// The herdr.view label: a process on a remote machine asks this Mac to open a file by writing it. Untrusted input.
// Form: <16 hex nonce>:<absolute path>. Which machine it is on comes from the terminal that carries it, never from the label.
// File type -> kind. A mod folder is copied alone, so this is a copy of shared/kinds.mjs; view.test.mjs fails if they drift.
export const KINDS = { ".pdb": "pdb", ".cif": "mmcif", ".mmcif": "mmcif", ".html": "html", ".htm": "html",
  ".png": "image", ".jpg": "image", ".jpeg": "image", ".svg": "image", ".webp": "image", ".gif": "image", ".pdf": "pdf" };
export const kindOf = (path) => KINDS[path.slice(path.lastIndexOf("/") + 1).match(/\.[^.]*$/)?.[0].toLowerCase()];

export const LABEL = "herdr.view";
export const MAX_LABEL = 4096; // hc accepts 100 KB and more, so the limit has to be here

export function parseView(value) {
  if (typeof value !== "string" || value.length > MAX_LABEL) throw new Error("not a view request");
  const m = /^([0-9a-f]{16}):(\/.+)$/s.exec(value);
  if (!m) throw new Error("not a view request");
  const [, nonce, path] = m;
  if (/[\0-\x1f\x7f]/.test(path) || path.split("/").slice(1).some((s) => s === "" || s === "." || s === ".."))
    throw new Error("the path is not a plain absolute path");
  if (!kindOf(path)) throw new Error("not a file type the viewer shows");
  return { nonce, path };
}

// Replay and flood guard: a nonce seen last on a terminal is ignored, and only `max` opens happen per window.
export function createGate({ max = 6, windowMs = 60000, terminals = 256 } = {}) {
  const last = new Map(); // terminal -> last nonce; the oldest terminal is dropped past `terminals`
  let opens = [];
  const known = new Set(); // live terminals already seen; a label on a terminal's first sight is old, not a request
  return {
    known,
    accept(terminal, nonce, now = Date.now()) {
      if (last.get(terminal) === nonce) return false;
      opens = opens.filter((t) => t > now - windowMs);
      if (opens.length >= max) return false;
      opens.push(now);
      last.delete(terminal);
      last.set(terminal, nonce);
      if (last.size > terminals) last.delete(last.keys().next().value);
      return true;
    },
    seen: (terminal, nonce) => last.get(terminal) === nonce,
    seed(terminal, nonce) { last.delete(terminal); last.set(terminal, nonce); if (last.size > terminals) last.delete(last.keys().next().value); },
    size: () => last.size,
  };
}


// A terminal's first sight only records its label (it may predate the app or the connection), so only a label written later opens.
// shortcut: `hc run -- herdr-view x` labels its terminal before the first poll sees it, so that one is not auto-opened; cmd-click still works.
export function planViews(terminals, gate, { now = Date.now() } = {}) {
  const opens = [], rejects = [], live = new Set(terminals.filter((t) => t.state === "live").map((t) => t.address));
  for (const a of gate.known) if (!live.has(a)) gate.known.delete(a);
  for (const t of terminals) {
    if (t.state !== "live") continue;
    const fresh = !gate.known.has(t.address);
    gate.known.add(t.address);
    const value = t.labels?.[LABEL];
    if (value === undefined) continue;
    let req;
    try { req = parseView(value); } catch (e) { rejects.push({ address: t.address, reason: e.message }); continue; }
    if (fresh) { gate.seed(t.address, req.nonce); continue; }
    if (gate.seen(t.address, req.nonce)) continue;
    if (!gate.accept(t.address, req.nonce, now)) { rejects.push({ address: t.address, reason: "too many opens in a minute" }); continue; }
    const slash = t.address.indexOf("/");
    opens.push({ address: t.address, machine: slash > 0 ? t.address.slice(0, slash) : null, path: req.path, kind: kindOf(req.path), nonce: req.nonce });
  }
  return { opens, rejects };
}

export function resolvePaneTarget(allPanes, address, modName) {
  const list = Array.isArray(allPanes) ? allPanes : [];
  const source = address ? list.find((p) => p?.terminal === address) ?? null : null;
  const existing = source?.tab
    ? list.find((p) => p?.mod === modName && p?.tab === source.tab) ?? null
    : list.find((p) => p?.mod === modName) ?? null;
  return {
    sourcePane: source?.pane ?? null,
    sourceTab: source?.tab ?? null,
    existingPane: existing?.pane ?? null,
    needSplit: !existing,
  };
}

// A mod folder is copied alone, so these two are copies of image/mod/state.js; view.test.mjs fails if they drift.
export const targetKey = (tab) => `viewer.image.target.${tab || "default"}`;
export function deliverImage({ panes, shared, setShared, run }, payload, { tab = null, pane = null, focus = false } = {}) {
  const key = targetKey(tab);
  const reads = shared(key) != null; // a viewer of this tab made the key, so it follows it
  const existing = panes().find((p) => p.mod === "viewer-image" && (!tab || p.tab === tab));
  setShared(key, payload);
  if (existing && reads) {
    if (focus) run("pane.focus", { pane: existing.pane });
    return;
  }
  run("pane.split", {
    direction: "right",
    mod: "viewer-image",
    ...(pane ? { pane } : {}),
    props: {
      ...payload,
      splitDir: "right",
      autoLayout: true,
      ...(pane ? { sourcePane: pane } : {}),
      ...(tab ? { sourceTab: tab } : {}),
    },
  });
  // A viewer opened without a tab (palette, older launcher) reads another key: the new pane takes its place.
  if (tab && existing) run("pane.close", { pane: existing.pane });
}

// The terminal that stands for `address` on screen: itself, else its nearest parent with a pane (a sub-agent has none).
// null when neither has one; nothing else may be picked then, or it would show in an unrelated tab.
export function ownerTerminal(allPanes, allTerminals, address) {
  const seen = new Set();
  for (let at = address; at && !seen.has(at); at = allTerminals.find((t) => t?.address === at)?.parent) {
    if (allPanes.some((p) => p?.terminal === at)) return at;
    seen.add(at);
  }
  return null;
}
