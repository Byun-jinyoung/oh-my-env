// The viewer's files under <appHome>/viewer-cache/<subdir>: private folders, content hashes, a size cap per folder.
// Nothing here follows a symlink: a folder or entry that is one is refused or left alone, never written through.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmodSync, lstatSync, mkdirSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

export const HOME = process.env.HERDR_APP_HOME?.trim() || join(homedir(), ".config/herdr-app");
export const MAX_CACHE = 200 * 1024 * 1024;
// Names this code gives its entries: <sha256>.<ext>, or <key16>-<sha256>.<ext> in copies/. Anything else is not ours.
const OURS = /^(?:[0-9a-f]{16}-)?[0-9a-f]{64}\.[a-z]{2,5}$/;

export function cacheDir(subdir) {
  let dir = HOME; // appHome itself may be a link (dotfile managers do that); what is made below it may not
  for (const part of ["viewer-cache", subdir]) {
    dir = join(dir, part);
    mkdirSync(dir, { mode: 0o700, recursive: true });
    const s = lstatSync(dir);
    if (!s.isDirectory() || s.isSymbolicLink() || s.uid !== process.getuid()) throw new Error(`refusing an unsafe cache folder: viewer-cache/${part}`);
    if (s.mode & 0o077) chmodSync(dir, 0o700);
  }
  return dir;
}

export const hashFile = (file) => createHash("sha256").update(readFileSync(file)).digest("hex");
export const isOwnFile = (file) => { try { const s = lstatSync(file); return s.isFile() && s.nlink === 1; } catch { return false; } };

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

// Oldest entries go first once the folder is over its cap; `keep` always stays. Only our own plain files count or go.
export function prune(dir, keep, cap = MAX_CACHE) {
  const files = readdirSync(dir).filter((n) => OURS.test(n)).flatMap((n) => {
    try { const s = lstatSync(join(dir, n)); return s.isFile() ? [{ n, bytes: s.size, at: s.mtimeMs }] : []; } catch { return []; }
  }).sort((a, b) => b.at - a.at);
  let total = files.find((f) => f.n === keep)?.bytes ?? 0;
  for (const f of files) if (f.n !== keep && (total += f.bytes) > cap) rmSync(join(dir, f.n), { force: true });
}
