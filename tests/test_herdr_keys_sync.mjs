// Strict TDD tests for S1.4: idempotent keys.json merge (cmd-g, cmd-shift-u, mod:go-to > Input;
// preserves cmd-p picker) and agent-clis.sh herdr-app manifest coverage.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const REPO = dirname(dirname(fileURLToPath(import.meta.url)));
const AGENT_CLIS_SH = join(REPO, "lib", "sync", "agent-clis.sh");

function runMerge(target, extraEnv = {}) {
  return spawnSync(
    "bash",
    [
      "-euo",
      "pipefail",
      "-c",
      `log_and_print() { echo "$1"; }
source "${AGENT_CLIS_SH}"
merge_herdr_keys "$1"`,
      "_",
      target,
    ],
    { encoding: "utf8", env: { ...process.env, ...extraEnv } },
  );
}

test("merge_herdr_keys merges cmd-g, cmd-shift-u, and mod:go-to > Input idempotently while preserving cmd-p", (t) => {
  const dir = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-keys-test-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const keysFile = join(dir, "keys.json");
  writeFileSync(
    keysFile,
    JSON.stringify(
      {
        global: { "cmd-p": "mod.open:picker", "cmd-t": "tab.new" },
        terminal: { "cmd-f": "terminal.search" },
      },
      null,
      2,
    ) + "\n",
  );

  const first = runMerge(keysFile);
  assert.equal(first.status, 0, first.stderr || first.stdout);
  const merged = JSON.parse(readFileSync(keysFile, "utf8"));
  assert.equal(merged.global["cmd-p"], "mod.open:picker", "cmd-p picker binding must be preserved");
  assert.equal(merged.global["cmd-t"], "tab.new");
  assert.equal(merged.global["cmd-g"], "mod.open:go-to");
  assert.equal(merged.global["cmd-shift-u"], "mod.open:agent-usage");
  assert.equal(merged.global["cmd-alt-u"], "layout.toggle:usage-side");
  assert.deepEqual(merged["mod:go-to > Input"], { up: "go-to.up", down: "go-to.down" });
  assert.deepEqual(merged.terminal, { "cmd-f": "terminal.search" });

  // Second run must be a pure no-op.
  const rawAfterFirst = readFileSync(keysFile, "utf8");
  const second = runMerge(keysFile);
  assert.equal(second.status, 0, second.stderr || second.stdout);
  assert.equal(readFileSync(keysFile, "utf8"), rawAfterFirst);
  assert.match(second.stdout, /already current/);
});

test("merge_herdr_keys fails closed on symlinked keys.json", (t) => {
  const dir = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-keys-sym-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const realFile = join(dir, "real.json");
  const linkFile = join(dir, "keys.json");
  writeFileSync(realFile, '{"global":{}}\n');
  symlinkSync(realFile, linkFile);

  const res = runMerge(linkFile);
  assert.notEqual(res.status, 0, "symlinked keys.json must fail closed");
  assert.match(res.stderr + res.stdout, /symlink|unsafe/i);
  assert.equal(readFileSync(realFile, "utf8"), '{"global":{}}\n');
});

test("agent-clis.sh install_herdr_files includes herdr-usage, mods/agent-usage, and mods/go-to", () => {
  const src = readFileSync(AGENT_CLIS_SH, "utf8");
  assert.match(src, /\bherdr-usage\b/);
  assert.match(src, /mods\/agent-usage\/\{main\.js,state\.js,mod\.json\}/);
  assert.match(src, /mods\/go-to\/\{alias\.js,attention\.js,fieldkeys\.js,main\.js,mod\.json,preview\.js,rows\.js,LICENSE,NOTICE\}/);
});

test("agent-usage palette offers a usage-side toggle that targets the my-layout node", () => {
  const modJson = JSON.parse(readFileSync(join(REPO, "runtimes/herdr-app/mods/agent-usage/mod.json"), "utf8"));
  const entry = modJson.palette.find((p) => p.command === "layout.toggle");
  assert.deepEqual(entry?.args, { id: "usage-side" });
  const layout = JSON.parse(readFileSync(join(REPO, "runtimes/herdr-app/layouts/my-layout.json"), "utf8"));
  assert.match(JSON.stringify(layout), /"id":\s*"usage-side"/);
});
