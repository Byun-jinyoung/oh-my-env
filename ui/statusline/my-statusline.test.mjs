// Strict TDD tests for S1.2: my-statusline.mjs CLAUDE_CONFIG_DIR isolation,
// atomic v:1 quota tee, default-only cc-alchemy refresh, and skills.sh multi-home propagation.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = dirname(dirname(HERE));
const STATUSLINE = join(HERE, "my-statusline.mjs");
const SKILLS_SH = join(REPO, "lib", "sync", "skills.sh");

function mkFixture(t) {
  const root = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-sl-test-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const home = join(root, "home");
  const defaultClaude = join(home, ".claude");
  const altClaude = join(defaultClaude, "accounts", "alt");
  const omsDir = join(home, ".config", "oh-my-setting");
  const fakeBin = join(root, "bin");
  mkdirSync(defaultClaude, { recursive: true });
  mkdirSync(altClaude, { recursive: true });
  mkdirSync(omsDir, { recursive: true });
  mkdirSync(fakeBin, { recursive: true });

  writeFileSync(
    join(omsDir, "provider-accounts.claude.json"),
    JSON.stringify({
      schema: 1,
      provider: "claude",
      accounts: [
        { id: "default", home: defaultClaude },
        { id: "alt", home: altClaude },
      ],
    }),
  );

  // Fake cc-alchemy-statusline that touches a marker file whenever invoked.
  const marker = join(root, "alchemy-invoked");
  const fakeAlchemy = join(fakeBin, "cc-alchemy-statusline");
  writeFileSync(fakeAlchemy, `#!/bin/sh\necho invoked >> "${marker}"\n`);
  chmodSync(fakeAlchemy, 0o755);

  return { root, home, defaultClaude, altClaude, omsDir, fakeBin, marker };
}

function runStatusline(payload, env) {
  return spawnSync(process.execPath, [STATUSLINE], {
    input: typeof payload === "string" ? payload : JSON.stringify(payload),
    encoding: "utf8",
    env,
  });
}

test("CLAUDE_CONFIG_DIR isolates statusline_cache.json and skips cc-alchemy on non-default home", (t) => {
  const { home, defaultClaude, altClaude, fakeBin, marker } = mkFixture(t);
  const futureIso = new Date(Date.now() + 3 * 3600_000).toISOString();
  writeFileSync(
    join(defaultClaude, "statusline_cache.json"),
    JSON.stringify({ five_hour: { utilization: 88, resets_at: futureIso }, seven_day: { utilization: 77, resets_at: futureIso } }),
  );
  writeFileSync(
    join(altClaude, "statusline_cache.json"),
    JSON.stringify({ five_hour: { utilization: 12, resets_at: futureIso }, seven_day: { utilization: 23, resets_at: futureIso } }),
  );

  const res = runStatusline(
    { model: { display_name: "Claude Opus" }, cwd: home },
    {
      ...process.env,
      HOME: home,
      XDG_CONFIG_HOME: join(home, ".config"),
      CLAUDE_CONFIG_DIR: altClaude,
      PATH: `${fakeBin}:${process.env.PATH}`,
    },
  );
  assert.equal(res.status, 0, res.stderr);
  assert.match(res.stdout, /12%/);
  assert.match(res.stdout, /23%/);
  assert.doesNotMatch(res.stdout, /88%/);
  assert.doesNotMatch(res.stdout, /77%/);
  // Give any detached child a brief window; non-default home must never spawn cc-alchemy.
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 120);
  assert.equal(existsSync(marker), false, "cc-alchemy-statusline must not run on non-default CLAUDE_CONFIG_DIR");
});

test("fresh stdin rate_limits atomically tees v:1 quota file for resolved account and preserves on empty stdin", (t) => {
  const { home, altClaude, fakeBin } = mkFixture(t);
  const fiveSec = Math.floor(Date.now() / 1000) + 3600;
  const weekIso = new Date(Date.now() + 3 * 86400_000).toISOString();
  const env = {
    ...process.env,
    HOME: home,
    XDG_CONFIG_HOME: join(home, ".config"),
    CLAUDE_CONFIG_DIR: altClaude,
    PATH: `${fakeBin}:${process.env.PATH}`,
  };

  const r1 = runStatusline(
    {
      model: { display_name: "Claude Sonnet" },
      cwd: home,
      rate_limits: {
        five_hour: { used_percentage: 0, resets_at: fiveSec },
        seven_day: { used_percentage: 34.56, resets_at: weekIso },
      },
    },
    env,
  );
  assert.equal(r1.status, 0, r1.stderr);

  const quotasDir = join(home, ".local", "state", "herdr-usage", "quotas");
  const quotaFile = join(quotasDir, "claude-alt.json");
  assert.equal(existsSync(quotaFile), true, "expected claude-alt.json quota snapshot");
  assert.equal(statSync(quotaFile).mode & 0o777, 0o600);
  assert.deepEqual(readdirSync(quotasDir), ["claude-alt.json"], "no leftover temp files");

  const doc = JSON.parse(readFileSync(quotaFile, "utf8"));
  assert.equal(doc.v, 1);
  assert.equal(doc.provider, "claude");
  assert.equal(doc.source, "claude-statusline");
  assert.equal(doc.account, "alt");
  assert.equal(typeof doc.at, "number");
  assert.deepEqual(doc.fiveHour, { pct: 0, resets: fiveSec * 1000 });
  assert.deepEqual(doc.week, { pct: 34.56, resets: Date.parse(weekIso) });

  // Stdin without rate_limits must leave the existing snapshot intact.
  const beforeRaw = readFileSync(quotaFile, "utf8");
  const r2 = runStatusline({ model: { display_name: "Claude Sonnet" }, cwd: home }, env);
  assert.equal(r2.status, 0, r2.stderr);
  assert.equal(readFileSync(quotaFile, "utf8"), beforeRaw);
});

test("skills.sh propagates statusLine idempotently across all Claude homes in provider-accounts.claude.json", (t) => {
  const { home, defaultClaude, altClaude } = mkFixture(t);
  writeFileSync(join(defaultClaude, "settings.json"), JSON.stringify({ theme: "dark" }) + "\n");
  writeFileSync(join(altClaude, "settings.json"), JSON.stringify({ existingFlag: true }) + "\n");

  const runSync = () =>
    spawnSync(
      "bash",
      [
        "-euo",
        "pipefail",
        "-c",
        `SCRIPT_DIR="${REPO}"
CONFIG_DIR="${defaultClaude}"
CODEX_DIR="${join(home, ".codex")}"
AGENTS_DIR="${join(home, ".agents")}"
GEMINI_DIR="${join(home, ".gemini")}"
make_link() { mkdir -p "$(dirname "$2")"; ln -sfn "$1" "$2"; }
log_and_print() { echo "$1"; }
source "${SKILLS_SH}"
sync_claude_statusline`,
      ],
      {
        encoding: "utf8",
        env: { ...process.env, HOME: home, XDG_CONFIG_HOME: join(home, ".config") },
      },
    );

  const first = runSync();
  assert.equal(first.status, 0, first.stderr || first.stdout);

  const defSettings = JSON.parse(readFileSync(join(defaultClaude, "settings.json"), "utf8"));
  const altSettings = JSON.parse(readFileSync(join(altClaude, "settings.json"), "utf8"));
  assert.equal(defSettings.theme, "dark");
  assert.deepEqual(defSettings.statusLine, { type: "command", command: "node $HOME/.claude/hud/my-statusline.mjs" });
  assert.equal(altSettings.existingFlag, true);
  assert.deepEqual(altSettings.statusLine, { type: "command", command: `node ${altClaude}/hud/my-statusline.mjs` });
  assert.equal(lstatSync(join(altClaude, "hud", "my-statusline.mjs")).isSymbolicLink(), true);

  // Second run must be idempotent (already registered, unchanged content).
  const beforeAlt = readFileSync(join(altClaude, "settings.json"), "utf8");
  const second = runSync();
  assert.equal(second.status, 0, second.stderr || second.stdout);
  assert.equal(readFileSync(join(altClaude, "settings.json"), "utf8"), beforeAlt);
  assert.match(second.stdout, /already registered/);
});
