// node --test 3d/engine.test.mjs   (no Herdr needed: the test plays the mod's part)
import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { chmodSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { fakeHc } from "../shared/test-helpers.mjs";

const path = (p) => fileURLToPath(new URL(p, import.meta.url));
const modSource = existsSync(path("mod")) ? path("mod") : path("../../../mods/viewer-3d"); // vault, or oh-my-env
const home = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-viewer-test-"));
const info = join(home, "viewer-cache/3d/engine.json");
const until = async (check, what, ms = 20000) => {
  for (const end = Date.now() + ms; Date.now() < end; await new Promise((r) => setTimeout(r, 50))) { const v = await check(); if (v) return v; }
  assert.fail(`timed out: ${what}`);
};
let engine, port, token;

function client(hello) {
  const messages = [], s = net.connect(port, "127.0.0.1");
  let rest = "";
  s.setEncoding("utf8").on("error", () => {}).on("data", (d) => { const l = (rest + d).split("\n"); rest = l.pop(); messages.push(...l.map((x) => JSON.parse(x))); });
  const send = (m) => s.write(JSON.stringify(m) + "\n");
  send(hello);
  return { messages, send, close: () => s.destroy(), closed: new Promise((ok) => s.on("close", ok)) };
}
const ask = async (m) => { const c = client({ t: "hello", role: "launcher", token }); c.send(m); await c.closed; return c.messages[0]; };
const camera = async () => (await ask({ t: "eval", js: "JSON.stringify(viewer.plugin.canvas3d.camera.getSnapshot().position)" })).value;

// Stand-ins: `hc` runs the remote reader here (or is the real one, with VIEWER_TEST_LINK=<machine>:<path>), `herdr-app` accepts anything.
const tool = (name, text) => { writeFileSync(join(home, name), `#!/bin/sh\n${text}\n`); chmodSync(join(home, name), 0o700); return join(home, name); };
const far = process.env.VIEWER_TEST_LINK?.split(":") ?? ["lab", path("../shared/samples/1tii.cif")];
const env = { ...process.env, HERDR_APP_HOME: home, PATH: `${home}:${process.env.PATH}` };
tool("herdr-app", `echo '{"focused_pane":null}'`);
if (!process.env.VIEWER_TEST_LINK) env.VIEWER_HC = fakeHc(home);

before(async () => {
  engine = spawn(process.execPath, [path("engine.mjs")], { env, stdio: "inherit" });
  await until(() => existsSync(info), "engine.json");
  ({ port, token } = JSON.parse(readFileSync(info, "utf8")));
});
after(async () => {
  if (engine.exitCode === null) { engine.kill(); await new Promise((ok) => engine.once("exit", ok)); } // SIGTERM, so it deletes its browser profile
  rmSync(home, { recursive: true, force: true });
});

test("engine.json is private and a connection without the token is dropped", async () => {
  assert.equal(statSync(info).mode & 0o777, 0o600);
  const bad = client({ t: "hello", role: "launcher", token: "wrong" });
  bad.send({ t: "stats" });
  await bad.closed;
  assert.deepEqual(bad.messages, []);
});

test("a view gets JPEG frames, and drag and wheel move the Mol* camera", async (t) => {
  const view = client({ t: "hello", role: "view", token });
  t.after(view.close);
  view.send({ t: "size", w: 500, h: 400 });
  assert.equal((await ask({ t: "open", file: path("../shared/samples/1hpv.pdb") })).ok, true);
  const frame = await until(() => view.messages.findLast((m) => m.t === "frame"), "a frame");
  assert.deepEqual([...readFileSync(join(home, frame.file)).subarray(0, 2)], [0xff, 0xd8]);

  const start = await camera();
  const mouse = (type, x, buttons) => view.send({ t: "mouse", type, x, y: 0.5, button: "left", buttons, clicks: 1, mods: {} });
  mouse("mousePressed", 0.3, 1);
  for (let i = 1; i <= 10; i++) { mouse("mouseMoved", 0.3 + i * 0.04, 1); await new Promise((r) => setTimeout(r, 20)); }
  mouse("mouseReleased", 0.7, 0);
  const turned = await until(async () => { const c = await camera(); return c !== start && c; }, "rotation");
  view.send({ t: "wheel", x: 0.5, y: 0.5, dx: 0, dy: -300, mods: {} });
  await until(async () => (await camera()) !== turned, "zoom");

  const frames = () => view.messages.filter((m) => m.t === "frame").length;
  for (let before = -1; before !== frames(); await new Promise((r) => setTimeout(r, 2000))) before = frames(); // a loop never gets past this
  assert.ok(frames() > 1);
});

test("a drag that starts while the sharp still is being taken turns the molecule like any other", async (t) => {
  const view = client({ t: "hello", role: "view", token });
  t.after(view.close);
  const ends = new Set();
  for (const pause of [0, 225, 235, 245, 255, 225, 235, 245, 255]) {
    const seen = view.messages.length;
    await ask({ t: "open", file: path("../shared/samples/1hpv.pdb") });
    await until(() => view.messages.slice(seen).some((m) => m.t === "frame"), "a frame");
    await new Promise((r) => setTimeout(r, pause));
    view.send({ t: "mouse", type: "mousePressed", x: 0.3, y: 0.5, button: "left", buttons: 1, clicks: 1, mods: {} });
    for (let i = 1; i <= 10; i++) {
      view.send({ t: "mouse", type: "mouseMoved", x: 0.3 + i * 0.04, y: 0.5, button: "left", buttons: 1, clicks: 0, mods: {} });
      await new Promise((r) => setTimeout(r, 20));
    }
    view.send({ t: "mouse", type: "mouseReleased", x: 0.7, y: 0.5, button: "left", buttons: 0, clicks: 1, mods: {} });
    await new Promise((r) => setTimeout(r, 600));
    ends.add((await ask({ t: "eval", js: "JSON.stringify(viewer.plugin.canvas3d.camera.getSnapshot().position.map(Math.round))" })).value);
  }
  assert.equal(ends.size, 1, `the same drag ended at ${[...ends].join(" ")}`);
});

test("a drag that arrives all at once still turns the molecule fully", async (t) => {
  const view = client({ t: "hello", role: "view", token });
  t.after(view.close);
  const drag = async (gap) => {
    await ask({ t: "open", file: path("../shared/samples/1hpv.pdb") });
    const start = await camera();
    view.send({ t: "mouse", type: "mousePressed", x: 0.3, y: 0.5, button: "left", buttons: 1, clicks: 1, mods: {} });
    for (let i = 1; i <= 10; i++) {
      view.send({ t: "mouse", type: "mouseMoved", x: 0.3 + i * 0.04, y: 0.5, button: "left", buttons: 1, clicks: 0, mods: {} });
      if (gap) await new Promise((r) => setTimeout(r, gap));
    }
    view.send({ t: "mouse", type: "mouseReleased", x: 0.7, y: 0.5, button: "left", buttons: 0, clicks: 1, mods: {} });
    await until(async () => (await camera()) !== start, "rotation");
    await new Promise((r) => setTimeout(r, 1000));
    return (await ask({ t: "eval", js: "JSON.stringify(viewer.plugin.canvas3d.camera.getSnapshot().position.map(Math.round))" })).value;
  };
  assert.equal(await drag(0), await drag(40));
});

test("Cmd-click: link.js opens a path from a remote terminal, and problems show in the pane", async (t) => {
  const view = client({ t: "hello", role: "view", token });
  t.after(view.close);
  const run = (args) => new Promise((ok) => execFile(args[0], args.slice(1), { env }, (e, stdout, stderr) => ok({ code: e ? e.code : 0, stdout, stderr })));
  const open = (...args) => run([process.execPath, path("open.mjs"), ...args]);
  const mod = join(home, "mods/viewer-3d");
  if (existsSync(path("mod"))) { // vault: the mod is copied in, and Cmd-click only when asked for
    await open(path("../shared/samples/1hpv.pdb"));
    assert.ok(!existsSync(join(mod, "link.js")) && !JSON.parse(readFileSync(join(mod, "mod.json"), "utf8")).link_handlers); // never on by itself
    assert.equal((await open("--install-links")).code, 0);
  } else cpSync(modSource, mod, { recursive: true }); // oh-my-env: setup.sh sync puts the whole mod in
  // Without a vault launcher.json, a click runs ~/.local/bin/viewer-3d, which sync links to this open.mjs.
  const me = join(home, "me");
  mkdirSync(join(me, ".local/bin"), { recursive: true });
  symlinkSync(path("open.mjs"), join(me, ".local/bin/viewer-3d"));

  const said = [];
  globalThis.herdrStub = { appHome: () => home, home: () => me, notify: (n) => said.push(n), panes: () => [], readTextFile: (f) => readFileSync(f, "utf8"), exec: (cmd, args) => run([cmd, ...args]) };
  const source = readFileSync(join(mod, "link.js"), "utf8").replace(/import (\{.*?\}) from "herdr";/, "const $1 = globalThis.herdrStub;");
  const { handleLink } = await import(`data:text/javascript,${encodeURIComponent(source)}`);
  const click = (raw) => handleLink({ link: { kind: "file", raw, path: null }, source: { machine: far[0], cwd: null } });

  assert.equal(await click(`${far[1]}:12`), "handled");
  await until(async () => { const s = await ask({ t: "stats" }); return s.status === "ready" && s.atoms === 5684; }, "the remote structure");
  assert.ok(view.messages.some((m) => m.note === `Copying from ${far[0]}…`));
  assert.equal((await ask({ t: "eval", js: "document.title" })).value.includes(`${far[0]}:1tii.cif`), true);
  await click("/no/such.pdb");
  await until(() => view.messages.some((m) => m.note?.includes("No such file or directory: /no/such.pdb")), "the error in the pane");
  assert.deepEqual(said, []);
  await click("no-folder.pdb");
  assert.match(said[0].body, /folder is unknown/);
  assert.equal(await click("/w/run.pml:3"), "handled");
  assert.match(said[1].body, /never opened by a click/);

  writeFileSync(join(mod, "main.js"), "// as setup.sh sync left it\n");
  await open(path("../shared/samples/1hpv.pdb")); // an installed mod is used as it is: never rewritten, links kept
  assert.ok(existsSync(join(mod, "link.js")));
  assert.equal(readFileSync(join(mod, "main.js"), "utf8"), "// as setup.sh sync left it\n");
  const dry = await open("--dry-run", path("../shared/samples/1hpv.pdb"));
  assert.deepEqual([dry.code, JSON.parse(dry.stdout).mod], [0, "installed, used as it is"]);
  // --dry-run with an action is refused before anything happens: the engine keeps running, the mod stays as it is
  for (const action of ["--quit", "--uninstall", "--install-links", "--stats"]) {
    const r = await open("--dry-run", action);
    assert.deepEqual([r.code, r.stderr.trim()], [1, `--dry-run goes only with a file to open, not with ${action}`]);
  }
  assert.equal((await ask({ t: "stats" })).status, "ready");
  assert.equal(readFileSync(join(mod, "main.js"), "utf8"), "// as setup.sh sync left it\n");
  assert.equal(readdirSync(join(home, "viewer-cache/copies")).length, 1);
});

test("a bad path is refused and a corrupt file reports an error", async () => {
  assert.match((await ask({ t: "open", file: "/nope.pdb" })).error, /ENOENT/);
  const bad = join(home, "bad.cif");
  writeFileSync(bad, "not a structure");
  const r = await ask({ t: "open", file: bad });
  assert.equal(r.ok, false);
  assert.match(r.error, /no structure found/);
  const htmlRejected = await ask({ t: "open", file: join(home, "slides.html") });
  assert.equal(htmlRejected.ok, false);
  assert.match(htmlRejected.error, /HTML files open in viewer-html: run viewer-html/);
});

test("the engine quits and deletes its folder after the last view leaves", async () => {
  await until(() => engine.exitCode !== null, "engine exit", 25000);
  assert.equal(existsSync(join(home, "viewer-cache/3d")), false);
});

test("without a vault launcher, a click runs ~/.local/bin/viewer-3d (what setup.sh sync installs)", async () => {
  const calls = [];
  globalThis.herdrStub = { appHome: () => "/app", home: () => "/me", notify: () => {}, panes: () => [], readTextFile: async () => { throw new Error("no file"); },
    exec: async (cmd, args) => { calls.push([cmd, ...args.slice(0, 3)]); return { code: 0, stderr: "" }; } };
  const source = readFileSync(join(modSource, "link.js"), "utf8").replace(/import (\{.*?\}) from "herdr";/, "const $1 = globalThis.herdrStub;");
  const { handleLink } = await import(`data:text/javascript,${encodeURIComponent(source)}#sync`);
  assert.equal(await handleLink({ link: { kind: "file", raw: "/x/a.pdb", path: "/x/a.pdb" }, source: {} }), "handled");
  assert.deepEqual(calls, [["/usr/bin/env", "HERDR_APP_HOME=/app", "/me/.local/bin/viewer-3d", "--link"]]);
});

test("the guard: the real Herdr's mod changes only with --allow-live, and nothing is written through a link", async () => {
  const { refusal } = await import("./open.mjs");
  const live = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-viewer-test-")); // stands in for ~/.config/herdr-app
  const other = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-viewer-test-"));
  try {
    assert.match(refusal(false, true, live, live), /would change the mod in the Herdr you use/); // not installed yet
    assert.equal(refusal(false, false, live, live), null); // installed by sync: used as it is
    assert.equal(refusal(true, true, live, live), null);
    assert.equal(refusal(false, true, other, live), null); // a throwaway Herdr
    symlinkSync(live, join(other, "mods"));
    assert.match(refusal(false, false, other, live), /mods in HERDR_APP_HOME is a link/);
    assert.match(refusal(true, true, other, live), /mods in HERDR_APP_HOME is a link/); // --allow-live never skips link checks
  } finally { rmSync(live, { recursive: true, force: true }); rmSync(other, { recursive: true, force: true }); }
});

test("a new pane waits out Herdr finding a new mod; any other refusal is shown as Herdr said it", async () => {
  const { split } = await import("./open.mjs");
  const dir = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-viewer-test-")), was = process.env.PATH;
  writeFileSync(join(dir, "herdr-app"), `#!/bin/sh
n=$(cat "${dir}/n" 2>/dev/null || echo 0); echo $((n + 1)) > "${dir}/n"
[ "$FAIL" = other ] && { echo '{"error":"layout is locked"}'; exit 1; }
[ "$n" -lt 3 ] && { echo '{"error":"no mod \\"viewer-3d\\" in mods/"}'; exit 1; }
echo '{}'
`);
  chmodSync(join(dir, "herdr-app"), 0o700);
  process.env.PATH = `${dir}:${was}`;
  try {
    await split();
    assert.equal(readFileSync(join(dir, "n"), "utf8").trim(), "4"); // 3 misses, then the pane
    process.env.FAIL = "other";
    await assert.rejects(split(), /herdr-app could not open the pane: \{"error":"layout is locked"\}/);
    assert.equal(readFileSync(join(dir, "n"), "utf8").trim(), "5"); // not retried
  } finally { process.env.PATH = was; delete process.env.FAIL; rmSync(dir, { recursive: true, force: true }); }
});

test("the oh-my-env copy uses only a complete synced mod: it never installs, rewrites or removes one", async () => {
  // The same open.mjs without a mod beside it, as in runtimes/herdr-app/lib/viewer/3d.
  const tree = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-viewer-test-")), app = join(tree, "app");
  mkdirSync(join(tree, "viewer/3d"), { recursive: true });
  cpSync(path("open.mjs"), join(tree, "viewer/3d/open.mjs"));
  symlinkSync(path("../shared"), join(tree, "viewer/shared"));
  symlinkSync(path("../../shared"), join(tree, "shared"));
  const run = (...args) => new Promise((ok) => execFile(process.execPath, [join(tree, "viewer/3d/open.mjs"), ...args],
    { env: { ...env, HERDR_APP_HOME: app } }, (e, stdout, stderr) => ok({ code: e ? e.code : 0, stdout, stderr: stderr.trim() })));
  const mod = join(app, "mods/viewer-3d"), sample = path("../shared/samples/1hpv.pdb");
  try {
    mkdirSync(mod, { recursive: true });
    writeFileSync(join(mod, "main.js"), "// half a sync\n"); // no mod.json, no link.js
    for (const args of [[sample], ["--allow-live", sample], ["--dry-run", sample]]) {
      const r = await run(...args);
      assert.deepEqual([r.code, r.stderr], [1, "the viewer-3d mod in this Herdr is missing or incomplete; run setup.sh sync"], args.join(" "));
    }
    for (const action of ["--install-links", "--uninstall"]) {
      const r = await run(action, "--allow-live");
      assert.deepEqual([r.code, r.stderr], [1, `setup.sh sync manages this viewer-3d's mod; ${action} is for a vault checkout`]);
    }
    assert.deepEqual(readdirSync(mod), ["main.js"]);
    assert.equal(readFileSync(join(mod, "main.js"), "utf8"), "// half a sync\n");
    for (const f of ["mod.json", "link.js", "layout.js"]) cpSync(join(modSource, f), join(mod, f));
    const ok = await run("--dry-run", sample);
    assert.deepEqual([ok.code, JSON.parse(ok.stdout).mod], [0, "installed, used as it is"]);
  } finally { rmSync(tree, { recursive: true, force: true }); }
});

test("sweepOrphanProfiles removes dead-owner and stale profiles while keeping active ones", async () => {
  const { PROFILE_PREFIX, sweepOrphanProfiles } = await import("../shared/cdp.mjs");
  const base = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-prof-sweep-"));
  try {
    const dead = join(base, `${PROFILE_PREFIX}dead`);
    const live = join(base, `${PROFILE_PREFIX}live`);
    const other = join(base, "unrelated-dir");
    for (const d of [dead, live, other]) mkdirSync(d);
    writeFileSync(join(dead, ".engine.pid"), "999999\n");
    writeFileSync(join(live, ".engine.pid"), `${process.pid}\n`);
    const removed = sweepOrphanProfiles(base, { isAlive: (p) => p === process.pid });
    assert.equal(removed, 1);
    assert.equal(existsSync(dead), false);
    assert.equal(existsSync(live), true);
    assert.equal(existsSync(other), true);
  } finally { rmSync(base, { recursive: true, force: true }); }
});

test("pidAlive rejects EPERM, stale engine.json with reused PID + dead port does not block startup, and atomic lock prevents cold double-start", async () => {
  const { pidAlive } = await import("../shared/cdp.mjs");
  if (process.getuid() !== 0) assert.equal(pidAlive(1), false); // PID 1 throws EPERM for non-root

  const h1 = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-stale-pid-"));
  const h2 = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-race-lock-"));
  const procs = [];
  try {
    // 1. Stale engine.json with LIVE reused PID (our own PID) + DEAD port 1 must NOT block startup.
    const d1 = join(h1, "viewer-cache/3d");
    mkdirSync(d1, { recursive: true, mode: 0o700 });
    writeFileSync(join(d1, "engine.json"), JSON.stringify({ port: 1, token: "stale", pid: process.pid }), { mode: 0o600 });
    const p1 = spawn(process.execPath, [path("engine.mjs")], { env: { ...process.env, HERDR_APP_HOME: h1 }, stdio: "pipe" });
    procs.push(p1);
    const liveInfo = await until(() => {
      if (p1.exitCode !== null) return { failed: p1.exitCode };
      try {
        const j = JSON.parse(readFileSync(join(d1, "engine.json"), "utf8"));
        return j.pid === p1.pid && j.port !== 1 ? j : null;
      } catch { return null; }
    }, "engine startup after stale PID reuse", 8000);
    assert.equal(liveInfo.failed, undefined, "engine should replace stale engine.json instead of aborting");
    assert.equal(liveInfo.pid, p1.pid);

    // 2. Concurrent cold start: only one wins the atomic startup lock; loser exits cleanly without breaking winner.
    const a = spawn(process.execPath, [path("engine.mjs")], { env: { ...process.env, HERDR_APP_HOME: h2 }, stdio: "pipe" });
    const b = spawn(process.execPath, [path("engine.mjs")], { env: { ...process.env, HERDR_APP_HOME: h2 }, stdio: "pipe" });
    procs.push(a, b);
    await until(() => (a.exitCode !== null) !== (b.exitCode !== null) && existsSync(join(h2, "viewer-cache/3d/engine.json")), "single lock winner", 8000);
    const winner = a.exitCode === null ? a : b;
    const loser = a.exitCode === null ? b : a;
    assert.notEqual(loser.exitCode, null);
    const j2 = JSON.parse(readFileSync(join(h2, "viewer-cache/3d/engine.json"), "utf8"));
    assert.equal(j2.pid, winner.pid);
  } finally {
    for (const p of procs) {
      if (p.exitCode === null) { p.kill(); await new Promise((ok) => p.once("exit", ok)); }
    }
    rmSync(h1, { recursive: true, force: true });
    rmSync(h2, { recursive: true, force: true });
  }
});
