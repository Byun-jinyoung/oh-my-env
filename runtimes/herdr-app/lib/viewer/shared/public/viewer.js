// window.viewerState is what the tests and the benchmark read: loading | ready | error.
window.viewerState = { status: "loading", cspViolations: [] };
document.addEventListener("securitypolicyviolation", (e) =>
  window.viewerState.cspViolations.push(`${e.effectiveDirective} ${e.blockedURI}`));

const app = document.getElementById("app");
const script = (src) => new Promise((ok, fail) => {
  const el = Object.assign(document.createElement("script"), { src, onload: ok, onerror: () => fail(new Error(`cannot load ${src}`)) });
  document.head.append(el);
});

async function structure(info) {
  await script("vendor/molstar.js");
  const viewer = await molstar.Viewer.create(app, {
    extensions: [], layoutIsExpanded: false, layoutShowControls: false, layoutShowRemoteState: false,
    layoutShowSequence: false, layoutShowLog: false, layoutShowLeftPanel: false,
    viewportShowExpand: false, viewportShowAnimation: false, volumeStreamingDisabled: true,
  });
  window.viewer = viewer;
  // For the benchmark: how often Mol* really drew during the last movement. Pauses are not slow frames.
  const draws = [];
  viewer.plugin.canvas3d.didDraw.subscribe(() => { if (draws.push(performance.now()) > 600) draws.shift(); });
  Object.defineProperty(window.viewerState, "drawFps", { enumerable: true, get() {
    const gaps = draws.slice(1).map((t, i) => t - draws[i]).filter((g) => g < 250);
    return gaps.length ? Math.round(1000 * gaps.length / gaps.reduce((a, b) => a + b, 0)) : null;
  } });
  Object.defineProperty(window.viewerState, "draws", { enumerable: true, get: () => draws.length });
  await viewer.loadStructureFromUrl("file", info.kind, false, { label: info.name });
  // Mol* reports a bad file in its log and resolves anyway, so look at what was built.
  const built = viewer.plugin.managers.structure.hierarchy.current.structures;
  window.viewerState.atoms = built.reduce((n, s) => n + (s.cell.obj?.data.elementCount ?? 0), 0);
  if (!window.viewerState.atoms) throw new Error("no structure found in this file");
}

const image = () => new Promise((ok, fail) => {
  app.append(Object.assign(new Image(), { src: "file", alt: "preview", onload: ok, onerror: () => fail(new Error("image cannot be decoded")) }));
});

const html = (info) => new Promise((ok) => {
  const frame = Object.assign(document.createElement("iframe"), {
    title: info.name,
    tabIndex: 0,
    onload: () => {
      try { frame.focus(); frame.contentWindow?.focus(); } catch {}
      ok();
    },
  });
  frame.setAttribute("sandbox", "allow-scripts");
  frame.src = info.htmlUrl;
  app.append(frame);
  if (!info.refused.length) return;
  const toast = document.createElement("div");
  toast.style.cssText = "position:fixed;right:8px;bottom:8px;max-width:72%;padding:4px 8px;border-radius:6px;background:rgba(24,24,27,0.82);color:#fca5a5;font:11px/1.35 system-ui,sans-serif;pointer-events:none;z-index:9";
  toast.textContent = `${info.refused.length} linked file(s) not loaded: ${info.refused.slice(0, 3).map((r) => `${r.ref} (${r.why})`).join(", ")}`;
  document.body.append(toast);
});

(async () => {
  try {
    const info = await (await fetch("info.json")).json();
    document.title = info.name;
    await { pdb: structure, mmcif: structure, image, html }[info.kind](info);
    Object.assign(window.viewerState, { status: "ready", readyMs: Math.round(performance.now()) });
  } catch (e) {
    Object.assign(window.viewerState, { status: "error", error: e.message });
    const box = document.getElementById("error");
    box.textContent = `Cannot show this file: ${e.message}`;
    box.hidden = false;
  }
})();
