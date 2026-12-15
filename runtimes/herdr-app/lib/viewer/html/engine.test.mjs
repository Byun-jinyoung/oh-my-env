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

  const tmp = join(deckDir, ".slides.tmp");
  writeFileSync(tmp, DECK_HTML(2));
  renameSync(tmp, deck);
  const meta2 = await until(() => view.messages.findLast((m) => m.t === "meta" && m.reloadSeq >= 2), "auto reload meta2", 6000);
  assert.ok(meta2.reloadSeq >= 2);
  const hashAfterReload = (await ask({ t: "eval", js: "new URL(document.querySelector('iframe').src).hash" })).value;
  assert.equal(hashAfterReload, "#3");

  // 2. Click <input id="box"> inside OOPIF, type "a-1" + Backspace -> "a-", verified via reload hash preservation.
  view.send({ t: "mouse", type: "mousePressed", x: 0.2, y: 0.25, button: "left", buttons: 1, clicks: 1, mods: {} });
  view.send({ t: "mouse", type: "mouseReleased", x: 0.2, y: 0.25, button: "left", buttons: 0, clicks: 1, mods: {} });
  for (const [k, ch] of [["a", "a"], ["-", "-"], ["1", "1"], ["backspace", ""]]) {
    view.send({ t: "key", type: "keyDown", key: k, keyChar: ch });
    view.send({ t: "key", type: "keyUp", key: k });
  }
  await new Promise((r) => setTimeout(r, 400));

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

  // Non-HTML file rejected cleanly.
  const bad = await ask({ t: "open", file: join(home, "model.pdb") });
  assert.equal(bad.ok, false);
  assert.match(bad.error, /viewer-html/);
});

test("viewer-html open.mjs handles local/remote defaults, flags, and symlink guard even with --allow-live", async () => {
  const { refusal } = await import("./open.mjs");
  const modDir = join(home, "mods/viewer-html");
  mkdirSync(modDir, { recursive: true });
  for (const f of ["mod.json", "main.js", "link.js"]) writeFileSync(join(modDir, f), "{}");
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
