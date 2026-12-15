#!/usr/bin/env node
// Unified launcher for the native GPUI viewer-image mod (0 Chrome RAM).
// Shared byte-for-byte between vault/herdr/viewer/image/open.mjs (dev/staging) and
// oh-my-env/runtimes/herdr-app/lib/viewer/image/open.mjs (installed runtime, bin/viewer-image).
//
// Usage:
//   viewer-image <file> | <machine>:<path> | --on <machine> [--cwd <dir>] <path> [--dry-run]
//   node viewer/image/open.mjs <target> [--allow-live] [--dry-run] | --uninstall [--allow-live] [--dry-run]
//
// Runtime mode (no sibling mod/ dir): requires a complete synced mods/viewer-image ({main,state,link}.js, mod.json)
// and NEVER writes inside mods/, strips link_handlers, or uninstalls.
// Vault staging mode (sibling mod/ present): honors HERDR_APP_HOME and refuses live ~/.config/herdr-app without --allow-live (Q1).

import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import {
  existsSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseTarget } from "../shared/remote.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const MOD_SRC = join(HERE, "mod");
const HAS_BUNDLED_MOD = existsSync(join(MOD_SRC, "main.js"));
const FETCHER_BIN = resolve(HERE, "../shared/viewer-fetch");
const MOD_NAME = "viewer-image";
const STAGED_MOD_FILES = ["main.js", "state.js"];
const SYNCED_MOD_FILES = ["main.js", "state.js", "link.js", "mod.json"];
const MOD_DISCOVERY_WAIT_MS = 2500;
const MOD_DISCOVERY_POLL_MS = 50;
const SLEEP_BUF = new Int32Array(new SharedArrayBuffer(4));

function sleepMs(ms) {
  Atomics.wait(SLEEP_BUF, 0, 0, ms);
}

function canonicalPath(p) {
  const abs = resolve(p);
  try {
    return realpathSync(abs);
  } catch {
    return abs;
  }
}

export function resolveAppHome(env = process.env, userHome = homedir()) {
  const liveHome = join(userHome, ".config/herdr-app");
  const raw = env.HERDR_APP_HOME && env.HERDR_APP_HOME.trim() ? env.HERDR_APP_HOME.trim() : null;
  const appHome = raw ? resolve(raw) : liveHome;
  const isLive = !raw || canonicalPath(appHome) === canonicalPath(liveHome);
  return { appHome, liveHome, isLive };
}

export function guardAppHome({ isLive }, allowLive) {
  if (isLive && !allowLive) {
    throw new Error(
      "Refusing to modify live ~/.config/herdr-app (Q1). Use `./isolated-herdr.sh run node image/open.mjs ...` or pass `--allow-live`.",
    );
  }
}

/** Reject symlinked or wrong-type descendants under appHome before any write or recursive uninstall. */
export function assertSafeChain(appHome, relSegments, { expectFile = false } = {}) {
  let cur = resolve(appHome);
  for (let i = 0; i < relSegments.length; i++) {
    cur = join(cur, relSegments[i]);
    let st;
    try {
      st = lstatSync(cur);
    } catch (err) {
      if (err?.code === "ENOENT") return;
      throw err;
    }
    if (st.isSymbolicLink()) {
      throw new Error(`Refusing symlinked descendant inside HERDR_APP_HOME: ${relSegments.slice(0, i + 1).join("/")}`);
    }
    const isLast = i === relSegments.length - 1;
    if (isLast && expectFile) {
      if (!st.isFile()) {
        throw new Error(`Expected regular file inside HERDR_APP_HOME: ${relSegments.join("/")}`);
      }
    } else if (!st.isDirectory()) {
      throw new Error(`Expected directory inside HERDR_APP_HOME: ${relSegments.slice(0, i + 1).join("/")}`);
    }
  }
}

function assertNoSymlinkChildren(dir, label) {
  if (!existsSync(dir)) return;
  for (const name of readdirSync(dir)) {
    const child = join(dir, name);
    if (lstatSync(child).isSymbolicLink()) {
      throw new Error(`Refusing symlinked entry inside ${label}: ${name}`);
    }
  }
}

/** In installed/runtime mode, verify a complete synced mods/viewer-image exists without mutating mods/. */
export function assertCompleteInstalledMod(appHome) {
  const modDir = join(appHome, "mods", MOD_NAME);
  assertSafeChain(appHome, ["mods", MOD_NAME]);
  for (const name of SYNCED_MOD_FILES) {
    assertSafeChain(appHome, ["mods", MOD_NAME, name], { expectFile: true });
    if (!existsSync(join(modDir, name))) {
      throw new Error(
        `viewer-image mod is incomplete or not installed at ${modDir} (missing ${name}); run setup.sh sync first.`,
      );
    }
  }
}

/** Write file only when bytes differ so Herdr avoids redundant mod hot-reloads. */
function writeIfChanged(dst, content) {
  const buf = Buffer.isBuffer(content) ? content : Buffer.from(content, "utf8");
  if (existsSync(dst)) {
    const st = lstatSync(dst);
    if (st.isSymbolicLink() || !st.isFile()) {
      throw new Error(`Refusing non-regular or symlinked mod file: ${dst}`);
    }
    const prev = readFileSync(dst);
    if (prev.equals(buf)) return false;
  }
  writeFileSync(dst, buf);
  return true;
}

/** Stage viewer/image/mod into $HERDR_APP_HOME/mods/viewer-image (vault dev mode only). */
export function syncModDir(srcDir, dstDir, appHome = resolve(dstDir, "../..")) {
  assertSafeChain(appHome, ["mods", MOD_NAME]);
  assertNoSymlinkChildren(dstDir, `mods/${MOD_NAME}`);
  mkdirSync(dstDir, { recursive: true, mode: 0o700 });
  let changed = 0;
  for (const name of STAGED_MOD_FILES) {
    assertSafeChain(appHome, ["mods", MOD_NAME, name], { expectFile: true });
    if (writeIfChanged(join(dstDir, name), readFileSync(join(srcDir, name)))) changed++;
  }
  assertSafeChain(appHome, ["mods", MOD_NAME, "mod.json"], { expectFile: true });
  const rawMod = JSON.parse(readFileSync(join(srcDir, "mod.json"), "utf8"));
  const { link_handlers: _omitLinks, ...stagedManifest } = rawMod;
  const manifestText = JSON.stringify({ ...stagedManifest, place: "none" }, null, 2) + "\n";
  if (writeIfChanged(join(dstDir, "mod.json"), manifestText)) changed++;
  return { changed, modDir: dstDir };
}

export function writeTargetJson(appHome, obj) {
  assertSafeChain(appHome, ["viewer-cache", "image", "target.json"], { expectFile: true });
  const filePath = join(appHome, "viewer-cache", "image", "target.json");
  const dir = dirname(filePath);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const tmp = join(dir, `.tmp-${randomBytes(6).toString("hex")}`);
  try {
    writeFileSync(tmp, JSON.stringify(obj) + "\n", { mode: 0o600, flag: "wx" });
    renameSync(tmp, filePath);
  } finally {
    rmSync(tmp, { force: true });
  }
}

export function planOpen(
  argv,
  { env = process.env, userHome = homedir(), fetcher = FETCHER_BIN, installedMode = !HAS_BUNDLED_MOD } = {},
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
  const targetFile = join(homeInfo.appHome, "viewer-cache", "image", "target.json");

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
      ["herdr-app", "do", "pane.split", JSON.stringify({ direction: "right", mod: MOD_NAME, props: payload })],
    ],
  };
}

/** Extract real stderr/stdout JSON error detail from a failed herdr-app CLI call. */
export function extractHerdrError(err) {
  const out = typeof err?.stdout === "string" ? err.stdout.trim() : "";
  const errText = typeof err?.stderr === "string" ? err.stderr.trim() : "";
  for (const raw of [out, errText]) {
    if (!raw) continue;
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.error === "string" && parsed.error.trim()) {
        return parsed.error.trim();
      }
    } catch {
      // Not JSON; fall through to raw text.
    }
  }
  return errText || out || String(err?.message ?? err);
}

function runHerdr(args, env) {
  try {
    return execFileSync("herdr-app", args, { env, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  } catch (err) {
    const detail = extractHerdrError(err);
    const wrapped = new Error(`herdr-app ${args.slice(0, 2).join(" ")} failed: ${detail}`);
    wrapped.detail = detail;
    wrapped.stdout = err?.stdout ?? "";
    wrapped.stderr = err?.stderr ?? "";
    throw wrapped;
  }
}

/**
 * Retry `pane.split` briefly when Herdr's FSEvents watcher has not yet indexed a newly installed mod
 * (`no mod "<name>" in mods/`). Non-discovery errors fail immediately with full stderr/stdout detail.
 */
export function splitPaneWithRetry(
  runFn,
  splitArgs,
  { modName = MOD_NAME, maxWaitMs = MOD_DISCOVERY_WAIT_MS, pollMs = MOD_DISCOVERY_POLL_MS, sleepFn = sleepMs } = {},
) {
  const escaped = modName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const notIndexedRe = new RegExp(`no mod\\s+"?${escaped}"?\\s+in mods/`, "i");
  const deadline = Date.now() + maxWaitMs;
  for (;;) {
    try {
      return runFn(splitArgs);
    } catch (err) {
      const detail = err?.detail ?? extractHerdrError(err);
      if (!notIndexedRe.test(detail) || Date.now() >= deadline) throw err;
      sleepFn(pollMs);
    }
  }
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
    assertSafeChain(plan.appHome, ["viewer-cache", "image", "target.json"], { expectFile: true });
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

  const payload = { ...plan.props, nonce: Date.now() };
  writeTargetJson(plan.appHome, payload);

  let mode = "reused";
  try {
    runHerdr(["do", `${MOD_NAME}.reload`], execEnv);
  } catch {
    mode = "split";
    let before = null;
    try {
      before = JSON.parse(runHerdr(["status"], execEnv)).focused_pane ?? null;
    } catch {
      before = null;
    }
    splitPaneWithRetry(
      (splitArgs) => runHerdr(splitArgs, execEnv),
      ["do", "pane.split", JSON.stringify({ direction: "right", mod: MOD_NAME, props: payload })],
    );
    if (before) {
      try {
        runHerdr(["do", "pane.focus", JSON.stringify({ pane: before })], execEnv);
      } catch {
        // Non-fatal if prior pane closed mid-flight.
      }
    }
  }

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
