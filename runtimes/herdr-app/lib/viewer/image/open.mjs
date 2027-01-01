#!/usr/bin/env node
// Unified launcher for the native GPUI viewer-image mod (0 Chrome RAM).
// Shared byte-for-byte between vault/herdr/viewer/image/open.mjs (dev/staging) and
// oh-my-env/runtimes/herdr-app/lib/viewer/image/open.mjs (installed runtime, bin/viewer-image).
//
// Usage:
//   viewer-image <file> | <machine>:<path> | --on <machine> [--cwd <dir>] <path> [--dry-run]
//   node viewer/image/open.mjs <target> [--allow-live] [--dry-run] | --uninstall [--allow-live] [--dry-run]

import { existsSync, rmSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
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
  resolveTerminalPlace,
  runHerdr,
  splitPaneWithRetry as sharedSplitPaneWithRetry,
  syncModDir as sharedSyncModDir,
  writeJsonAtomic,
} from "../../shared/launcher.mjs";
import { parseTarget } from "../shared/remote.mjs";

export { assertSafeChain, extractHerdrError, resolveAppHome, resolveTerminalPane };

const HERE = dirname(fileURLToPath(import.meta.url));
const MOD_SRC = join(HERE, "mod");
const HAS_BUNDLED_MOD = existsSync(join(MOD_SRC, "main.js"));
const FETCHER_BIN = resolve(HERE, "../shared/viewer-fetch");
const MOD_NAME = "viewer-image";
const STAGED_MOD_FILES = ["main.js", "state.js", "layout.js"];
const SYNCED_MOD_FILES = ["main.js", "state.js", "link.js", "layout.js", "mod.json"];
const TARGET_REL = ["viewer-cache", "image", "target.json"];

export function guardAppHome(homeInfo, allowLive) {
  return sharedGuardAppHome(
    homeInfo,
    allowLive,
    "Use `./isolated-herdr.sh run node image/open.mjs ...` or pass `--allow-live`.",
  );
}

export function assertCompleteInstalledMod(appHome) {
  return sharedAssertCompleteInstalledMod(appHome, MOD_NAME, SYNCED_MOD_FILES);
}

export function syncModDir(srcDir, dstDir, appHome = resolve(dstDir, "../..")) {
  return sharedSyncModDir(srcDir, dstDir, {
    modName: MOD_NAME,
    modFiles: STAGED_MOD_FILES,
    appHome,
    transformManifest(rawMod) {
      const { link_handlers: _omitLinks, ...stagedManifest } = rawMod;
      return { ...stagedManifest, place: "none" };
    },
  });
}

export function writeTargetJson(appHome, obj) {
  return writeJsonAtomic(appHome, TARGET_REL, obj);
}

export function splitPaneWithRetry(runFn, splitArgs, opts = {}) {
  return sharedSplitPaneWithRetry(runFn, splitArgs, { modName: MOD_NAME, ...opts });
}

export function planOpen(
  argv,
  { env = process.env, userHome = homedir(), fetcher = FETCHER_BIN, installedMode = !HAS_BUNDLED_MOD, pane = null } = {},
) {
  const { target, flags } = parseTarget(argv, ["allow-live", "uninstall", "dry-run"]);
  const homeInfo = resolveAppHome(env, userHome);

  if (installedMode) {
    if (flags.uninstall) {
      throw new Error("viewer-image is managed by setup.sh sync; remove mods/viewer-image via rollback if needed.");
    }
  } else {
    guardAppHome(homeInfo, Boolean(flags["allow-live"]));
  }

  const modDir = join(homeInfo.appHome, "mods", MOD_NAME);
  const targetFile = join(homeInfo.appHome, ...TARGET_REL);

  if (flags.uninstall) {
    return {
      action: "uninstall",
      installedMode,
      appHome: homeInfo.appHome,
      isLive: homeInfo.isLive,
      modDir,
      targetFile,
      dryRun: Boolean(flags["dry-run"]),
    };
  }

  if (!target) {
    const usage = installedMode
      ? "Usage: viewer-image <file> | <machine>:<path> | --on <machine> [--cwd <dir>] <path> [--dry-run]"
      : "Usage: open.mjs <file> | <machine>:<path> | --on <machine> [--cwd <dir>] <path> [--allow-live] [--dry-run] | --uninstall";
    throw new Error(usage);
  }

  const payload = target.machine
    ? { path: target.path, machine: target.machine, cwd: target.cwd ?? null, cacheSubdir: "image", fetcher }
    : { path: target.file, machine: null, cwd: null, cacheSubdir: "image", fetcher };

  if (!target.machine && !flags["dry-run"] && !existsSync(target.file)) {
    throw new Error(`File not found: ${target.file}`);
  }

  return {
    action: "open",
    installedMode,
    appHome: homeInfo.appHome,
    isLive: homeInfo.isLive,
    modDir,
    targetFile,
    fetcher,
    props: payload,
    dryRun: Boolean(flags["dry-run"]),
    commands: [
      ["herdr-app", "do", `${MOD_NAME}.reload`],
      [
        "herdr-app",
        "do",
        "pane.split",
        JSON.stringify({ direction: "right", mod: MOD_NAME, ...(pane ? { pane } : {}), props: payload }),
      ],
    ],
  };
}

/** What target.json and a new pane get: with `place`, the image goes to the tab the command ran in. */
export function launchPayload(props, place, nonce = Date.now()) {
  const from = place?.tab ? { sourceTab: place.tab, sourcePane: place.pane } : {};
  return { ...props, nonce, splitDir: "right", autoLayout: true, ...from };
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
    assertSafeChain(plan.appHome, TARGET_REL, { expectFile: true });
    rmSync(plan.modDir, { recursive: true, force: true });
    rmSync(plan.targetFile, { force: true });
    const out = { ok: true, action: "uninstall", modDir: plan.modDir };
    console.log(JSON.stringify(out));
    return out;
  }

  if (plan.installedMode) {
    assertCompleteInstalledMod(plan.appHome);
  } else {
    syncModDir(MOD_SRC, plan.modDir, plan.appHome);
  }

  const place = resolveTerminalPlace(runHerdr, env.HC_TERMINAL_ID, execEnv);
  const payload = launchPayload(plan.props, place);
  writeTargetJson(plan.appHome, payload);
  const mode = openOrReusePane({ modName: MOD_NAME, payload, execEnv });
  const out = { ok: true, action: "open", mode, mod: MOD_NAME, target: payload.path, machine: payload.machine };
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
