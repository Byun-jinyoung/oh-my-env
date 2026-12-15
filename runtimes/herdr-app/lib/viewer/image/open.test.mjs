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
const BIN_LINK = path.resolve(HERE, "../../../bin/viewer-image");

test("installed-mode planOpen resolves real viewer-fetch, accepts --allow-live, and rejects --uninstall", () => {
  const fakeHome = path.join(os.tmpdir(), "fake-home-rt-img");
  const localPlan = planOpen(["--dry-run", "figs/plot.png"], { env: {}, userHome: fakeHome });
  assert.equal(localPlan.installedMode, true);
  assert.equal(localPlan.appHome, path.join(fakeHome, ".config/herdr-app"));
  assert.match(localPlan.fetcher, /runtimes\/herdr-app\/lib\/viewer\/shared\/viewer-fetch$/);
  assert.equal(localPlan.props.cacheSubdir, "image");

  const withAllow = planOpen(["--dry-run", "--allow-live", "lcdd-server:out/fig.png"], { env: {}, userHome: fakeHome });
  assert.equal(withAllow.props.machine, "lcdd-server");
  assert.equal(withAllow.props.path, "out/fig.png");

  assert.throws(() => planOpen(["--uninstall"], { env: {}, userHome: fakeHome }), /setup\.sh sync/);
});

test("runtime open.mjs requires complete synced mod (never stages/strips even w/ --allow-live) & blocks symlinks", () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "rt-img-open-test-"));
  const sentinelDir = fs.mkdtempSync(path.join(os.tmpdir(), "rt-img-sentinel-"));
  const sentinelFile = path.join(sentinelDir, "keep.txt");
  fs.writeFileSync(sentinelFile, "precious");
  try {
    const samplePng = path.join(scratch, "a.png");
    fs.writeFileSync(samplePng, "stub");

    // 1. Missing installed mod fails clearly without writing into mods/.
    assert.throws(() => main([samplePng], { HERDR_APP_HOME: scratch }), /incomplete or not installed/);
    assert.equal(fs.existsSync(path.join(scratch, "mods")), false);

    // 2. Incomplete mod (main.js only, missing state.js/link.js/mod.json) fails even with --allow-live, never overwrites.
    const modDir = path.join(scratch, "mods/viewer-image");
    fs.mkdirSync(modDir, { recursive: true });
    fs.writeFileSync(path.join(modDir, "main.js"), "// custom");
    assert.throws(() => main(["--allow-live", samplePng], { HERDR_APP_HOME: scratch }), /incomplete or not installed/);
    assert.equal(fs.readFileSync(path.join(modDir, "main.js"), "utf8"), "// custom");
    assert.equal(fs.existsSync(path.join(modDir, "mod.json")), false);

    // 3. Complete 4-file synced mod passes assertCompleteInstalledMod.
    for (const f of ["state.js", "link.js", "mod.json"]) fs.writeFileSync(path.join(modDir, f), "{}");
    assertCompleteInstalledMod(scratch);

    // 4. Symlinked viewer-cache refused before writeTargetJson.
    fs.symlinkSync(sentinelDir, path.join(scratch, "viewer-cache"));
    assert.throws(() => writeTargetJson(scratch, { path: samplePng }), /Refusing symlinked descendant/);
    assert.equal(fs.readFileSync(sentinelFile, "utf8"), "precious");
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
    fs.rmSync(sentinelDir, { recursive: true, force: true });
  }
});

test("bin/viewer-image symlink runs cleanly from cwd=/ in --dry-run mode (0 GUI calls)", () => {
  const stdout = execFileSync(BIN_LINK, ["--dry-run", "lcdd-local:plot.png"], {
    cwd: "/",
    encoding: "utf8",
  });
  const parsed = JSON.parse(stdout);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.dryRun, true);
  assert.equal(parsed.installedMode, true);
  assert.equal(parsed.props.machine, "lcdd-local");
  assert.equal(parsed.props.path, "plot.png");
});

test("extractHerdrError & splitPaneWithRetry handle mod discovery race and preserve real errors", () => {
  assert.equal(
    extractHerdrError({ stdout: '{"error":"no mod \\"viewer-image\\" in mods/"}', stderr: "" }),
    'no mod "viewer-image" in mods/',
  );
  let tries = 0;
  const res = splitPaneWithRetry(
    () => {
      tries++;
      if (tries < 2) {
        const e = new Error('herdr-app do pane.split failed: no mod "viewer-image" in mods/');
        e.detail = 'no mod "viewer-image" in mods/';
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
