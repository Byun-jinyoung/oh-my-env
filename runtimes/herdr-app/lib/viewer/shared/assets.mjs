// What a launcher opens: the file (copied first if it is on another machine) and, only when asked, the files an HTML
// page links to. Linked files must sit in the page's folder or below, be of a known type, and not be symlinks.
// Each approved file is read into memory then and there, so what is served later cannot be swapped underneath.
import { closeSync, constants, fstatSync, openSync, readFileSync, readSync, realpathSync, statSync } from "node:fs";
import { basename, dirname, extname, join, posix } from "node:path";
import { locate, remote } from "./remote.mjs";

export const ASSET_TYPES = [
  ".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif", ".ico",
  ".css", ".js", ".mjs", ".json", ".csv", ".tsv",
  ".woff", ".woff2", ".ttf", ".otf", ".wasm",
];
export const MAX_ASSETS = 50, MAX_ASSET_BYTES = 16 * 1024 * 1024;

// A src/href value -> the decoded relative path it names, or throws why not.
export function checkRef(raw) {
  const ref = raw.replace(/[?#].*$/s, "").replace(/^(\.\/)+/, "");
  if (/^[a-z][a-z0-9+.-]*:/i.test(ref) || ref.startsWith("/")) throw new Error("not a relative path");
  let rel;
  try { rel = decodeURIComponent(ref); } catch { throw new Error("bad % escape"); }
  if (/[\0-\x1f\\]/.test(rel) || rel.split("/").some((s) => s === "" || s === "." || s === "..")) throw new Error("leaves the folder or is not plain");
  if (!ASSET_TYPES.includes(extname(rel).toLowerCase())) throw new Error("not a linked file type that is copied");
  return rel;
}

export function cssRefsIn(css, relDirOrOpts = "", opts = {}) {
  const relDir = typeof relDirOrOpts === "string" ? relDirOrOpts : "";
  const allowNet = Boolean((typeof relDirOrOpts === "object" && relDirOrOpts ? relDirOrOpts : opts)?.allowNet);
  const refs = [], refused = [];
  for (const [, a, b, c] of css.matchAll(/url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s"']+))\s*\)/gi)) {
    const raw = (a ?? b ?? c ?? "").trim();
    if (!raw || raw.startsWith("#") || /^data:/i.test(raw) || (allowNet && /^https:\/\//i.test(raw))) continue;
    try {
      const clean = raw.replace(/[?#].*$/s, "");
      if (/^[a-z][a-z0-9+.-]*:/i.test(clean) || clean.startsWith("/")) throw new Error("not a relative path");
      let dec;
      try { dec = decodeURIComponent(clean); } catch { throw new Error("bad % escape"); }
      if (/[\0-\x1f\\]/.test(dec) || dec.includes("//")) throw new Error("leaves the folder or is not plain");
      const joined = relDir && relDir !== "." ? posix.normalize(posix.join(relDir, dec)) : dec.replace(/^(\.\/)+/, "");
      const rel = checkRef(joined.replace(/%/g, "%25"));
      if (!refs.includes(rel)) refs.push(rel);
    } catch (e) { refused.push({ ref: raw, why: e.message }); }
  }
  return { refs, refused };
}

export function refsIn(html, { allowNet = false } = {}) {
  const refs = [], refused = [];
  for (const [, a, b, c] of html.matchAll(/<(?:img|link|script|source)\b[^>]*?\s(?:src|href)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/gi)) {
    const raw = (a ?? b ?? c ?? "").trim();
    if (allowNet && /^https:\/\//i.test(raw)) continue;
    try { const rel = checkRef(raw); if (!refs.includes(rel)) refs.push(rel); }
    catch (e) { refused.push({ ref: raw, why: e.message }); }
  }
  for (const [, styleBody] of html.matchAll(/<style\b[^>]*>([\s\S]*?)<\/style>/gi)) {
    const sub = cssRefsIn(styleBody, "", { allowNet });
    for (const r of sub.refs) if (!refs.includes(r)) refs.push(r);
    refused.push(...sub.refused);
  }
  return { refs, refused };
}

// Reads at most `max` bytes of `file`, only if it is the plain file at that exact path: no link at the end or above.
// The checks run after opening, against the open file, so a swap in between is caught.
function snapshot(file, max) {
  let fd;
  try {
    fd = openSync(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const s = fstatSync(fd), now = statSync(file);
    if (realpathSync(file) !== file || s.dev !== now.dev || s.ino !== now.ino) throw new Error("linked files are not copied");
    if (!s.isFile()) throw new Error("not a regular file");
    if (s.size > max) throw new Error("over 16 MiB in all");
    const bytes = Buffer.alloc(s.size);
    if (readSync(fd, bytes, 0, s.size, 0) !== s.size) throw new Error("the file changed while it was read");
    return bytes;
  } catch (e) {
    throw e.code === "ELOOP" ? new Error("linked files are not copied") : e.code === "ENOENT" ? new Error("missing") : e;
  } finally { if (fd !== undefined) closeSync(fd); }
}

// -> { file, name, assets: Map<rel, Buffer> | null, refused: [{ref, why}] }, ready for serve(file, prepared).
export async function prepare(target, { assets = false, allowNet = false } = {}) {
  const located = await locate(target);
  const file = located.file, name = located.name;
  if (!assets || ![".html", ".htm"].includes(extname(file).toLowerCase())) return { file, name, assets: null, refused: [] };
  const big = statSync(file).size > MAX_ASSET_BYTES;
  const { refs, refused } = refsIn(big ? "" : readFileSync(file, "utf8"), { allowNet });
  if (big) refused.push({ ref: "(this page)", why: "over 16 MiB, so its linked files were not read" });
  const base = target.machine ? dirname(located.source) : dirname(realpathSync(file));
  const keepRels = target.machine ? [`copies/${basename(file)}`] : null;
  const found = new Map(), queue = [...refs], queued = new Set(refs);
  let bytes = 0;
  for (const rel of queue) {
    const refuse = (why) => refused.push({ ref: rel, why });
    if (found.size === MAX_ASSETS) { refuse(`more than ${MAX_ASSETS} files`); continue; }
    try {
      const local = target.machine // our own copy, so only appHome's own link (if any) is resolved away
        ? realpathSync((await locate(remote(target.machine, `${base}/${rel}`), { extensions: ASSET_TYPES, exact: true, maxBytes: MAX_ASSET_BYTES - bytes, keepRels })).file)
        : join(base, rel);
      const content = snapshot(local, MAX_ASSET_BYTES - bytes);
      bytes += content.length;
      found.set(rel, content);
      if (extname(rel).toLowerCase() === ".css") {
        const sub = cssRefsIn(content.toString("utf8"), posix.dirname(rel), { allowNet });
        for (const r of sub.refs) if (!queued.has(r)) { queued.add(r); queue.push(r); }
        refused.push(...sub.refused);
      }
    } catch (e) { refuse(/over the|limit/.test(e.message) ? "over 16 MiB in all" : e.message); }
  }
  return { file, name, assets: found, refused };
}
