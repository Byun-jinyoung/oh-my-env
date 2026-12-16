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
  if (hrs < 24) return `${hrs}h${String(remMins).padStart(2, "0")}m`.replace(/00m$/, "00m");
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

function levelForPct(pct) {
  if (typeof pct !== "number") return "ok";
  return pct >= 90 ? "critical" : pct >= 75 ? "warn" : "ok";
}

function maxLevel(a, b) {
  const rank = { ok: 0, warn: 1, critical: 2 };
  return (rank[a] ?? 0) >= (rank[b] ?? 0) ? a : b;
}

function shortSeatToken(prefix, seat) {
  if (!seat) return `${prefix} —`;
  if (seat.status === "login-pending") return `${prefix} pending`;
  if (seat.status === "unavailable") return `${prefix} off`;
  const t = tightestOf(seat.fiveHour, seat.week);
  if (!t) return `${prefix} --`;
  return `${prefix} ${t.pct}%${seat.stale ? "*" : ""}`;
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

  return [
    {
      id: "claude",
      label: "Claude",
      summary: `${shortSeatToken("d", claudeDef)} · ${shortSeatToken("a", claudeAlt)}`,
      reset: cReset,
      pct: cMax >= 0 ? cMax : null,
      level: maxLevel(levelForPct(cT1?.pct), levelForPct(cT2?.pct)),
      railText: cMax >= 0 ? `C ${cMax}%` : "C --",
    },
    {
      id: "codex",
      label: "Codex",
      summary: `${shortSeatToken("d", codexDef)} · ${shortSeatToken("a", codexAlt)}`,
      reset: xReset,
      pct: xMax >= 0 ? xMax : null,
      level: maxLevel(levelForPct(xT1?.pct), levelForPct(xT2?.pct)),
      railText: xMax >= 0 ? `X ${xMax}%` : "X --",
    },
    {
      id: "agy",
      label: "AGY",
      summary:
        agy?.status === "unavailable"
          ? "unavailable"
          : `g ${aTg ? `${aTg.pct}%` : "--"} · 3p ${aT3 ? `${aT3.pct}%` : "--"}`,
      reset: aReset,
      pct: aMax >= 0 ? aMax : null,
      level: maxLevel(levelForPct(aTg?.pct), levelForPct(aT3?.pct)),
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
        title: "AGY · Gemini Models",
        status: s.status,
        stale: Boolean(s.stale),
        fiveHourText: fmtWin(gem.fiveHour, nowMs),
        weekText: fmtWin(gem.week, nowMs),
        barPct: tg?.pct ?? 0,
        level: levelForPct(tg?.pct),
        hint: null,
      });
      rows.push({
        key: "agy:3p",
        title: "AGY · Claude & GPT",
        status: s.status,
        stale: Boolean(s.stale),
        fiveHourText: fmtWin(tp.fiveHour, nowMs),
        weekText: fmtWin(tp.week, nowMs),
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
      title: `${provLabel} · ${s.account}`,
      status: s.status,
      stale: Boolean(s.stale),
      fiveHourText: fmtWin(s.fiveHour, nowMs),
      weekText: fmtWin(s.week, nowMs),
      barPct: t?.pct ?? 0,
      level: levelForPct(t?.pct),
      hint: s.status === "login-pending" ? loginHintFor(s.provider, s.account) : null,
    });
  }
  return rows;
}
