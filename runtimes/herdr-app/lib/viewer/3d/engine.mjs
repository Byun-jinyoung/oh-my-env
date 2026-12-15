// viewer-3d engine: headless Chrome -> JPEG files in <appHome>/viewer-cache/3d -> the Herdr mod, and pointer input back.
// Started by open.mjs. Quits, and deletes its folder, GRACE ms after the last pane disconnects.
import { randomBytes, timingSafeEqual } from "node:crypto";
import { chmodSync, closeSync, existsSync, lstatSync, openSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync, writeSync } from "node:fs";
import { rename, unlink, writeFile } from "node:fs/promises";
import net from "node:net";
import { homedir } from "node:os";
import { join } from "node:path";
import { cacheDir } from "../shared/cache.mjs";
import { headless, pidAlive, settled, sweepOrphanProfiles } from "../shared/cdp.mjs";
import { prepare } from "../shared/assets.mjs";
import { remote } from "../shared/remote.mjs";
import { serve } from "../shared/server.mjs";

const HOME = process.env.HERDR_APP_HOME?.trim() || join(homedir(), ".config/herdr-app");
const REL = "viewer-cache/3d";
const SCALE = Number(process.env.VIEWER_SCALE ?? 2), QUALITY = Number(process.env.VIEWER_QUALITY ?? 75);
const KEEP = 8, GRACE = 15000, STILL = 250, MAX_LINE = 64 * 1024, MAX_STATS = 2000;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, Number(v) || 0));
const pushStat = (arr, v) => { arr.push(v); if (arr.length > MAX_STATS) arr.splice(0, arr.length - MAX_STATS); };

// Symlink-safe setup of viewer-cache/3d + atomic startup lock + port liveness check + orphan profile sweep.
const DIR = cacheDir("3d", HOME);
const INFO_PATH = join(DIR, "engine.json");
const LOCK_PATH = join(DIR, ".engine.lock");

function portAlive(port) {
  if (!Number.isInteger(port) || port <= 0) return Promise.resolve(false);
  return new Promise((done) => {
    const s = net.connect(port, "127.0.0.1");
    const finish = (ok) => { s.destroy(); done(ok); };
    s.setTimeout(200, () => finish(false));
    s.once("connect", () => finish(true));
    s.once("error", () => finish(false));
  });
}

function readPrevPort() {
  try {
    const st = lstatSync(INFO_PATH);
    if (st.isFile() && !st.isSymbolicLink()) return Number(JSON.parse(readFileSync(INFO_PATH, "utf8"))?.port) || 0;
  } catch {}
  return 0;
}

async function claimEngineLock() {
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const fd = openSync(LOCK_PATH, "wx", 0o600);
      try { writeSync(fd, `${process.pid}\n`); } finally { closeSync(fd); }
      return;
    } catch (e) {
      if (e?.code !== "EEXIST") throw e;
      let lockSt = null, lockPid = 0;
      try {
        lockSt = lstatSync(LOCK_PATH);
        if (lockSt.isFile() && !lockSt.isSymbolicLink()) lockPid = Number(readFileSync(LOCK_PATH, "utf8").trim());
      } catch {}
      const prevPort = readPrevPort();
      if (await portAlive(prevPort)) throw new Error(`another viewer-3d engine is already running on port ${prevPort}`);
      if (lockPid && lockPid !== process.pid && pidAlive(lockPid) && lockSt && Date.now() - lockSt.mtimeMs < 5000) {
        throw new Error(`another viewer-3d engine (pid ${lockPid}) is already starting`);
      }
      rmSync(LOCK_PATH, { force: true });
    }
  }
  throw new Error("could not acquire viewer-3d engine startup lock");
}

await claimEngineLock();
const prevPort = readPrevPort();
if (await portAlive(prevPort)) {
  rmSync(LOCK_PATH, { force: true });
  throw new Error(`another viewer-3d engine is already running on port ${prevPort}`);
}
for (const name of readdirSync(DIR)) {
  const full = join(DIR, name);
  try {
    const st = lstatSync(full);
    if (st.isFile() && !st.isSymbolicLink() && /^(?:\.?f\d+\.jpg|engine\.json(?:\.tmp)?)$/.test(name)) {
      rmSync(full, { force: true });
    }
  } catch {}
}
sweepOrphanProfiles();

const token = randomBytes(24).toString("hex");
const views = new Set();
let server, page, size = { w: 900, h: 700 }, n = 0, note = "Loading…", lastFrame = null;
const stats = { opened: 0, readyMs: null, frames: [], shown: [], inputToFrame: [] };
const tell = (message, to = views) => { for (const s of to) if (s.writableLength < 256 * 1024) s.write(JSON.stringify(message) + "\n"); };

// ---- frames ----
let writing = false, queued = null, lastCast = null, stillTimer = null, inputAt = null;
async function publish(bytes) {
  if (writing) { queued = bytes; return; } // only the newest waits
  writing = true;
  const name = `f${++n}.jpg`, id = n, tmp = join(DIR, `.${name}`);
  try {
    await writeFile(tmp, bytes);
    await rename(tmp, join(DIR, name)); // a new path per frame: Herdr caches image() by path
    lastFrame = { t: "frame", n: id, file: `${REL}/${name}` };
    const now = performance.now();
    pushStat(stats.frames, now);
    if (inputAt) { pushStat(stats.inputToFrame, now - inputAt); inputAt = null; }
    tell(lastFrame);
    unlink(join(DIR, `f${id - KEEP}.jpg`)).catch(() => {});
  } finally { writing = false; }
  if (queued) { const next = queued; queued = null; await publish(next); }
}
// Once the page is still, replace the last stream frame with a sharper one. Never during a drag, and input waits for it:
// a press that lands while Chrome takes a screenshot turned the molecule the wrong way in 3 of 9 runs.
let sharpening = null, held = false, streamed = false;
function sharpenLater() {
  clearTimeout(stillTimer);
  stillTimer = setTimeout(async () => {
    if (held || sending || !page || !streamed) return;
    const target = page;
    streamed = false;
    sharpening = target.send("Page.captureScreenshot", { format: "jpeg", quality: 95 }).catch(() => null);
    const shot = await sharpening;
    sharpening = null;
    if (shot && target === page && !inputs.length) await publish(Buffer.from(shot.data, "base64"));
  }, STILL);
}

async function cast() {
  const target = page;
  await target.resize(size.w, size.h, SCALE);
  await target.send("Page.stopScreencast");
  await target.send("Page.startScreencast", { format: "jpeg", quality: QUALITY, maxWidth: size.w * SCALE, maxHeight: size.h * SCALE });
  streamed = true; // a page that never changes may send no frame at all, so take at least one still
  sharpenLater();
}

let opening = Promise.resolve();
const open = (target) => (opening = opening.catch(() => {}).then(() => load(target)));
async function load(target) {
  let next;
  try { // a bad path throws before the current page is touched
    if (target.machine) tell({ t: "state", note: note = `Copying from ${target.machine}…` });
    const prepared = await prepare(target, { assets: target.assets });
    next = await serve(prepared.file, prepared);
  } catch (e) {
    lastFrame = null;
    tell({ t: "state", note: note = `Cannot open this file: ${e.message}` });
    throw e;
  }
  const started = performance.now();
  Object.assign(stats, { opened: stats.opened + 1, readyMs: null, frames: [], shown: [], inputToFrame: [] });
  clearTimeout(stillTimer);
  const oldServer = server;
  server = next; lastFrame = lastCast = null;
  tell({ t: "state", note: note = "Loading…" });
  if (page) await page.send("Page.navigate", { url: next.url });
  else await launch(next.url);
  oldServer?.close();
  const state = await settled(page, next.url).catch((e) => {
    tell({ t: "state", note: note = `Cannot show this file: ${e.message}` });
    throw e;
  });
  stats.readyMs = Math.round(performance.now() - started);
  Object.assign(stats, { status: state.status, error: state.error, atoms: state.atoms });
  await cast();
}
async function launch(url) {
  const opened = page = await headless(url, { width: size.w, height: size.h, scale: SCALE });
  opened.on("Page.screencastFrame", ({ data, sessionId }) => {
    opened.send("Page.screencastFrameAck", { sessionId }).catch(() => {});
    if (page !== opened || !stats.readyMs || data === lastCast) return; // a still screenshot makes Chrome resend an identical frame
    lastCast = data;
    streamed = true;
    publish(Buffer.from(data, "base64")).catch((e) => tell({ t: "state", note: note = `Cannot write a frame: ${e.message}` }));
    sharpenLater();
  });
  opened.exited.then(() => {
    if (page !== opened) return;
    page = null;
    tell({ t: "state", note: note = "The browser stopped. Open the file again." });
  });
}

// ---- input: one event in flight; moves keep only the newest, wheel deltas add up, presses keep their order ----
const inputs = [];
let sending = false, pressed = false, firstMove = null;
function input(event) {
  const last = inputs.at(-1);
  if (event.type === "mousePressed") pressed = true;
  else if (pressed) { pressed = false; firstMove = event; }
  if (last && last !== firstMove && last.type === event.type && event.type === "mouseMoved" && event !== firstMove) inputs[inputs.length - 1] = event;
  else if (last && last.type === event.type && event.type === "mouseWheel") { last.deltaX += event.deltaX; last.deltaY += event.deltaY; }
  else inputs.push(event);
  pump();
}
async function pump() {
  if (sending || !page) return;
  sending = true;
  while (inputs.length && page) {
    await sharpening;
    const event = inputs.shift();
    if (event.buttons || event.type === "mouseWheel") inputAt ??= performance.now();
    if (event.type === "mousePressed") held = true;
    await page.send("Input.dispatchMouseEvent", event).catch(() => {});
    if (event.type === "mouseReleased") held = false;
  }
  sending = false;
  sharpenLater();
}
const modifiers = (m = {}) => (m.alt ? 1 : 0) | (m.control ? 2 : 0) | (m.platform ? 4 : 0) | (m.shift ? 8 : 0);

const fromView = {
  size(m) {
    const w = Math.round(clamp(m.w, 100, 4000)), h = Math.round(clamp(m.h, 100, 4000));
    if (w === size.w && h === size.h) return;
    size = { w, h };
    if (page && stats.readyMs) cast().catch(() => {});
  },
  mouse(m) {
    if (!["mouseMoved", "mousePressed", "mouseReleased"].includes(m.type) || !["none", "left", "right", "middle"].includes(m.button)) return;
    input({ type: m.type, x: clamp(m.x, -5, 5) * size.w, y: clamp(m.y, -5, 5) * size.h, button: m.button,
      buttons: clamp(m.buttons, 0, 7), clickCount: clamp(m.clicks, 0, 3), modifiers: modifiers(m.mods) });
  },
  wheel(m) {
    input({ type: "mouseWheel", x: clamp(m.x, 0, 1) * size.w, y: clamp(m.y, 0, 1) * size.h,
      deltaX: clamp(m.dx, -5000, 5000), deltaY: clamp(m.dy, -5000, 5000), modifiers: modifiers(m.mods) });
  },
  shown() { pushStat(stats.shown, performance.now()); },
};
const fromLauncher = {
  async open(m, socket) {
    try {
      const done = open({ ...(m.machine ? remote(m.machine, m.path, m.cwd) : { file: String(m.file) }), assets: m.assets === true });
      if (m.wait === false) { socket.end('{"ok":true}\n'); return await done.catch(() => {}); }
      await done; socket.end(JSON.stringify({ ok: stats.status === "ready", views: views.size, ...summary() }) + "\n"); }
    catch (e) { socket.end(JSON.stringify({ ok: false, views: views.size, error: e.message }) + "\n"); }
  },
  views(_m, socket) { socket.end(JSON.stringify({ ok: true, views: views.size }) + "\n"); },
  stats(m, socket) { socket.end(JSON.stringify(summary()) + "\n"); if (m.reset) Object.assign(stats, { frames: [], shown: [], inputToFrame: [] }); },
  eval(m, socket) { Promise.resolve().then(() => page.evaluate(String(m.js))).then((value) => socket.end(JSON.stringify({ value }) + "\n"), (e) => socket.end(JSON.stringify({ error: e.message }) + "\n")); },
  quit(_m, socket) { socket.end("{}\n"); quit(0); },
};
const pick = (list, q) => list.length ? Math.round([...list].sort((a, b) => a - b)[Math.floor((list.length - 1) * q)]) : null;
function summary() {
  const gaps = (t) => t.slice(1).map((v, i) => v - t[i]).filter((g) => g < STILL);
  const rate = (t) => { const g = gaps(t); return g.length ? Math.round(10000 / (g.reduce((a, b) => a + b, 0) / g.length)) / 10 : null; };
  return { status: stats.status, error: stats.error, atoms: stats.atoms, readyMs: stats.readyMs, size, scale: SCALE, frames: stats.frames.length,
    fps: rate(stats.frames), shown: stats.shown.length, shownFps: rate(stats.shown),
    gapP95: pick(gaps(stats.frames), 0.95), inputToFrameP50: pick(stats.inputToFrame, 0.5), inputToFrameP95: pick(stats.inputToFrame, 0.95) };
}

// ---- connections ----
let graceTimer = null, pingTimer = null, quitting = false;
const armGrace = () => { clearTimeout(graceTimer); graceTimer = setTimeout(() => { if (!views.size) quit(0); }, GRACE); };
async function quit(code = 0) {
  if (quitting) return;
  quitting = true;
  clearTimeout(graceTimer);
  clearTimeout(stillTimer);
  clearInterval(pingTimer);
  try { listener.close(); } catch {}
  await page?.close().catch(() => {});
  try { server?.close(); } catch {}
  try {
    const st = lstatSync(DIR);
    if (st.isDirectory() && !st.isSymbolicLink()) rmSync(DIR, { recursive: true, force: true });
  } catch {}
  process.exit(code);
}
process.on("SIGTERM", () => quit(0)).on("SIGINT", () => quit(0));
process.on("uncaughtException", (err) => { console.error(err); quit(1); });
process.on("unhandledRejection", (err) => { console.error(err); quit(1); });

const listener = net.createServer((socket) => {
  let rest = "", handlers = null;
  socket.setNoDelay(true).setEncoding("utf8");
  socket.on("error", () => {}).on("close", () => { if (views.delete(socket)) armGrace(); });
  socket.on("data", (chunk) => {
    const lines = (rest + chunk).split("\n");
    rest = lines.pop();
    if (rest.length > MAX_LINE) return socket.destroy();
    for (const line of lines) {
      let m;
      try { m = JSON.parse(line); } catch { return socket.destroy(); }
      if (!handlers) {
        const given = Buffer.from(String(m?.token ?? "")), want = Buffer.from(token);
        if (m?.t !== "hello" || given.length !== want.length || !timingSafeEqual(given, want)) return socket.destroy();
        handlers = m.role === "view" ? fromView : fromLauncher;
        if (m.role === "view") { views.add(socket); tell(lastFrame ?? { t: "state", note }, [socket]); }
      } else if (Object.hasOwn(handlers, m?.t)) handlers[m.t](m, socket);
    }
  });
});
pingTimer = setInterval(() => tell({ t: "ping" }), 10000);
listener.listen(0, "127.0.0.1", () => {
  writeFileSync(`${INFO_PATH}.tmp`, JSON.stringify({ port: listener.address().port, token, pid: process.pid }), { mode: 0o600 });
  chmodSync(`${INFO_PATH}.tmp`, 0o600);
  renameSync(`${INFO_PATH}.tmp`, INFO_PATH);
  armGrace();
});
