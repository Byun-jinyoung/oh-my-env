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
// Modes:
//   - --repo <dir>  : pin board to one <repo>/.xmsg/ project (strict; no fallback)
//   - registry      : default (no --repo/--root/--demo); reads ~/.local/state/herdr-xmsg/registry.json via herdr-xmsg
//   - --root <dir>  : legacy v1 state root mode
//   - --demo        : isolated 2-project demo root in $TMPDIR
//
// Runtime mode (no sibling mod/ dir): requires a complete 3-file plain synced mods/xmsg-board
// ({main,state}.js, mod.json) and NEVER writes inside mods/ or uninstalls.

import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import {
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const PROJECT_ID_RE = /^[a-z][a-z0-9_-]{0,47}$/;
const isValidProjectId = (id) => typeof id === "string" && PROJECT_ID_RE.test(id);

const HERE = dirname(fileURLToPath(import.meta.url));
const MOD_SRC = join(HERE, "mod");
const HAS_BUNDLED_MOD = existsSync(join(MOD_SRC, "main.js"));
const XMSG_BIN = resolve(HERE, "../xmsg/herdr-xmsg");
const MOD_NAME = "xmsg-board";
const MOD_FILES = ["main.js", "state.js", "mod.json"];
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
      "Refusing to modify live ~/.config/herdr-app (Q1). Use `./viewer/isolated-herdr.sh run node xmsg-board/open.mjs --demo` or pass `--allow-live`.",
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

/** In installed/runtime mode, require a complete 3-file plain synced mods/xmsg-board without mutating mods/. */
export function assertCompleteInstalledMod(appHome) {
  const modDir = join(appHome, "mods", MOD_NAME);
  assertSafeChain(appHome, ["mods", MOD_NAME]);
  for (const name of MOD_FILES) {
    assertSafeChain(appHome, ["mods", MOD_NAME, name], { expectFile: true });
    if (!existsSync(join(modDir, name))) {
      throw new Error(
        `xmsg-board mod is incomplete or not installed at ${modDir} (missing ${name}); run setup.sh sync first.`,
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

/** Stage xmsg-board/mod into $HERDR_APP_HOME/mods/xmsg-board (vault dev mode only; skips gpui-kit.d.ts). */
export function syncModDir(srcDir, dstDir, appHome = resolve(dstDir, "../..")) {
  assertSafeChain(appHome, ["mods", MOD_NAME]);
  assertNoSymlinkChildren(dstDir, `mods/${MOD_NAME}`);
  mkdirSync(dstDir, { recursive: true, mode: 0o700 });
  let changed = 0;
  for (const name of MOD_FILES) {
    assertSafeChain(appHome, ["mods", MOD_NAME, name], { expectFile: true });
    if (writeIfChanged(join(dstDir, name), readFileSync(join(srcDir, name)))) changed++;
  }
  return { changed, modDir: dstDir };
}

export function writeTargetJson(appHome, obj) {
  assertSafeChain(appHome, [MOD_NAME, "target.json"], { expectFile: true });
  const filePath = join(appHome, MOD_NAME, "target.json");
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
    run(
      "--project",
      s.project,
      "handoff",
      "--to",
      s.member,
      "--message-id",
      `demo-${s.project}-2`,
      `--text=${s.handoff}`,
    );
    run("--project", s.project, "sync");
  }

  return { root: demoRoot, projects: ["alpha", "beta"] };
}

export function planOpen(
  argv,
  { env = process.env, userHome = homedir(), bin = XMSG_BIN, installedMode = !HAS_BUNDLED_MOD } = {},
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
  if (positionals.length > 0) {
    throw new Error(`Unexpected positional arguments: ${positionals.join(" ")}`);
  }

  if (values["dry-run"] && values.uninstall) {
    throw new Error("Cannot combine --dry-run with --uninstall");
  }
  if (values.uninstall && (values.repo !== undefined || values.root !== undefined || values.demo || values.project !== undefined)) {
    throw new Error("Cannot combine --uninstall with --repo, --root, --demo, or --project");
  }
  if (values.repo !== undefined && values.demo) {
    throw new Error("Cannot combine --repo with --demo");
  }
  if (values.repo !== undefined && values.root !== undefined) {
    throw new Error("Cannot combine --repo with --root");
  }
  if (values.demo && values.root !== undefined) {
    throw new Error("Cannot combine --demo with --root");
  }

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
    return {
      action: "uninstall",
      installedMode,
      appHome: homeInfo.appHome,
      isLive: homeInfo.isLive,
      modDir,
      targetFile,
      dryRun: false,
    };
  }

  if (values.project !== undefined && !isValidProjectId(values.project)) {
    throw new Error(`Invalid --project id: ${values.project}`);
  }
  if (values.repo !== undefined && !values.repo.trim()) {
    throw new Error("Invalid --repo directory: must be non-empty");
  }
  if (values.root !== undefined && !values.root.trim()) {
    throw new Error("Invalid --root directory: must be non-empty");
  }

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
    action: "open",
    mode,
    installedMode,
    appHome: homeInfo.appHome,
    isLive: homeInfo.isLive,
    modDir,
    targetFile,
    bin,
    demo,
    repo,
    root,
    project,
    pinned,
    props,
    dryRun: Boolean(values["dry-run"]),
    commands: [
      ["herdr-app", "do", `${MOD_NAME}.reload`],
      ["herdr-app", "do", "pane.split", JSON.stringify({ direction: "right", mod: MOD_NAME, props })],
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
    assertSafeChain(plan.appHome, [MOD_NAME, "target.json"], { expectFile: true });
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

  const out = {
    ok: true,
    action: "open",
    mode,
    targetMode: plan.mode,
    mod: MOD_NAME,
    repo: plan.repo,
    root,
    demo: plan.demo,
    project: plan.project,
  };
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
