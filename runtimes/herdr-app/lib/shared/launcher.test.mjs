import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import {
  assertCompleteInstalledMod,
  assertNoSymlinkChildren,
  assertSafeChain,
  canonicalPath,
  extractHerdrError,
  guardAppHome,
  openOrReusePane,
  resolveAppHome,
  resolveTerminalPane,
  resolveTerminalPlace,
  splitPaneWithRetry,
  syncModDir,
  writeIfChanged,
  writeJsonAtomic,
} from "./launcher.mjs";

test("resolveAppHome & guardAppHome enforce Q1 live-home protection", () => {
  const fakeUser = path.join(os.tmpdir(), "launcher-q1-user");
  const live = path.join(fakeUser, ".config/herdr-app");
  assert.equal(resolveAppHome({}, fakeUser).isLive, true);
  assert.equal(resolveAppHome({ HERDR_APP_HOME: live }, fakeUser).isLive, true);
  assert.equal(resolveAppHome({ HERDR_APP_HOME: path.join(fakeUser, "iso") }, fakeUser).isLive, false);
  assert.throws(() => guardAppHome({ isLive: true }, false, "use --allow-live"), /Q1.*--allow-live/);
  assert.doesNotThrow(() => guardAppHome({ isLive: true }, true));
  assert.doesNotThrow(() => guardAppHome({ isLive: false }, false));
});

test("assertSafeChain, assertNoSymlinkChildren, writeJsonAtomic, and syncModDir block symlinks and avoid redundant writes", () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "launcher-safe-"));
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), "launcher-out-"));
  try {
    const app = path.join(scratch, "app");
    const src = path.join(scratch, "src");
    fs.mkdirSync(app);
    fs.mkdirSync(src);
    fs.writeFileSync(path.join(src, "main.js"), "// main\n");
    fs.writeFileSync(path.join(src, "mod.json"), JSON.stringify({ place: "right", link_handlers: ["x"] }));

    const first = syncModDir(src, path.join(app, "mods/demo"), {
      modName: "demo",
      modFiles: ["main.js"],
      appHome: app,
      transformManifest: ({ link_handlers: _omit, ...rest }) => ({ ...rest, place: "none" }),
    });
    assert.equal(first.changed, 2);
    const second = syncModDir(src, path.join(app, "mods/demo"), {
      modName: "demo",
      modFiles: ["main.js"],
      appHome: app,
      transformManifest: ({ link_handlers: _omit, ...rest }) => ({ ...rest, place: "none" }),
    });
    assert.equal(second.changed, 0);
    assertCompleteInstalledMod(app, "demo", ["main.js", "mod.json"]);
    assert.throws(() => assertCompleteInstalledMod(app, "demo", ["main.js", "missing.js"]), /missing missing\.js/);

    writeJsonAtomic(app, ["demo", "target.json"], { ok: true });
    const targetPath = path.join(app, "demo/target.json");
    assert.equal(fs.statSync(targetPath).mode & 0o777, 0o600);
    assert.deepEqual(JSON.parse(fs.readFileSync(targetPath, "utf8")), { ok: true });
    assert.equal(writeIfChanged(targetPath, fs.readFileSync(targetPath)), false);

    // Symlink protections
    fs.symlinkSync(outside, path.join(app, "mods/demo/evil"));
    assert.throws(() => assertNoSymlinkChildren(path.join(app, "mods/demo"), "mods/demo"), /Refusing symlinked entry/);
    fs.unlinkSync(path.join(app, "mods/demo/evil"));
    fs.symlinkSync(outside, path.join(app, "linked"));
    assert.throws(() => assertSafeChain(app, ["linked", "file.json"], { expectFile: true }), /Refusing symlinked descendant/);
    assert.equal(canonicalPath(path.join(app, "linked")), fs.realpathSync(outside));
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
    fs.rmSync(outside, { recursive: true, force: true });
  }
});

test("extractHerdrError, splitPaneWithRetry, and openOrReusePane handle reuse, cold retry, and focus restore", () => {
  assert.equal(extractHerdrError({ stdout: '{"error":"no mod \\"x\\" in mods/"}' }), 'no mod "x" in mods/');
  assert.equal(extractHerdrError({ stderr: "raw err" }), "raw err");

  const calls = [];
  const reused = openOrReusePane({
    modName: "demo",
    payload: { a: 1 },
    execEnv: {},
    runFn: (args) => { calls.push(args); return "{}"; },
  });
  assert.equal(reused, "reused");
  assert.deepEqual(calls, [["do", "demo.reload"]]);

  const splitCalls = [];
  let splitAttempts = 0;
  const splitMode = openOrReusePane({
    modName: "demo",
    payload: { a: 2 },
    execEnv: {},
    sleepFn: () => {},
    runFn: (args) => {
      splitCalls.push(args);
      if (args[1] === "demo.reload") throw new Error("not open");
      if (args[0] === "status") return '{"focused_pane":"p-orig"}';
      if (args[1] === "pane.split" && ++splitAttempts < 2) {
        const e = new Error('no mod "demo" in mods/');
        e.detail = 'no mod "demo" in mods/';
        throw e;
      }
      return "{}";
    },
  });
  assert.equal(splitMode, "split");
  assert.equal(splitAttempts, 2);
  assert.deepEqual(splitCalls.at(-1), ["do", "pane.focus", JSON.stringify({ pane: "p-orig" })]);
  assert.throws(
    () => splitPaneWithRetry(() => { const e = new Error("fatal"); e.detail = "fatal"; throw e; }, ["do", "pane.split"], {
      modName: "demo",
      sleepFn: () => { throw new Error("should not retry"); },
    }),
    /fatal/,
  );
});

test("resolveTerminalPane & openOrReusePane target calling HC_TERMINAL_ID pane and fail open cleanly", () => {
  const lsJson = JSON.stringify({
    spaces: [
      {
        name: "Remote",
        machine: "lcdd-local",
        tabs: [{ terminals: [{ terminal: "lcdd-local/t7", pane: "p-remote-7" }, { terminal: "lcdd-local/t140", pane: "p-remote-140" }] }],
      },
      {
        name: "Local",
        machine: null,
        tabs: [{ terminals: [{ terminal: "t7", pane: "p-local-7" }, { terminal: "t11v", pane: "p-local-11v" }] }],
      },
    ],
  });
  const fakeLs = (args) => {
    assert.deepEqual(args, ["ls"]);
    return lsJson;
  };
  assert.equal(resolveTerminalPane(fakeLs, "t7"), "p-local-7");
  assert.equal(resolveTerminalPane(fakeLs, "lcdd-local/t7"), "p-remote-7");
  assert.equal(resolveTerminalPane(fakeLs, "t140"), null, "only another host has a t140");
  assert.equal(resolveTerminalPane(fakeLs, ""), null);
  assert.equal(resolveTerminalPane(fakeLs, "t999"), null);
  assert.equal(resolveTerminalPane(() => { throw new Error("offline"); }, "t11v"), null);
  const tabbed = () => JSON.stringify({ spaces: [{ tabs: [{ id: "tb-a", terminals: [{ terminal: "t7", pane: "p7", sub_agents: ["t9"] }] }] }] });
  assert.deepEqual(resolveTerminalPlace(tabbed, "t7"), { pane: "p7", tab: "tb-a" });
  assert.deepEqual(resolveTerminalPlace(tabbed, "t9"), { pane: "p7", tab: "tb-a" }, "a sub-agent without a pane");
  const twoHosts = () => JSON.stringify({ spaces: [
    { tabs: [{ id: "tb-b", terminals: [{ terminal: "lab/t7", pane: "pB", sub_agents: ["lab/t9"] }] }] },
    { tabs: [{ id: "tb-a", terminals: [{ terminal: "t1", pane: "pA", sub_agents: ["t7"] }] }] },
  ] });
  assert.deepEqual(resolveTerminalPlace(twoHosts, "t7"), { pane: "pA", tab: "tb-a" }, "a local sub-agent, not lab/t7");
  assert.deepEqual(resolveTerminalPlace(twoHosts, "lab/t9"), { pane: "pB", tab: "tb-b" });
  assert.equal(resolveTerminalPlace(twoHosts, "t9"), null);

  let splitPayload = null;
  openOrReusePane({
    modName: "demo",
    payload: { x: 1 },
    execEnv: { HC_TERMINAL_ID: "t11v" },
    runFn: (args) => {
      if (args[1] === "demo.reload") throw new Error("not open");
      if (args[0] === "ls") return lsJson;
      if (args[0] === "status") return '{"focused_pane":"p-other-tab"}';
      if (args[1] === "pane.split") splitPayload = JSON.parse(args[2]);
      return "{}";
    },
  });
  assert.deepEqual(splitPayload, { direction: "right", mod: "demo", pane: "p-local-11v", props: { x: 1 } });
});
