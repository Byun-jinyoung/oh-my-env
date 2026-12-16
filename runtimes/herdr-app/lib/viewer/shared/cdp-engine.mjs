// Shared headless-Chrome CDP screencast engine for viewer-3d and viewer-html.
// Streams JPEG frames under <appHome>/viewer-cache/<cacheSubdir> and forwards pointer/wheel/key input back.
import { randomBytes, timingSafeEqual } from "node:crypto";
import { chmodSync, closeSync, lstatSync, openSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync, writeSync } from "node:fs";
import { rename, unlink, writeFile } from "node:fs/promises";
import net from "node:net";
import { homedir } from "node:os";
import { basename, extname, join } from "node:path";
import { prepare } from "./assets.mjs";
import { cacheDir } from "./cache.mjs";
import { headless, pidAlive, settled, sweepOrphanProfiles } from "./cdp.mjs";
import { acquireChromeSlot, releaseChromeSlot, touchChromeSlot } from "./cdp-registry.mjs";
import { cdpModifiers, mapGpuiKeyToCdp, navKeyEvents } from "./keys.mjs";
import { KINDS } from "./kinds.mjs";
import * as remoteMod from "./remote.mjs";
import { serve } from "./server.mjs";
import { createFileWatcher } from "./watch.mjs";

const HOME = process.env.HERDR_APP_HOME?.trim() || join(homedir(), ".config/herdr-app");
const SCALE = Number(process.env.VIEWER_SCALE ?? 2), QUALITY = Number(process.env.VIEWER_QUALITY ?? 75);
const KEEP = 8, STILL = 250, MAX_LINE = 64 * 1024, MAX_STATS = 2000;
const GRACE = Number(process.env.VIEWER_GRACE_MS ?? 15000);
const INITIAL_GRACE = Number(process.env.VIEWER_INITIAL_GRACE_MS ?? 120000);
const IDLE_SLEEP = Number(process.env.VIEWER_IDLE_SLEEP_MS ?? 180000);
const HANDSHAKE_MS = Number(process.env.VIEWER_HANDSHAKE_MS ?? 5000);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, Number(v) || 0));
const pushStat = (arr, v) => { arr.push(v); if (arr.length > MAX_STATS) arr.splice(0, arr.length - MAX_STATS); };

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

export async function startCdpEngine({
  modName = "viewer-3d",
  cacheSubdir = "3d",
  allowKinds = null,
  rejectHint = null,
  defaultAssets = false,
  defaultWatch = false,
  enableKeys = false,
} = {}) {
  const REL = `viewer-cache/${cacheSubdir}`;
  const DIR = cacheDir(cacheSubdir, HOME);
  const INFO_PATH = join(DIR, "engine.json");
  const LOCK_PATH = join(DIR, ".engine.lock");

  const readPrevPort = () => {
    try {
      const st = lstatSync(INFO_PATH);
      if (st.isFile() && !st.isSymbolicLink()) return Number(JSON.parse(readFileSync(INFO_PATH, "utf8"))?.port) || 0;
    } catch {}
    return 0;
  };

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
        if (await portAlive(prevPort)) throw new Error(`another ${modName} engine is already running on port ${prevPort}`);
        if (lockSt && Date.now() - lockSt.mtimeMs < 5000 && (!lockPid || (lockPid !== process.pid && pidAlive(lockPid)))) {
          throw new Error(`another ${modName} engine (pid ${lockPid || "starting"}) is already starting`);
        }
        rmSync(LOCK_PATH, { force: true });
      }
    }
    throw new Error(`could not acquire ${modName} engine startup lock`);
  }

  await claimEngineLock();
  const prevPort = readPrevPort();
  if (await portAlive(prevPort)) {
    rmSync(LOCK_PATH, { force: true });
    throw new Error(`another ${modName} engine is already running on port ${prevPort}`);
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
  let server, page, watcher = null, watchKey = "", currentTarget = null;
  let sleepingHash = "", waking = null, idleTimer = null, lastSlotTouch = 0;
  let size = { w: 900, h: 700 }, n = 0, note = "Loading…", lastFrame = null, lastMeta = null, reloadSeq = 0;
  const stats = { opened: 0, readyMs: null, frames: [], shown: [], inputToFrame: [] };
  const tell = (message, to = views) => { for (const s of to) if (s.writableLength < 256 * 1024) s.write(JSON.stringify(message) + "\n"); };

  let writing = false, queued = null, lastCast = null, stillTimer = null, inputAt = null;
  async function publish(bytes) {
    if (writing) { queued = bytes; return; }
    writing = true;
    const name = `f${++n}.jpg`, id = n, tmp = join(DIR, `.${name}`);
    try {
      await writeFile(tmp, bytes);
      await rename(tmp, join(DIR, name));
      lastFrame = { t: "frame", n: id, file: `${REL}/${name}` };
      const now = performance.now();
      pushStat(stats.frames, now);
      if (inputAt) { pushStat(stats.inputToFrame, now - inputAt); inputAt = null; }
      tell(lastFrame);
      unlink(join(DIR, `f${id - KEEP}.jpg`)).catch(() => {});
    } finally { writing = false; }
    if (queued) { const next = queued; queued = null; await publish(next); }
  }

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
    streamed = true;
    sharpenLater();
  }

  async function readIframeHash(targetPage = page) {
    if (!targetPage) return "";
    try {
      const { targetInfos } = await targetPage.send("Target.getTargets");
      const iframeUrl = targetInfos?.find((t) => t.type === "iframe")?.url ?? "";
      const h = iframeUrl ? new URL(iframeUrl).hash : "";
      return /^#[A-Za-z0-9._~:@!$&'()*+,;=%/-]*$/.test(h) ? h : "";
    } catch { return ""; }
  }

  function armIdle() {
    clearTimeout(idleTimer);
    if (!page || IDLE_SLEEP <= 0) return;
    idleTimer = setTimeout(() => { sleep().catch(() => {}); }, IDLE_SLEEP);
    idleTimer.unref?.();
  }

  function touchActivity() {
    armIdle();
    const now = Date.now();
    if (page && now - lastSlotTouch >= 5000) {
      lastSlotTouch = now;
      touchChromeSlot({ appHome: HOME, subdir: cacheSubdir, port: listener.address()?.port ?? 0 });
    }
  }

  async function sleepChrome() {
    clearTimeout(idleTimer);
    idleTimer = null;
    if (!page) {
      releaseChromeSlot({ appHome: HOME, subdir: cacheSubdir });
      return { ok: true, sleeping: Boolean(currentTarget), hadChrome: false };
    }
    const closing = page;
    await sharpening?.catch?.(() => {});
    const saved = await readIframeHash(closing);
    if (saved) sleepingHash = saved;
    page = null;
    dropInput();
    clearTimeout(stillTimer);
    try { server?.close(); } catch {}
    server = null;
    releaseChromeSlot({ appHome: HOME, subdir: cacheSubdir });
    await closing.close().catch(() => {});
    return { ok: true, sleeping: Boolean(currentTarget), hadChrome: true };
  }

  // Input aimed at a page that is gone must not be replayed into the next one.
  function dropInput() {
    inputs.length = 0;
    pressed = held = false;
  }

  function wakeIfSleeping() {
    if (page || !currentTarget || waking) return;
    waking = open(currentTarget, { isReload: true })
      .catch(() => {})
      .finally(() => {
        waking = null;
        pump();
      });
  }

  function resetWatcher(target, extraFiles = []) {
    watcher?.close();
    watcher = null;
    watchKey = "";
    if (!target?.watch) return;
    const files = [...extraFiles].sort();
    watchKey = files.join("\0");
    watcher = createFileWatcher({
      target,
      extraFiles: files,
      onChange: () => { open(target, { isReload: true }).catch(() => {}); },
      isPaused: () => views.size === 0,
      statRemoteFn: remoteMod.statRemote,
    });
  }

  let opening = Promise.resolve();
  const open = (target, opts = {}) => {
    if (!everConnected && !views.size) armGrace(INITIAL_GRACE);
    return (opening = opening.catch(() => {}).then(() => load(target, opts)));
  };
  // Queued with loads, so a sleep never closes a page mid-launch or releases the slot a load just took.
  const sleep = () => (opening = opening.catch(() => {}).then(sleepChrome));
  async function load(target, { isReload = false } = {}) {
    const asked = target.machine ? target.path : target.file;
    const ext = extname(asked).toLowerCase();
    const kind = KINDS[ext];
    if (allowKinds && kind && !allowKinds.includes(kind)) {
      const msg = rejectHint ? rejectHint(asked, kind) : `${modName} does not open ${kind} files`;
      lastFrame = null;
      tell({ t: "state", note: note = msg });
      throw new Error(msg);
    }
    const hash = isReload ? (page ? await readIframeHash() : sleepingHash) : "";
    if (!page && isReload) sleepingHash = "";
    let prepared, next;
    try {
      if (target.machine) tell({ t: "state", note: note = `Copying from ${target.machine}…` });
      prepared = await prepare(target, { assets: Boolean(target.assets), allowNet: Boolean(target.allowNet) });
      next = await serve(prepared.file, { ...prepared, allowNet: Boolean(target.allowNet), hash });
    } catch (e) {
      lastFrame = null;
      tell({ t: "state", note: note = `Cannot open this file: ${e.message}` });
      throw e;
    }
    const started = performance.now();
    Object.assign(stats, { opened: stats.opened + 1, readyMs: null, frames: [], shown: [], inputToFrame: [] });
    clearTimeout(stillTimer);
    const oldServer = server;
    server = next; lastCast = null;
    if (!isReload) {
      lastFrame = null;
      tell({ t: "state", note: note = "Loading…" });
    }
    if (page) {
      await page.send("Page.navigate", { url: next.url });
    } else {
      const slot = await acquireChromeSlot({ appHome: HOME, subdir: cacheSubdir, port: listener.address()?.port ?? 0 });
      if (!slot.ok) {
        server = oldServer;
        next.close();
        sleepingHash = hash || sleepingHash;
        dropInput();
        lastFrame = null;
        const message = "Chrome limit reached and the other viewer did not go to sleep. Try again in a moment.";
        tell({ t: "state", note: note = message });
        throw new Error(message);
      }
      await launch(next.url).catch((e) => {
        releaseChromeSlot({ appHome: HOME, subdir: cacheSubdir });
        throw e;
      });
    }
    oldServer?.close();
    const state = await settled(page, next.url).catch((e) => {
      tell({ t: "state", note: note = `Cannot show this file: ${e.message}` });
      throw e;
    });
    stats.readyMs = Math.round(performance.now() - started);
    Object.assign(stats, { status: state.status, error: state.error, atoms: state.atoms });
    currentTarget = target;
    const extraFiles = !target.machine && prepared.assets ? [...prepared.assets.keys()] : [];
    const nextWatchKey = [...extraFiles].sort().join("\0");
    if (!isReload || nextWatchKey !== watchKey) resetWatcher(target, extraFiles);
    reloadSeq += 1;
    lastMeta = {
      t: "meta",
      name: prepared.name ?? basename(prepared.file),
      source: target.machine ? `${target.machine}:${target.path}` : target.file,
      live: Boolean(target.watch),
      watching: Boolean(watcher),
      allowNet: Boolean(target.allowNet),
      refusedCount: prepared.refused?.length ?? 0,
      reloadSeq,
    };
    await cast();
    tell(lastMeta);
    touchActivity();
    if (!everConnected && !views.size) armGrace(INITIAL_GRACE);
  }

  async function launch(url) {
    const opened = page = await headless(url, { width: size.w, height: size.h, scale: SCALE });
    opened.on("Page.screencastFrame", ({ data, sessionId }) => {
      opened.send("Page.screencastFrameAck", { sessionId }).catch(() => {});
      if (page !== opened || !stats.readyMs || data === lastCast) return;
      lastCast = data;
      streamed = true;
      publish(Buffer.from(data, "base64")).catch((e) => tell({ t: "state", note: note = `Cannot write a frame: ${e.message}` }));
      sharpenLater();
    });
    opened.exited.then(() => {
      if (page !== opened) return;
      page = null;
      releaseChromeSlot({ appHome: HOME, subdir: cacheSubdir });
      tell({ t: "state", note: note = "The browser stopped. Open the file again." });
    });
  }

  const inputs = [];
  let sending = false, pressed = false, firstMove = null;
  function input(event, method = "Input.dispatchMouseEvent") {
    const item = { method, event };
    const last = inputs.at(-1);
    if (method === "Input.dispatchMouseEvent") {
      if (event.type === "mousePressed") pressed = true;
      else if (pressed) { pressed = false; firstMove = item; }
      if (last && last !== firstMove && last.method === method && last.event.type === event.type && event.type === "mouseMoved" && item !== firstMove) {
        inputs[inputs.length - 1] = item;
      } else if (last && last.method === method && last.event.type === event.type && event.type === "mouseWheel") {
        last.event.deltaX += event.deltaX; last.event.deltaY += event.deltaY;
      } else inputs.push(item);
    } else inputs.push(item);
    const realAction = method !== "Input.dispatchMouseEvent" || event.type !== "mouseMoved" || pressed;
    if (realAction) {
      touchActivity();
      if (!page) wakeIfSleeping();
    }
    pump();
  }
  async function pump() {
    if (sending || !page) return;
    sending = true;
    while (inputs.length && page) {
      await sharpening;
      if (!page || !inputs.length) break; // a sleep emptied the queue while we waited
      const { method, event } = inputs.shift();
      if (method === "Input.dispatchKeyEvent" || event.buttons || event.type === "mouseWheel") inputAt ??= performance.now();
      if (method === "Input.dispatchMouseEvent" && event.type === "mousePressed") held = true;
      await page.send(method, event).catch(() => {});
      if (method === "Input.dispatchMouseEvent" && event.type === "mouseReleased") held = false;
    }
    sending = false;
    sharpenLater();
  }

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
        buttons: clamp(m.buttons, 0, 7), clickCount: clamp(m.clicks, 0, 3), modifiers: cdpModifiers(m.mods) });
    },
    wheel(m) {
      input({ type: "mouseWheel", x: clamp(m.x, 0, 1) * size.w, y: clamp(m.y, 0, 1) * size.h,
        deltaX: clamp(m.dx, -5000, 5000), deltaY: clamp(m.dy, -5000, 5000), modifiers: cdpModifiers(m.mods) });
    },
    key(m) {
      if (!enableKeys) return;
      for (const ev of mapGpuiKeyToCdp(m)) input(ev, "Input.dispatchKeyEvent");
    },
    nav(m) {
      if (!enableKeys) return;
      for (const ev of navKeyEvents(m.dir)) input(ev, "Input.dispatchKeyEvent");
    },
    reload() {
      if (currentTarget) open(currentTarget, { isReload: true }).catch(() => {});
    },
    shown() { pushStat(stats.shown, performance.now()); },
  };

  const fromLauncher = {
    async open(m, socket) {
      try {
        const baseTarget = m.machine ? remoteMod.remote(m.machine, m.path, m.cwd) : { file: String(m.file) };
        const isLocal = !baseTarget.machine;
        const target = {
          ...baseTarget,
          assets: typeof m.assets === "boolean" ? m.assets : (isLocal && defaultAssets),
          watch: typeof m.watch === "boolean" ? m.watch : (isLocal && defaultWatch),
          allowNet: m.allowNet === true,
        };
        const done = open(target);
        if (m.wait === false) { socket.end('{"ok":true}\n'); return await done.catch(() => {}); }
        await done; socket.end(JSON.stringify({ ok: stats.status === "ready", views: views.size, ...summary() }) + "\n");
      } catch (e) { socket.end(JSON.stringify({ ok: false, views: views.size, error: e.message }) + "\n"); }
    },
    views(_m, socket) { socket.end(JSON.stringify({ ok: true, views: views.size }) + "\n"); },
    sleep(_m, socket) {
      sleep().then(
        (r) => socket.end(JSON.stringify(r) + "\n"),
        (e) => socket.end(JSON.stringify({ ok: false, error: e.message }) + "\n"),
      );
    },
    stats(m, socket) { socket.end(JSON.stringify(summary()) + "\n"); if (m.reset) Object.assign(stats, { frames: [], shown: [], inputToFrame: [] }); },
    eval(m, socket) { Promise.resolve().then(() => page.evaluate(String(m.js))).then((value) => socket.end(JSON.stringify({ value }) + "\n"), (e) => socket.end(JSON.stringify({ error: e.message }) + "\n")); },
    quit(_m, socket) { socket.end("{}\n"); quit(0); },
  };

  const pick = (list, q) => list.length ? Math.round([...list].sort((a, b) => a - b)[Math.floor((list.length - 1) * q)]) : null;
  function summary() {
    const gaps = (t) => t.slice(1).map((v, i) => v - t[i]).filter((g) => g < STILL);
    const rate = (t) => { const g = gaps(t); return g.length ? Math.round(10000 / (g.reduce((a, b) => a + b, 0) / g.length)) / 10 : null; };
    return { status: stats.status, error: stats.error, atoms: stats.atoms, readyMs: stats.readyMs, size, scale: SCALE,
      sleeping: !page && Boolean(currentTarget), chromePid: page?.pid ?? null,
      reloadSeq, watching: Boolean(watcher), allowNet: Boolean(currentTarget?.allowNet),
      frames: stats.frames.length, fps: rate(stats.frames), shown: stats.shown.length, shownFps: rate(stats.shown),
      gapP95: pick(gaps(stats.frames), 0.95), inputToFrameP50: pick(stats.inputToFrame, 0.5), inputToFrameP95: pick(stats.inputToFrame, 0.95) };
  }

  let graceTimer = null, pingTimer = null, quitting = false, everConnected = false;
  const armGrace = (ms = everConnected ? GRACE : INITIAL_GRACE) => {
    clearTimeout(graceTimer);
    graceTimer = setTimeout(() => { if (!views.size) quit(0); }, ms);
  };
  async function quit(code = 0) {
    if (quitting) return;
    quitting = true;
    watcher?.close();
    clearTimeout(graceTimer);
    clearTimeout(idleTimer);
    clearTimeout(stillTimer);
    clearInterval(pingTimer);
    releaseChromeSlot({ appHome: HOME, subdir: cacheSubdir });
    for (const s of views) {
      try { s.destroy(); } catch {}
    }
    views.clear();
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
    const authTimer = setTimeout(() => { if (!handlers) socket.destroy(); }, HANDSHAKE_MS);
    authTimer.unref?.();
    socket.setNoDelay(true).setEncoding("utf8");
    socket.on("error", () => {}).on("close", () => {
      clearTimeout(authTimer);
      if (views.delete(socket) && !views.size) armGrace(GRACE);
    });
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
          clearTimeout(authTimer);
          handlers = m.role === "view" ? fromView : fromLauncher;
          if (m.role === "view") {
            everConnected = true;
            clearTimeout(graceTimer);
            views.add(socket);
            if (lastMeta) tell(lastMeta, [socket]);
            tell(lastFrame ?? { t: "state", note }, [socket]);
          }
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
}
