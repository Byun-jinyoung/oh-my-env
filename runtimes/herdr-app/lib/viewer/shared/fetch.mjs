// viewer-fetch: one local or remote file -> a copy under <appHome>/viewer-cache/<subdir>/<sha256>.<ext> that the
// image mod can show with image(). HEIC, TIFF and BMP become PNG; raster images over --max-px are scaled down.
// Prints exactly one JSON line; the contract is frozen (docs/spec/viewer.md).
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { constants, copyFileSync, realpathSync, renameSync, rmSync, statSync, utimesSync } from "node:fs";
import { basename, extname, join } from "node:path";
import { SIPS, cacheDir, hashFile, left, pixels, pruneAll, trusted } from "./cache.mjs";
import { jsonCommand } from "./cli.mjs";
import { MAX_FILE, locate } from "./remote.mjs";
import { KINDS } from "./kinds.mjs";

const CONVERT = [".heic", ".heif", ".tif", ".tiff", ".bmp"]; // sips reads these; image() may not
const SUBDIRS = ["image", "pymol", "remote"];
export const DEADLINE_MS = 110000; // the whole run; the image mod waits 120 s
const kindOf = (ext) => KINDS[ext] ?? (CONVERT.includes(ext) ? "image" : null);

export async function fetchFile(target, { subdir = "remote", maxPx = 4096, deadline = Date.now() + DEADLINE_MS } = {}) {
  if (!SUBDIRS.includes(subdir)) throw new Error(`--cache-subdir must be one of ${SUBDIRS.join(", ")}`);
  if (!Number.isInteger(maxPx) || maxPx < 16 || maxPx > 16384) throw new Error("--max-px must be a whole number from 16 to 16384");
  let src, name;
  if (target.machine) {
    ({ file: src, name } = await locate(target, { extensions: [...Object.keys(KINDS), ...CONVERT], deadline }));
  } else {
    src = realpathSync(target.file);
    name = basename(target.file);
    if (!statSync(src).isFile()) throw new Error("not a regular file");
    if (statSync(src).size > MAX_FILE) throw new Error(`over the ${MAX_FILE >> 20} MB limit`);
  }
  const ext = extname(src).toLowerCase(), kind = kindOf(ext);
  if (!kind) throw new Error(`not a file type the viewer shows: ${basename(src)}`);

  const dir = cacheDir(subdir), raster = kind === "image" && ext !== ".svg" && ext !== ".gif"; // sips would drop a GIF's frames
  const outExt = CONVERT.includes(ext) ? ".png" : ext, tmp = join(dir, `.${randomBytes(8).toString("hex")}${outExt}`);
  try {
    const sips = () => left(deadline, 15000, "the image conversion");
    const { width, height } = raster ? pixels(src, sips()) : {};
    const shrink = Math.max(width ?? 0, height ?? 0) > maxPx;
    if (CONVERT.includes(ext) || shrink)
      execFileSync(SIPS, [...(CONVERT.includes(ext) ? ["-s", "format", "png"] : []), ...(shrink ? ["-Z", String(maxPx)] : []), src, "--out", tmp], { stdio: "ignore", timeout: sips(), killSignal: "SIGKILL" });
    else copyFileSync(src, tmp, constants.COPYFILE_FICLONE); // a clone on APFS: no extra space
    const sha256 = hashFile(tmp), entry = `${sha256}${outExt}`, file = join(dir, entry), cached = trusted(file, sha256);
    if (cached) { const now = new Date(); utimesSync(file, now, now); } else renameSync(tmp, file);
    pruneAll({ keepRel: `${subdir}/${entry}` });
    const size = kind === "image" ? pixels(file, sips()) : { width: null, height: null };
    return { ok: true, file, rel: `viewer-cache/${subdir}/${entry}`, name, kind, format: outExt.slice(1), ...size, bytes: statSync(file).size, sha256, cached };
  } finally { rmSync(tmp, { force: true }); }
}

export const main = (argv) => jsonCommand(argv, ["cache-subdir", "max-px"],
  "viewer-fetch [--on <machine>] [--cwd <dir>] [--cache-subdir image|pymol|remote] [--max-px 4096] <path | machine:path>",
  (target, f) => fetchFile(target, { subdir: f["cache-subdir"], maxPx: f["max-px"] === undefined ? undefined : Number(f["max-px"]) }));
