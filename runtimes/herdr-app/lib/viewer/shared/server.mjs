// Loopback viewer server behind viewer-3d. Node stdlib only.
//   node shared/server.mjs <file.pdb|cif|html|png|jpg|svg>   -> prints one JSON line {url, kind, pid}
// The page and the previewed HTML live on two different ports, so they are two different origins.
import http from "node:http";
import { randomBytes } from "node:crypto";
import { createReadStream, realpathSync, statSync } from "node:fs";
import { basename, dirname, extname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { KINDS } from "./kinds.mjs";

const PUBLIC = join(dirname(fileURLToPath(import.meta.url)), "public");
const TYPES = {
  ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
  ".csv": "text/csv; charset=utf-8", ".tsv": "text/tab-separated-values; charset=utf-8",
  ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
  ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
  ".webp": "image/webp", ".gif": "image/gif", ".ico": "image/x-icon",
  ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf", ".wasm": "application/wasm",
};
// Only these are served from public/, so a request path never reaches the filesystem.
const ASSETS = new Set(["viewer.html", "viewer.js", "vendor/molstar.js", "vendor/molstar.css"]);
const MAX_BYTES = 200 * 1024 * 1024;

// Mol*'s bundle builds functions from strings while loading (its MP4 encoder), so structure pages need
// 'unsafe-eval'. They run only the fixed scripts above; previewed HTML never gets it.
const PAGE_CSP = (htmlOrigin, kind) => ["default-src 'none'",
  `script-src 'self'${kind === "pdb" || kind === "mmcif" ? " 'unsafe-eval'" : ""}`, "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:", "font-src 'self' data:", "connect-src 'self' data:", "worker-src blob:",
  `frame-src ${htmlOrigin}`, "base-uri 'none'", "form-action 'none'"].join("; ");
// Untrusted HTML: inline script runs, but in an opaque origin with no network (unless `allowNet` opts into https:)
// and no navigation. With copied linked files, it may also load/fetch those from its own server (`own`).
const HTML_CSP = (pageOrigin, { own = "", allowNet = false, hasWasm = false } = {}) => {
  const src = [own, allowNet ? "https:" : ""].filter(Boolean).join(" ");
  const tail = src ? ` ${src}` : "";
  return [
    "sandbox allow-scripts", "default-src 'none'",
    `script-src 'unsafe-inline'${hasWasm ? " 'wasm-unsafe-eval'" : ""}${tail}`,
    `style-src 'unsafe-inline'${tail}`, `img-src data: blob:${tail}`, `font-src data:${tail}`,
    `connect-src ${src || "'none'"}`, ...(allowNet ? ["worker-src blob:"] : []),
    "base-uri 'none'", "form-action 'none'", `frame-ancestors ${pageOrigin}`,
  ].join("; ");
};

// `assets`: linked files of an HTML page, Map<relative path, Buffer> from assets.mjs; `refused`: what was left out.
export async function serve(file, { name = basename(file), assets = null, refused = [], allowNet = false, hash = "" } = {}) {
  const path = realpathSync(file);
  const ext = extname(path).toLowerCase();
  const kind = KINDS[ext];
  const stat = statSync(path);
  if (!stat.isFile()) throw new Error("not a regular file");
  if (!kind) throw new Error(`unsupported file type: ${ext || "(none)"}`);
  if (stat.size > MAX_BYTES) throw new Error(`file is larger than ${MAX_BYTES / 1048576} MB`);

  const token = randomBytes(16).toString("hex");
  const prefix = `/${token}/`;
  const cleanHash = typeof hash === "string" && /^#[A-Za-z0-9._~:@!$&'()*+,;=%/-]*$/.test(hash) ? hash : "";
  const hasWasm = Boolean(assets && [...assets.keys()].some((k) => k.toLowerCase().endsWith(".wasm")));
  let pageOrigin, htmlOrigin;

  const send = (res, code, type, body, csp, extra = null) => {
    res.writeHead(code, { "content-type": type, "cache-control": "no-store", "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer", ...(csp && { "content-security-policy": csp }), ...extra });
    if (typeof body === "string" || Buffer.isBuffer(body)) res.end(body);
    else body.on("error", () => res.destroy()).pipe(res);
  };
  // Host check stops DNS rebinding; the random token stops other local pages guessing the URL.
  const guarded = (origin, handler) => (req, res) => {
    if (`http://${req.headers.host}` !== origin() || req.method !== "GET" || !req.url.startsWith(prefix))
      return send(res, 403, "text/plain", "forbidden");
    handler(req.url.slice(prefix.length).split("?")[0], res);
  };

  const page = http.createServer(guarded(() => pageOrigin, (asked, res) => {
    if (asked === "info.json") return send(res, 200, "application/json", JSON.stringify(
      { kind, name, bytes: stat.size, htmlUrl: kind === "html" ? `${htmlOrigin}${prefix}doc${cleanHash}` : null, refused }));
    if (asked === "file" && kind !== "html")
      return send(res, 200, TYPES[ext] ?? "text/plain; charset=utf-8", createReadStream(path), "default-src 'none'; style-src 'unsafe-inline'; sandbox");
    const asset = asked === "" ? "viewer.html" : asked;
    if (!ASSETS.has(asset)) return send(res, 404, "text/plain", "not found");
    send(res, 200, TYPES[extname(asset)], createReadStream(join(PUBLIC, asset)), PAGE_CSP(htmlOrigin, kind));
  }));
  const html = http.createServer(guarded(() => htmlOrigin, (asked, res) => {
    if (kind !== "html") return send(res, 404, "text/plain", "not found");
    if (asked === "doc") return send(res, 200, TYPES[".html"], createReadStream(path),
      HTML_CSP(pageOrigin, { own: assets?.size ? htmlOrigin : "", allowNet, hasWasm }));
    let rel;
    try { rel = decodeURIComponent(asked); } catch {}
    const bytes = assets?.get(rel); // only what assets.mjs approved and read; a request path never reaches the filesystem
    if (!bytes) return send(res, 404, "text/plain", "not found");
    send(res, 200, TYPES[extname(rel).toLowerCase()] ?? "application/octet-stream", bytes,
      "default-src 'none'; sandbox", { "access-control-allow-origin": "*" });
  }));

  const listen = (server) => new Promise((ok, fail) => server.once("error", fail)
    .listen(0, "127.0.0.1", () => ok(`http://127.0.0.1:${server.address().port}`)));
  pageOrigin = await listen(page);
  htmlOrigin = await listen(html);
  return { url: `${pageOrigin}${prefix}`, htmlOrigin, kind, close: () => { for (const s of [page, html]) { s.close(); s.closeAllConnections(); } } };
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const s = await serve(process.argv[2] ?? "");
    console.log(JSON.stringify({ url: s.url, kind: s.kind, pid: process.pid }));
  } catch (e) { console.error(`viewer server: ${e.message}`); process.exit(1); }
}
