#!/usr/bin/env node
// Lean 5-seat multi-account quota collector & isolated account launcher for Herdr + OMS 0.7.0.
// Supports Claude x2 (`CLAUDE_CONFIG_DIR`), Codex x2 (`CODEX_HOME`), and AGY x1 (`agy usage --json`),
// writing standard `~/.local/state/herdr-usage/quotas/<provider>-<id>.json` (`v: 1`) files; `--no-write` writes nothing at all.

import { execFileSync, spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import {
  chmodSync,
  closeSync,
  existsSync,
  lstatSync,
  mkdirSync,
  openSync,
  readFileSync,
  readSync,
  readdirSync,
  realpathSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { homedir } from "node:os";
import { dirname, isAbsolute, join } from "node:path";
import { fileURLToPath } from "node:url";

const VALID_ID = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const STALE_MS = 600_000;
const AGY_CACHE_MS = 120_000;
const TAIL_BYTES = 512 * 1024;

const CLAUDE_SCRUB = [
  "ANTHROPIC_API_KEY",
  "ANTHROPIC_AUTH_TOKEN",
  "CLAUDE_CODE_OAUTH_TOKEN",
  "ANTHROPIC_BASE_URL",
  "CLAUDE_CODE_USE_BEDROCK",
  "CLAUDE_CODE_USE_VERTEX",
  "CLAUDE_CODE_USE_FOUNDRY",
  "CLAUDE_CODE_USE_ANTHROPIC_AWS",
];
const CODEX_SCRUB = ["CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY", "OPENAI_BASE_URL"];

const clampPct = (n) => Math.max(0, Math.min(100, Math.round(Number(n))));
const readJson = (p) => {
  try {
    const st = lstatSync(p);
    if (!st.isFile() || st.isSymbolicLink()) return null;
    return JSON.parse(readFileSync(p, "utf8"));
  } catch {
    return null;
  }
};

function ensurePrivateDir(dir) {
  const parts = [];
  let cur = dir;
  while (!existsSync(cur)) {
    parts.unshift(cur);
    const parent = dirname(cur);
    if (parent === cur) break;
    cur = parent;
  }
  const stCur = lstatSync(cur);
  if (stCur.isSymbolicLink() || !stCur.isDirectory()) throw new Error(`Refusing symlink or non-directory: ${cur}`);
  for (const p of parts) {
    mkdirSync(p, { mode: 0o700 });
  }
  const st = lstatSync(dir);
  if (st.isSymbolicLink() || !st.isDirectory()) throw new Error(`Refusing symlinked directory: ${dir}`);
}

function writePrivateJsonAtomic(dir, filename, obj) {
  ensurePrivateDir(dir);
  const target = join(dir, filename);
  try {
    const st = lstatSync(target);
    if (st.isSymbolicLink()) throw new Error(`Refusing symlinked quota file: ${target}`);
  } catch (e) {
    if (e?.code !== "ENOENT") throw e;
  }
  const tmp = join(dir, `.${filename}.${randomBytes(6).toString("hex")}.tmp`);
  try {
    writeFileSync(tmp, JSON.stringify(obj) + "\n", { mode: 0o600 });
    chmodSync(tmp, 0o600);
    renameSync(tmp, target);
  } catch (e) {
    rmSync(tmp, { force: true });
    throw e;
  }
}

function parseEpochMs(val) {
  if (typeof val === "number" && Number.isFinite(val) && val > 0) {
    return val < 1e12 ? Math.round(val * 1000) : Math.round(val);
  }
  if (typeof val === "string" && val.trim()) {
    const n = Number(val);
    if (Number.isFinite(n) && n > 0) return n < 1e12 ? Math.round(n * 1000) : Math.round(n);
    const t = Date.parse(val);
    if (Number.isFinite(t) && t > 0) return t;
  }
  return null;
}

const NUMERIC = /^\s*\d+(\.\d+)?\s*$/;

// Raw input is checked before Number(): null, "", booleans and non-numeric text are never read as 0.
export function classifyWindow(pctRaw, resetsRaw, now) {
  const pct = typeof pctRaw === "number" ? pctRaw : typeof pctRaw === "string" && NUMERIC.test(pctRaw) ? Number(pctRaw) : NaN;
  const resets = parseEpochMs(resetsRaw);
  if (!Number.isFinite(pct) || pct < 0 || pct > 100 || !resets) return { state: "invalid" };
  return resets <= now ? { state: "expired" } : { state: "valid", pct: clampPct(pct), resets };
}

const newAcc = () => ({ fiveHour: null, week: null, expired: { fiveHour: false, week: false } });

function addWindow(acc, slot, pctRaw, resetsRaw, now) {
  const c = classifyWindow(pctRaw, resetsRaw, now);
  if (c.state === "valid") acc[slot] = pickWindow(acc[slot], { pct: c.pct, resets: c.resets });
  else if (c.state === "expired") acc.expired[slot] = true;
}

// A slot is "expired" only when no candidate for it is still valid.
const settle = (acc) => ({
  fiveHour: acc.fiveHour,
  week: acc.week,
  expired: { fiveHour: !acc.fiveHour && acc.expired.fiveHour, week: !acc.week && acc.expired.week },
});

function reasonOf(e) {
  if (e?.code === "MALFORMED") return "malformed";
  if (e?.status === 1) return "empty";
  if (e?.code === "ETIMEDOUT" || e?.status === 4) return "timeout";
  if (e?.code === "ENOENT" || e?.status === 3) return "missing-binary";
  return "spawn-failed";
}

function pickWindow(a, b) {
  if (!a) return b;
  if (!b) return a;
  return a.resets >= b.resets ? a : b;
}

const configHomeOf = (userHome) =>
  process.env.XDG_CONFIG_HOME && isAbsolute(process.env.XDG_CONFIG_HOME) ? process.env.XDG_CONFIG_HOME : join(userHome, ".config");

const NICK_KEY = /^((claude|codex):[a-z0-9][a-z0-9_-]{0,63}|agy:(gemini|3p))$/;

// Display-only names from <config>/herdr-usage/nicknames.json. A missing, broken, unreadable or symlinked
// file yields {} so the mod draws default names; control characters never reach the UI.
export function readNicknames(configHome) {
  const doc = readJson(join(configHome, "herdr-usage", "nicknames.json"));
  const out = {};
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return out;
  for (const [key, value] of Object.entries(doc)) {
    if (!NICK_KEY.test(key) || typeof value !== "string") continue;
    const name = [...value.normalize("NFC").replace(/[\p{Cc}\p{Cf}]/gu, "").trim()].slice(0, 32).join("");
    if (name) out[key] = name;
  }
  return out;
}

export function discoverAccounts({
  userHome = homedir(),
  omsConfigDir = join(configHomeOf(userHome), "oh-my-setting"),
} = {}) {
  const shared = readJson(join(omsConfigDir, "provider-accounts.json"));
  const claudeOnly = readJson(join(omsConfigDir, "provider-accounts.claude.json"));
  const out = [];

  for (const [provider, defRel] of [
    ["claude", ".claude"],
    ["codex", ".codex"],
  ]) {
    const defHome = join(userHome, defRel);
    let rows = shared?.providers?.[provider]?.accounts;
    if (!Array.isArray(rows) || !rows.length) {
      if (provider === "claude" && Array.isArray(claudeOnly?.accounts) && claudeOnly.accounts.length) {
        rows = [{ id: "default", home: defHome }, ...claudeOnly.accounts];
      } else {
        rows = [{ id: "default", home: defHome }];
      }
    }
    const seen = new Set();
    for (const r of rows) {
      if (typeof r?.id === "string" && VALID_ID.test(r.id) && typeof r?.home === "string" && isAbsolute(r.home) && !seen.has(r.id)) {
        seen.add(r.id);
        out.push({ provider, id: r.id, home: r.home });
      }
    }
  }
  out.push({ provider: "agy", id: "default", home: join(userHome, ".gemini") });
  return out;
}

function isDirNonEmpty(p) {
  try {
    const st = lstatSync(p);
    return st.isDirectory() && !st.isSymbolicLink() && readdirSync(p).length > 0;
  } catch {
    return false;
  }
}

function isRegFile(p) {
  try {
    const st = lstatSync(p);
    return st.isFile() && !st.isSymbolicLink();
  } catch {
    return false;
  }
}

function readClaudeSeat(seat, stateDir, now) {
  const qDoc = readJson(join(stateDir, "quotas", `claude-${seat.id}.json`));
  const sDoc = readJson(join(seat.home, "statusline_cache.json"));
  const uDoc = readJson(join(seat.home, "statusline/.usage-cache.json"));

  const acc = newAcc();
  addWindow(acc, "fiveHour", qDoc?.fiveHour?.pct, qDoc?.fiveHour?.resets, now);
  addWindow(acc, "week", qDoc?.week?.pct, qDoc?.week?.resets, now);
  addWindow(acc, "fiveHour", sDoc?.five_hour?.used_percentage ?? sDoc?.five_hour?.utilization, sDoc?.five_hour?.resets_at, now);
  addWindow(acc, "week", sDoc?.seven_day?.used_percentage ?? sDoc?.seven_day?.utilization, sDoc?.seven_day?.resets_at, now);
  addWindow(acc, "fiveHour", uDoc?.fiveHour, uDoc?.fiveHourResets, now);
  addWindow(acc, "week", uDoc?.sevenDay, uDoc?.sevenDayResets, now);
  const { fiveHour, week, expired } = settle(acc);
  const timestamps = [
    parseEpochMs(qDoc?.at),
    parseEpochMs(sDoc?.cached_at),
    isRegFile(join(seat.home, "statusline_cache.json")) ? statSync(join(seat.home, "statusline_cache.json")).mtimeMs : null,
  ].filter(Boolean);
  const at = timestamps.length ? Math.max(...timestamps) : null;
  const loggedIn =
    Boolean(fiveHour || week || at) ||
    isDirNonEmpty(join(seat.home, "projects")) ||
    isRegFile(join(seat.home, ".credentials.json")) ||
    isRegFile(join(seat.home, ".claude.json"));

  return { status: loggedIn ? "ready" : "login-pending", source: "statusline", at, fiveHour, week, expired };
}

function findRateLimits(obj) {
  if (!obj || typeof obj !== "object") return null;
  if (obj.rate_limits && typeof obj.rate_limits === "object") return obj.rate_limits;
  if (obj.payload && typeof obj.payload === "object") return findRateLimits(obj.payload);
  return null;
}

function recentSessionFiles(sessionsRoot) {
  if (!isDirNonEmpty(sessionsRoot)) return [];
  const files = [];
  // Dirent types do not follow links, so a symlinked YYYY, MM or DD directory is skipped.
  const subdirs = (dir, name) =>
    readdirSync(dir, { withFileTypes: true }).filter((e) => e.isDirectory() && name.test(e.name)).map((e) => e.name).sort();
  try {
    for (const y of subdirs(sessionsRoot, /^\d{4}$/).slice(-2)) {
      const yDir = join(sessionsRoot, y);
      for (const m of subdirs(yDir, /^\d{2}$/).slice(-2)) {
        const mDir = join(yDir, m);
        const days = subdirs(mDir, /^\d{2}$/).slice(-3);
        for (const d of days) {
          const dDir = join(mDir, d);
          for (const f of readdirSync(dDir)) {
            if (!f.endsWith(".jsonl")) continue;
            const full = join(dDir, f);
            try {
              const st = lstatSync(full);
              if (st.isFile() && !st.isSymbolicLink()) files.push({ full, mtimeMs: st.mtimeMs, size: st.size });
            } catch {}
          }
        }
      }
    }
  } catch {}
  return files.sort((a, b) => b.mtimeMs - a.mtimeMs).slice(0, 6);
}

const CODEX_RPC_SCRIPT = `
const { spawn } = require("node:child_process");
const child = spawn("codex", ["app-server"], { stdio: ["pipe", "pipe", "ignore"] });
let buf = "";
const done = (out) => { try { child.kill(); } catch {} if (out) process.stdout.write(out); process.exit(out ? 0 : 1); };
const timer = setTimeout(() => { try { child.kill(); } catch {} process.exit(4); }, 3800);
child.on("error", (e) => { clearTimeout(timer); try { child.kill(); } catch {} process.exit(e && e.code === "ENOENT" ? 3 : 1); });
child.on("exit", () => { clearTimeout(timer); done(""); });
child.stdout.on("data", (d) => {
  buf += d.toString();
  const lines = buf.split("\\n");
  buf = lines.pop() ?? "";
  for (const line of lines) {
    if (!line.trim()) continue;
    let m;
    try { m = JSON.parse(line); } catch { continue; }
    if (m.id === 1) {
      child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "initialized" }) + "\\n");
      child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 2, method: "account/rateLimits/read", params: {} }) + "\\n");
    } else if (m.id === 2) {
      clearTimeout(timer);
      done(JSON.stringify(m.result ?? null));
    }
  }
});
child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: { clientInfo: { name: "herdr-usage", version: "0.1.0" }, capabilities: {} } }) + "\\n");
`;

function defaultRunCodex(codexHome) {
  const env = { ...process.env, CODEX_HOME: codexHome };
  for (const k of ["OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY"]) delete env[k];
  const raw = execFileSync(process.execPath, ["-e", CODEX_RPC_SCRIPT], {
    env,
    timeout: 4500,
    encoding: "utf8",
    stdio: ["ignore", "pipe", "ignore"],
  });
  if (!raw.trim()) return null;
  try { return JSON.parse(raw); } catch { throw Object.assign(new Error("malformed"), { code: "MALFORMED" }); }
}

// Codex reports a primary and a secondary window; the window length says which one is the 5h and which the weekly.
function addRateLimits(acc, rl, now) {
  for (const [slotName, win] of [
    ["primary", rl.primary],
    ["secondary", rl.secondary],
  ]) {
    if (!win || typeof win !== "object") continue;
    const mins = Number(win.windowDurationMins ?? win.window_minutes);
    const slot = mins >= 1440 || (!Number.isFinite(mins) && slotName === "secondary") ? "week" : "fiveHour";
    addWindow(acc, slot, win.usedPercent ?? win.used_percent, win.resetsAt ?? win.resets_at, now);
  }
}

function parseCodexAppServerLimits(res, now) {
  const rl = res?.rateLimits;
  if (!rl || typeof rl !== "object") return null;
  const acc = newAcc();
  addRateLimits(acc, rl, now);
  return acc.fiveHour || acc.week ? settle(acc) : null;
}

function readCodexSeat(seat, { stateDir, now, codexCacheMs, forceRefresh, runCodex }) {
  const hasAuth = isRegFile(join(seat.home, "auth.json"));
  const stored = readJson(join(stateDir, "quotas", `codex-${seat.id}.json`));
  const storedAt = parseEpochMs(stored?.at);
  const storedAcc = newAcc();
  addWindow(storedAcc, "fiveHour", stored?.fiveHour?.pct, stored?.fiveHour?.resets, now);
  addWindow(storedAcc, "week", stored?.week?.pct, stored?.week?.resets, now);
  const storedWin = settle(storedAcc);

  if (
    hasAuth &&
    !forceRefresh &&
    stored?.source === "codex-app-server" &&
    storedAt &&
    now - storedAt < codexCacheMs &&
    (storedWin.fiveHour || storedWin.week)
  ) {
    return { status: "ready", source: "codex-app-server", at: storedAt, ...storedWin };
  }

  const files = recentSessionFiles(join(seat.home, "sessions"));
  const loggedIn = hasAuth || files.length > 0;
  const acc = newAcc();
  let at = null;

  for (const { full, mtimeMs, size } of files) {
    let fd;
    try {
      fd = openSync(full, "r");
      const len = Math.min(size, TAIL_BYTES);
      const buf = Buffer.alloc(len);
      readSync(fd, buf, 0, len, Math.max(0, size - len));
      const lines = buf.toString("utf8").trim().split("\n");
      for (let i = lines.length - 1; i >= 0; i--) {
        const line = lines[i];
        if (!line.includes('"rate_limits"')) continue;
        let parsed;
        try { parsed = JSON.parse(line); } catch { continue; }
        const rl = findRateLimits(parsed);
        if (!rl) continue;
        addRateLimits(acc, rl, now);
        at = parseEpochMs(parsed.timestamp) ?? Math.round(mtimeMs);
        break;
      }
    } catch {} finally {
      if (fd !== undefined) try { closeSync(fd); } catch {}
    }
    if (acc.fiveHour || acc.week || at) break;
  }

  const sessionFresh = Boolean(at && now - at <= STALE_MS && acc.fiveHour && acc.week);
  let refresh;
  if (hasAuth && (forceRefresh || !sessionFresh)) {
    try {
      const live = parseCodexAppServerLimits(runCodex(seat.home), now);
      if (live) return { status: "ready", source: "codex-app-server", at: now, ...live };
      refresh = { ok: false, reason: "empty" };
    } catch (e) {
      refresh = { ok: false, reason: reasonOf(e) };
    }
  }

  const win = settle(acc);
  const extra = refresh ? { refresh } : {};
  if (!win.fiveHour && !win.week && (storedWin.fiveHour || storedWin.week)) {
    return { status: "ready", source: stored.source ?? "codex-app-server", at: storedAt, ...storedWin, ...extra };
  }
  return { status: loggedIn ? "ready" : "login-pending", source: "session-log", at, ...win, ...extra };
}

function defaultRunAgy() {
  return execFileSync("agy", ["usage", "--json"], {
    timeout: 4000,
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  });
}

// null for anything that is not the expected usage document, so a bad answer is never cached or drawn.
function parseAgyPayload(raw, now) {
  let groups;
  try { groups = JSON.parse(raw)?.command?.data?.groups; } catch { return null; }
  if (!Array.isArray(groups)) return null;
  const find = (re) => groups.find((x) => re.test(String(x?.name ?? "")));
  const gemini = find(/gemini/i);
  const thirdParty = find(/claude|gpt/i);
  // At least one recognised group must carry a bucket list; an empty or unrelated answer is not usage data.
  if (!Array.isArray(gemini?.buckets) && !Array.isArray(thirdParty?.buckets)) return null;
  const extract = (group) => {
    const acc = newAcc();
    for (const b of Array.isArray(group?.buckets) ? group.buckets : []) {
      const slot = b?.window === "5h" ? "fiveHour" : b?.window === "weekly" ? "week" : null;
      const rem = b?.remaining_fraction;
      if (slot && typeof rem === "number" && Number.isFinite(rem)) addWindow(acc, slot, (1 - rem) * 100, b?.reset_time, now);
    }
    return settle(acc);
  };
  return { gemini: extract(gemini), thirdParty: extract(thirdParty) };
}

function readAgySeat({ stateDir, now, agyCacheMs, forceRefresh, runAgy, writeCache }) {
  const cacheFile = join(stateDir, "agy-cache.json");
  const cached = readJson(cacheFile);
  let raw = null;
  let at = null;
  let refresh;
  if (!forceRefresh && cached?.raw && typeof cached.at === "number" && now - cached.at < agyCacheMs) {
    raw = cached.raw;
    at = cached.at;
  } else {
    let fresh = null;
    try {
      fresh = runAgy();
    } catch (e) {
      refresh = { ok: false, reason: reasonOf(e) };
    }
    if (fresh !== null) {
      const parsed = parseAgyPayload(fresh, now);
      const slots = parsed && [parsed.gemini, parsed.thirdParty].some((g) => g.fiveHour || g.week || g.expired.fiveHour || g.expired.week);
      if (parsed && !slots) {
        refresh = { ok: false, reason: "empty" };
      } else if (parsed) {
        raw = fresh;
        at = now;
        if (writeCache) {
          try { writePrivateJsonAtomic(stateDir, "agy-cache.json", { at, raw }); } catch { refresh = { ok: true, warning: "cache-write" }; }
        }
      } else {
        refresh = { ok: false, reason: "malformed" };
      }
    }
    if (!raw && cached?.raw && typeof cached.at === "number") {
      raw = cached.raw;
      at = cached.at;
    }
  }
  const extra = refresh ? { refresh } : {};
  const parsed = raw ? parseAgyPayload(raw, now) : null;
  if (!parsed) return { status: "unavailable", source: "agy-cli", at: null, fiveHour: null, week: null, expired: { fiveHour: false, week: false }, subgroups: null, ...extra };
  return {
    status: "ready",
    source: "agy-cli",
    at,
    fiveHour: parsed.gemini.fiveHour,
    week: parsed.gemini.week,
    expired: parsed.gemini.expired,
    subgroups: parsed,
    ...extra,
  };
}

function decorateSeat(seat, reading, now) {
  const { status, source, at, fiveHour, week, subgroups, expired, refresh } = reading;
  const stale = typeof at === "number" ? now - at > STALE_MS : false;
  let tightest = null;
  let maxPct = -1;
  if (fiveHour && fiveHour.pct > maxPct) {
    maxPct = fiveHour.pct;
    tightest = "5h";
  }
  if (week && week.pct >= maxPct && week.pct >= 0) {
    maxPct = week.pct;
    tightest = "week";
  }
  const level = maxPct >= 90 ? "critical" : maxPct >= 75 ? "warn" : "ok";
  return {
    key: `${seat.provider}:${seat.id}`,
    provider: seat.provider,
    account: seat.id,
    status,
    source,
    at,
    stale,
    tightest,
    level,
    fiveHour: fiveHour ?? null,
    week: week ?? null,
    expired: expired ?? { fiveHour: false, week: false },
    ...(refresh ? { refresh } : {}),
    ...(subgroups ? { subgroups } : {}),
  };
}

// True when the stored record already carries this reading (e.g. just written by my-statusline).
function sameQuota(stored, reading) {
  // `at` may be a fractional mtime, so both sides are rounded the same way.
  if (stored?.v !== 1 || (reading.at !== null && parseEpochMs(stored.at) !== parseEpochMs(reading.at))) return false;
  const key = (w) => (w ? `${clampPct(w.pct)}@${parseEpochMs(w.resets)}` : "");
  return key(stored.fiveHour) === key(reading.fiveHour) && key(stored.week) === key(reading.week);
}

export function collectQuotas({
  userHome = homedir(),
  omsConfigDir,
  configHome = configHomeOf(userHome),
  stateDir = join(userHome, ".local/state/herdr-usage"),
  now = Date.now(),
  agyCacheMs = AGY_CACHE_MS,
  forceRefresh = false,
  writeQuotas = true,
  runAgy = defaultRunAgy,
  runCodex = defaultRunCodex,
} = {}) {
  const accounts = discoverAccounts({ userHome, ...(omsConfigDir ? { omsConfigDir } : {}) });
  const quotasDir = join(stateDir, "quotas");
  if (writeQuotas) ensurePrivateDir(quotasDir);

  const seats = accounts.map((seat) => {
    const reading =
      seat.provider === "claude"
        ? readClaudeSeat(seat, stateDir, now)
        : seat.provider === "codex"
          ? readCodexSeat(seat, { stateDir, now, codexCacheMs: agyCacheMs, forceRefresh, runCodex })
          : readAgySeat({ stateDir, now, agyCacheMs, forceRefresh, runAgy, writeCache: writeQuotas });

    const quotaFile = `${seat.provider}-${seat.id}.json`;
    if (writeQuotas && (reading.fiveHour || reading.week) && !sameQuota(readJson(join(quotasDir, quotaFile)), reading)) {
      writePrivateJsonAtomic(quotasDir, quotaFile, {
        v: 1,
        provider: seat.provider,
        source: reading.source,
        account: seat.id,
        at: reading.at ?? now,
        ...(reading.fiveHour ? { fiveHour: reading.fiveHour } : {}),
        ...(reading.week ? { week: reading.week } : {}),
      });
    }
    return decorateSeat(seat, reading, now);
  });

  return { ok: true, at: now, seats, nicknames: readNicknames(configHome) };
}

export function buildAccountLaunchEnv({
  accountSpec,
  userHome = homedir(),
  omsConfigDir,
  baseEnv = process.env,
} = {}) {
  const [provider, id] = String(accountSpec ?? "").split(":");
  if (!provider || !id || !VALID_ID.test(id)) {
    throw new Error(`Invalid --account '${accountSpec}' (expected <claude|codex|agy>:<id>)`);
  }
  const accounts = discoverAccounts({ userHome, ...(omsConfigDir ? { omsConfigDir } : {}) });
  const seat = accounts.find((s) => s.provider === provider && s.id === id);
  if (!seat) {
    throw new Error(`Account '${provider}:${id}' is not registered in OMS provider-accounts`);
  }
  const env = { ...baseEnv, HERDR_ACCOUNT: `${provider}:${id}` };
  const scrubbed = [];
  if (provider === "claude") {
    for (const k of CLAUDE_SCRUB) {
      if (k in env) { delete env[k]; scrubbed.push(k); }
    }
    env.CLAUDE_CONFIG_DIR = seat.home;
  } else if (provider === "codex") {
    for (const k of CODEX_SCRUB) {
      if (k in env) { delete env[k]; scrubbed.push(k); }
    }
    env.CODEX_HOME = seat.home;
  }
  return { seat, env, scrubbed };
}

export function runLaunch(
  argv,
  {
    userHome = homedir(),
    omsConfigDir,
    baseEnv = process.env,
    runHc = (args, env) => spawnSync("hc", args, { env, stdio: "ignore" }),
    spawnFn = (cmd, args, opts) => spawnSync(cmd, args, opts),
  } = {},
) {
  let accountSpec = null;
  let cmdStart = -1;
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--account") accountSpec = argv[++i];
    else if (argv[i].startsWith("--account=")) accountSpec = argv[i].slice(10);
    else if (argv[i] === "--") { cmdStart = i + 1; break; }
    else { cmdStart = i; break; }
  }
  const cmdArgs = cmdStart >= 0 ? argv.slice(cmdStart) : [];
  if (!accountSpec || !cmdArgs.length) {
    throw new Error("Usage: herdr-usage launch --account <claude|codex>:<id> -- <command> [args...]");
  }
  const { seat, env } = buildAccountLaunchEnv({ accountSpec, userHome, omsConfigDir, baseEnv });
  const termId = typeof env.HC_TERMINAL_ID === "string" ? env.HC_TERMINAL_ID.trim() : "";
  if (termId) {
    try { runHc(["label", termId, `herdr.account=${seat.provider}:${seat.id}`], env); } catch {}
  }
  const res = spawnFn(cmdArgs[0], cmdArgs.slice(1), { env, stdio: "inherit" });
  if (res.error) throw res.error;
  return res.status ?? 1;
}

export function main(argv = process.argv.slice(2)) {
  if (argv[0] === "launch") {
    process.exitCode = runLaunch(argv.slice(1));
    return;
  }
  if (argv[0] === "env") {
    const idx = argv.indexOf("--account");
    const spec = idx >= 0 ? argv[idx + 1] : argv.find((a) => a.startsWith("--account="))?.slice(10);
    const { seat, scrubbed } = buildAccountLaunchEnv({ accountSpec: spec });
    const homeEnv = seat.provider === "claude" ? "CLAUDE_CONFIG_DIR" : seat.provider === "codex" ? "CODEX_HOME" : null;
    console.log(JSON.stringify({ ok: true, account: `${seat.provider}:${seat.id}`, homeEnv, home: seat.home, scrubbed }));
    return;
  }
  const forceRefresh = argv.includes("--refresh");
  const pretty = argv.includes("--pretty");
  const writeQuotas = !argv.includes("--no-write");
  if (argv.includes("--help") || argv.includes("-h")) {
    console.log("Usage: herdr-usage [--refresh] [--pretty] [--no-write] | launch --account <p>:<id> -- <cmd> [...] | env --account <p>:<id>");
    return;
  }
  const out = collectQuotas({ forceRefresh, writeQuotas });
  console.log(JSON.stringify(out, null, pretty ? 2 : 0));
}

const selfPath = fileURLToPath(import.meta.url);
if (process.argv[1]) {
  try {
    if (realpathSync(process.argv[1]) === realpathSync(selfPath)) main();
  } catch (e) {
    console.error(e?.message ?? String(e));
    process.exitCode = 1;
  }
}
