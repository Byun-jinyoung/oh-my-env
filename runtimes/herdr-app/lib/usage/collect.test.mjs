import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, symlinkSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { buildAccountLaunchEnv, classifyWindow, collectQuotas, discoverAccounts, readNicknames, runLaunch } from "./collect.mjs";

function makeFixture(t) {
  const root = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-usage-test-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const userHome = join(root, "home");
  const omsConfigDir = join(userHome, ".config/oh-my-setting");
  const stateDir = join(userHome, ".local/state/herdr-usage");
  mkdirSync(omsConfigDir, { recursive: true });
  mkdirSync(join(userHome, ".claude/projects"), { recursive: true });
  mkdirSync(join(userHome, ".claude/accounts/alt"), { recursive: true, mode: 0o700 });
  mkdirSync(join(userHome, ".codex/sessions/2026/12/16"), { recursive: true });
  mkdirSync(join(userHome, ".codex/accounts/alt"), { recursive: true, mode: 0o700 });
  writeFileSync(
    join(omsConfigDir, "provider-accounts.json"),
    JSON.stringify({
      schema: 1,
      providers: {
        claude: {
          policy: "ordered",
          accounts: [
            { id: "default", home: join(userHome, ".claude") },
            { id: "alt", home: join(userHome, ".claude/accounts/alt") },
          ],
        },
        codex: {
          policy: "ordered",
          accounts: [
            { id: "default", home: join(userHome, ".codex") },
            { id: "alt", home: join(userHome, ".codex/accounts/alt") },
          ],
        },
      },
    }),
  );
  return { root, userHome, omsConfigDir, stateDir };
}

test("discoverAccounts resolves 5 canonical seats from OMS registries and falls back cleanly when absent", (t) => {
  const { userHome, omsConfigDir } = makeFixture(t);
  const seats = discoverAccounts({ omsConfigDir, userHome });
  assert.deepEqual(
    seats.map((s) => `${s.provider}:${s.id}`),
    ["claude:default", "claude:alt", "codex:default", "codex:alt", "agy:default"],
  );

  const fallback = discoverAccounts({ omsConfigDir: join(userHome, "missing-oms"), userHome });
  assert.deepEqual(
    fallback.map((s) => `${s.provider}:${s.id}`),
    ["claude:default", "codex:default", "agy:default"],
  );
});

test("collectQuotas aggregates Claude cache/quotas, Codex session rate_limits, and agy usage --json with login-pending detection and atomic v:1 quota files", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  const now = Date.parse("2026-12-16T05:00:00Z");

  // 1. Claude default has statusline_cache.json; claude:alt is untouched -> login-pending.
  writeFileSync(
    join(userHome, ".claude/statusline_cache.json"),
    JSON.stringify({
      cached_at: "2026-12-16T04:58:00Z",
      five_hour: { utilization: 34.4, resets_at: "2026-12-16T08:00:00Z" },
      seven_day: { utilization: 91.6, resets_at: "2026-12-20T05:00:00Z" },
    }),
  );

  // 2. Codex default has auth.json + session jsonl with weekly (10080m) & 5h (300m) windows; codex:alt has neither -> login-pending.
  writeFileSync(join(userHome, ".codex/auth.json"), "{}");
  writeFileSync(
    join(userHome, ".codex/sessions/2026/12/16/rollout-1.jsonl"),
    [
      JSON.stringify({ timestamp: "2026-12-16T04:50:00Z", type: "meta" }),
      JSON.stringify({
        timestamp: "2026-12-16T04:55:00Z",
        payload: {
          rate_limits: {
            primary: { used_percent: 20.2, window_minutes: 10080, resets_at: Math.floor((now + 5 * 86400_000) / 1000) },
            secondary: { used_percent: 62.8, window_minutes: 300, resets_at: Math.floor((now + 2 * 3600_000) / 1000) },
          },
        },
      }),
    ].join("\n") + "\n",
  );

  // 3. Mock `agy usage --json` output matching live schema + verify 120s cache avoids duplicate calls.
  let agyCalls = 0;
  const fakeAgyJson = JSON.stringify({
    status: "SUCCESS",
    command: {
      name: "usage",
      data: {
        groups: [
          {
            name: "Gemini Models",
            buckets: [
              { id: "gemini-weekly", window: "weekly", remaining_fraction: 0.054, reset_time: "2026-12-20T10:18:26Z" },
              { id: "gemini-5h", window: "5h", remaining_fraction: 0.87, reset_time: "2026-12-16T07:00:00Z" },
            ],
          },
          {
            name: "Claude and GPT models",
            buckets: [
              { id: "3p-weekly", window: "weekly", remaining_fraction: 0.75, reset_time: "2026-12-23T04:31:17Z" },
              { id: "3p-5h", window: "5h", remaining_fraction: 1.0, reset_time: "2026-12-16T09:31:17Z" },
            ],
          },
        ],
      },
    },
  });
  const runAgy = () => {
    agyCalls += 1;
    return fakeAgyJson;
  };

  const snap = collectQuotas({ omsConfigDir, stateDir, userHome, now, runAgy });
  assert.equal(snap.ok, true);
  assert.equal(agyCalls, 1);
  assert.equal(snap.seats.length, 5);

  const byKey = Object.fromEntries(snap.seats.map((s) => [s.key, s]));
  assert.equal(byKey["claude:default"].status, "ready");
  assert.equal(byKey["claude:default"].fiveHour.pct, 34);
  assert.equal(byKey["claude:default"].week.pct, 92);
  assert.equal(byKey["claude:default"].tightest, "week");
  assert.equal(byKey["claude:default"].level, "critical");

  assert.equal(byKey["claude:alt"].status, "login-pending");
  assert.equal(byKey["claude:alt"].fiveHour, null);

  assert.equal(byKey["codex:default"].status, "ready");
  assert.equal(byKey["codex:default"].week.pct, 20);
  assert.equal(byKey["codex:default"].fiveHour.pct, 63);
  assert.equal(byKey["codex:default"].tightest, "5h");

  assert.equal(byKey["codex:alt"].status, "login-pending");

  assert.equal(byKey["agy:default"].status, "ready");
  assert.equal(byKey["agy:default"].week.pct, 95); // 1 - 0.054 = 94.6 -> 95%
  assert.equal(byKey["agy:default"].fiveHour.pct, 13);
  assert.equal(byKey["agy:default"].subgroups.thirdParty.week.pct, 25);
  assert.equal(byKey["agy:default"].subgroups.thirdParty.fiveHour.pct, 0);

  // Cached second call within 120s must not re-invoke agy unless forceRefresh=true.
  collectQuotas({ omsConfigDir, stateDir, userHome, now: now + 30_000, runAgy });
  assert.equal(agyCalls, 1);
  collectQuotas({ omsConfigDir, stateDir, userHome, now: now + 30_000, runAgy, forceRefresh: true });
  assert.equal(agyCalls, 2);

  // Verify v:1 quota files written with 0600 permissions.
  const qClaude = join(stateDir, "quotas/claude-default.json");
  assert.equal(statSync(qClaude).mode & 0o777, 0o600);
  const parsedQ = JSON.parse(readFileSync(qClaude, "utf8"));
  assert.equal(parsedQ.v, 1);
  assert.equal(parsedQ.provider, "claude");
  assert.equal(parsedQ.account, "default");
  assert.equal(parsedQ.week.pct, 92);

  // Reject symlinked quotas dir.
  rmSync(join(stateDir, "quotas"), { recursive: true, force: true });
  symlinkSync(userHome, join(stateDir, "quotas"));
  assert.throws(() => collectQuotas({ omsConfigDir, stateDir, userHome, now, runAgy }), /symlink/i);
});

test("buildAccountLaunchEnv & runLaunch isolate home env, scrub conflicting overrides, and tag hc label herdr.account", (t) => {
  const { userHome, omsConfigDir } = makeFixture(t);
  const baseEnv = {
    PATH: "/usr/bin",
    HC_TERMINAL_ID: "t11v",
    ANTHROPIC_API_KEY: "override-1",
    CLAUDE_CODE_OAUTH_TOKEN: "override-2",
    OPENAI_API_KEY: "override-3",
  };

  const claudeLaunch = buildAccountLaunchEnv({
    accountSpec: "claude:alt",
    omsConfigDir,
    userHome,
    baseEnv,
  });
  assert.equal(claudeLaunch.env.CLAUDE_CONFIG_DIR, join(userHome, ".claude/accounts/alt"));
  assert.equal(claudeLaunch.env.HERDR_ACCOUNT, "claude:alt");
  assert.equal("ANTHROPIC_API_KEY" in claudeLaunch.env, false);
  assert.equal("CLAUDE_CODE_OAUTH_TOKEN" in claudeLaunch.env, false);
  assert.equal(claudeLaunch.env.OPENAI_API_KEY, "override-3");

  const codexLaunch = buildAccountLaunchEnv({
    accountSpec: "codex:alt",
    omsConfigDir,
    userHome,
    baseEnv,
  });
  assert.equal(codexLaunch.env.CODEX_HOME, join(userHome, ".codex/accounts/alt"));
  assert.equal("OPENAI_API_KEY" in codexLaunch.env, false);

  assert.throws(
    () => buildAccountLaunchEnv({ accountSpec: "claude:nonexistent", omsConfigDir, userHome, baseEnv }),
    /not registered/i,
  );

  const hcCalls = [];
  let spawned = null;
  const code = runLaunch(
    ["--account", "claude:alt", "--", "claude", "--version"],
    {
      omsConfigDir,
      userHome,
      baseEnv,
      runHc: (args) => hcCalls.push(args),
      spawnFn: (cmd, args, opts) => {
        spawned = { cmd, args, env: opts.env };
        return { status: 0 };
      },
    },
  );
  assert.equal(code, 0);
  assert.deepEqual(hcCalls, [["label", "t11v", "herdr.account=claude:alt"]]);
  assert.equal(spawned.cmd, "claude");
  assert.deepEqual(spawned.args, ["--version"]);
  assert.equal(spawned.env.CLAUDE_CONFIG_DIR, join(userHome, ".claude/accounts/alt"));
});

test("recentSessionFiles ignores symlinked year, month and day directories", (t) => {
  const { root, userHome, omsConfigDir, stateDir } = makeFixture(t);
  const now = Date.parse("2026-12-16T05:00:00Z");
  const line = JSON.stringify({
    timestamp: "2026-12-16T04:55:00Z",
    payload: { rate_limits: { primary: { used_percent: 50, window_minutes: 300, resets_at: now / 1000 + 3600 } } },
  });
  const outside = join(root, "outside");
  mkdirSync(join(outside, "2026/12/16"), { recursive: true });
  writeFileSync(join(outside, "2026/12/16/rollout-x.jsonl"), line + "\n");
  const sessions = join(userHome, ".codex/accounts/alt/sessions");
  const read = () => collectQuotas({ omsConfigDir, stateDir, userHome, now, runAgy: () => "{}" })
    .seats.find((s) => s.key === "codex:alt").fiveHour;

  for (const [link, target] of [["2026", "2026"], ["2026/12", "2026/12"], ["2026/12/16", "2026/12/16"]]) {
    rmSync(sessions, { recursive: true, force: true });
    mkdirSync(join(sessions, link, ".."), { recursive: true });
    symlinkSync(join(outside, target), join(sessions, link));
    assert.equal(read(), null, `followed symlinked ${link}`);
  }
  rmSync(sessions, { recursive: true, force: true });
  mkdirSync(join(sessions, "2026/12/16"), { recursive: true });
  writeFileSync(join(sessions, "2026/12/16/rollout-x.jsonl"), line + "\n");
  assert.equal(read().pct, 50);
});

test("an unchanged quota record is not rewritten, including a fresh one from my-statusline", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  const now = Date.parse("2026-12-16T05:00:00Z");
  const file = join(stateDir, "quotas/claude-default.json");
  mkdirSync(join(stateDir, "quotas"), { recursive: true, mode: 0o700 });
  const tee = (pct) => JSON.stringify({
    v: 1, provider: "claude", source: "claude-statusline", account: "default", at: now - 1000,
    fiveHour: { pct, resets: now + 3600_000 },
  }) + "\n";
  const collect = () => collectQuotas({ omsConfigDir, stateDir, userHome, now, runAgy: () => "{}" });

  writeFileSync(file, tee(34.4), { mode: 0o600 });
  const inode = statSync(file).ino;
  collect();
  collect();
  assert.equal(readFileSync(file, "utf8"), tee(34.4));
  assert.equal(statSync(file).ino, inode);

  // A newer reading from another source still replaces the record.
  writeFileSync(join(userHome, ".claude/statusline_cache.json"), JSON.stringify({
    cached_at: new Date(now).toISOString(),
    five_hour: { utilization: 70, resets_at: new Date(now + 7200_000).toISOString() },
  }));
  collect();
  const replaced = JSON.parse(readFileSync(file, "utf8"));
  assert.equal(replaced.fiveHour.pct, 70);
  const after = statSync(file).ino;
  collect();
  assert.equal(statSync(file).ino, after);
});

test("collectQuotas reads Codex app-server rateLimits for freshly logged-in alt seat with 0 sessions and caches 120s", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  const now = Date.parse("2026-12-16T05:00:00Z");
  writeFileSync(join(userHome, ".codex/accounts/alt/auth.json"), "{}");

  let codexCalls = 0;
  const runCodex = (home) => {
    codexCalls += 1;
    assert.ok(home.endsWith("/.codex/accounts/alt"));
    return {
      rateLimits: {
        primary: { usedPercent: 4, windowDurationMins: 300, resetsAt: Math.floor((now + 3600_000) / 1000) },
        secondary: { usedPercent: 12, windowDurationMins: 10080, resetsAt: Math.floor((now + 4 * 86400_000) / 1000) },
      },
    };
  };

  const first = collectQuotas({ userHome, omsConfigDir, stateDir, now, runAgy: () => "{}", runCodex });
  const alt1 = first.seats.find((s) => s.key === "codex:alt");
  assert.equal(alt1.status, "ready");
  assert.equal(alt1.source, "codex-app-server");
  assert.equal(alt1.stale, false);
  assert.equal(alt1.fiveHour.pct, 4);
  assert.equal(alt1.week.pct, 12);
  assert.equal(codexCalls, 1);

  const second = collectQuotas({ userHome, omsConfigDir, stateDir, now: now + 30_000, runAgy: () => "{}", runCodex });
  const alt2 = second.seats.find((s) => s.key === "codex:alt");
  assert.equal(alt2.week.pct, 12);
  assert.equal(codexCalls, 1, "codex app-server quota should reuse 120s cached file");
});

// ---- window classification, expiry evidence, refresh reasons, read-only mode (B2 rev2) ----
const NOW = Date.parse("2026-12-16T05:00:00Z");
const iso = (ms) => new Date(ms).toISOString();
const agyJson = (gem, tp = []) =>
  JSON.stringify({ command: { data: { groups: [{ name: "Gemini Models", buckets: gem }, { name: "Claude and GPT models", buckets: tp }] } } });
const okAgy = () => agyJson([{ window: "5h", remaining_fraction: 0.5, reset_time: iso(NOW + 3600_000) }]);
const bySeat = (snap) => Object.fromEntries(snap.seats.map((s) => [s.key, s]));

test("classifyWindow validates raw input before Number() and separates expired from invalid", () => {
  const future = NOW + 3600_000;
  assert.deepEqual(classifyWindow(50, future, NOW), { state: "valid", pct: 50, resets: future });
  assert.equal(classifyWindow("42", future, NOW).state, "valid");
  assert.equal(classifyWindow(0, future, NOW).state, "valid"); // a real 0% stays valid
  for (const bad of [null, undefined, "", "  ", true, "abc", NaN, -1, 101]) {
    assert.equal(classifyWindow(bad, future, NOW).state, "invalid", `pct=${String(bad)}`);
  }
  assert.equal(classifyWindow(99, NOW - 1000, NOW).state, "expired");
  assert.equal(classifyWindow(99, NOW, NOW).state, "expired");
  assert.equal(classifyWindow(99, null, NOW).state, "invalid");
});

test("an expired 5h window with a valid 0% week reports expiry separately and keeps valid-only quota files", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  writeFileSync(
    join(userHome, ".claude/statusline_cache.json"),
    JSON.stringify({
      cached_at: iso(NOW - 30_000),
      five_hour: { utilization: 99, resets_at: iso(NOW - 60_000) },
      seven_day: { utilization: 0, resets_at: iso(NOW + 3600_000) },
    }),
  );
  const seat = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: okAgy }))["claude:default"];
  assert.equal(seat.fiveHour, null);
  assert.equal(seat.week.pct, 0);
  assert.deepEqual(seat.expired, { fiveHour: true, week: false });
  assert.equal(seat.tightest, "week");
  assert.equal(seat.level, "ok");
  const q = JSON.parse(readFileSync(join(stateDir, "quotas/claude-default.json"), "utf8"));
  assert.equal(q.fiveHour, undefined);
  assert.equal(q.week.pct, 0);
});

test("a seat never borrows another seat's data and a logged-in seat without data is missing, not 0", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  writeFileSync(
    join(userHome, ".claude/statusline_cache.json"),
    JSON.stringify({ cached_at: iso(NOW), seven_day: { utilization: 40, resets_at: iso(NOW + 3600_000) } }),
  );
  writeFileSync(join(userHome, ".claude/accounts/alt/.claude.json"), "{}");
  const alt = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: okAgy }))["claude:alt"];
  assert.equal(alt.status, "ready");
  assert.equal(alt.fiveHour, null);
  assert.equal(alt.week, null);
  assert.deepEqual(alt.expired, { fiveHour: false, week: false });
});

test("AGY null remaining_fraction is invalid (no false 100%) and expired buckets are flagged per group", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  const raw = agyJson(
    [
      { window: "weekly", remaining_fraction: null, reset_time: iso(NOW + 3600_000) },
      { window: "5h", remaining_fraction: 0.5, reset_time: iso(NOW - 1000) },
    ],
    [{ window: "weekly", remaining_fraction: 0.75, reset_time: iso(NOW + 3600_000) }],
  );
  const agy = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: () => raw }))["agy:default"];
  assert.equal(agy.week, null);
  assert.equal(agy.fiveHour, null);
  assert.deepEqual(agy.subgroups.gemini.expired, { fiveHour: true, week: false });
  assert.equal(agy.subgroups.thirdParty.week.pct, 25);
  assert.deepEqual(agy.subgroups.thirdParty.expired, { fiveHour: false, week: false });
});

test("a failed codex refresh keeps the last value, reports a fixed reason code and never leaks CLI text", (t) => {
  const cases = [
    [Object.assign(new Error("RAW-CLI-TEXT-DO-NOT-LEAK"), { code: "ETIMEDOUT" }), "timeout"],
    [Object.assign(new Error("RAW-CLI-TEXT-DO-NOT-LEAK"), { code: "ENOENT" }), "missing-binary"],
    [new Error("RAW-CLI-TEXT-DO-NOT-LEAK"), "spawn-failed"],
    [Object.assign(new Error("RAW-CLI-TEXT-DO-NOT-LEAK"), { status: 1 }), "empty"],
    [Object.assign(new Error("RAW-CLI-TEXT-DO-NOT-LEAK"), { code: "MALFORMED" }), "malformed"],
    [null, "empty"],
  ];
  for (const [failure, reason] of cases) {
    const { userHome, omsConfigDir, stateDir } = makeFixture(t);
    writeFileSync(join(userHome, ".codex/auth.json"), "{}");
    mkdirSync(join(stateDir, "quotas"), { recursive: true, mode: 0o700 });
    writeFileSync(
      join(stateDir, "quotas/codex-default.json"),
      JSON.stringify({ v: 1, provider: "codex", source: "codex-app-server", account: "default", at: NOW - 10_000, week: { pct: 20, resets: NOW + 3600_000 } }),
    );
    const runCodex = () => { if (failure) throw failure; return null; };
    const snap = collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: okAgy, runCodex, forceRefresh: true });
    const seat = bySeat(snap)["codex:default"];
    assert.equal(seat.week.pct, 20, `last value kept (${reason})`);
    assert.deepEqual(seat.refresh, { ok: false, reason });
    assert.equal(JSON.stringify(snap).includes("RAW-CLI-TEXT"), false);
  }
});

test("a malformed AGY answer never throws, never replaces the cache and keeps the last good value", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  const good = okAgy();
  mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  const cacheFile = join(stateDir, "agy-cache.json");
  writeFileSync(cacheFile, JSON.stringify({ at: NOW - 300_000, raw: good }));
  const before = readFileSync(cacheFile, "utf8");
  const withGroups = (groups) => JSON.stringify({ command: { data: { groups } } });
  for (const bad of [
    "not json{",
    withGroups("x"),
    withGroups([]),
    withGroups([{ name: "Gemini Models", buckets: "x" }]),
    withGroups([{ name: "Gemini Models", buckets: {} }, { name: "Claude and GPT models", buckets: null }]),
    withGroups([{ name: "Unrelated", buckets: [] }]),
  ]) {
    const agy = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: () => bad }))["agy:default"];
    assert.equal(agy.status, "ready");
    assert.equal(agy.fiveHour.pct, 50);
    assert.deepEqual(agy.refresh, { ok: false, reason: "malformed" });
    assert.equal(readFileSync(cacheFile, "utf8"), before);
  }
  rmSync(cacheFile);
  const none = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: () => "not json{" }))["agy:default"];
  assert.equal(none.status, "unavailable");
  assert.deepEqual(none.refresh, { ok: false, reason: "malformed" });
  assert.equal(existsSync(cacheFile), false);
  const gone = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: () => { throw Object.assign(new Error("x"), { code: "ENOENT" }); } }))["agy:default"];
  assert.deepEqual(gone.refresh, { ok: false, reason: "missing-binary" });
});

test("an AGY cache write failure keeps the valid value and only warns", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  symlinkSync(join(userHome, "elsewhere.json"), join(stateDir, "agy-cache.json"));
  const agy = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: okAgy }))["agy:default"];
  assert.equal(agy.status, "ready");
  assert.equal(agy.fiveHour.pct, 50);
  assert.deepEqual(agy.refresh, { ok: true, warning: "cache-write" });
});

test("writeQuotas:false (--no-write) writes nothing: no state dir, no agy cache, existing files untouched", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  const agy = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: okAgy, writeQuotas: false }))["agy:default"];
  assert.equal(agy.fiveHour.pct, 50);
  assert.equal(existsSync(stateDir), false);

  mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  const cacheFile = join(stateDir, "agy-cache.json");
  writeFileSync(cacheFile, JSON.stringify({ at: NOW - 300_000, raw: agyJson([{ window: "5h", remaining_fraction: 0.9, reset_time: iso(NOW + 3600_000) }]) }));
  utimesSync(cacheFile, new Date(NOW - 400_000), new Date(NOW - 400_000));
  const bytes = readFileSync(cacheFile, "utf8");
  const mtime = statSync(cacheFile).mtimeMs;
  collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: okAgy, writeQuotas: false });
  assert.equal(readFileSync(cacheFile, "utf8"), bytes);
  assert.equal(statSync(cacheFile).mtimeMs, mtime);
  assert.equal(existsSync(join(stateDir, "quotas")), false);
});

test("recognised AGY groups without any valid or expired slot are empty: reason code, cache kept; one usable group is enough", (t) => {
  const { userHome, omsConfigDir, stateDir } = makeFixture(t);
  const good = okAgy();
  mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  const cacheFile = join(stateDir, "agy-cache.json");
  writeFileSync(cacheFile, JSON.stringify({ at: NOW - 300_000, raw: good }));
  const before = readFileSync(cacheFile, "utf8");
  const groups = (g, c) => JSON.stringify({ command: { data: { groups: [{ name: "Gemini Models", buckets: g }, { name: "Claude and GPT models", buckets: c }] } } });
  for (const empty of [groups([], []), groups([{}], [{}]), groups([{ window: "5h", remaining_fraction: null }], [])]) {
    const agy = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: () => empty }))["agy:default"];
    assert.deepEqual(agy.refresh, { ok: false, reason: "empty" });
    assert.equal(agy.fiveHour.pct, 50, "last good value kept");
    assert.equal(readFileSync(cacheFile, "utf8"), before);
  }
  const one = groups([], [{ window: "weekly", remaining_fraction: 0.5, reset_time: iso(NOW + 3600_000) }]);
  const agy = bySeat(collectQuotas({ omsConfigDir, stateDir, userHome, now: NOW, runAgy: () => one }))["agy:default"];
  assert.equal(agy.refresh, undefined);
  assert.equal(agy.subgroups.thirdParty.week.pct, 50);
});

test("nicknames come from <config>/herdr-usage/nicknames.json; a missing, broken, unreadable or symlinked file yields none", (t) => {
  const { root, userHome, omsConfigDir, stateDir } = makeFixture(t);
  const configHome = join(userHome, ".config");
  const dir = join(configHome, "herdr-usage");
  const file = join(dir, "nicknames.json");
  assert.deepEqual(readNicknames(configHome), {});
  mkdirSync(dir, { recursive: true });

  writeFileSync(file, "{ not json");
  assert.deepEqual(readNicknames(configHome), {});
  writeFileSync(file, '["claude:default"]');
  assert.deepEqual(readNicknames(configHome), {});

  const doc = {
    "claude:default": "  연구실\u0007\n계정  ",
    "codex:alt": "x".repeat(40),
    "agy:gemini": "젬".normalize("NFD"),
    "agy:3p": "   ",
    "claude:alt": 7,
    "other:default": "nope",
  };
  writeFileSync(file, JSON.stringify(doc));
  const want = { "claude:default": "연구실계정", "codex:alt": "x".repeat(32), "agy:gemini": "젬" };
  assert.deepEqual(readNicknames(configHome), want);
  const out = collectQuotas({ userHome, omsConfigDir, stateDir, configHome, writeQuotas: false, runAgy: () => "{}", runCodex: () => null });
  assert.deepEqual(out.nicknames, want);

  if (process.getuid?.() !== 0) {
    chmodSync(file, 0o000);
    assert.deepEqual(readNicknames(configHome), {});
    chmodSync(file, 0o600);
  }
  const real = join(root, "real.json");
  writeFileSync(real, JSON.stringify(doc));
  rmSync(file);
  symlinkSync(real, file);
  assert.deepEqual(readNicknames(configHome), {});
});
