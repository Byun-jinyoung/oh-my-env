export const STAND_NAME_PREFIX = "name:";
export const MISSING_STAND_GRACE_MS = 30000;
const VALID_STATUS = new Set(["blocked", "done", "working", "idle"]);

export function machinePrefix(addr) {
  const s = String(addr ?? "");
  const cut = s.lastIndexOf("/");
  return cut > 0 ? s.slice(0, cut + 1) : "";
}

export function sameMachine(addr, prefix) {
  return machinePrefix(addr) === prefix;
}

export function isLive(byAddr, addr) {
  return byAddr.get(addr)?.state === "live";
}

export function isEnded(byAddr, addr) {
  const prog = byAddr.get(addr)?.program;
  return !isLive(byAddr, addr) || prog?.shell === true || prog?.agent === false;
}

export function normalizeStatus(status) {
  if (status === "error") return "blocked";
  return VALID_STATUS.has(status) ? status : "idle";
}

/**
 * Resolve `herdr.stand` on parent `p`:
 * - unprefixed (`t13w`, `machine/t13w`): exact live non-ended address on `p`'s machine
 * - `name:<terminal-name>`: unique same-machine live non-ended root (`!k.parent`) terminal
 * Zero or multiple `name:` matches fail closed with a structured diagnostic.
 */
export function resolveStandLabel(p, rawLabel, all, byAddr) {
  const named = String(rawLabel ?? "").trim();
  if (!named) return { target: null, diagnostic: null };
  const prefix = machinePrefix(p);
  if (!named.startsWith(STAND_NAME_PREFIX)) {
    const to = named.includes("/") ? named : prefix + named;
    if (to !== p && isLive(byAddr, to) && !isEnded(byAddr, to)) {
      return { target: to, diagnostic: null };
    }
    return { target: null, diagnostic: null };
  }
  const wantName = named.slice(STAND_NAME_PREFIX.length);
  if (!wantName) {
    return { target: null, diagnostic: { parent: p, label: named, reason: "invalid", candidates: [] } };
  }
  const matches = all.filter((k) =>
    k &&
    k.address !== p &&
    sameMachine(k.address, prefix) &&
    !k.parent &&
    k.name === wantName &&
    isLive(byAddr, k.address) &&
    !isEnded(byAddr, k.address)
  );
  if (matches.length === 1) {
    return { target: matches[0].address, diagnostic: null };
  }
  if (matches.length > 1) {
    return {
      target: null,
      diagnostic: {
        parent: p,
        label: named,
        reason: "ambiguous",
        candidates: matches.map((m) => m.address).sort(),
      },
    };
  }
  return { target: null, diagnostic: { parent: p, label: named, reason: "missing", candidates: [] } };
}

/**
 * Derive space placement for a pane-less virtual stand-in:
 * 1) labelled parent's existing pane space
 * 2) first live pane-backed child's space (explicit fallback)
 * Returns null if neither parent nor any live child has a pane in `spaces()`
 * (never fabricates a space id).
 */
export function resolveStandSpace(p, all, tabOf, tabToSpace) {
  const pTab = tabOf.get(p);
  const pSpace = pTab ? tabToSpace.get(pTab) : null;
  if (pSpace) return { id: pSpace.id, name: pSpace.name };
  for (const c of all) {
    if (!c || c.parent !== p || c.state !== "live") continue;
    const cTab = tabOf.get(c.address);
    const cSpace = cTab ? tabToSpace.get(cTab) : null;
    if (cSpace) return { id: cSpace.id, name: cSpace.name };
  }
  return null;
}

export function buildVirtualStandAgent(terminal, spaceInfo, focusedTerminal = null) {
  return {
    address: terminal.address,
    pane: null,
    space: spaceInfo.id,
    space_name: spaceInfo.name,
    tab: null,
    tab_index: 0,
    tab_name: "",
    status: normalizeStatus(terminal.status),
    app: terminal.report?.app ?? null,
    program: terminal.program ?? null,
    title: terminal.name || terminal.title || "",
    pane_name: null,
    seq: typeof terminal.turn === "number" ? terminal.turn : 0,
    pinned: Boolean(terminal.labels?.["herdr.pinned"]),
    focused: focusedTerminal === terminal.address,
    virtual: true,
  };
}

function insertAdjacentToSpace(nextList, entry, spaceOrder) {
  const sameSpaceIdx = nextList.findIndex((a) => a.space === entry.space);
  if (sameSpaceIdx >= 0) {
    nextList.splice(sameSpaceIdx, 0, entry);
    return;
  }
  const entryOrder = spaceOrder.get(entry.space);
  if (entryOrder !== undefined) {
    const laterIdx = nextList.findIndex((a) => {
      const o = spaceOrder.get(a.space);
      return o !== undefined && o > entryOrder;
    });
    if (laterIdx >= 0) {
      nextList.splice(laterIdx, 0, entry);
      return;
    }
  }
  nextList.push(entry);
}

/**
 * Resolve all stand-ins (explicit `herdr.stand` labels + same-tab fallback),
 * keeping `paneBacked` separate from `listed` so pane-less virtual stand-ins
 * nest children while still activating via `terminal.peek`.
 */
export function resolveStands({ list, all, byAddr, panes, spaces, focusedTerminal = null }) {
  const paneBacked = new Set(list.map((a) => a.address));
  const listed = new Map(list.map((a) => [a.address, a.status]));
  const nextList = [...list];
  const tabOf = new Map(panes.filter((p) => p.terminal).map((p) => [p.terminal, p.tab]));
  const tabToSpace = new Map(spaces.flatMap((s) => (s.tabs ?? []).map((tb) => [tb.id, s])));
  const spaceOrder = new Map(spaces.map((s, idx) => [s.id, idx]));
  const stand = new Map();
  const diagnostics = [];
  const seenParents = new Set();

  for (const k of all) {
    const p = k.parent;
    if (!p || seenParents.has(p)) continue;
    seenParents.add(p);
    const named = String(byAddr.get(p)?.labels?.["herdr.stand"] ?? "").trim();
    if (named) {
      const resolved = resolveStandLabel(p, named, all, byAddr);
      if (resolved.diagnostic) diagnostics.push(resolved.diagnostic);
      if (resolved.target) {
        if (listed.has(resolved.target)) {
          stand.set(p, resolved.target);
        } else {
          const targetTerm = byAddr.get(resolved.target);
          const spaceInfo = targetTerm ? resolveStandSpace(p, all, tabOf, tabToSpace) : null;
          if (targetTerm && spaceInfo) {
            stand.set(p, resolved.target);
            const virtualRow = buildVirtualStandAgent(targetTerm, spaceInfo, focusedTerminal);
            listed.set(virtualRow.address, virtualRow.status);
            insertAdjacentToSpace(nextList, virtualRow, spaceOrder);
          } else if (targetTerm) {
            diagnostics.push({
              parent: p,
              label: named,
              reason: "no_space",
              candidates: [resolved.target],
            });
          }
        }
      }
      // Explicit herdr.stand fails closed and never falls through to same-tab fallback.
      continue;
    }
    if (!isEnded(byAddr, p)) continue;
    const tab = tabOf.get(p);
    const root = tab && panes.find((x) =>
      x.tab === tab &&
      x.terminal &&
      x.terminal !== p &&
      isLive(byAddr, x.terminal) &&
      !isEnded(byAddr, x.terminal) &&
      paneBacked.has(x.terminal) &&
      !byAddr.get(x.terminal)?.parent
    );
    if (root) stand.set(p, root.terminal);
  }
  return { list: nextList, listed, paneBacked, stand, diagnostics };
}

// One parent per terminal, built once per render: its own core parent, else the label
// `herdr.parent=<address>` (set with `hc label`, since parent cannot be changed after start; a
// bare label on a remote machine gets that machine's "machine/" prefix), then the stand-in of that
// parent. A stand-in whose label points at the parent it replaces would be its own parent, so a
// self edge means "root". Any other cycle is cut where the walk closes (addresses in sorted order)
// and reported, so every live terminal is shown exactly once and tree walks always end.
export function buildParentMap(all, stand, diagnostics = []) {
  const parents = new Map();
  for (const k of all) {
    let p = k.parent;
    if (!p && k.labels?.["herdr.parent"]) {
      p = k.labels["herdr.parent"];
      const cut = String(k.address).lastIndexOf("/");
      if (!p.includes("/") && cut > 0) p = k.address.slice(0, cut + 1) + p;
    }
    p = stand.get(p) ?? p;
    parents.set(k.address, p && p !== k.address ? p : null);
  }
  const done = new Set();
  for (const start of [...parents.keys()].sort()) {
    const path = [];
    let a = start;
    while (a && !done.has(a) && !path.includes(a)) {
      path.push(a);
      a = parents.get(a);
    }
    if (a && !done.has(a)) {
      parents.set(a, null);
      diagnostics.push({ parent: a, label: "herdr.parent", reason: "cycle", candidates: path.slice(path.indexOf(a)).sort() });
    }
    path.forEach((x) => done.add(x));
  }
  return parents;
}

// Live terminals below `addr`, depth first, each with the tree lines in front of it. It walks every
// terminal, listed agent or not, so a kept sub-agent under a pane-less parent still hangs in the tree.
export function treeRows(all, parents, addr, lead = []) {
  const kids = all.filter((k) => parents.get(k.address) === addr && k.state === "live");
  return kids.flatMap((k, i) => {
    const last = i === kids.length - 1;
    return [
      { t: k, lines: [...lead, last ? "└" : "├"] },
      ...treeRows(all, parents, k.address, [...lead, last ? "" : "│"]),
    ];
  });
}

// The rows that stand on their own. A kept sub-agent is shown under its tree, never again as a
// top-level row: not when another row's tree reaches it (`trees`: address -> treeRows of each
// listed agent), not under a live listed parent, and no row for the old main a stand-in replaced.
export function rootAgents(list, { byAddr, parents, listed, stand, trees }) {
  const reached = new Set([...trees.values()].flatMap((rows) => rows.map((s) => s.t.address)));
  return list.filter((a) => {
    const p = byAddr.get(parents.get(a.address));
    return !reached.has(a.address) && !(p?.state === "live" && listed.has(p.address)) && !stand.has(a.address);
  });
}

export function agentClickAction(a, paneBacked) {
  if (a?.pane && paneBacked?.has(a.address)) {
    return { command: "pane.focus", args: { pane: a.pane } };
  }
  return { command: "terminal.peek", args: { terminal: a.address } };
}

export function buildAgentOrder(list, paneBacked, treeOf) {
  return list.flatMap((a) => [
    ...(paneBacked.has(a.address) ? [a.address] : []),
    ...treeOf(a.address).map((s) => s.t.address).filter((x) => paneBacked.has(x)),
  ]);
}

export function groupAgents(rest, { byPriority, rankOf, sectionLabels, sectionStatus, idleRank }) {
  if (byPriority) {
    const groups = [];
    for (const a of rest) {
      const r = rankOf(a) || idleRank;
      const id = `sec-${r}`;
      if (groups.at(-1)?.id === id) groups.at(-1).members.push(a);
      else groups.push({ id, label: sectionLabels[r], status: sectionStatus[r], members: [a] });
    }
    return groups;
  }
  const bySpace = new Map();
  for (const a of rest) {
    const id = `sp-${a.space}`;
    let g = bySpace.get(id);
    if (!g) {
      g = { id, label: a.space_name || "", status: null, members: [] };
      bySpace.set(id, g);
    }
    g.members.push(a);
  }
  return [...bySpace.values()];
}

/**
 * Deduplicate user-facing stand-in warnings across 30s re-renders.
 * Ambiguity/invalid warns immediately; `missing` warns only after `graceMs`.
 */
export function collectStandWarnings(diagnostics, now, state, graceMs = MISSING_STAND_GRACE_MS) {
  const activeKeys = new Set();
  const warnings = [];
  for (const d of diagnostics) {
    const key = `${d.parent}\u0000${d.label}`;
    activeKeys.add(key);
    if (d.reason === "ambiguous") {
      state.missingSince.delete(key);
      const sig = `ambiguous:${d.candidates.join(",")}`;
      if (state.warned.get(key) !== sig) {
        state.warned.set(key, sig);
        warnings.push({
          title: "Ambiguous herdr.stand",
          body: `${d.parent} (${d.label}) matched multiple: ${d.candidates.join(", ")}`,
          diagnostic: d,
        });
      }
    } else if (d.reason === "invalid") {
      state.missingSince.delete(key);
      if (state.warned.get(key) !== "invalid") {
        state.warned.set(key, "invalid");
        warnings.push({
          title: "Invalid herdr.stand",
          body: `${d.parent} has empty name: stand-in label`,
          diagnostic: d,
        });
      }
    } else if (d.reason === "no_space") {
      state.missingSince.delete(key);
      const sig = `no_space:${d.candidates.join(",")}`;
      if (state.warned.get(key) !== sig) {
        state.warned.set(key, sig);
        warnings.push({
          title: "Unplaced herdr.stand",
          body: `${d.parent} (${d.label}) resolved ${d.candidates.join(", ")} but neither parent nor live child has a pane space`,
          diagnostic: d,
        });
      }
    } else if (d.reason === "cycle") {
      state.missingSince.delete(key);
      const sig = `cycle:${d.candidates.join(",")}`;
      if (state.warned.get(key) !== sig) {
        state.warned.set(key, sig);
        warnings.push({
          title: "herdr.parent cycle",
          body: `${d.candidates.join(" -> ")} point at each other; shown from ${d.parent}`,
          diagnostic: d,
        });
      }
    } else if (d.reason === "missing") {
      if (!state.missingSince.has(key)) state.missingSince.set(key, now);
      const first = state.missingSince.get(key);
      if (now - first >= graceMs && state.warned.get(key) !== "missing") {
        state.warned.set(key, "missing");
        warnings.push({
          title: "Missing herdr.stand",
          body: `${d.parent} (${d.label}) has no live stand-in`,
          diagnostic: d,
        });
      }
    }
  }
  for (const key of [...state.warned.keys()]) {
    if (!activeKeys.has(key)) state.warned.delete(key);
  }
  for (const key of [...state.missingSince.keys()]) {
    if (!activeKeys.has(key)) state.missingSince.delete(key);
  }
  return warnings;
}

// Fold memory: id -> name seen when folded (agent address or group id). The name guards address reuse.
export function parseFolded(raw) {
  const m = new Map();
  try {
    const o = JSON.parse(raw ?? "{}");
    if (o && typeof o === "object" && !Array.isArray(o)) {
      for (const [id, name] of Object.entries(o)) if (typeof name === "string") m.set(id, name);
    }
  } catch {}
  return m;
}

export const serializeFolded = (m) => JSON.stringify(Object.fromEntries(m));

export function isFolded(m, id, name = "") {
  if (!m.has(id)) return false;
  if (m.get(id) === name) return true;
  m.delete(id);
  return false;
}

// Returns true when the row is open after the toggle.
export function toggleFold(m, id, name = "") {
  if (isFolded(m, id, name)) {
    m.delete(id);
    return true;
  }
  m.set(id, name);
  return false;
}

// AgentInfo has no name; the terminal row does. Toggle and lookup must read it from the same place.
export const foldName = (a, byAddr) => byAddr.get(a.address)?.name ?? "";
