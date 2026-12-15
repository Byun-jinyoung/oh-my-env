// Headless Chrome over --remote-debugging-pipe: no DevTools TCP port, so nothing else on this Mac can attach.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = process.env.VIEWER_CHROME ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

export async function headless(url, { width = 900, height = 700, scale = 1 } = {}) {
  const profile = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-viewer-b-"));
  const proc = spawn(CHROME, ["--headless=new", "--remote-debugging-pipe", `--user-data-dir=${profile}`,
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
  const waiting = new Map(), listeners = new Map();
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
      } else listeners.get(m.method)?.(m.params);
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
  const { sessionId } = await raw("Target.attachToTarget", { targetId: targetInfos.find((t) => t.type === "page").targetId, flatten: true });
  const send = (method, params) => raw(method, params, sessionId);
  const evaluate = async (expression) => {
    const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
    return r.result.value;
  };
  const resize = (w, h, s = scale) => send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: s, mobile: false });
  await send("Page.enable");
  await resize(width, height);
  await send("Page.navigate", { url });
  return { send, evaluate, resize, pid: proc.pid, exited, on: (event, fn) => listeners.set(event, fn),
    close: async () => {
      raw("Browser.close").catch(() => {});
      const force = setTimeout(() => proc.kill("SIGKILL"), 3000);
      await cleaned;
      clearTimeout(force);
    } };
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
