// Pure state & presentation formatting for the 5-seat Herdr Agent Usage mod (0 GPUI/Node imports).

export const POLL_MS = 120_000;
export const EXEC_TIMEOUT_MS = 10_000;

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

function shortSeatItem(prefix, seat) {
  if (!seat) return { text: `${prefix} —`, pct: null, level: "none" };
  if (seat.status === "login-pending") return { text: `${prefix} pending`, pct: null, level: "none" };
  if (seat.status === "unavailable") return { text: `${prefix} off`, pct: null, level: "none" };
  const t = tightestOf(seat.fiveHour, seat.week);
  if (!t) return { text: `${prefix} --`, pct: null, level: "none" };
  return { text: `${prefix} ${t.pct}%${seat.stale ? "*" : ""}`, pct: t.pct, level: levelForPct(t.pct) };
}

function shortBucketItem(prefix, win, unavailable) {
  if (unavailable) return { text: `${prefix} off`, pct: null, level: "none" };
  if (!win) return { text: `${prefix} --`, pct: null, level: "none" };
  return { text: `${prefix} ${win.pct}%`, pct: win.pct, level: levelForPct(win.pct) };
}

export function buildSidebarRows(snapshot, nowMs = Date.now()) {
  const seats = snapshot?.seats ?? [];
  const find = (p, a) => seats.find((s) => s.provider === p && s.account === a) ?? null;

  const claudeDef = find("claude", "default");
  const claudeAlt = find("claude", "alt");
  const cT1 = tightestOf(claudeDef?.fiveHour, claudeDef?.week);
  const cT2 = tightestOf(claudeAlt?.fiveHour, claudeAlt?.week);
  const cMax = Math.max(cT1?.pct ?? -1, cT2?.pct ?? -1);
  const cReset = formatResetCountdown((cT1?.pct ?? -1) >= (cT2?.pct ?? -1) ? cT1?.resets : cT2?.resets, nowMs);

  const codexDef = find("codex", "default");
  const codexAlt = find("codex", "alt");
  const xT1 = tightestOf(codexDef?.fiveHour, codexDef?.week);
  const xT2 = tightestOf(codexAlt?.fiveHour, codexAlt?.week);
  const xMax = Math.max(xT1?.pct ?? -1, xT2?.pct ?? -1);
  const xReset = formatResetCountdown((xT1?.pct ?? -1) >= (xT2?.pct ?? -1) ? xT1?.resets : xT2?.resets, nowMs);

  const agy = find("agy", "default");
  const gem = agy?.subgroups?.gemini ?? { fiveHour: agy?.fiveHour ?? null, week: agy?.week ?? null };
  const tp = agy?.subgroups?.thirdParty ?? { fiveHour: null, week: null };
  const aTg = tightestOf(gem.fiveHour, gem.week);
  const aT3 = tightestOf(tp.fiveHour, tp.week);
  const aMax = Math.max(aTg?.pct ?? -1, aT3?.pct ?? -1);
  const aReset = formatResetCountdown((aTg?.pct ?? -1) >= (aT3?.pct ?? -1) ? aTg?.resets : aT3?.resets, nowMs);

  const cItems = [shortSeatItem("d", claudeDef), shortSeatItem("a", claudeAlt)];
  const xItems = [shortSeatItem("d", codexDef), shortSeatItem("a", codexAlt)];
  const aUnavail = agy?.status === "unavailable";
  const aItems = [shortBucketItem("g", aTg, aUnavail), shortBucketItem("3p", aT3, aUnavail)];

  return [
    {
      id: "claude",
      icon: AGENT_ICONS.claude,
      label: "Claude",
      items: cItems,
      summary: `${cItems[0].text} · ${cItems[1].text}`,
      reset: cReset,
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
      reset: xReset,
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
      reset: aReset,
      pct: aMax >= 0 ? aMax : null,
      level: maxLevel(aItems[0].level, aItems[1].level),
      railText: aMax >= 0 ? `A ${aMax}%` : "A --",
    },
  ];
}

function fmtWin(win, nowMs) {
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

export function buildDialogRows(snapshot, nowMs = Date.now()) {
  const seats = snapshot?.seats ?? [];
  const rows = [];
  for (const s of seats) {
    if (s.provider === "agy") {
      const gem = s.subgroups?.gemini ?? { fiveHour: s.fiveHour, week: s.week };
      const tp = s.subgroups?.thirdParty ?? { fiveHour: null, week: null };
      const tg = tightestOf(gem.fiveHour, gem.week);
      const t3 = tightestOf(tp.fiveHour, tp.week);
      rows.push({
        key: "agy:gemini",
        icon: AGENT_ICONS.agy,
        title: "Gemini Models",
        status: s.status,
        stale: Boolean(s.stale),
        fiveHourText: fmtWin(gem.fiveHour, nowMs),
        fiveHourLevel: levelForPct(gem.fiveHour?.pct),
        weekText: fmtWin(gem.week, nowMs),
        weekLevel: levelForPct(gem.week?.pct),
        barPct: tg?.pct ?? 0,
        level: levelForPct(tg?.pct),
        hint: null,
      });
      rows.push({
        key: "agy:3p",
        icon: AGENT_ICONS.agy,
        title: "Claude & GPT",
        status: s.status,
        stale: Boolean(s.stale),
        fiveHourText: fmtWin(tp.fiveHour, nowMs),
        fiveHourLevel: levelForPct(tp.fiveHour?.pct),
        weekText: fmtWin(tp.week, nowMs),
        weekLevel: levelForPct(tp.week?.pct),
        barPct: t3?.pct ?? 0,
        level: levelForPct(t3?.pct),
        hint: null,
      });
      continue;
    }
    const t = tightestOf(s.fiveHour, s.week);
    const provLabel = s.provider === "claude" ? "Claude" : s.provider === "codex" ? "Codex" : s.provider;
    rows.push({
      key: s.key,
      icon: AGENT_ICONS[s.provider] ?? null,
      title: `${provLabel} · ${s.account}`,
      status: s.status,
      stale: Boolean(s.stale),
      fiveHourText: fmtWin(s.fiveHour, nowMs),
      fiveHourLevel: levelForPct(s.fiveHour?.pct),
      weekText: fmtWin(s.week, nowMs),
      weekLevel: levelForPct(s.week?.pct),
      barPct: t?.pct ?? 0,
      level: levelForPct(t?.pct),
      hint: s.status === "login-pending" ? loginHintFor(s.provider, s.account) : null,
    });
  }
  return rows;
}
