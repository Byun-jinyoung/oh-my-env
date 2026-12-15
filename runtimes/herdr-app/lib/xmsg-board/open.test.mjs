import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  assertCompleteInstalledMod,
  extractHerdrError,
  main,
  planOpen,
  splitPaneWithRetry,
  writeTargetJson,
} from "./open.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const BIN_LINK = path.resolve(HERE, "../../bin/xmsg-board");

test("installed-mode planOpen defaults to registry mode, supports --repo pin, resolves lib/xmsg/herdr-xmsg, and guards flags", () => {
  const fakeHome = path.join(os.tmpdir(), "fake-home-rt-xmsg");
  const plan = planOpen(["--dry-run"], { env: {}, userHome: fakeHome });
  assert.equal(plan.installedMode, true);
  assert.equal(plan.mode, "registry");
  assert.equal(plan.demo, false);
  assert.equal(plan.appHome, path.join(fakeHome, ".config/herdr-app"));
  assert.equal(plan.root, null);
  assert.equal(plan.repo, null);
  assert.match(plan.bin, /runtimes\/herdr-app\/lib\/xmsg\/herdr-xmsg$/);

  const repoPlan = planOpen(["--repo", "/work/demo-repo", "--dry-run"], { env: {}, userHome: fakeHome });
  assert.equal(repoPlan.mode, "repo");
  assert.equal(repoPlan.repo, path.resolve("/work/demo-repo"));
  assert.equal(repoPlan.pinned, true);
  assert.equal(repoPlan.props.repo, path.resolve("/work/demo-repo"));

  const demoPlan = planOpen(["--demo", "--dry-run", "--allow-live"], { env: {}, userHome: fakeHome });
  assert.equal(demoPlan.mode, "demo");
  assert.equal(demoPlan.demo, true);
  assert.equal(demoPlan.project, "alpha");
  assert.equal(demoPlan.props.demo, true);

  assert.throws(() => planOpen(["--uninstall"], { env: {}, userHome: fakeHome }), /setup\.sh sync/);
  assert.throws(() => planOpen(["--dry-run", "--uninstall"], { env: {}, userHome: fakeHome }), /Cannot combine --dry-run/);
  assert.throws(() => planOpen(["--repo", "./r", "--demo"], { env: {}, userHome: fakeHome }), /Cannot combine --repo with --demo/);
  assert.throws(() => planOpen(["--repo", "./r", "--root", "./s"], { env: {}, userHome: fakeHome }), /Cannot combine --repo with --root/);
  assert.throws(() => planOpen(["--demo", "--root", "./r"], { env: {}, userHome: fakeHome }), /Cannot combine --demo/);
});

test("runtime open.mjs requires complete 5-file plain synced mod (never stages even w/ --allow-live) & blocks symlinks", () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "rt-xmsg-open-test-"));
  const sentinelDir = fs.mkdtempSync(path.join(os.tmpdir(), "rt-xmsg-sentinel-"));
  const sentinelFile = path.join(sentinelDir, "keep.txt");
  fs.writeFileSync(sentinelFile, "precious");
  try {
    assert.throws(() => main(["--root", scratch], { HERDR_APP_HOME: scratch }), /incomplete or not installed/);
    assert.equal(fs.existsSync(path.join(scratch, "mods")), false);

    const modDir = path.join(scratch, "mods/xmsg-board");
    fs.mkdirSync(modDir, { recursive: true });
    fs.writeFileSync(path.join(modDir, "main.js"), "// custom");
    assert.throws(() => main(["--allow-live", "--root", scratch], { HERDR_APP_HOME: scratch }), /incomplete or not installed/);
    assert.equal(fs.readFileSync(path.join(modDir, "main.js"), "utf8"), "// custom");
    assert.equal(fs.existsSync(path.join(modDir, "mod.json")), false);

    // Complete 5-file plain synced mod passes assertCompleteInstalledMod.
    for (const f of ["state.js", "ui.js", "views.js", "mod.json"]) fs.writeFileSync(path.join(modDir, f), "{}");
    assertCompleteInstalledMod(scratch);

    fs.symlinkSync(sentinelDir, path.join(scratch, "xmsg-board"));
    assert.throws(() => writeTargetJson(scratch, { root: "/example/root" }), /Refusing symlinked descendant/);
    assert.equal(fs.readFileSync(sentinelFile, "utf8"), "precious");
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
    fs.rmSync(sentinelDir, { recursive: true, force: true });
  }
});

test("bin/xmsg-board symlink runs cleanly from cwd=/ in --dry-run mode for --demo and --repo (0 GUI calls)", () => {
  const stdout = execFileSync(BIN_LINK, ["--demo", "--dry-run"], {
    cwd: "/",
    encoding: "utf8",
  });
  const parsed = JSON.parse(stdout);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.dryRun, true);
  assert.equal(parsed.installedMode, true);
  assert.equal(parsed.demo, true);
  assert.equal(parsed.project, "alpha");

  const repoOut = execFileSync(BIN_LINK, ["--repo", HERE, "--dry-run"], {
    cwd: "/",
    encoding: "utf8",
  });
  const repoParsed = JSON.parse(repoOut);
  assert.equal(repoParsed.ok, true);
  assert.equal(repoParsed.mode, "repo");
  assert.equal(repoParsed.pinned, true);
  assert.equal(repoParsed.repo, path.resolve(HERE));
});

test("extractHerdrError & splitPaneWithRetry handle mod discovery race and preserve real errors", () => {
  assert.equal(
    extractHerdrError({ stdout: '{"error":"no mod \\"xmsg-board\\" in mods/"}', stderr: "" }),
    'no mod "xmsg-board" in mods/',
  );
  let tries = 0;
  const res = splitPaneWithRetry(
    () => {
      tries++;
      if (tries < 2) {
        const e = new Error('herdr-app do pane.split failed: no mod "xmsg-board" in mods/');
        e.detail = 'no mod "xmsg-board" in mods/';
        throw e;
      }
      return '{"pane":"p1"}';
    },
    ["do", "pane.split", "{}"],
    { maxWaitMs: 200, pollMs: 5, sleepFn: () => {} },
  );
  assert.equal(res, '{"pane":"p1"}');
  assert.equal(tries, 2);
});
