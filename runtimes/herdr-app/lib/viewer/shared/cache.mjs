// The viewer's files under <appHome>/viewer-cache/<subdir>: private folders, content hashes, bounded LRU caps.
// Nothing here follows a symlink: a folder or entry that is one is refused or left alone, never written through.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmodSync, existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

export const HOME = process.env.HERDR_APP_HOME?.trim() || join(homedir(), ".config/herdr-app");
export const CACHE_SUBDIRS = ["remote", "pymol", "image", "copies"];
export const MAX_CACHE = 200 * 1024 * 1024;
export const MAX_FILES_PER_DIR = 500;
export const STALE_TMP_MS = 10 * 60 * 1000;
export const MAX_TOTAL_BYTES = (() => {
  const mb = Number(process.env.VIEWER_CACHE_MAX_MB);
  return Number.isFinite(mb) && mb > 0 ? Math.floor(mb * 1024 * 1024) : 400 * 1024 * 1024;
})();

// Names this code gives its entries: <sha256>.<ext>, or <key16>-<sha256>.<ext> in copies/. Anything else is not ours.
const OURS = /^(?:[0-9a-f]{16}-)?[0-9a-f]{64}\.[a-z]{2,5}$/;
// Orphan temp files written by fetch.mjs, render.mjs, or remote.mjs before atomic rename.
const STALE_TMP = /^\.[0-9a-f]{16}(?:\.[a-z0-9]{1,5})?(?:\.err)?$/;

function safeOwnStat(file) {
  try {
    const s = lstatSync(file);
    return s.isFile() && !s.isSymbolicLink() && s.nlink === 1 && s.uid === process.getuid() ? s : null;
  } catch {
    return null;
  }
}

export function cacheDir(subdir, home = HOME) {
  let dir = home; // appHome itself may be a link (dotfile managers do that); what is made below it may not
  for (const part of ["viewer-cache", subdir]) {
    dir = join(dir, part);
    mkdirSync(dir, { mode: 0o700, recursive: true });
    const s = lstatSync(dir);
    if (!s.isDirectory() || s.isSymbolicLink() || s.uid !== process.getuid()) throw new Error(`refusing an unsafe cache folder: viewer-cache/${part}`);
    if (s.mode & 0o077) chmodSync(dir, 0o700);
  }
  return dir;
}

function existingSafeSubdir(home, subdir) {
  const root = join(home, "viewer-cache");
  if (!existsSync(root)) return null;
  const rs = lstatSync(root);
  if (!rs.isDirectory() || rs.isSymbolicLink() || rs.uid !== process.getuid()) return null;
  const dir = join(root, subdir);
  if (!existsSync(dir)) return null;
  const ds = lstatSync(dir);
  if (!ds.isDirectory() || ds.isSymbolicLink() || ds.uid !== process.getuid()) return null;
  return dir;
}

export const hashFile = (file) => createHash("sha256").update(readFileSync(file)).digest("hex");
export const isOwnFile = (file) => Boolean(safeOwnStat(file));

// A cached entry is used only if it is a plain file whose bytes still match the hash in its name.
export function trusted(file, sha256) {
  if (isOwnFile(file) && hashFile(file) === sha256) return true;
  rmSync(file, { force: true }); // a link or a changed file: drop it (rm never follows a link)
  return false;
}

// Time left before `deadline` (ms since epoch), at most `cap`; throws once it has passed.
export function left(deadline, cap, what) {
  const ms = Math.min(cap, deadline - Date.now());
  if (ms <= 0) throw new Error(`${what} took longer than the time allowed`);
  return ms;
}

// Pixel size from macOS `sips`, or nulls when it cannot read the file. VIEWER_SIPS swaps the program, for tests.
export const SIPS = process.env.VIEWER_SIPS ?? "/usr/bin/sips";
export function pixels(file, timeout = 15000) {
  try {
    const out = execFileSync(SIPS, ["-g", "pixelWidth", "-g", "pixelHeight", file], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout, killSignal: "SIGKILL" });
    const get = (k) => Math.round(Number(new RegExp(`${k}: ([\\d.]+)`).exec(out)?.[1])) || null;
    return { width: get("pixelWidth"), height: get("pixelHeight") };
  } catch (e) {
    if (e.signal === "SIGKILL") throw new Error("reading the picture size took too long");
    return { width: null, height: null };
  }
}

function toKeepSet(keep) {
  if (!keep) return new Set();
  return typeof keep === "string" ? new Set([keep]) : new Set(keep);
}

// Oldest entries go first once the folder exceeds byte/file caps; `keep` (name or iterable) always stays.
// Only our own plain non-symlink files (plus stale dot-temps >10m) are ever removed.
export function prune(dir, keep = null, capOrOpts = MAX_CACHE) {
  const opts = typeof capOrOpts === "number" ? { maxBytes: capOrOpts } : (capOrOpts ?? {});
  const maxBytes = opts.maxBytes ?? MAX_CACHE;
  const maxFiles = opts.maxFiles ?? MAX_FILES_PER_DIR;
  const sweepStaleTmp = opts.sweepStaleTmp !== false;
  const now = opts.now ?? Date.now();
  const keepSet = toKeepSet(keep);

  let evicted = 0, freedBytes = 0;
  const files = [];

  for (const n of readdirSync(dir)) {
    const full = join(dir, n);
    if (sweepStaleTmp && STALE_TMP.test(n)) {
      const s = safeOwnStat(full);
      if (s && now - s.mtimeMs > STALE_TMP_MS) {
        rmSync(full, { force: true });
        evicted += 1;
        freedBytes += s.size;
      }
      continue;
    }
    if (!OURS.test(n)) continue;
    const s = safeOwnStat(full);
    if (s) files.push({ n, full, bytes: s.size, at: s.mtimeMs });
  }

  files.sort((a, b) => b.at - a.at);
  let remainingBytes = 0, remainingFiles = 0;
  const entries = [];
  for (const f of files) {
    if (keepSet.has(f.n)) {
      remainingBytes += f.bytes;
      remainingFiles += 1;
      entries.push(f);
    }
  }

  for (const f of files) {
    if (keepSet.has(f.n)) continue;
    if (remainingBytes + f.bytes > maxBytes || remainingFiles + 1 > maxFiles) {
      rmSync(f.full, { force: true });
      evicted += 1;
      freedBytes += f.bytes;
    } else {
      remainingBytes += f.bytes;
      remainingFiles += 1;
      entries.push(f);
    }
  }
  return { evicted, freedBytes, remainingFiles, remainingBytes, entries };
}

// Enforce per-subdir AND global cross-subdir LRU caps across CACHE_SUBDIRS in one stat pass.
// Strictly ignores viewer-cache/3d/ (engine.json, active frames), target.json, and symlinks.
export function pruneAll({
  home = HOME,
  keepRel = null,
  keepRels = null,
  maxTotalBytes = MAX_TOTAL_BYTES,
  maxSubdirBytes = MAX_CACHE,
  maxFiles = MAX_FILES_PER_DIR,
  now = Date.now(),
} = {}) {
  const keepSet = toKeepSet(keepRels);
  if (keepRel) keepSet.add(keepRel);

  let evicted = 0, freedBytes = 0;
  const pooled = [];

  for (const subdir of CACHE_SUBDIRS) {
    const dir = existingSafeSubdir(home, subdir);
    if (!dir) continue;
    const prefix = `${subdir}/`;
    const subKeep = new Set();
    for (const rel of keepSet) if (rel.startsWith(prefix)) subKeep.add(rel.slice(prefix.length));
    const subRes = prune(dir, subKeep, { maxBytes: maxSubdirBytes, maxFiles, sweepStaleTmp: true, now });
    evicted += subRes.evicted;
    freedBytes += subRes.freedBytes;
    for (const e of subRes.entries) pooled.push({ rel: `${prefix}${e.n}`, full: e.full, bytes: e.bytes, at: e.at });
  }

  pooled.sort((a, b) => b.at - a.at);
  let remainingBytes = 0, remainingFiles = 0;
  for (const f of pooled) {
    if (keepSet.has(f.rel)) {
      remainingBytes += f.bytes;
      remainingFiles += 1;
    }
  }

  for (const f of pooled) {
    if (keepSet.has(f.rel)) continue;
    if (remainingBytes + f.bytes > maxTotalBytes) {
      rmSync(f.full, { force: true });
      evicted += 1;
      freedBytes += f.bytes;
    } else {
      remainingBytes += f.bytes;
      remainingFiles += 1;
    }
  }
  return { evicted, freedBytes, remainingFiles, remainingBytes };
}
