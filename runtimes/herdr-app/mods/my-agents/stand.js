export const STAND_NAME_PREFIX = "name:";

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
 * Deduplicate user-facing stand-in warnings across re-renders (H3: immediate on
 * ambiguous/invalid only; transient 0-match absence does not warn).
 */
export function collectStandWarnings(diagnostics, _now, state) {
  const activeKeys = new Set();
  const warnings = [];
  for (const d of diagnostics) {
    const key = `${d.parent}\u0000${d.label}`;
    if (d.reason === "ambiguous") {
      activeKeys.add(key);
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
      activeKeys.add(key);
      if (state.warned.get(key) !== "invalid") {
        state.warned.set(key, "invalid");
        warnings.push({
          title: "Invalid herdr.stand",
          body: `${d.parent} has empty name: stand-in label`,
          diagnostic: d,
        });
      }
    }
  }
  for (const key of [...state.warned.keys()]) {
    if (!activeKeys.has(key)) state.warned.delete(key);
  }
  return warnings;
}
