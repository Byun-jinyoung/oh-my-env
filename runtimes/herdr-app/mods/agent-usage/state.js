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
    nicknames: parsed.nicknames && typeof parsed.nicknames === "object" ? parsed.nicknames : {},
  };
}

export const AGENT_ICONS = {
  claude: "icons/claude.svg",
  codex: "icons/codex.svg",
  agy: "icons/antigravity.svg",
};

const clampPct = (n) => Math.max(0, Math.min(100, Math.round(n)));

// Quota files store the used share; every screen shows what is left.
const leftPct = (win) => 100 - clampPct(win.pct);

export function levelForLeft(left) {
  if (typeof left !== "number") return "none";
  if (left <= 10) return "critical";
  if (left <= 25) return "warn";
  if (left < 50) return "mid";
  return "ok";
}

const worstLevel = (levels) => {
  const rank = { none: -1, ok: 0, mid: 1, warn: 2, critical: 3 };
  return levels.reduce((a, b) => (rank[b] > rank[a] ? b : a), "none");
};

// Terminal-style columns: Hangul, CJK, full-width forms and emoji take two.
const colsOf = (ch) => {
  const c = ch.codePointAt(0);
  const wide =
    (c >= 0x1100 && c <= 0x115f) || (c >= 0x2e80 && c <= 0xa4cf) || (c >= 0xac00 && c <= 0xd7a3) || (c >= 0xf900 && c <= 0xfaff) ||
    (c >= 0xfe30 && c <= 0xfe4f) || (c >= 0xff00 && c <= 0xff60) || (c >= 0xffe0 && c <= 0xffe6) || c >= 0x1f300;
  return wide ? 2 : 1;
};

export const SIDEBAR_NAME_COLS = 10;

export function fitCols(text, cols = SIDEBAR_NAME_COLS) {
  const chars = [...text];
  if (chars.reduce((n, ch) => n + colsOf(ch), 0) <= cols) return text;
  let out = "";
  let used = 0;
  for (const ch of chars) {
    if (used + colsOf(ch) > cols - 1) break;
    out += ch;
    used += colsOf(ch);
  }
  return `${out}…`;
}

const nicknameOf = (snapshot, key) => {
  const name = snapshot?.nicknames?.[key];
  return typeof name === "string" && name.trim() ? name.trim() : null;
};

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

// One weekly figure for the sidebar. The 5-hour window never stands in for a missing weekly one.
function weekItem(name, group, seatV, nowMs) {
  const none = (value) => ({ name, value, left: null, level: "none", resets: null, reset: "" });
  if (seatV?.health === "login-pending") return none("login");
  if (seatV?.health === "unavailable") return none("off");
  const failed = seatV?.failed ? "!" : "";
  const v = groupView(group, nowMs);
  if (!v.week) return none(`${v.expired.week ? "exp" : "—"}${failed}`);
  const left = leftPct(v.week);
  return { name, value: `${left}%${failed}${seatV?.stale ? "*" : ""}`, left, level: levelForLeft(left), resets: v.week.resets ?? null, reset: formatResetCountdown(v.week.resets, nowMs) };
}

export function buildSidebarRows(snapshot, nowMs = Date.now()) {
  const seats = snapshot?.seats ?? [];
  const find = (p, a) => seats.find((s) => s.provider === p && s.account === a) ?? null;
  const name = (key, fallback) => fitCols(nicknameOf(snapshot, key) ?? fallback);
  const seatItem = (provider, account, fallback) => {
    const seat = find(provider, account);
    return weekItem(name(`${provider}:${account}`, fallback), seat, seat ? seatView(seat, nowMs) : null, nowMs);
  };

  const agy = find("agy", "default");
  const agyV = agy ? seatView(agy, nowMs) : null;
  const gem = agy?.subgroups?.gemini ?? { week: agy?.week ?? null, expired: agy?.expired };
  const tp = agy?.subgroups?.thirdParty ?? null;

  const row = (id, label, letter, items) => {
    const known = items.filter((it) => it.left != null);
    const lowest = known.length ? known.reduce((a, b) => (b.left < a.left ? b : a)) : null;
    const railValue = lowest ? `${lowest.left}%` : items.some((it) => it.value.startsWith("exp")) ? "exp" : "—";
    return {
      id,
      icon: AGENT_ICONS[id],
      label,
      items,
      summary: items.map((it) => `${it.name} ${it.value}`).join(" · "),
      reset: formatResetCountdown(lowest?.resets, nowMs),
      left: lowest?.left ?? null,
      level: worstLevel(items.map((it) => it.level)),
      railValue,
      railText: `${letter} ${railValue}`,
    };
  };

  return [
    row("claude", "Claude", "C", [seatItem("claude", "default", "def"), seatItem("claude", "alt", "alt")]),
    row("codex", "Codex", "X", [seatItem("codex", "default", "def"), seatItem("codex", "alt", "alt")]),
    row("agy", "AGY", "A", [
      weekItem(name("agy:gemini", "Gemini"), gem, agyV, nowMs),
      weekItem(name("agy:3p", "3P"), tp, agyV, nowMs),
    ]),
  ];
}

// Value and reset are separate so the dialog can keep both in fixed columns.
function windowCell(win, nowMs, expired) {
  if (expired) return { value: "exp", reset: "", level: "none" };
  if (!win) return { value: "—", reset: "", level: "none" };
  const left = leftPct(win);
  return { value: `${left}%`, reset: formatResetCountdown(win.resets, nowMs), level: levelForLeft(left) };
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
      const left = v.week ? leftPct(v.week) : null;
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
        fiveHour: windowCell(v.fiveHour, nowMs, v.expired.fiveHour),
        week: windowCell(v.week, nowMs, v.expired.week),
        barPct: left,
        level: levelForLeft(left),
        hint,
      };
    };
    if (s.provider === "agy") {
      const agyTitle = (key, fallback) => (nicknameOf(snapshot, key) ? `AGY · ${nicknameOf(snapshot, key)}` : fallback);
      rows.push(rowFor("agy:gemini", agyTitle("agy:gemini", "Gemini Models"), s.subgroups?.gemini ?? s, null));
      rows.push(rowFor("agy:3p", agyTitle("agy:3p", "Claude & GPT"), s.subgroups?.thirdParty ?? { fiveHour: null, week: null }, null));
      continue;
    }
    const provLabel = s.provider === "claude" ? "Claude" : s.provider === "codex" ? "Codex" : s.provider;
    rows.push(rowFor(s.key, `${provLabel} · ${nicknameOf(snapshot, s.key) ?? s.account}`, s, s.status === "login-pending" ? loginHintFor(s.provider, s.account) : null));
  }
  return rows;
}
