// node --test html/engine.test.mjs   (real Headless Chrome, no Herdr GUI needed)
import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

const here = (p) => fileURLToPath(new URL(p, import.meta.url));
const home = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-html-test-"));
const info = join(home, "viewer-cache/html/engine.json");
const until = async (check, what, ms = 15000) => {
  for (const end = Date.now() + ms; Date.now() < end; await new Promise((r) => setTimeout(r, 50))) {
    const v = await check();
    if (v) return v;
  }
  assert.fail(`timed out: ${what}`);
};

const env = { ...process.env, HERDR_APP_HOME: home };
let engine, port, token;

function client(hello) {
  const messages = [], s = net.connect(port, "127.0.0.1");
  let rest = "";
  s.setEncoding("utf8").on("error", () => {}).on("data", (d) => {
    const l = (rest + d).split("\n");
    rest = l.pop();
    messages.push(...l.filter(Boolean).map((x) => JSON.parse(x)));
  });
  const send = (m) => s.write(JSON.stringify(m) + "\n");
  send(hello);
  return { messages, send, close: () => s.destroy(), closed: new Promise((ok) => s.on("close", ok)) };
}
const ask = async (m) => { const c = client({ t: "hello", role: "launcher", token }); c.send(m); await c.closed; return c.messages[0]; };

const DECK_HTML = (ver) => `<!doctype html><html><head><link rel="stylesheet" href="style.css"></head>
<body style="margin:0;background:#111;color:#fff;font:24px sans-serif">
<div id="slide">v${ver}:1</div>
<input id="box" style="position:fixed;left:20px;top:60px;width:300px;height:60px;font-size:20px" value="" />
<script>
  const box = document.getElementById("box");
  let cur = Number((location.hash || "#1").slice(1)) || 1;
  const el = document.getElementById("slide");
  const show = () => { el.textContent = "v${ver}:" + cur; if (!location.hash.startsWith("#box=")) location.hash = "#" + cur; };
  show();
  box.addEventListener("input", () => { location.hash = "#box=" + box.value; });
  window.addEventListener("keydown", (e) => {
    if (document.activeElement === box) return;
    if (e.key === "ArrowRight" || e.key === " ") { cur += 1; show(); }
    else if (e.key === "ArrowLeft") { cur = Math.max(1, cur - 1); show(); }
    else if (e.key === "Home") { cur = 1; show(); }
    else if (e.key === "End") { cur = 9; show(); }
  });
</script></body></html>`;

before(async () => {
  engine = spawn(process.execPath, [here("engine.mjs")], { env, stdio: "inherit" });
  await until(() => existsSync(info), "html engine.json");
  ({ port, token } = JSON.parse(readFileSync(info, "utf8")));
});

after(async () => {
  if (engine && engine.exitCode === null) {
    engine.kill();
    await new Promise((ok) => engine.once("exit", ok));
  }
  rmSync(home, { recursive: true, force: true });
});

test("viewer-html engine isolates viewer-cache/html, forwards keys/nav, auto-reloads on atomic save, and supports manual reload", async (t) => {
  assert.equal(statSync(info).mode & 0o777, 0o600);
  const deckDir = join(home, "deck");
  mkdirSync(deckDir, { recursive: true });
  const deck = join(deckDir, "slides.html");
  const css = join(deckDir, "style.css");
  writeFileSync(css, "body { outline: 0; }");
  writeFileSync(deck, DECK_HTML(1));

  const view = client({ t: "hello", role: "view", token });
  t.after(view.close);
  view.send({ t: "size", w: 640, h: 360 });

  const opened = await ask({ t: "open", file: deck });
  assert.equal(opened.ok, true);
  assert.equal(opened.watching, true);
  assert.equal(opened.allowNet, false);
  const meta1 = await until(() => view.messages.findLast((m) => m.t === "meta"), "meta1");
  assert.equal(meta1.live, true);
  assert.equal(meta1.reloadSeq, 1);

  const frame1 = await until(() => view.messages.findLast((m) => m.t === "frame"), "frame1");
  assert.match(frame1.file, /^viewer-cache\/html\/f\d+\.jpg$/);

  // 1. Advance slide 1 -> 3 via nav + Space; atomic save triggers Live Reload preserving OOPIF #3 hash.
  view.send({ t: "nav", dir: "next" });
  view.send({ t: "key", type: "keyDown", key: "space", keyChar: " " });
  view.send({ t: "key", type: "keyUp", key: "space" });
  await new Promise((r) => setTimeout(r, 400));

  const frame2Count = view.messages.filter((m) => m.t === "frame").length;
  const tmp = join(deckDir, ".slides.tmp");
  writeFileSync(tmp, DECK_HTML(2));
  renameSync(tmp, deck);
  const meta2 = await until(() => view.messages.findLast((m) => m.t === "meta" && m.reloadSeq >= 2), "auto reload meta2", 6000);
  assert.ok(meta2.reloadSeq >= 2);
  await until(() => view.messages.filter((m) => m.t === "frame").length > frame2Count, "frame after reload", 6000);
  const hashAfterReload = (await ask({ t: "eval", js: "new URL(document.querySelector('iframe').src).hash" })).value;
  assert.equal(hashAfterReload, "#3");
  await new Promise((r) => setTimeout(r, 250));

  // 2. Click <input id="box"> inside OOPIF, type "a-1" + Backspace -> "a-", verified via reload hash preservation.
  view.send({ t: "mouse", type: "mousePressed", x: 0.2, y: 0.25, button: "left", buttons: 1, clicks: 1, mods: {} });
  view.send({ t: "mouse", type: "mouseReleased", x: 0.2, y: 0.25, button: "left", buttons: 0, clicks: 1, mods: {} });
  await new Promise((r) => setTimeout(r, 200));
  for (const [k, ch] of [["a", "a"], ["-", "-"], ["1", "1"], ["backspace", ""]]) {
    view.send({ t: "key", type: "keyDown", key: k, keyChar: ch });
    view.send({ t: "key", type: "keyUp", key: k });
  }
  await new Promise((r) => setTimeout(r, 500));

  const beforeManual = meta2.reloadSeq;
  view.send({ t: "reload" });
  const meta3 = await until(() => view.messages.findLast((m) => m.t === "meta" && m.reloadSeq > beforeManual), "manual reload meta3", 6000);
  assert.ok(meta3.reloadSeq > beforeManual);
  const boxHash = (await ask({ t: "eval", js: "new URL(document.querySelector('iframe').src).hash" })).value;
  assert.equal(boxHash, "#box=a-");

  // 3. Editing linked style.css triggers automatic Live Reload.
  const beforeCss = meta3.reloadSeq;
  writeFileSync(css, "body { outline: 2px solid #0f0; }");
  const meta4 = await until(() => view.messages.findLast((m) => m.t === "meta" && m.reloadSeq > beforeCss), "css asset reload meta4", 6000);
  assert.ok(meta4.reloadSeq > beforeCss);

  // 4. Bug #1 regression: at Retina scale=2 (640x360 -> 1280x720), cross-port OOPIF fills all 4 quadrants (bottom-right not white).
  const darkHtml = join(deckDir, "dark.html");
  writeFileSync(darkHtml, "<!doctype html><style>html,body{margin:0;height:100%;background:#0f172a}</style><body></body>");
  const beforeDark = view.messages.filter((m) => m.t === "frame").length;
  assert.equal((await ask({ t: "open", file: darkHtml })).ok, true);
  const darkFrame = await until(() => view.messages.filter((m) => m.t === "frame").length > beforeDark && view.messages.findLast((m) => m.t === "frame"), "dark frame", 6000);
  const b64 = readFileSync(join(home, darkFrame.file)).toString("base64");
  const quad = (await ask({
    t: "eval",
    js: `new Promise((ok, fail) => {
      const img = new Image();
      img.onload = () => {
        const c = Object.assign(document.createElement("canvas"), { width: img.naturalWidth, height: img.naturalHeight });
        const ctx = c.getContext("2d");
        ctx.drawImage(img, 0, 0);
        const tl = [...ctx.getImageData(Math.floor(c.width * 0.25), Math.floor(c.height * 0.25), 1, 1).data];
        const br = [...ctx.getImageData(Math.floor(c.width * 0.75), Math.floor(c.height * 0.75), 1, 1).data];
        ok({ w: c.width, h: c.height, tl, br });
      };
      img.onerror = () => fail(new Error("bad jpeg"));
      img.src = "data:image/jpeg;base64,${b64}";
    })`,
  })).value;
  assert.equal(quad.w, 1280);
  assert.equal(quad.h, 720);
  assert.ok(quad.br[0] < 50 && quad.br[1] < 60 && quad.br[2] < 80, `OOPIF clipped at Retina 2x (bottom-right RGBA=${JSON.stringify(quad.br)})`);

  // Non-HTML file rejected cleanly.
  const bad = await ask({ t: "open", file: join(home, "model.pdb") });
  assert.equal(bad.ok, false);
  assert.match(bad.error, /viewer-html/);
});

test("viewer-html open.mjs handles local/remote defaults, flags, and symlink guard even with --allow-live", async () => {
  const { refusal } = await import("./open.mjs");
  const modDir = join(home, "mods/viewer-html");
  mkdirSync(modDir, { recursive: true });
  for (const f of ["mod.json", "main.js", "link.js", "layout.js"]) writeFileSync(join(modDir, f), "{}");
  const run = (...args) => new Promise((ok) => execFile(process.execPath, [here("open.mjs"), ...args],
    { env }, (e, stdout, stderr) => ok({ code: e ? e.code : 0, stdout: stdout.trim(), stderr: stderr.trim() })));

  const localDry = await run("--dry-run", join(home, "report.html"));
  assert.equal(localDry.code, 0, localDry.stderr);
  const j1 = JSON.parse(localDry.stdout);
  assert.equal(j1.assets, true);
  assert.equal(j1.watch, true);
  assert.equal(j1.allowNet, false);

  const localOptOut = await run("--dry-run", "--no-assets", "--no-watch", "--allow-net", join(home, "report.html"));
  const j2 = JSON.parse(localOptOut.stdout);
  assert.equal(j2.assets, false);
  assert.equal(j2.watch, false);
  assert.equal(j2.allowNet, true);

  const remoteDefault = await run("--dry-run", "lcdd-local:/work/report.html");
  const j3 = JSON.parse(remoteDefault.stdout);
  assert.equal(j3.assets, false);
  assert.equal(j3.watch, false);

  const remoteWatch = await run("--dry-run", "--watch", "--assets", "lcdd-local:/work/report.html");
  const j4 = JSON.parse(remoteWatch.stdout);
  assert.equal(j4.assets, true);
  assert.equal(j4.watch, true);

  const pdbRefused = await run("--dry-run", join(home, "1hpv.pdb"));
  assert.equal(pdbRefused.code, 1);

  const other = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-html-sym-"));
  try {
    symlinkSync(home, join(other, "mods"));
    assert.match(refusal(true, true, other, home), /mods in HERDR_APP_HOME is a link/);
  } finally {
    rmSync(other, { recursive: true, force: true });
  }
});

test("INITIAL_GRACE keeps cold engine alive past GRACE before first view, then GRACE quits after view disconnects", async (t) => {
  const gHome = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-html-grace-"));
  const gInfo = join(gHome, "viewer-cache/html/engine.json");
  const gHtml = join(gHome, "hello.html");
  writeFileSync(gHtml, "<!doctype html><body>grace</body>");
  const proc = spawn(process.execPath, [here("engine.mjs")], {
    env: { ...process.env, HERDR_APP_HOME: gHome, VIEWER_GRACE_MS: "300", VIEWER_INITIAL_GRACE_MS: "1500" },
    stdio: "inherit",
  });
  const exited = new Promise((ok) => proc.once("exit", (code) => ok(code)));
  t.after(async () => {
    if (proc.exitCode === null) {
      proc.kill();
      await exited;
    }
    rmSync(gHome, { recursive: true, force: true });
  });

  await until(() => existsSync(gInfo), "grace engine.json");
  const { port: gPort, token: gToken } = JSON.parse(readFileSync(gInfo, "utf8"));
  const gClient = (hello) => {
    const messages = [], s = net.connect(gPort, "127.0.0.1");
    let rest = "";
    s.setEncoding("utf8").on("error", () => {}).on("data", (d) => {
      const l = (rest + d).split("\n");
      rest = l.pop();
      messages.push(...l.filter(Boolean).map((x) => JSON.parse(x)));
    });
    const send = (m) => s.write(JSON.stringify(m) + "\n");
    send(hello);
    return { messages, send, close: () => s.destroy(), closed: new Promise((ok) => s.on("close", ok)) };
  };
  const gAsk = async (m) => { const c = gClient({ t: "hello", role: "launcher", token: gToken }); c.send(m); await c.closed; return c.messages[0]; };

  // Stay alive >600ms (>2x GRACE=300ms) while no view has ever connected.
  await new Promise((r) => setTimeout(r, 650));
  assert.equal(proc.exitCode, null, "engine quit prematurely before INITIAL_GRACE");
  assert.deepEqual(await gAsk({ t: "views" }), { ok: true, views: 0 });
  assert.equal((await gAsk({ t: "open", file: gHtml, watch: false, assets: false })).ok, true);

  // Connect first view, receive initial state/frame, then disconnect -> must quit on short GRACE (~300ms, <900ms).
  const v = gClient({ t: "hello", role: "view", token: gToken });
  await until(() => v.messages.some((m) => m.t === "frame" || m.t === "state"), "view initial payload", 5000);
  const t0 = Date.now();
  v.close();
  const code = await Promise.race([
    exited,
    new Promise((_, rej) => setTimeout(() => rej(new Error("engine did not quit within post-disconnect GRACE")), 1000)),
  ]);
  assert.equal(code, 0);
  assert.ok(Date.now() - t0 < 1000);
  assert.equal(existsSync(join(gHome, "viewer-cache/html")), false);
});

test("S2.1 idle sleep/wake RPC & unauthenticated socket handshake timeout preserve last JPEG and slide #hash", async (t) => {
  const sHome = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-html-sleep-"));
  const sInfo = join(sHome, "viewer-cache/html/engine.json");
  const sDeck = join(sHome, "sleep-deck.html");
  writeFileSync(sDeck, DECK_HTML(1));
  const proc = spawn(process.execPath, [here("engine.mjs")], {
    env: {
      ...process.env,
      HERDR_APP_HOME: sHome,
      VIEWER_IDLE_SLEEP_MS: "500",
      VIEWER_HANDSHAKE_MS: "180",
      VIEWER_MAX_CHROME: "1",
    },
    stdio: "inherit",
  });
  t.after(async () => {
    if (proc.exitCode === null) {
      proc.kill();
      await new Promise((ok) => proc.once("exit", ok));
    }
    rmSync(sHome, { recursive: true, force: true });
  });

  await until(() => existsSync(sInfo), "sleep engine.json");
  const { port: sPort, token: sToken } = JSON.parse(readFileSync(sInfo, "utf8"));

  // 1. Unauthenticated socket that never sends "hello" is dropped within VIEWER_HANDSHAKE_MS.
  const idleSock = net.connect(sPort, "127.0.0.1");
  const closedWithin = await Promise.race([
    new Promise((ok) => idleSock.once("close", () => ok(true))),
    new Promise((ok) => setTimeout(() => ok(false), 700)),
  ]);
  idleSock.destroy();
  assert.equal(closedWithin, true, "unauthenticated socket was not closed by handshake timeout");

  const sClient = (hello) => {
    const messages = [], s = net.connect(sPort, "127.0.0.1");
    let rest = "";
    s.setEncoding("utf8").on("error", () => {}).on("data", (d) => {
      const l = (rest + d).split("\n");
      rest = l.pop();
      messages.push(...l.filter(Boolean).map((x) => JSON.parse(x)));
    });
    const send = (m) => s.write(JSON.stringify(m) + "\n");
    send(hello);
    return { messages, send, close: () => s.destroy(), closed: new Promise((ok) => s.on("close", ok)) };
  };
  const sAsk = async (m) => { const c = sClient({ t: "hello", role: "launcher", token: sToken }); c.send(m); await c.closed; return c.messages[0]; };

  const view = sClient({ t: "hello", role: "view", token: sToken });
  t.after(view.close);
  assert.equal((await sAsk({ t: "open", file: sDeck, watch: false, assets: false })).ok, true);
  const f1 = await until(() => view.messages.findLast((m) => m.t === "frame"), "initial frame before sleep");
  view.send({ t: "nav", dir: "next" });
  await new Promise((r) => setTimeout(r, 250));

  // 2. Wait past VIEWER_IDLE_SLEEP_MS=500 -> Chrome sleeps automatically while keeping last JPEG on disk!
  const sleptStats = await until(async () => {
    const st = await sAsk({ t: "stats" });
    return st?.sleeping === true && st?.chromePid === null ? st : null;
  }, "automatic idle sleep", 4000);
  assert.equal(sleptStats.sleeping, true);
  assert.equal(existsSync(join(sHome, f1.file)), true, "last JPEG frame must remain while Chrome sleeps");

  // 3. Explicit { t: "sleep" } RPC is idempotent, and view reload wakes Chrome preserving #2 slide hash!
  assert.equal((await sAsk({ t: "sleep" })).ok, true);
  const beforeWake = sleptStats.reloadSeq;
  view.send({ t: "reload" });
  await until(() => view.messages.findLast((m) => m.t === "meta" && m.reloadSeq > beforeWake), "wake meta", 8000);
  const wokeStats = await sAsk({ t: "stats" });
  assert.equal(wokeStats.sleeping, false);
  assert.ok(Number.isInteger(wokeStats.chromePid) && wokeStats.chromePid > 0);
  const hash = (await sAsk({ t: "eval", js: "new URL(document.querySelector('iframe').src).hash" })).value;
  assert.equal(hash, "#2");
});

// Isolated engine plus a launcher `ask` and a view client, for the sleep/slot regressions below.
async function isolatedEngine(t, extraEnv = {}) {
  const dir = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-html-slot-"));
  const infoPath = join(dir, "viewer-cache/html/engine.json");
  const proc = spawn(process.execPath, [here("engine.mjs")], {
    env: { ...process.env, HERDR_APP_HOME: dir, VIEWER_IDLE_SLEEP_MS: "0", ...extraEnv },
    stdio: "inherit",
  });
  t.after(async () => {
    if (proc.exitCode === null) {
      proc.kill();
      await new Promise((ok) => proc.once("exit", ok));
    }
    rmSync(dir, { recursive: true, force: true });
  });
  await until(() => existsSync(infoPath), "isolated engine.json");
  const creds = JSON.parse(readFileSync(infoPath, "utf8"));
  const connect = (role) => {
    const messages = [], s = net.connect(creds.port, "127.0.0.1");
    let rest = "";
    s.setEncoding("utf8").on("error", () => {}).on("data", (d) => {
      const l = (rest + d).split("\n");
      rest = l.pop();
      messages.push(...l.filter(Boolean).map((x) => JSON.parse(x)));
    });
    const send = (m) => s.write(JSON.stringify(m) + "\n");
    send({ t: "hello", role, token: creds.token });
    t.after(() => s.destroy());
    return { messages, send, closed: new Promise((ok) => s.on("close", ok)) };
  };
  const ask = async (m) => { const c = connect("launcher"); c.send(m); await c.closed; return c.messages[0]; };
  const slot = () => {
    const file = join(dir, "viewer-cache/chrome-slots.json");
    return existsSync(file) ? JSON.parse(readFileSync(file, "utf8")).slots.html : undefined;
  };
  return { dir, ask, connect, slot };
}

const pause = (ms) => new Promise((r) => setTimeout(r, ms));

test("a sleep RPC arriving mid-launch waits for the load, and a dead or failed Chrome frees its slot", async (t) => {
  const engine = await isolatedEngine(t);
  const deck = join(engine.dir, "deck.html");
  writeFileSync(deck, DECK_HTML(1));
  const opening = engine.ask({ t: "open", file: deck, watch: false, assets: false });
  await pause(60);
  const slept = await engine.ask({ t: "sleep" });
  assert.equal((await opening).ok, true);
  assert.equal(slept.hadChrome, true, "sleep ran before the Chrome it was meant to stop existed");
  const asleep = await engine.ask({ t: "stats" });
  assert.equal(asleep.chromePid, null);
  assert.equal(engine.slot(), undefined);

  assert.equal((await engine.ask({ t: "open", file: deck, watch: false, assets: false })).ok, true);
  assert.ok(engine.slot(), "running Chrome holds a slot");
  process.kill((await engine.ask({ t: "stats" })).chromePid, "SIGKILL");
  await until(async () => (await engine.ask({ t: "stats" })).chromePid === null, "engine notices Chrome exit");
  await until(() => engine.slot() === undefined, "slot released after Chrome exit", 3000);

  const broken = await isolatedEngine(t, { VIEWER_CHROME: "/usr/bin/false" });
  const failed = await broken.ask({ t: "open", file: deck, watch: false, assets: false });
  assert.equal(failed.ok, false);
  assert.equal(broken.slot(), undefined, "failed launch kept its slot");
});

test("inputs still queued when Chrome sleeps are not replayed into the woken page", async (t) => {
  const engine = await isolatedEngine(t);
  const deck = join(engine.dir, "slow.html");
  // Every ArrowRight blocks the renderer, so later key events are still queued in the engine at sleep time.
  writeFileSync(deck, `<!doctype html><body><script>
    let n = Number(location.hash.slice(1)) || 1;
    location.hash = "#" + n;
    addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight") return;
      for (const end = Date.now() + 700; Date.now() < end; );
      location.hash = "#" + (++n);
    });
  </script></body>`);
  const view = engine.connect("view");
  assert.equal((await engine.ask({ t: "open", file: deck, watch: false, assets: false })).ok, true);
  // The iframe src only carries the live #hash after a reload, so reload before reading it.
  const reloadedHash = async () => {
    const seq = (await engine.ask({ t: "stats" })).reloadSeq;
    view.send({ t: "reload" });
    await until(() => view.messages.findLast((m) => m.t === "meta" && m.reloadSeq > seq), "reload meta", 8000);
    return (await engine.ask({ t: "eval", js: "new URL(document.querySelector('iframe').src).hash" })).value;
  };
  for (let i = 0; i < 4; i++) view.send({ t: "nav", dir: "next" });
  await pause(150);
  assert.equal((await engine.ask({ t: "sleep" })).hadChrome, true);
  const woken = await reloadedHash();
  view.send({ t: "key", type: "keyDown", key: "a", keyChar: "a" });
  view.send({ t: "key", type: "keyUp", key: "a" });
  await pause(3000);
  assert.equal(await reloadedHash(), woken, "pre-sleep arrow keys reached the reloaded page");
});

test("a Chrome slot that cannot be freed blocks the launch with a clear error", async (t) => {
  const engine = await isolatedEngine(t, { VIEWER_MAX_CHROME: "1" });
  const deck = join(engine.dir, "deck.html");
  writeFileSync(deck, DECK_HTML(1));
  // A live owner (this test process) that cannot be told to sleep: no engine.json for its subdir.
  const slots = join(engine.dir, "viewer-cache/chrome-slots.json");
  const held = { subdir: "3d", port: 1, pid: process.pid, lastActiveAt: 1 };
  writeFileSync(slots, JSON.stringify({ schema: 1, slots: { "3d": held } }), { mode: 0o600 });

  const refused = await engine.ask({ t: "open", file: deck, watch: false, assets: false });
  assert.equal(refused.ok, false);
  assert.match(refused.error, /Chrome limit/);
  assert.equal((await engine.ask({ t: "stats" })).chromePid, null);
  assert.deepEqual(Object.keys(JSON.parse(readFileSync(slots, "utf8")).slots), ["3d"]);

  rmSync(slots);
  assert.equal((await engine.ask({ t: "open", file: deck, watch: false, assets: false })).ok, true);
});
