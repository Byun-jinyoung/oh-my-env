// Pure state, frozen viewer-fetch contract, zoom/pan math, and link resolution for viewer-image.
// Zero Node-only imports so both GPUI main.js/link.js and Node tests can import directly.

export const MIN_SCALE = 0.1;
export const MAX_SCALE = 8.0;
export const ZOOM_STEP = 1.25;
export const DEFAULT_MAX_PX = 4096;
export const IMAGE_EXTENSIONS = ["png", "jpg", "jpeg", "svg", "webp", "bmp", "tif", "tiff", "heic"];

function nonEmpty(v) {
  return typeof v === "string" && v.trim().length > 0 ? v.trim() : null;
}

/** Resolve viewer-fetch executable path from props, shared state, or ~/.local/bin/viewer-fetch. */
export function resolveFetcherBin(modProps, sharedBin, userHome = null) {
  const p = modProps && typeof modProps === "object" ? modProps : {};
  const fallback = nonEmpty(userHome)
    ? `${userHome.trim().replace(/\/+$/, "")}/.local/bin/viewer-fetch`
    : "viewer-fetch";
  return nonEmpty(p.fetcher) ?? nonEmpty(sharedBin) ?? fallback;
}

/**
 * Build frozen `viewer-fetch` argv array:
 *   [--on <machine>] [--cwd <dir>] [--cache-subdir image|pymol|remote] [--max-px 4096] <path-or-machine:path>
 */
export function buildFetchArgs({ path, machine = null, cwd = null, cacheSubdir = "image", maxPx = DEFAULT_MAX_PX }) {
  const target = nonEmpty(path);
  if (!target) throw new Error("Missing image target path");
  if (!["image", "pymol", "remote"].includes(cacheSubdir)) {
    throw new Error(`Invalid cache subdir: ${String(cacheSubdir)}`);
  }
  const args = [];
  if (nonEmpty(machine)) args.push("--on", machine.trim());
  if (nonEmpty(cwd)) args.push("--cwd", cwd.trim());
  args.push("--cache-subdir", cacheSubdir);
  if (Number.isFinite(Number(maxPx)) && Number(maxPx) > 0) {
    args.push("--max-px", String(Math.round(Number(maxPx))));
  }
  args.push(target);
  return args;
}

/** Parse and strictly validate one-line JSON stdout from `viewer-fetch`. */
export function parseFetchResult(rawStdout) {
  const line = typeof rawStdout === "string" ? rawStdout.trim().split(/\r?\n/).findLast((l) => l.trim().length > 0) : null;
  if (!line) throw new Error("viewer-fetch produced empty output");
  let parsed;
  try {
    parsed = JSON.parse(line);
  } catch (err) {
    throw new Error(`Malformed viewer-fetch JSON: ${String(err.message ?? err)}`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("viewer-fetch output must be a JSON object");
  }
  if (parsed.ok === false) {
    throw new Error(nonEmpty(parsed.error) ?? "viewer-fetch failed");
  }
  if (parsed.ok !== true) {
    throw new Error("viewer-fetch JSON missing boolean ok field");
  }
  const rel = nonEmpty(parsed.rel);
  if (!rel || !rel.startsWith("viewer-cache/") || rel.includes("..") || rel.startsWith("/")) {
    throw new Error(`Unsafe or invalid viewer-cache relative path: ${String(parsed.rel)}`);
  }
  const kind = nonEmpty(parsed.kind);
  if (kind !== "image") {
    throw new Error(`Unsupported non-image asset kind: ${String(parsed.kind ?? "missing")}`);
  }
  const width = parsed.width === null || parsed.width === undefined ? null : Number(parsed.width);
  const height = parsed.height === null || parsed.height === undefined ? null : Number(parsed.height);
  const bytes = Number.isFinite(Number(parsed.bytes)) ? Math.max(0, Number(parsed.bytes)) : 0;
  return {
    ok: true,
    file: nonEmpty(parsed.file),
    rel,
    name: nonEmpty(parsed.name) ?? rel.split("/").pop(),
    kind,
    format: nonEmpty(parsed.format) ?? (rel.includes(".") ? rel.split(".").pop().toLowerCase() : ""),
    width: Number.isFinite(width) && width > 0 ? width : null,
    height: Number.isFinite(height) && height > 0 ? height : null,
    bytes,
    sha256: nonEmpty(parsed.sha256) ?? "",
    cached: Boolean(parsed.cached),
  };
}

/** Clamp zoom scale to [MIN_SCALE, MAX_SCALE]. */
export function clampScale(scale) {
  const n = Number(scale);
  if (!Number.isFinite(n)) return 1.0;
  return Math.max(MIN_SCALE, Math.min(MAX_SCALE, n));
}

/**
 * Compute rendered display width/height & effective scale.
 * In "fit" mode, image fits inside viewport and never exceeds 1:1 natural pixel size.
 */
export function computeDisplaySize(imgW, imgH, viewW, viewH, mode = "fit", scale = 1.0) {
  const vw = Math.max(64, Number(viewW) || 640);
  const vh = Math.max(64, Number(viewH) || 480);
  const padW = Math.max(32, vw - 24);
  const padH = Math.max(32, vh - 24);

  if (!imgW || !imgH) {
    const s = mode === "fit" ? 1.0 : clampScale(scale);
    return {
      width: Math.max(32, Math.round(padW * s)),
      height: Math.max(32, Math.round(padH * s)),
      effectiveScale: s,
    };
  }

  let effectiveScale;
  if (mode === "fit") {
    effectiveScale = Math.min(1.0, padW / imgW, padH / imgH);
  } else if (mode === "actual") {
    effectiveScale = 1.0;
  } else {
    effectiveScale = clampScale(scale);
  }
  return {
    width: Math.max(1, Math.round(imgW * effectiveScale)),
    height: Math.max(1, Math.round(imgH * effectiveScale)),
    effectiveScale,
  };
}

const CLICK_SUFFIX_RE = new RegExp(`^(.*\\.(?:${IMAGE_EXTENSIONS.join("|")}))(?::\\d.*|#L\\d.*)$`, "is");

/** Normalize clicked file paths: decode file:// URIs and strip :line[:col] / #Lline suffixes. */
export function normalizeClickedPath(raw) {
  let p = nonEmpty(raw);
  if (!p) return null;
  if (/^file:\/\//i.test(p)) {
    const stripped = p.replace(/^file:\/\/[^/?#]*/i, "").replace(/[?#].*$/, "");
    try {
      p = decodeURIComponent(stripped);
    } catch {
      return null;
    }
  }
  const m = CLICK_SUFFIX_RE.exec(p);
  if (m) p = m[1];
  return nonEmpty(p);
}

/** Resolve a Herdr LinkClick into a normalized viewer target (local or remote). */
export function resolveLinkClick(click) {
  if (!click || !click.link || click.link.kind !== "file") return null;
  const src = click.source && typeof click.source === "object" ? click.source : {};
  const machine = nonEmpty(src.machine);
  const cwd = nonEmpty(src.cwd);
  // Remote terminal clicks have click.link.path === null (AGENTS.md:1198).
  const rawPath = machine ? click.link.raw : (nonEmpty(click.link.path) ?? click.link.raw);
  const path = normalizeClickedPath(rawPath);
  if (!path) return null;
  return { path, machine, cwd };
}

/** Format byte count cleanly (B / KB / MB). */
export function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

/** Format header summary `<name> · <W>×<H> · <size> · <pct>%`. */
export function formatHeaderMeta(asset, effectiveScale) {
  if (!asset) return "";
  const parts = [asset.name];
  if (asset.width && asset.height) parts.push(`${asset.width}×${asset.height}`);
  if (asset.bytes > 0) parts.push(formatBytes(asset.bytes));
  if (Number.isFinite(effectiveScale) && effectiveScale > 0) {
    parts.push(`${Math.round(effectiveScale * 100)}%`);
  }
  return parts.join(" · ");
}

/**
 * Expand a Rust-style extension regex like `(?i)\.(png|jpe?g|tiff?)$` into concrete lowercase extensions
 * for static disjoint-ownership assertions across link_handlers.
 */
export function expandPatternExtensions(pattern) {
  const m = String(pattern ?? "").match(/\\\.\(([^)]+)\)\$$/);
  if (!m) return [];
  const out = new Set();
  for (const raw of m[1].split("|")) {
    const token = raw.trim().toLowerCase();
    if (!token) continue;
    // Expand simple optional char `x?` (e.g., jpe?g -> jpg, jpeg; tiff? -> tif, tiff; html? -> htm, html).
    const opt = token.match(/^([a-z0-9]*)([a-z0-9])\?([a-z0-9]*)$/);
    if (opt) {
      out.add(opt[1] + opt[3]);
      out.add(opt[1] + opt[2] + opt[3]);
    } else {
      out.add(token);
    }
  }
  return [...out].sort();
}
