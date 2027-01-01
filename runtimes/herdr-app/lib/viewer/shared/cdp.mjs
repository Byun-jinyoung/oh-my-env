// Headless Chrome over --remote-debugging-pipe: no DevTools TCP port, so nothing else on this Mac can attach.
import { spawn } from "node:child_process";
import { lstatSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = process.env.VIEWER_CHROME ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
export const PROFILE_PREFIX = "herdr-viewer-b-";
export const ORPHAN_PROFILE_MS = 30 * 60 * 1000;

export function pidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try { process.kill(pid, 0); return true; } catch { return false; }
}

// Sweep abandoned herdr-viewer-b-* Chrome profiles (dead owning engine PID, or unowned >30m old).
export function sweepOrphanProfiles(
  baseTmp = process.env.TMPDIR ?? tmpdir(),
  { maxAgeMs = ORPHAN_PROFILE_MS, now = Date.now(), isAlive = pidAlive } = {},
) {
  let removed = 0;
  let entries;
  try { entries = readdirSync(baseTmp); } catch { return 0; }
  for (const name of entries) {
    if (!name.startsWith(PROFILE_PREFIX)) continue;
    const full = join(baseTmp, name);
    let s;
    try { s = lstatSync(full); } catch { continue; }
    if (!s.isDirectory() || s.isSymbolicLink() || s.uid !== process.getuid()) continue;
    let deadOwner = false;
    const pidFile = join(full, ".engine.pid");
    try {
      const ps = lstatSync(pidFile);
      if (ps.isFile() && !ps.isSymbolicLink()) {
        const ownerPid = Number(readFileSync(pidFile, "utf8").trim());
        if (ownerPid === process.pid || isAlive(ownerPid)) continue;
        deadOwner = true;
      }
    } catch {
      // Older profile without .engine.pid: fall back to age threshold.
    }
    if (deadOwner || now - s.mtimeMs > maxAgeMs) {
      try { rmSync(full, { recursive: true, force: true }); removed += 1; } catch {}
    }
  }
  return removed;
}

// One Chrome. Every page gets its own window, so each stays visible and keeps painting.
export async function launchChrome({ scale = 1 } = {}) {
  const profile = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), PROFILE_PREFIX));
  try { writeFileSync(join(profile, ".engine.pid"), `${process.pid}\n`, { mode: 0o600 }); } catch {}
  const proc = spawn(CHROME, ["--headless=new", "--remote-debugging-pipe", `--user-data-dir=${profile}`,
    `--force-device-scale-factor=${scale}`,
    "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--mute-audio",
    "--disable-background-networking", "--disable-component-update", "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows", "--use-angle=metal", "about:blank"],
    { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });
  const exited = new Promise((ok) => proc.once("exit", ok));
  // Chrome's helpers can still be writing for a moment after it exits, so a failed delete is retried.
  const cleaned = exited.then(async () => {
    for (let i = 0; i < 20; i++) {
      try { return rmSync(profile, { recursive: true, force: true }); } catch { await new Promise((r) => setTimeout(r, 250)); }
    }
    console.error(`could not delete the browser profile ${profile}`);
  });

  let id = 0, rest = "";
  const waiting = new Map(), listeners = new Map(); // listeners: "<sessionId> <event>"
  const failAll = (why) => { for (const { fail } of waiting.values()) fail(new Error(why)); waiting.clear(); };
  proc.on("error", (e) => failAll(`Chrome: ${e.message}`));
  exited.then(() => failAll("Chrome exited"));
  proc.stdio[3].on("error", () => {});
  proc.stdio[4].setEncoding("utf8").on("data", (chunk) => {
    const parts = (rest + chunk).split("\0");
    rest = parts.pop();
    for (const part of parts) {
      const m = JSON.parse(part);
      if (m.id) {
        const w = waiting.get(m.id);
        waiting.delete(m.id);
        if (m.error) w?.fail(new Error(m.error.message)); else w?.ok(m.result);
      } else listeners.get(`${m.sessionId} ${m.method}`)?.(m.params);
    }
  });
  const raw = (method, params = {}, sessionId) => new Promise((ok, fail) => {
    if (proc.exitCode !== null || proc.signalCode) return fail(new Error("Chrome exited"));
    const n = ++id;
    const timer = setTimeout(() => { waiting.delete(n); fail(new Error(`${method}: Chrome did not answer`)); }, 30000);
    waiting.set(n, { ok: (v) => { clearTimeout(timer); ok(v); }, fail: (e) => { clearTimeout(timer); fail(e); } });
    proc.stdio[3].write(JSON.stringify({ id: n, method, params, sessionId }) + "\0");
  });

  const { targetInfos } = await raw("Target.getTargets");
  let spare = targetInfos.find((t) => t.type === "page").targetId;
  async function newPage(url, { width = 900, height = 700 } = {}) {
    const first = spare;
    spare = null;
    const targetId = first ?? (await raw("Target.createTarget", { url: "about:blank", newWindow: true })).targetId;
    const { sessionId } = await raw("Target.attachToTarget", { targetId, flatten: true });
    const send = (method, params) => raw(method, params, sessionId);
    const evaluate = async (expression) => {
      const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
      return r.result.value;
    };
    const resize = (w, h) => send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 0, mobile: false });
    await send("Page.enable");
    await send("Emulation.setFocusEmulationEnabled", { enabled: true });
    await resize(width, height);
    await send("Page.navigate", { url });
    return { send, evaluate, resize, pid: proc.pid, exited, on: (event, fn) => listeners.set(`${sessionId} ${event}`, fn),
      close: async () => {
        for (const key of listeners.keys()) if (key.startsWith(`${sessionId} `)) listeners.delete(key);
        await raw("Target.closeTarget", { targetId }).catch(() => {});
      } };
  }
  return { newPage, pid: proc.pid, exited,
    close: async () => {
      raw("Browser.close").catch(() => {});
      const force = setTimeout(() => proc.kill("SIGKILL"), 3000);
      await cleaned;
      clearTimeout(force);
    } };
}

// A Chrome with one page; closing the page closes the Chrome.
export async function headless(url, options = {}) {
  const browser = await launchChrome(options);
  try {
    return { ...(await browser.newPage(url, options)), close: browser.close };
  } catch (e) {
    await browser.close().catch(() => {});
    throw e;
  }
}

// Waits for viewer.js to finish; throws on timeout so callers never mistake "still loading" for "shown".
// The URL check matters when a page is reused: the previous document can still answer for a moment.
export async function settled(page, url, ms = 60000) {
  for (const end = Date.now() + ms; Date.now() < end; await new Promise((r) => setTimeout(r, 50))) {
    const state = await page.evaluate(`location.href === ${JSON.stringify(url)} ? window.viewerState ?? null : null`).catch(() => null);
    if (state && state.status !== "loading") return state;
  }
  throw new Error("the viewer page did not finish loading");
}
