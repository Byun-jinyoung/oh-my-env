// A PDF page -> a PNG under <appHome>/viewer-cache/image/<sha256>.png that the image mod shows. poppler reads the PDF,
// so the file is checked first (magic, size), the arguments are plain values, and the run has a time limit.
import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { closeSync, constants, fstatSync, openSync, readSync, realpathSync, renameSync, rmSync, statSync, utimesSync } from "node:fs";
import { join } from "node:path";
import { promisify } from "node:util";
import { HOME, cacheDir, hashFile, pruneAll, trusted } from "./cache.mjs";

const run = promisify(execFile);
export const MAX_PDF = 50 * 1024 * 1024;
const PDFTOPPM = process.env.VIEWER_PDFTOPPM ?? "pdftoppm", PDFINFO = process.env.VIEWER_PDFINFO ?? "pdfinfo";
const LIMIT_MS = 30000;
export const MAX_PX = 4096; // a page's longest side, so a poster-sized page cannot become a 20000 px PNG
// pdftoppm -scale-to always resizes (it would enlarge a letter page), so the resolution is lowered only when the page is huge.
export const fitDpi = (wPt, hPt, dpi) => Math.max(1, Math.min(dpi, Math.floor((MAX_PX * 72) / Math.max(wPt, hPt))));

export const isPdf = (head) => head.subarray(0, 5).toString("latin1") === "%PDF-";

export function pageArgs(file, page, outBase, dpi = 100) {
  if (!Number.isInteger(page) || page < 1 || page > 100000) throw new Error("page must be a whole number from 1 to 100000");
  if (!Number.isInteger(dpi) || dpi < 1 || dpi > 300) throw new Error("resolution must be a whole number from 1 to 300");
  return ["-png", "-singlefile", "-r", String(dpi), "-f", String(page), "-l", String(page), file, outBase];
}

// Resolves the path, opens it without following a link (O_NOFOLLOW), and refuses anything but a PDF of a bounded size. Returns the real path.
function check(file) {
  let real;
  try { real = realpathSync(file); } catch (e) { throw new Error(e.code === "ENOENT" ? "the PDF is not there any more: open the file again" : e.message); }
  const fd = openSync(real, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const info = fstatSync(fd);
    if (!info.isFile()) throw new Error("not a regular file");
    if (info.size > MAX_PDF) throw new Error(`over the ${MAX_PDF >> 20} MB limit`);
    const head = Buffer.alloc(5);
    readSync(fd, head, 0, 5, 0);
    if (!isPdf(head)) throw new Error("not a PDF");
  } finally { closeSync(fd); }
  return real;
}

export async function pdfPages(file) {
  const real = check(file);
  const { stdout } = await run(PDFINFO, ["--", real], { timeout: LIMIT_MS, killSignal: "SIGKILL" }).catch((e) => { throw new Error(`could not read the PDF: ${e.code === "ENOENT" ? "pdfinfo is not installed" : e.message.split("\n")[0]}`); });
  const n = Number(/^Pages:\s+(\d+)/m.exec(stdout)?.[1]);
  if (!(n >= 1)) throw new Error("could not read the page count");
  return n;
}

// What pruneAll must keep: the page PNG, and the PDF itself when it is a cached copy (a remote file), or paging on would find it gone.
export function keepList(real, entry) {
  const root = join(realpathSync(HOME), "viewer-cache") + "/";
  return real.startsWith(root) ? [`image/${entry}`, real.slice(root.length)] : [`image/${entry}`];
}

async function pageDpi(real, page, dpi) {
  const { stdout } = await run(PDFINFO, ["-f", String(page), "-l", String(page), "--", real], { timeout: LIMIT_MS, killSignal: "SIGKILL" }).catch(() => { throw new Error("could not read the page size"); });
  const m = /^Page\s+\d+ size:\s+([\d.]+) x ([\d.]+) pts/m.exec(stdout);
  if (!m || !(Number(m[1]) > 0) || !(Number(m[2]) > 0)) throw new Error("could not read the page size");
  return fitDpi(Number(m[1]), Number(m[2]), dpi);
}

export async function renderPage(file, page, { dpi = 100 } = {}) {
  pageArgs("", page, "", dpi); // refuse a bad page or resolution before any poppler call
  const real = check(file), pages = await pdfPages(real);
  if (page > pages) throw new Error(`the PDF has ${pages} pages, not ${page}`);
  const dir = cacheDir("image"), base = join(dir, `.${randomBytes(8).toString("hex")}`), tmp = `${base}.png`;
  try {
    await run(PDFTOPPM, pageArgs(real, page, base, await pageDpi(real, page, dpi)), { timeout: LIMIT_MS, killSignal: "SIGKILL" })
      .catch((e) => { throw new Error(`could not draw the page: ${e.code === "ENOENT" ? "pdftoppm is not installed" : e.killed ? "took too long" : "the PDF is damaged"}`); });
    const sha256 = hashFile(tmp), entry = `${sha256}.png`, out = join(dir, entry), cached = trusted(out, sha256);
    if (cached) { const now = new Date(); utimesSync(out, now, now); } else renameSync(tmp, out);
    pruneAll({ keepRels: keepList(real, entry) });
    return { ok: true, file: out, rel: `viewer-cache/image/${entry}`, page, pages, bytes: statSync(out).size, sha256, cached };
  } finally { rmSync(tmp, { force: true }); }
}
