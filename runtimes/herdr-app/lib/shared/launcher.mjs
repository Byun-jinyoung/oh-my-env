// Shared launcher primitives for Herdr GPUI mods (viewer-image, viewer-3d, xmsg-board).
// Byte-identical between vault/herdr/shared/launcher.mjs and
// oh-my-env/runtimes/herdr-app/lib/shared/launcher.mjs.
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

export const MOD_DISCOVERY_WAIT_MS = 2500;
export const MOD_DISCOVERY_POLL_MS = 50;
const SLEEP_BUF = new Int32Array(new SharedArrayBuffer(4));

function sleepMs(ms) {
  Atomics.wait(SLEEP_BUF, 0, 0, ms);
}

export function canonicalPath(p) {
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

export function guardAppHome(
  { isLive },
  allowLive,
  hint = "Use `./viewer/isolated-herdr.sh run ...` or pass `--allow-live`.",
) {
  if (isLive && !allowLive) {
    throw new Error(`Refusing to modify live ~/.config/herdr-app (Q1). ${hint}`);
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

export function assertNoSymlinkChildren(dir, label) {
  if (!existsSync(dir)) return;
  for (const name of readdirSync(dir)) {
    const child = join(dir, name);
    if (lstatSync(child).isSymbolicLink()) {
      throw new Error(`Refusing symlinked entry inside ${label}: ${name}`);
    }
  }
}

/** In installed/runtime mode, require a complete plain synced mods/<modName> without mutating mods/. */
export function assertCompleteInstalledMod(appHome, modName, modFiles) {
  const modDir = join(appHome, "mods", modName);
  assertSafeChain(appHome, ["mods", modName]);
  for (const name of modFiles) {
    assertSafeChain(appHome, ["mods", modName, name], { expectFile: true });
    if (!existsSync(join(modDir, name))) {
      throw new Error(
        `${modName} mod is incomplete or not installed at ${modDir} (missing ${name}); run setup.sh sync first.`,
      );
    }
  }
}

/** Write file only when bytes differ so Herdr avoids redundant mod hot-reloads. */
export function writeIfChanged(dst, content) {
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

/** Stage mod files into $HERDR_APP_HOME/mods/<modName> (vault dev mode only). */
export function syncModDir(
  srcDir,
  dstDir,
  { modName, modFiles, appHome = resolve(dstDir, "../.."), transformManifest = null } = {},
) {
  assertSafeChain(appHome, ["mods", modName]);
  assertNoSymlinkChildren(dstDir, `mods/${modName}`);
  mkdirSync(dstDir, { recursive: true, mode: 0o700 });
  let changed = 0;
  for (const name of modFiles) {
    assertSafeChain(appHome, ["mods", modName, name], { expectFile: true });
    if (writeIfChanged(join(dstDir, name), readFileSync(join(srcDir, name)))) changed++;
  }
  if (typeof transformManifest === "function") {
    assertSafeChain(appHome, ["mods", modName, "mod.json"], { expectFile: true });
    const rawMod = JSON.parse(readFileSync(join(srcDir, "mod.json"), "utf8"));
    const rendered = JSON.stringify(transformManifest(rawMod), null, 2) + "\n";
    if (writeIfChanged(join(dstDir, "mod.json"), rendered)) changed++;
  }
  return { changed, modDir: dstDir };
}

/** Atomically write a 0600 JSON file at relSegments under appHome after symlink validation. */
export function writeJsonAtomic(appHome, relSegments, obj) {
  assertSafeChain(appHome, relSegments, { expectFile: true });
  const filePath = join(appHome, ...relSegments);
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

export function runHerdr(args, env) {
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
  { modName, maxWaitMs = MOD_DISCOVERY_WAIT_MS, pollMs = MOD_DISCOVERY_POLL_MS, sleepFn = sleepMs } = {},
) {
  const escaped = String(modName ?? "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const notIndexedRe = escaped
    ? new RegExp(`no mod\\s+"?${escaped}"?\\s+in mods/`, "i")
    : /no mod\b/i;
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

/** Resolve `HC_TERMINAL_ID` to its Herdr `pane` id via `herdr-app ls` (null fail-open). */
export function resolveTerminalPlace(
  execHerdr = runHerdr,
  terminalId = process.env.HC_TERMINAL_ID,
  execEnv = process.env,
) {
  if (typeof terminalId !== "string" || !terminalId.trim()) return null;
  const id = terminalId.trim();
  try {
    const spaces = JSON.parse(execHerdr(["ls"], execEnv))?.spaces;
    if (!Array.isArray(spaces)) return null;
    const terms = [];
    for (const sp of spaces) {
      for (const tb of sp?.tabs ?? []) {
        for (const tm of tb?.terminals ?? []) {
          if (typeof tm?.terminal === "string" && typeof tm?.pane === "string" && tm.pane) {
            terms.push({ ...tm, tab: tb.id });
          }
        }
      }
    }
    // Exact names only: a bare "t7" is this machine's, never "<host>/t7".
    const found = terms.find((t) => t.terminal === id)
      // A sub-agent without a pane is listed under its parent's terminal.
      ?? terms.find((t) => t.sub_agents?.includes(id));
    if (found) return { pane: found.pane, tab: found.tab };
  } catch {}
  return null;
}

/** Reuse an existing mod pane via `<modName>.reload` or split right and restore previous pane focus. */
export function resolveTerminalPane(execHerdr = runHerdr, terminalId = process.env.HC_TERMINAL_ID, execEnv = process.env) {
  return resolveTerminalPlace(execHerdr, terminalId, execEnv)?.pane ?? null;
}
export function openOrReusePane({
  modName,
  payload,
  pane = null,
  execEnv,
  runFn = runHerdr,
  maxWaitMs = MOD_DISCOVERY_WAIT_MS,
  pollMs = MOD_DISCOVERY_POLL_MS,
  sleepFn = sleepMs,
}) {
  try {
    runFn(["do", `${modName}.reload`], execEnv);
    return "reused";
  } catch {
    const targetPane = pane ?? resolveTerminalPane(runFn, execEnv?.HC_TERMINAL_ID, execEnv);
    let before = null;
    try {
      before = JSON.parse(runFn(["status"], execEnv)).focused_pane ?? null;
    } catch {
      before = null;
    }
    splitPaneWithRetry(
      (splitArgs) => runFn(splitArgs, execEnv),
      [
        "do",
        "pane.split",
        JSON.stringify({
          direction: "right",
          mod: modName,
          ...(targetPane ? { pane: targetPane } : {}),
          props: payload,
        }),
      ],
      { modName, maxWaitMs, pollMs, sleepFn },
    );
    if (before) {
      try {
        runFn(["do", "pane.focus", JSON.stringify({ pane: before })], execEnv);
      } catch {
        // Non-fatal if prior pane closed mid-flight.
      }
    }
    return "split";
  }
}
