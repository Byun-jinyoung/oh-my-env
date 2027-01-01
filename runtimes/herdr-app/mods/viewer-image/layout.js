// Pure split-direction and aspect-ratio resize planner shared by viewer-{html,image,3d}.
// Zero Node-only imports so both GPUI mods (copied as layout.js) and Node tests can import directly.

export const DEFAULT_MIN_TERM_W = 320;
export const DEFAULT_MIN_TERM_H = 240;
export const DEFAULT_MIN_VIEWER_W = 320;
export const DEFAULT_MIN_VIEWER_H = 260;
export const DEFAULT_MAX_SHARE = 0.65;
export const DEFAULT_RESIZE_THRESHOLD = 32;
export const FLIP_GAIN_RATIO = 1.15;

export function oppositeResizeDir(dir) {
  if (dir === "left") return "right";
  if (dir === "right") return "left";
  if (dir === "up") return "down";
  if (dir === "down") return "up";
  return dir;
}

function fitArea(boxW, boxH, aspect) {
  const bw = Math.max(1, Number(boxW) || 1);
  const bh = Math.max(1, Number(boxH) || 1);
  if (!Number.isFinite(aspect) || aspect <= 0) {
    return { w: bw, h: bh, area: bw * bh };
  }
  const wByH = bh * aspect;
  if (wByH <= bw) return { w: wByH, h: bh, area: wByH * bh };
  const hByW = bw / aspect;
  return { w: bw, h: hByW, area: bw * hByW };
}

function clampAxis(desired, total, minViewer, minTerm, maxShare) {
  const upper = Math.max(minViewer, Math.min(total * maxShare, total - minTerm));
  const lower = Math.min(minViewer, upper);
  return Math.round(Math.min(upper, Math.max(lower, desired)));
}

/**
 * Compute optimal split direction ("right" | "down") and pane.resize command to minimize empty space.
 * Assumes default Herdr split opens 50:50 unless tabW/tabH are supplied explicitly.
 */
export function planViewerLayout({
  paneW,
  paneH,
  splitDir = "right",
  contentAspect = 16 / 9,
  toolbarH = 30,
  tabW = null,
  tabH = null,
  allowFlip = false,
  invertSign = false,
  minTermW = DEFAULT_MIN_TERM_W,
  minTermH = DEFAULT_MIN_TERM_H,
  minViewerW = DEFAULT_MIN_VIEWER_W,
  minViewerH = DEFAULT_MIN_VIEWER_H,
  maxShare = DEFAULT_MAX_SHARE,
  thresholdPx = DEFAULT_RESIZE_THRESHOLD,
} = {}) {
  const dir = splitDir === "down" ? "down" : "right";
  const pw = Math.max(1, Math.round(Number(paneW) || 0));
  const ph = Math.max(1, Math.round(Number(paneH) || 0));
  const aspect = Number.isFinite(contentAspect) && contentAspect > 0 ? contentAspect : 16 / 9;
  const bar = Math.max(0, Number(toolbarH) || 0);

  const estTabW = Math.max(pw, Math.round(Number(tabW) || (dir === "right" ? pw * 2 : pw)));
  const estTabH = Math.max(ph, Math.round(Number(tabH) || (dir === "down" ? ph * 2 : ph)));

  const rightTargetW = clampAxis((Math.max(1, estTabH - bar)) * aspect, estTabW, minViewerW, minTermW, maxShare);
  const downTargetH = clampAxis(estTabW / aspect + bar, estTabH, minViewerH, minTermH, maxShare);

  const rightFit = fitArea(rightTargetW, Math.max(1, estTabH - bar), aspect);
  const downFit = fitArea(estTabW, Math.max(1, downTargetH - bar), aspect);

  const curFit = dir === "right" ? rightFit : downFit;
  const altDir = dir === "right" ? "down" : "right";
  const altFit = dir === "right" ? downFit : rightFit;

  const shouldFlip = Boolean(allowFlip && altFit.area >= curFit.area * FLIP_GAIN_RATIO);
  const flipTo = shouldFlip ? altDir : dir;

  const currentAxisPx = dir === "right" ? pw : ph;
  const targetPx = dir === "right" ? rightTargetW : downTargetH;
  const deltaPx = targetPx - currentAxisPx;

  let resizeDir = null;
  let resizePx = 0;
  if (!shouldFlip && Math.abs(deltaPx) >= thresholdPx) {
    resizePx = Math.abs(deltaPx);
    const growDir = dir === "right" ? "left" : "up";
    const shrinkDir = dir === "right" ? "right" : "down";
    const baseDir = deltaPx > 0 ? growDir : shrinkDir;
    resizeDir = invertSign ? oppositeResizeDir(baseDir) : baseDir;
  }

  return {
    splitDir: dir,
    flipTo,
    shouldFlip,
    targetPx,
    deltaPx,
    resizeDir,
    resizePx,
    rightArea: Math.round(rightFit.area),
    downArea: Math.round(downFit.area),
    estTabW,
    estTabH,
  };
}

/**
 * Locate this viewer mod's own pane and a terminal sibling in the same tab (never crosses tabs/spaces).
 */
export function findOwnAndSiblingPane(allPanes, modName, { sourceTab = null, sourcePane = null } = {}) {
  const list = Array.isArray(allPanes) ? allPanes : [];
  // A viewer that knows its tab is only ever found there: another tab's pane must not be split, resized or closed.
  const own = (sourceTab
    ? list.find((p) => p?.mod === modName && p?.tab === sourceTab)
    : list.find((p) => p?.mod === modName && p?.focused) ?? list.find((p) => p?.mod === modName)) ?? null;
  const tab = own?.tab ?? sourceTab ?? null;
  let sibling = null;
  if (tab) {
    if (sourcePane) {
      sibling = list.find((p) => p?.pane === sourcePane && p?.tab === tab && p?.terminal) ?? null;
    }
    if (!sibling) {
      sibling = list.find((p) => p?.tab === tab && p?.terminal && p?.pane !== own?.pane) ?? null;
    }
  }
  return {
    ownPane: own?.pane ?? null,
    siblingPane: sibling?.pane ?? null,
    tab,
  };
}
