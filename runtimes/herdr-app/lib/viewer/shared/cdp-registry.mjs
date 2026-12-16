// Cross-engine Headless Chrome slot registry (`<appHome>/viewer-cache/chrome-slots.json`).
// Caps concurrent Chrome instances (`VIEWER_MAX_CHROME`, default 2) by hibernating LRU idle engines over loopback `{ t: "sleep" }`.

import { randomBytes } from "node:crypto";
import { chmodSync, closeSync, existsSync, lstatSync, mkdirSync, openSync, readFileSync, renameSync, rmSync, writeFileSync, writeSync } from "node:fs";
import net from "node:net";
import { join } from "node:path";
import { HOME } from "./cache.mjs";
import { pidAlive } from "./cdp.mjs";

const SLOTS_FILE = "chrome-slots.json";
const LOCK_FILE = ".chrome-slots.lock";

function cacheRoot(home = HOME) {
  const dir = join(home, "viewer-cache");
  mkdirSync(dir, { mode: 0o700, recursive: true });
  const s = lstatSync(dir);
  if (!s.isDirectory() || s.isSymbolicLink() || s.uid !== process.getuid()) {
    throw new Error("refusing an unsafe cache folder: viewer-cache");
  }
  if (s.mode & 0o077) chmodSync(dir, 0o700);
  return dir;
}

function withSlotsLock(root, fn) {
  const lockPath = join(root, LOCK_FILE);
  for (let attempt = 0; attempt < 40; attempt++) {
    try {
      const fd = openSync(lockPath, "wx", 0o600);
      try { writeSync(fd, `${process.pid}\n`); } finally { closeSync(fd); }
      try {
        return fn();
      } finally {
        rmSync(lockPath, { force: true });
      }
    } catch (e) {
      if (e?.code !== "EEXIST") throw e;
      try {
        const st = lstatSync(lockPath);
        const owner = st.isFile() && !st.isSymbolicLink() ? Number(readFileSync(lockPath, "utf8").trim()) : 0;
        if ((owner && !pidAlive(owner)) || Date.now() - st.mtimeMs > 5000) {
          rmSync(lockPath, { force: true });
          continue;
        }
      } catch {}
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 25);
    }
  }
  throw new Error("Could not acquire chrome-slots registry lock");
}

function loadSlotsUnlocked(root) {
  const target = join(root, SLOTS_FILE);
  try {
    const st = lstatSync(target);
    if (st.isSymbolicLink() || !st.isFile()) throw new Error(`Refusing symlink or non-regular file: ${target}`);
    const parsed = JSON.parse(readFileSync(target, "utf8"));
    const rawSlots = parsed?.slots && typeof parsed.slots === "object" ? parsed.slots : {};
    const clean = {};
    for (const [sub, row] of Object.entries(rawSlots)) {
      if (row && typeof row === "object" && Number.isInteger(row.pid) && pidAlive(row.pid)) {
        clean[sub] = {
          subdir: sub,
          port: Number(row.port) || 0,
          pid: row.pid,
          lastActiveAt: Number(row.lastActiveAt) || 0,
        };
      }
    }
    return clean;
  } catch (e) {
    if (e?.code === "ENOENT") return {};
    throw e;
  }
}

function saveSlotsUnlocked(root, slots) {
  const target = join(root, SLOTS_FILE);
  try {
    const st = lstatSync(target);
    if (st.isSymbolicLink() || !st.isFile()) throw new Error(`Refusing symlink or non-regular file: ${target}`);
  } catch (e) {
    if (e?.code !== "ENOENT") throw e;
  }
  const tmp = join(root, `.${SLOTS_FILE}.${randomBytes(6).toString("hex")}.tmp`);
  try {
    writeFileSync(tmp, JSON.stringify({ schema: 1, slots }) + "\n", { mode: 0o600 });
    chmodSync(tmp, 0o600);
    renameSync(tmp, target);
  } catch (e) {
    rmSync(tmp, { force: true });
    throw e;
  }
}

export function readChromeSlots(appHome) {
  const root = cacheRoot(appHome);
  return withSlotsLock(root, () => loadSlotsUnlocked(root));
}

export function defaultSendSleep(slot, appHome) {
  return new Promise((done) => {
    try {
      const infoPath = join(cacheRoot(appHome), slot.subdir, "engine.json");
      if (!existsSync(infoPath) || lstatSync(infoPath).isSymbolicLink()) return done({ ok: false });
      const { port, token } = JSON.parse(readFileSync(infoPath, "utf8"));
      if (!port || !token) return done({ ok: false });
      let out = "";
      const s = net.connect(port, "127.0.0.1", () => {
        s.write(`${JSON.stringify({ t: "hello", role: "launcher", token })}\n{"t":"sleep"}\n`);
      });
      s.setTimeout(2500, () => { s.destroy(); done({ ok: false }); });
      s.setEncoding("utf8")
        .on("data", (d) => { out += d; })
        .on("error", () => done({ ok: false }))
        .on("close", () => {
          try { done(JSON.parse(out.trim())); } catch { done({ ok: false }); }
        });
    } catch {
      done({ ok: false });
    }
  });
}

export async function acquireChromeSlot({
  appHome,
  subdir,
  port = 0,
  pid = process.pid,
  maxChrome = Number(process.env.VIEWER_MAX_CHROME ?? 2),
  now = Date.now(),
  sendSleep = defaultSendSleep,
} = {}) {
  const cap = Math.max(1, Number(maxChrome) || 2);
  const root = cacheRoot(appHome);
  const tried = new Set(), evicted = [];
  // A victim keeps its slot until it confirms; the cap is re-checked under the lock on every pass.
  for (;;) {
    const victim = withSlotsLock(root, () => {
      const slots = loadSlotsUnlocked(root);
      const others = Object.values(slots)
        .filter((s) => s.subdir !== subdir)
        .sort((a, b) => a.lastActiveAt - b.lastActiveAt);
      if (others.length < cap) {
        slots[subdir] = { subdir, port, pid, lastActiveAt: now };
        saveSlotsUnlocked(root, slots);
        return null;
      }
      return others.find((s) => !tried.has(s.subdir)) ?? false;
    });
    if (victim === null) return { ok: true, evicted };
    if (victim === false) return { ok: false, reason: "chrome-cap-exhausted", evicted };
    tried.add(victim.subdir);
    const reply = await Promise.resolve().then(() => sendSleep(victim, appHome)).catch(() => null);
    if (!reply?.ok) continue;
    withSlotsLock(root, () => {
      const slots = loadSlotsUnlocked(root);
      const current = slots[victim.subdir];
      // Changed since we read it: it woke or was replaced, so this "ok" does not cover it.
      if (current && (current.pid !== victim.pid || current.lastActiveAt !== victim.lastActiveAt)) return;
      delete slots[victim.subdir];
      saveSlotsUnlocked(root, slots);
      evicted.push(victim.subdir);
    });
  }
}

export function touchChromeSlot({ appHome, subdir, port = 0, pid = process.pid, now = Date.now() } = {}) {
  try {
    const root = cacheRoot(appHome);
    withSlotsLock(root, () => {
      const slots = loadSlotsUnlocked(root);
      if (slots[subdir]) {
        slots[subdir].lastActiveAt = now;
        if (port) slots[subdir].port = port;
        slots[subdir].pid = pid;
        saveSlotsUnlocked(root, slots);
      }
    });
  } catch {}
}

export function releaseChromeSlot({ appHome, subdir } = {}) {
  try {
    const root = cacheRoot(appHome);
    withSlotsLock(root, () => {
      const slots = loadSlotsUnlocked(root);
      if (subdir in slots) {
        delete slots[subdir];
        saveSlotsUnlocked(root, slots);
      }
    });
  } catch {}
}
