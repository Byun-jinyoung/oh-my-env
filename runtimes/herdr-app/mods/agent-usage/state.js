// Pure state & presentation formatting for the 5-seat Herdr Agent Usage mod (0 GPUI/Node imports).

export const POLL_MS = 120_000;
// Above the collector's serial worst case: 2 codex seats x 4.5 s + agy 4 s (+ margin).
export const EXEC_TIMEOUT_MS = 16_000;
export const STALE_MS = 600_000; // same limit as usage/collect.mjs
export const CLAIM_TTL_MS = EXEC_TIMEOUT_MS + 2_000;
export const RENDER_FRESH_MS = POLL_MS * 2;
const CLAUDE_NOTE = "Updates while a Claude session of this seat is running; otherwise shown as stale.";

export const claimFresh = (claim, now) => typeof claim?.t === "number" && now - claim.t < CLAIM_TTL_MS;

// Timer ticks poll only while the app window is presented and this view was drawn recently
// (a hidden block is not drawn, so it stops polling).
export const shouldTick = ({ now, windowVisible = true, lastRenderAt = 0 }) =>
  windowVisible !== false && now - lastRenderAt <= RENDER_FRESH_MS;

// One collection at a time across every view: a fresh claim blocks everyone, a fresh snapshot blocks all but forced runs.
export function shouldRefresh({ now, force = false, claim = null, snapshotAt = null }) {
  if (claimFresh(claim, now)) return false;
  return force || typeof snapshotAt !== "number" || now - snapshotAt >= POLL_MS / 2;
}

export function resolveUsageBin(homeDir, overrideBin = null) {
  if (typeof overrideBin === "string" && overrideBin.trim()) return overrideBin.trim();
  const base = typeof homeDir === "string" && homeDir.trim() ? homeDir.trim().replace(/\/+$/, "") : "";
  return `${base}/.local/bin/herdr-usage`;
}

export function formatResetCountdown(resetsMs, nowMs = Date.now()) {
  if (typeof resetsMs !== "number" || !Number.isFinite(resetsMs) || resetsMs <= nowMs) return "";
  const mins = Math.floor((resetsMs - nowMs) / 60_000);
  if (mins < 1) return "<1m";
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hrs < 24) return remMins ? `${hrs}h${String(remMins).padStart(2, "0")}m` : `${hrs}h`;
  const days = Math.floor(hrs / 24);
  return `${days}d${hrs % 24}h`;
}

export function parseUsageSnapshot(raw) {
  const parsed = typeof raw === "string" ? JSON.parse(raw) : raw;
  if (!parsed || typeof parsed !== "object" || parsed.ok !== true || !Array.isArray(parsed.seats)) {
    throw new Error("Invalid herdr-usage snapshot payload");
  }
  return {
    ok: true,
    at: typeof parsed.at === "number" ? parsed.at : Date.now(),
    seats: parsed.seats,
  };
}

function tightestOf(fiveHour, week) {
  let win = null;
  let kind = null;
  if (fiveHour && typeof fiveHour.pct === "number") {
    win = fiveHour;
    kind = "5h";
  }
  if (week && typeof week.pct === "number" && (!win || week.pct >= win.pct)) {
    win = week;
    kind = "wk";
  }
  return win ? { kind, pct: Math.max(0, Math.min(100, Math.round(win.pct))), resets: win.resets ?? null } : null;
}

export const AGENT_ICONS = {
  claude: "icons/claude.svg",
  codex: "icons/codex.svg",
  agy: "icons/antigravity.svg",
};

export function levelForPct(pct) {
  if (typeof pct !== "number") return "none";
  if (pct >= 90) return "critical";
  if (pct >= 75) return "warn";
  if (pct >= 50) return "mid";
  return "ok";
}

function maxLevel(a, b) {
  const rank = { none: -1, ok: 0, mid: 1, warn: 2, critical: 3 };
  return (rank[a] ?? -1) >= (rank[b] ?? -1) ? a : b;
}

// A window as of now: dropped once its reset time has passed.
const live = (w, nowMs) => (w && typeof w.pct === "number" && !(typeof w.resets === "number" && w.resets <= nowMs) ? w : null);

// A group of windows (a seat, or one AGY group) judged at render time.
function groupView(g, nowMs) {
  const fiveHour = live(g?.fiveHour, nowMs);
  const week = live(g?.week, nowMs);
  const passed = (slot, view) => !view && Boolean(g?.expired?.[slot] || g?.[slot]);
  return { fiveHour, week, expired: { fiveHour: passed("fiveHour", fiveHour), week: passed("week", week) } };
}

function seatView(seat, nowMs) {
  const v = groupView(seat, nowMs);
  const stale = Boolean(seat.stale) || (typeof seat.at === "number" && nowMs - seat.at > STALE_MS);
  const failed = seat.refresh?.ok === false;
  const anyExpired = v.expired.fiveHour || v.expired.week;
  let health = "ok";
  if (seat.status === "login-pending" || seat.status === "unavailable") health = seat.status;
  else if (failed) health = "refresh-failed";
  else if (!v.fiveHour && !v.week) health = anyExpired ? "expired" : "missing";
  else if (stale) health = "stale";
  return { ...v, stale, failed, anyExpired, health };
}

export const seatHealth = (seat, nowMs = Date.now()) => seatView(seat, nowMs).health;

const flagsOf = (v) => `${v.failed ? "!" : ""}${v.anyExpired ? "~" : ""}${v.stale ? "*" : ""}`;

function shortSeatItem(prefix, seat, nowMs) {
  if (!seat) return { text: `${prefix} —`, pct: null, level: "none" };
  const v = seatView(seat, nowMs);
  if (v.health === "login-pending") return { text: `${prefix} pending`, pct: null, level: "none" };
  if (v.health === "unavailable") return { text: `${prefix} off`, pct: null, level: "none" };
  const t = tightestOf(v.fiveHour, v.week);
  if (!t) return { text: `${prefix} ${v.anyExpired ? "exp" : "--"}${v.failed ? "!" : ""}`, pct: null, level: "none" };
  return { text: `${prefix} ${t.pct}%${flagsOf(v)}`, pct: t.pct, level: levelForPct(t.pct) };
}

function shortBucketItem(prefix, group, seatV, nowMs) {
  if (seatV?.health === "unavailable") return { text: `${prefix} off`, pct: null, level: "none" };
  const v = groupView(group, nowMs);
  const t = tightestOf(v.fiveHour, v.week);
  if (!t) return { text: `${prefix} ${v.expired.fiveHour || v.expired.week ? "exp" : "--"}`, pct: null, level: "none" };
  const flags = `${seatV?.failed ? "!" : ""}${v.expired.fiveHour || v.expired.week ? "~" : ""}${seatV?.stale ? "*" : ""}`;
  return { text: `${prefix} ${t.pct}%${flags}`, pct: t.pct, level: levelForPct(t.pct) };
}

export function buildSidebarRows(snapshot, nowMs = Date.now()) {
  const seats = snapshot?.seats ?? [];
  const find = (p, a) => seats.find((s) => s.provider === p && s.account === a) ?? null;
  const tightSeat = (seat) => {
    const v = seat ? seatView(seat, nowMs) : null;
    return tightestOf(v?.fiveHour, v?.week);
  };
  const tightGroup = (g) => {
    const v = groupView(g, nowMs);
    return tightestOf(v.fiveHour, v.week);
  };
  const resetOf = (a, b) => formatResetCountdown((a?.pct ?? -1) >= (b?.pct ?? -1) ? a?.resets : b?.resets, nowMs);

  const claudeDef = find("claude", "default");
  const claudeAlt = find("claude", "alt");
  const cT1 = tightSeat(claudeDef);
  const cT2 = tightSeat(claudeAlt);
  const cMax = Math.max(cT1?.pct ?? -1, cT2?.pct ?? -1);

  const codexDef = find("codex", "default");
  const codexAlt = find("codex", "alt");
  const xT1 = tightSeat(codexDef);
  const xT2 = tightSeat(codexAlt);
  const xMax = Math.max(xT1?.pct ?? -1, xT2?.pct ?? -1);

  const agy = find("agy", "default");
  const agyV = agy ? seatView(agy, nowMs) : null;
  const gem = agy?.subgroups?.gemini ?? { fiveHour: agy?.fiveHour ?? null, week: agy?.week ?? null, expired: agy?.expired };
  const tp = agy?.subgroups?.thirdParty ?? { fiveHour: null, week: null };
  const aTg = tightGroup(gem);
  const aT3 = tightGroup(tp);
  const aMax = Math.max(aTg?.pct ?? -1, aT3?.pct ?? -1);

  const cItems = [shortSeatItem("d", claudeDef, nowMs), shortSeatItem("a", claudeAlt, nowMs)];
  const xItems = [shortSeatItem("d", codexDef, nowMs), shortSeatItem("a", codexAlt, nowMs)];
  const aItems = [shortBucketItem("g", gem, agyV, nowMs), shortBucketItem("3p", tp, agyV, nowMs)];
  const aUnavail = agyV?.health === "unavailable";

  return [
    {
      id: "claude",
      icon: AGENT_ICONS.claude,
      label: "Claude",
      items: cItems,
      summary: `${cItems[0].text} · ${cItems[1].text}`,
      reset: resetOf(cT1, cT2),
      pct: cMax >= 0 ? cMax : null,
      level: maxLevel(cItems[0].level, cItems[1].level),
      railText: cMax >= 0 ? `C ${cMax}%` : "C --",
    },
    {
      id: "codex",
      icon: AGENT_ICONS.codex,
      label: "Codex",
      items: xItems,
      summary: `${xItems[0].text} · ${xItems[1].text}`,
      reset: resetOf(xT1, xT2),
      pct: xMax >= 0 ? xMax : null,
      level: maxLevel(xItems[0].level, xItems[1].level),
      railText: xMax >= 0 ? `X ${xMax}%` : "X --",
    },
    {
      id: "agy",
      icon: AGENT_ICONS.agy,
      label: "AGY",
      items: aItems,
      summary: aUnavail ? "unavailable" : `${aItems[0].text} · ${aItems[1].text}`,
      reset: resetOf(aTg, aT3),
      pct: aMax >= 0 ? aMax : null,
      level: maxLevel(aItems[0].level, aItems[1].level),
      railText: aMax >= 0 ? `A ${aMax}%` : "A --",
    },
  ];
}

function fmtWin(win, nowMs, expired = false) {
  if (expired) return "exp";
  if (!win || typeof win.pct !== "number") return "—";
  const cd = formatResetCountdown(win.resets, nowMs);
  const pct = Math.max(0, Math.min(100, Math.round(win.pct)));
  return cd ? `${pct}% (${cd})` : `${pct}%`;
}

function loginHintFor(provider, account) {
  if (account === "default") return null;
  if (provider === "claude") return `CLAUDE_CONFIG_DIR=~/.claude/accounts/${account} claude`;
  if (provider === "codex") return `CODEX_HOME=~/.codex/accounts/${account} codex login`;
  return null;
}

const BADGE = { "login-pending": "login-pending", unavailable: "unavailable", expired: "expired", missing: "no data", stale: "stale *", ok: "ready" };

function ageText(at, nowMs) {
  if (typeof at !== "number") return "";
  const mins = Math.floor(Math.max(0, nowMs - at) / 60_000);
  if (mins < 1) return "updated just now";
  return mins < 60 ? `updated ${mins}m ago` : `updated ${Math.floor(mins / 60)}h ago`;
}

export function buildDialogRows(snapshot, nowMs = Date.now()) {
  const rows = [];
  for (const s of snapshot?.seats ?? []) {
    const sv = seatView(s, nowMs);
    const reason = sv.failed ? (s.refresh.reason ?? null) : null;
    const note = s.provider === "claude" ? CLAUDE_NOTE : null;
    const common = {
      status: s.status,
      reason,
      at: typeof s.at === "number" ? s.at : null,
      note,
    };
    const rowFor = (key, title, group, hint) => {
      const gv = seatView({ ...s, fiveHour: group.fiveHour ?? null, week: group.week ?? null, expired: group.expired }, nowMs);
      const v = groupView(group, nowMs);
      const t = tightestOf(v.fiveHour, v.week);
      return {
        key,
        icon: AGENT_ICONS[s.provider] ?? null,
        title,
        ...common,
        stale: gv.stale,
        health: gv.health,
        badge: gv.health === "refresh-failed" ? `failed: ${reason ?? "error"}` : (BADGE[gv.health] ?? gv.health),
        detail: [
          ageText(s.at, nowMs),
          reason ? `refresh failed: ${reason}` : "",
          s.refresh?.warning === "cache-write" ? "cache not saved" : "",
          gv.health === "ok" ? "" : (note ?? ""),
        ].filter(Boolean).join(" · "),
        fiveHourText: fmtWin(v.fiveHour, nowMs, v.expired.fiveHour),
        fiveHourLevel: levelForPct(v.fiveHour?.pct),
        weekText: fmtWin(v.week, nowMs, v.expired.week),
        weekLevel: levelForPct(v.week?.pct),
        barPct: t?.pct ?? 0,
        level: levelForPct(t?.pct),
        hint,
      };
    };
    if (s.provider === "agy") {
      rows.push(rowFor("agy:gemini", "Gemini Models", s.subgroups?.gemini ?? s, null));
      rows.push(rowFor("agy:3p", "Claude & GPT", s.subgroups?.thirdParty ?? { fiveHour: null, week: null }, null));
      continue;
    }
    const provLabel = s.provider === "claude" ? "Claude" : s.provider === "codex" ? "Codex" : s.provider;
    rows.push(rowFor(s.key, `${provLabel} · ${s.account}`, s, s.status === "login-pending" ? loginHintFor(s.provider, s.account) : null));
  }
  return rows;
}
