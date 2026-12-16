#!/usr/bin/env node
// Unified launcher for the per-project xmsg-board v2 GPUI mod.
// Shared byte-for-byte between vault/herdr/xmsg-board/open.mjs (dev/staging) and
// oh-my-env/runtimes/herdr-app/lib/xmsg-board/open.mjs (installed runtime, bin/xmsg-board).
//
// Usage:
//   xmsg-board [--repo <dir>] [--project <id>] [--root <dir>] [--demo] [--dry-run]
//   node xmsg-board/open.mjs [--repo <dir>] [--project <id>] [--root <dir>] [--demo] [--allow-live] [--dry-run]
//   node xmsg-board/open.mjs --uninstall [--allow-live]
//
// Runtime mode (no sibling mod/ dir): requires a complete 5-file plain synced mods/xmsg-board
// ({main,state,ui,views}.js, mod.json) and NEVER writes inside mods/ or uninstalls.

import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import {
  assertCompleteInstalledMod as sharedAssertCompleteInstalledMod,
  assertNoSymlinkChildren,
  assertSafeChain,
  canonicalPath,
  extractHerdrError,
  guardAppHome as sharedGuardAppHome,
  openOrReusePane,
  resolveAppHome,
  resolveTerminalPane,
  splitPaneWithRetry as sharedSplitPaneWithRetry,
  syncModDir as sharedSyncModDir,
  writeJsonAtomic,
} from "../shared/launcher.mjs";

const PROJECT_ID_RE = /^[a-z][a-z0-9_-]{0,47}$/;
const isValidProjectId = (id) => typeof id === "string" && PROJECT_ID_RE.test(id);

const HERE = dirname(fileURLToPath(import.meta.url));
const MOD_SRC = join(HERE, "mod");
const HAS_BUNDLED_MOD = existsSync(join(MOD_SRC, "main.js"));
const XMSG_BIN = resolve(HERE, "../xmsg/herdr-xmsg");
const MOD_NAME = "xmsg-board";
export const MOD_FILES = ["main.js", "state.js", "ui.js", "views.js", "mod.json"];
const Q1_HINT = "Use `./viewer/isolated-herdr.sh run node xmsg-board/open.mjs --demo` or pass `--allow-live`.";

export { assertSafeChain, extractHerdrError, resolveAppHome, resolveTerminalPane };

export function guardAppHome(homeInfo, allowLive) {
  return sharedGuardAppHome(homeInfo, allowLive, Q1_HINT);
}

export function assertCompleteInstalledMod(appHome) {
  return sharedAssertCompleteInstalledMod(appHome, MOD_NAME, MOD_FILES);
}

export function syncModDir(srcDir, dstDir, appHome = resolve(dstDir, "../..")) {
  return sharedSyncModDir(srcDir, dstDir, { modName: MOD_NAME, modFiles: MOD_FILES, appHome });
}

export function writeTargetJson(appHome, obj) {
  return writeJsonAtomic(appHome, [MOD_NAME, "target.json"], obj);
}

export function splitPaneWithRetry(runFn, splitArgs, opts = {}) {
  return sharedSplitPaneWithRetry(runFn, splitArgs, { modName: MOD_NAME, ...opts });
}

/** Seed a disposable 2-project demo root in $TMPDIR via the real herdr-xmsg CLI. */
export function seedDemoRoot({ bin = XMSG_BIN, baseTmp = tmpdir(), env = process.env } = {}) {
  const demoRoot = mkdtempSync(join(baseTmp, "herdr-xmsg-demo-"));
  const run = (...args) =>
    execFileSync(bin, ["--root", demoRoot, ...args], {
      env,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
    });

  const specs = [
    {
      project: "alpha",
      member: "worker-a",
      note: "Welcome to xmsg-board v2 demo (project alpha). Switch projects or send a note below (wake OFF).",
      handoff: [
        "task: Inspect viewer-cache metrics",
        "ref: viewer/shared/viewer-fetch",
        "next: worker-a",
        "needs: Confirm pass/fail on cold cache",
        "---",
        "Demo structured handoff payload.",
      ].join("\n"),
    },
    {
      project: "beta",
      member: "worker-b",
      note: "Project beta is strictly isolated from alpha (separate OMS room & mailbox).",
      handoff: "Handoff beta: verify retry idempotency with same --message-id.",
    },
  ];

  for (const s of specs) {
    run("--project", s.project, "init-project", "--expect", s.member);
    run("--project", s.project, "register", s.member, "--host", "local");
    run("--project", s.project, "send", "--to", "all", "--message-id", `demo-${s.project}-1`, `--text=${s.note}`);
    run("--project", s.project, "handoff", "--to", s.member, "--message-id", `demo-${s.project}-2`, `--text=${s.handoff}`);
    run("--project", s.project, "sync");
  }

  return { root: demoRoot, projects: ["alpha", "beta"] };
}

export function planOpen(
  argv,
  { env = process.env, userHome = homedir(), bin = XMSG_BIN, installedMode = !HAS_BUNDLED_MOD, pane = null } = {},
) {
  const { values, positionals } = parseArgs({
    args: argv,
    allowPositionals: false,
    options: {
      repo: { type: "string" },
      root: { type: "string" },
      project: { type: "string" },
      demo: { type: "boolean", default: false },
      "allow-live": { type: "boolean", default: false },
      uninstall: { type: "boolean", default: false },
      "dry-run": { type: "boolean", default: false },
    },
  });
  if (positionals.length > 0) throw new Error(`Unexpected positional arguments: ${positionals.join(" ")}`);
  if (values["dry-run"] && values.uninstall) throw new Error("Cannot combine --dry-run with --uninstall");
  if (values.uninstall && (values.repo !== undefined || values.root !== undefined || values.demo || values.project !== undefined)) {
    throw new Error("Cannot combine --uninstall with --repo, --root, --demo, or --project");
  }
  if (values.repo !== undefined && values.demo) throw new Error("Cannot combine --repo with --demo");
  if (values.repo !== undefined && values.root !== undefined) throw new Error("Cannot combine --repo with --root");
  if (values.demo && values.root !== undefined) throw new Error("Cannot combine --demo with --root");

  const homeInfo = resolveAppHome(env, userHome);
  if (installedMode) {
    if (values.uninstall) {
      throw new Error("xmsg-board is managed by setup.sh sync; remove mods/xmsg-board via rollback if needed.");
    }
  } else {
    guardAppHome(homeInfo, Boolean(values["allow-live"]));
  }

  const modDir = join(homeInfo.appHome, "mods", MOD_NAME);
  const targetFile = join(homeInfo.appHome, MOD_NAME, "target.json");

  if (values.uninstall) {
    return { action: "uninstall", installedMode, appHome: homeInfo.appHome, isLive: homeInfo.isLive, modDir, targetFile, dryRun: false };
  }
  if (values.project !== undefined && !isValidProjectId(values.project)) throw new Error(`Invalid --project id: ${values.project}`);
  if (values.repo !== undefined && !values.repo.trim()) throw new Error("Invalid --repo directory: must be non-empty");
  if (values.root !== undefined && !values.root.trim()) throw new Error("Invalid --root directory: must be non-empty");

  const demo = Boolean(values.demo);
  const repo = values.repo !== undefined ? resolve(values.repo) : null;
  const root = values.root !== undefined ? resolve(values.root) : null;
  const mode = repo ? "repo" : demo ? "demo" : root ? "root" : "registry";
  const project = values.project ?? (demo ? "alpha" : null);
  const pinned = Boolean(repo) || Boolean(values.project);

  const props = {
    bin,
    ...(repo ? { repo, pinned: true } : {}),
    ...(mode === "demo" ? { root: "<temp-demo-root>", demo: true } : {}),
    ...(mode === "root" ? { root } : {}),
    ...(project ? { project } : {}),
    ...(pinned && !repo ? { pinned: true } : {}),
  };

  return {
    action: "open", mode, installedMode, appHome: homeInfo.appHome, isLive: homeInfo.isLive,
    modDir, targetFile, bin, demo, repo, root, project, pinned, props, dryRun: Boolean(values["dry-run"]),
    commands: [
      ["herdr-app", "do", `${MOD_NAME}.reload`],
      [
        "herdr-app",
        "do",
        "pane.split",
        JSON.stringify({ direction: "right", mod: MOD_NAME, ...(pane ? { pane } : {}), props }),
      ],
    ],
  };
}

export function main(argv, env = process.env) {
  const plan = planOpen(argv, { env });
  if (plan.dryRun) {
    console.log(JSON.stringify({ ok: true, dryRun: true, ...plan }));
    return plan;
  }

  const execEnv = { ...env, HERDR_APP_HOME: plan.appHome };

  if (plan.action === "uninstall") {
    assertSafeChain(plan.appHome, ["mods", MOD_NAME]);
    assertNoSymlinkChildren(plan.modDir, `mods/${MOD_NAME}`);
    assertSafeChain(plan.appHome, [MOD_NAME, "target.json"], { expectFile: true });
    rmSync(plan.modDir, { recursive: true, force: true });
    rmSync(plan.targetFile, { force: true });
    const out = { ok: true, action: "uninstall", modDir: plan.modDir };
    console.log(JSON.stringify(out));
    return out;
  }

  if (plan.installedMode) assertCompleteInstalledMod(plan.appHome);
  else syncModDir(MOD_SRC, plan.modDir, plan.appHome);

  const root = plan.demo ? seedDemoRoot({ bin: plan.bin, env }).root : plan.root;
  const payload = {
    bin: plan.bin,
    ...(plan.repo ? { repo: plan.repo, pinned: true } : {}),
    ...(root ? { root } : {}),
    ...(plan.project ? { project: plan.project } : {}),
    ...(plan.pinned && !plan.repo ? { pinned: true } : {}),
    ...(plan.demo ? { demo: true } : {}),
    nonce: Date.now(),
  };
  writeTargetJson(plan.appHome, payload);

  const mode = openOrReusePane({ modName: MOD_NAME, payload, execEnv });
  const out = { ok: true, action: "open", mode, targetMode: plan.mode, mod: MOD_NAME, repo: plan.repo, root, demo: plan.demo, project: plan.project };
  console.log(JSON.stringify(out));
  return out;
}

if (process.argv[1] && canonicalPath(process.argv[1]) === canonicalPath(fileURLToPath(import.meta.url))) {
  try {
    main(process.argv.slice(2));
  } catch (err) {
    console.error(err?.message ?? String(err));
    process.exit(1);
  }
}
