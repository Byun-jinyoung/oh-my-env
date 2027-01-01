#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# One sandbox root for every step, removed once. Previously each step made its
# own mktemp dir and re-registered an EXIT trap, so the later trap replaced the
# earlier one; and step [5] wrote to a fixed /tmp path that collided between
# concurrent runs and was never cleaned.
TMP="$(mktemp -d "${TMPDIR:-/tmp}/oh-my-env-smoke.XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT HUP INT TERM

# Keep sub-tools off the real user environment. HOME alone is not enough:
# anything honouring XDG or writing a git config still reaches ~/.config,
# ~/.cache and ~/.gitconfig.
export XDG_CONFIG_HOME="$TMP/xdg-config"
export XDG_CACHE_HOME="$TMP/xdg-cache"
export XDG_DATA_HOME="$TMP/xdg-data"
export TMPDIR="$TMP/runtime"
export GIT_CONFIG_GLOBAL=/dev/null
export GIT_CONFIG_SYSTEM=/dev/null
export GIT_CONFIG_NOSYSTEM=1
mkdir -p "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME" "$TMPDIR"

fail() { echo "FAIL: $*" >&2; exit 1; }

# macOS ships no timeout(1). Without it the hook smoke exits 127 and the hang
# check in [9] passes vacuously, so keep GNU's contract: 124 when time runs out.
if ! command -v timeout >/dev/null 2>&1; then
  if command -v gtimeout >/dev/null 2>&1; then
    timeout() { gtimeout "$@"; }
  else
    timeout() {
      perl -e 'my $s = shift; my $p = fork // die "fork: $!";
        if (!$p) { exec { $ARGV[0] } @ARGV; exit 127 }
        $SIG{ALRM} = sub { kill "TERM", $p; waitpid $p, 0; exit 124 };
        alarm $s; waitpid $p, 0;
        exit($? & 127 ? 128 + ($? & 127) : $? >> 8)' "$@"
    }
  fi
fi

echo "[1] shell syntax"
bash -n "$ROOT/setup.sh" "$ROOT/lib/common.sh" "$ROOT/lib/sync.sh" "$ROOT"/lib/sync/*.sh "$ROOT/lib/doctor.sh" "$ROOT"/lib/doctor/*.sh

echo "[2] required sync domains"
for f in \
  "$ROOT/lib/sync/core.sh" \
  "$ROOT/lib/sync/rules.sh" \
  "$ROOT/lib/sync/skills.sh" \
  "$ROOT/lib/sync/agent-clis.sh" \
  "$ROOT/lib/sync/external-tools.sh" \
  "$ROOT/lib/sync/plugins-mcp.sh" \
  "$ROOT/lib/sync/frameworks.sh"; do
  test -f "$f"
done

echo "[3] required doctor domains"
for f in \
  "$ROOT/lib/doctor/local-prereqs.sh" \
  "$ROOT/lib/doctor/claude.sh" \
  "$ROOT/lib/doctor/codex-integrity.sh" \
  "$ROOT/lib/doctor/agent-mcp.sh" \
  "$ROOT/lib/doctor/frameworks.sh" \
  "$ROOT/lib/doctor/main.sh"; do
  test -f "$f"
done

echo "[4] public command functions"
grep -q '^cmd_sync()' "$ROOT/lib/sync.sh"
grep -q '^cmd_doctor()' "$ROOT/lib/doctor/main.sh"
grep -q '^sync_external_tools()' "$ROOT/lib/sync/external-tools.sh"
grep -q '^sync_plugins_mcp()' "$ROOT/lib/sync/plugins-mcp.sh"
grep -q '^sync_agent_mcp_frameworks()' "$ROOT/lib/sync/frameworks.sh"
grep -q '^doctor_agent_mcp_surfaces()' "$ROOT/lib/doctor/agent-mcp.sh"

echo "[5] isolated HOME validate"
tmp_home="$TMP/home"; mkdir -p "$tmp_home"
HOME="$tmp_home" bash "$ROOT/setup.sh" validate >"$TMP/validate.out"
grep -q '=== oh-my-env validate ===' "$TMP/validate.out"

echo "[6] oma subcommand isolated smoke (stubbed bunx, no network)"
oma_tmp="$TMP/oma"
stub_bin="$oma_tmp/bin"; mkdir -p "$stub_bin" "$oma_tmp/home"
# offline stub: oma install materializes the explicit workflow skill surface.
cat > "$stub_bin/bunx" <<'STUB'
#!/usr/bin/env bash
mkdir -p "$PWD/.agents/skills/ultrawork"
printf '%s\n' '# explicit workflow fixture' > "$PWD/.agents/skills/ultrawork/SKILL.md"
# Re-inject the prompt hook on every install so the second cmd_oma invocation
# proves cleanup converges after an installer refresh, not merely on a no-op.
python3 - "$PWD/.claude/settings.json" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
if path.exists():
    text = path.read_text()
    marker = '    ],\n    "PreToolUse"'
    injected = """,
      {
        "hooks": [
          {
            "name": "oma-hook-UserPromptSubmit",
            "type": "command",
            "command": "\\\"$CLAUDE_PROJECT_DIR/.claude/hooks/oma-hook.sh\\\" --vendor 'claude' --event 'UserPromptSubmit'"
          }
        ]
      }"""
    if marker not in text:
        raise SystemExit("fixture UserPromptSubmit insertion point missing")
    path.write_text(text.replace(marker, injected + marker, 1))
PY
echo "stub: oma installed"
STUB
chmod +x "$stub_bin/bunx"
oma_proj="$oma_tmp/proj"; mkdir -p "$oma_proj/.claude"
cat > "$oma_proj/.claude/settings.json" <<'JSON'
{
  "unknown": { "keep": [1, {"two": true}] },
  "hooks": {
    "UserPromptSubmit": [
      {
        "matcher": "",
        "hooks": [
          {"type": "command", "command": "user-prompt-audit --keep"}
        ]
      },
      {
        "matcher": "",
        "hooks": [
          {
            "name": "oma-hook-UserPromptSubmit",
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR/.claude/hooks/oma-hook.sh\" --vendor 'claude' --event 'UserPromptSubmit'"
          }
        ]
      },
      {
        "matcher": "*",
        "hooks": [
          {
            "name": "oma-hook-UserPromptSubmit",
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR/.claude/hooks/oma-hook.sh\" --vendor 'claude' --event 'UserPromptSubmit'"
          },
          {"type": "command", "command": "user-prompt-audit --also-keep"}
        ]
      }
    ],
    "PreToolUse": [{"hooks": [{"type": "command", "command": "oma-hook-PreToolUse"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "oma-hook-Stop"}]}]
  }
}
JSON
cat > "$oma_proj/CLAUDE.md" <<'MD'
# Project notes

<!-- OMA:START — managed by oh-my-agent. Do not edit this block manually. -->

## Workflows

Execute by naming the workflow in your prompt. Keywords are auto-detected via hooks.

## Auto-Detection

Hooks: `UserPromptSubmit` (keyword detection), `PreToolUse`, `Stop` (persistent mode)
Keywords defined in `.agents/hooks/core/triggers.json` (multi-language).
Persistent workflows (orchestrate, ultrawork, work, ralph) block termination until complete.
Deactivate: say "workflow done".

## Rules

2. Workflows execute via keyword detection or explicit naming, never self-initiated.
<!-- OMA:END -->
MD
# OMA_SKIP_DEPS=1 keeps this hermetic/offline: skip the [0] oma-CLI/serena
# global install step (bun add -g / uv tool install would hit the network).
run_oma() { OMA_SKIP_DEPS=1 PATH="$stub_bin:$PATH" HOME="$oma_tmp/home" bash "$ROOT/setup.sh" oma "$oma_proj" >/dev/null 2>&1; }
run_oma
# a) oma-config.yaml overlaid byte-identical to the tracked template (managed)
cmp -s "$oma_proj/.agents/oma-config.yaml" "$ROOT/templates/oma/oma-config.yaml"
# b) statusLine pinned in settings.local.json -> our unified script
python3 -c "import json,sys; d=json.load(open('$oma_proj/.claude/settings.local.json')); sys.exit(0 if d.get('statusLine',{}).get('command','').endswith('my-statusline.mjs') else 1)"
# c) generic prompts cannot route through OMA, while user hooks, OMA state
# hooks, and explicit skill surfaces remain available.
grep -Fq '"unknown": { "keep": [1, {"two": true}] },' "$oma_proj/.claude/settings.json"
test -f "$oma_proj/.agents/skills/ultrawork/SKILL.md"
python3 - "$oma_proj/.claude/settings.json" <<'PY'
import json, sys

settings = json.load(open(sys.argv[1]))
hooks = settings["hooks"]
commands = {
    event: [
        hook.get("command", "")
        for group in groups
        for hook in group.get("hooks", [])
    ]
    for event, groups in hooks.items()
}
if any("oma-hook-UserPromptSubmit" in command for command in commands.get("UserPromptSubmit", [])):
    raise SystemExit("generic prompts can still route through OMA")
if commands.get("UserPromptSubmit") != ["user-prompt-audit --keep", "user-prompt-audit --also-keep"]:
    raise SystemExit("unrelated UserPromptSubmit hooks changed")
if commands.get("PreToolUse") != ["oma-hook-PreToolUse"] or commands.get("Stop") != ["oma-hook-Stop"]:
    raise SystemExit("explicit workflow state hooks changed")
if settings.get("unknown") != {"keep": [1, {"two": True}]}:
    raise SystemExit("unknown settings changed")
PY
grep -Fq 'Execute workflows only through explicit slash invocation or by explicitly naming the workflow in your prompt.' "$oma_proj/CLAUDE.md"
grep -Fq '## Auto-Detection' "$oma_proj/CLAUDE.md" \
  && fail "OMA Auto-Detection section survived explicit-only rewrite"
# d) idempotent: a second run leaves all managed outputs byte-stable
cp "$oma_proj/.claude/settings.local.json" "$oma_tmp/sl1"
cp "$oma_proj/.claude/settings.json" "$oma_tmp/settings1"
cp "$oma_proj/CLAUDE.md" "$oma_tmp/claude1"
run_oma
cmp -s "$oma_proj/.claude/settings.local.json" "$oma_tmp/sl1"
cmp -s "$oma_proj/.claude/settings.json" "$oma_tmp/settings1"
cmp -s "$oma_proj/CLAUDE.md" "$oma_tmp/claude1"
cmp -s "$oma_proj/.agents/oma-config.yaml" "$ROOT/templates/oma/oma-config.yaml"

# e) tracked product instructions are never rewritten implicitly
tracked_oma="$oma_tmp/tracked"; mkdir -p "$tracked_oma/.claude"
printf '# user project contract\n' > "$tracked_oma/CLAUDE.md"
printf '{"hooks":{"UserPromptSubmit":[{"hooks":[{"command":"user-owned"}]}]}}\n' \
  > "$tracked_oma/.claude/settings.json"
git -C "$tracked_oma" init -q
git -C "$tracked_oma" config user.email smoke@example.invalid
git -C "$tracked_oma" config user.name smoke
git -C "$tracked_oma" add CLAUDE.md .claude/settings.json
git -C "$tracked_oma" commit -qm baseline
cp "$tracked_oma/CLAUDE.md" "$oma_tmp/tracked-claude"
cp "$tracked_oma/.claude/settings.json" "$oma_tmp/tracked-settings"
rc=0
OMA_SKIP_DEPS=1 PATH="$stub_bin:$PATH" HOME="$oma_tmp/home" \
  bash "$ROOT/setup.sh" oma "$tracked_oma" >/dev/null 2>&1 || rc=$?
[ "$rc" -ne 0 ] || fail "oma rewrote tracked project instructions without explicit admission"
cmp -s "$tracked_oma/CLAUDE.md" "$oma_tmp/tracked-claude" \
  || fail "oma changed tracked CLAUDE.md before refusing"
cmp -s "$tracked_oma/.claude/settings.json" "$oma_tmp/tracked-settings" \
  || fail "oma changed tracked settings.json before refusing"

echo "[7] Claude hook manifest contract"
# The defect this step exists to catch: runtimes/claude/hooks/ once held six
# hooks while only three were wired into settings.json, so three shipped as
# silent dead code on any machine that had not been hand-edited. Nothing failed.
manifest="$ROOT/runtimes/claude/hooks/manifest.json"
test -f "$manifest" || fail "hook manifest missing: $manifest"
python3 -m json.tool "$manifest" >/dev/null || fail "hook manifest is not valid JSON"

# a) every manifest entry names a script that actually ships
python3 - "$manifest" "$ROOT/runtimes/claude/hooks" <<'PY' || fail "manifest lists a script that does not exist"
import json, sys
from pathlib import Path
manifest, hooks_dir = Path(sys.argv[1]), Path(sys.argv[2])
missing = [h["script"] for h in json.loads(manifest.read_text())["hooks"]
           if not (hooks_dir / h["script"]).is_file()]
if missing:
    print("missing:", ", ".join(missing)); sys.exit(1)
PY

# b) every shipped non-test hook is claimed by the manifest — this is the
#    direction that actually catches "added a hook, forgot to register it"
python3 - "$manifest" "$ROOT/runtimes/claude/hooks" <<'PY' || fail "a shipped hook is absent from the manifest"
import json, sys
from pathlib import Path
manifest, hooks_dir = Path(sys.argv[1]), Path(sys.argv[2])
listed = {h["script"] for h in json.loads(manifest.read_text())["hooks"]}
shipped = {p.name for p in hooks_dir.glob("*.js") if not p.name.startswith("test-")}
unclaimed = sorted(shipped - listed)
if unclaimed:
    print("shipped but unregistered:", ", ".join(unclaimed)); sys.exit(1)
if any(s.startswith("test-") for s in listed):
    print("manifest must not list test fixtures"); sys.exit(1)
PY

# c) reconcile against a settings.json holding foreign hooks: ours all land,
#    foreign survive untouched, and a second run is a byte-identical no-op
hook_cfg="$TMP/hookcfg"; mkdir -p "$hook_cfg/hooks"
cat > "$hook_cfg/settings.json" <<JSON
{"statusLine":{"command":"keep-me"},
 "autoCompactWindow":300000,
 "modelSettings":{"opus":{"autoCompactWindow":"auto","effortLevel":"high"},
                  "sonnet":{"autoCompactWindow":300000,"effortLevel":"medium"},
                  "haiku":{"effortLevel":"low"}},
 "hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"rtk hook claude"}]}],
          "SessionStart":[{"hooks":[{"type":"command","command":"$hook_cfg/hooks/foreign-tool.mjs"}]}]}}
JSON
(
  SCRIPT_DIR="$ROOT" CONFIG_DIR="$hook_cfg"
  export SCRIPT_DIR CONFIG_DIR
  log_and_print() { echo "$@"; }
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  ensure_rules_enforcement_hooks >/dev/null
  cp "$hook_cfg/settings.json" "$TMP/hooks-after1.json"
  ensure_rules_enforcement_hooks >/dev/null
) || fail "ensure_rules_enforcement_hooks errored"
cmp -s "$TMP/hooks-after1.json" "$hook_cfg/settings.json" \
  || fail "hook reconcile is not idempotent"
python3 - "$manifest" "$hook_cfg/settings.json" <<'PY' || fail "hook reconcile produced wrong settings.json"
import json, re, sys
from pathlib import Path
manifest, settings = Path(sys.argv[1]), Path(sys.argv[2])
d = json.loads(settings.read_text())
cmds = [x.get("command", "") for arr in d["hooks"].values() for g in arr for x in g.get("hooks", [])]
# Count on the full installed path, the same key ensure_rules_enforcement_hooks
# uses. A bare basename over-counts whenever one script's name is a substring of
# another's: "compact-gate" appears inside "precompact-gate.sh", so the CLI hook
# looked registered twice and a correct manifest failed this check.
hooks_dir = settings.parent / "hooks"
for h in json.loads(manifest.read_text())["hooks"]:
    needle = f"{hooks_dir}/{h['script']}"
    if sum(needle in c for c in cmds) != 1:
        print(f"{h['script']} not registered exactly once"); sys.exit(1)
if not any("rtk hook claude" == c for c in cmds): print("foreign rtk hook lost"); sys.exit(1)
if not any("foreign-tool.mjs" in c for c in cmds): print("foreign SessionStart hook lost"); sys.exit(1)
if d.get("statusLine", {}).get("command") != "keep-me": print("non-hook key clobbered"); sys.exit(1)

# A registered hook can still be inert. The compact gate is sized against
# autoCompactWindow, which lives in settings.json and not in any hook file, so
# shipping the hook without the option left every machine but the one it was
# tuned on compacting at the old point. Assert the option travels with the hook,
# and that the pair still satisfies the invariant it exists for: the gate's
# ceiling must sit ABOVE the compaction point, or the gate hits
# ceiling-reached on every call and allows compaction it was meant to defer.
want = json.loads(manifest.read_text()).get("settings", {})
if "autoCompactWindow" not in want:
    print("manifest no longer ships autoCompactWindow"); sys.exit(1)
for key, value in want.items():
    if d.get(key) != value:
        print(f"{key} not reconciled: {d.get(key)!r} != {value!r}"); sys.exit(1)
# Per-model overrides follow the manifest window; other per-model keys survive,
# and an entry without the key does not gain one.
ms = d.get("modelSettings", {})
if [ms[m].get("autoCompactWindow") for m in ("opus", "sonnet")] != [want["autoCompactWindow"]] * 2:
    print(f"per-model autoCompactWindow not reconciled: {ms}"); sys.exit(1)
if [ms[m].get("effortLevel") for m in ("opus", "sonnet", "haiku")] != ["high", "medium", "low"]:
    print(f"per-model effortLevel clobbered: {ms}"); sys.exit(1)
if "autoCompactWindow" in ms["haiku"]:
    print("per-model autoCompactWindow invented for haiku"); sys.exit(1)
ceilings = [int(m) for c in cmds for m in re.findall(r"COMPACT_HARD_CEILING=(\d+)", c)]
if len(ceilings) != 1: print(f"expected one compact ceiling, found {ceilings}"); sys.exit(1)
if ceilings[0] <= d["autoCompactWindow"]:
    print(f"ceiling {ceilings[0]} is not above compaction point {d['autoCompactWindow']}"); sys.exit(1)
PY

# d) cross-review regressions: a foreign command that merely MENTIONS one of our
#    basenames, and an entry for the test fixture, must both survive. Matching
#    "in our hooks dir" AND "mentions our basename" separately deleted both.
hk2="$TMP/hookcfg2"; mkdir -p "$hk2/hooks"
cat > "$hk2/settings.json" <<JSON
{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"node \\"$hk2/hooks/foreign-wrapper.mjs\\" --note bash-size-guard.js"}]}],
          "Stop":[{"hooks":[{"type":"command","command":"node \\"$hk2/hooks/test-pre-edit-gate.js\\""}]}]}}
JSON
(
  SCRIPT_DIR="$ROOT" CONFIG_DIR="$hk2"; export SCRIPT_DIR CONFIG_DIR
  log_and_print() { echo "$@"; }
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  ensure_rules_enforcement_hooks >/dev/null
)
grep -q 'foreign-wrapper.mjs'   "$hk2/settings.json" || fail "reconcile deleted a foreign hook"
grep -q 'test-pre-edit-gate.js' "$hk2/settings.json" || fail "reconcile pruned the test fixture entry"

echo "[8] managed-block assembly preserves user content"
# The defect this step exists to catch: global rule assembly used to be a
# truncating `> "$target"` over ~/.claude/CLAUDE.md, ~/.codex/AGENTS.md and
# ~/.gemini/GEMINI.md, so anything the user added there died on the next sync.
mb="$TMP/mb"; mkdir -p "$mb"
printf 'BODY v1\n' > "$mb/body1"
printf 'BODY v2\n' > "$mb/body2"
(
  SCRIPT_DIR="$ROOT"; export SCRIPT_DIR
  log_and_print() { echo "$@"; }
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true

  write_managed_block "$mb/t.md" "$mb/body1"
  cp "$mb/t.md" "$mb/snap1"
  write_managed_block "$mb/t.md" "$mb/body1"
  cmp -s "$mb/snap1" "$mb/t.md" || { echo "managed block not idempotent"; exit 1; }

  printf '\n## user note\nkeep this\n' >> "$mb/t.md"
  write_managed_block "$mb/t.md" "$mb/body2"
  grep -q 'keep this' "$mb/t.md" || { echo "user content outside markers destroyed"; exit 1; }
  grep -q 'BODY v2'   "$mb/t.md" || { echo "managed body not refreshed"; exit 1; }
  ! grep -q 'BODY v1' "$mb/t.md" || { echo "stale managed body left behind"; exit 1; }

  printf 'legacy user content\n' > "$mb/legacy.md"
  write_managed_block "$mb/legacy.md" "$mb/body1" >/dev/null
  ls "$mb"/legacy.md.bak.* >/dev/null 2>&1 || { echo "pre-marker file not backed up"; exit 1; }

  # A file carrying only one marker is malformed, not legacy. Adopting it moves
  # the visible content into a backup and leaves the live file holding just the
  # generated block, so refuse and keep it byte-identical instead.
  printf '# mine\n%s\nvisible to the user\n' "$OMA_BLOCK_BEGIN" > "$mb/half.md"
  cp "$mb/half.md" "$mb/half.before"
  rc=0; write_managed_block "$mb/half.md" "$mb/body2" >/dev/null || rc=$?
  cmp -s "$mb/half.before" "$mb/half.md" || { echo "half-marked file was rewritten"; exit 1; }

  # Refusing to write is right; refusing SILENTLY is what let a sync report
  # success with one CLI left on the previous rules. The status is the only
  # thing a caller can act on, so it is asserted here rather than assumed.
  #
  # `set -e` is suppressed inside this subshell — the whole `( ... )` is the
  # left operand of `|| fail` — so a bare call would swallow the status and
  # this check would pass no matter what the function returned. Capture it.
  [ "$rc" -eq 3 ] || { echo "half-marked refusal reported rc=$rc, want 3"; exit 1; }

  rc=0; write_managed_block "$mb/t.md" "$mb/body2" >/dev/null || rc=$?
  [ "$rc" -eq 0 ] || { echo "an up-to-date target reported rc=$rc, want 0"; exit 1; }

  # A body carrying a marker would make the next run split in the wrong place.
  printf 'x %s x\n' "$OMA_BLOCK_BEGIN" > "$mb/body-marked"
  rc=0; write_managed_block "$mb/fresh.md" "$mb/body-marked" >/dev/null || rc=$?
  [ "$rc" -eq 3 ] || { echo "marker-in-body refusal reported rc=$rc, want 3"; exit 1; }
) || fail "managed-block assembly regressed"

echo "[9] Obsidian work-journal (fake vault, never the real one)"
# Runs entirely against $TMP. The real vault is Syncthing-backed and holds the
# user's notes; a test must never be one typo away from writing into it.
jv="$TMP/vault"; mkdir -p "$jv"
OMA_VAULT="$TMP/no-such-vault" bash "$ROOT/scripts/journal.sh" add "x" >/dev/null 2>&1 \
  || fail "journal must fail open when the vault is absent"
OMA_VAULT="$jv" bash "$ROOT/scripts/journal.sh" add "first" --outcome "done" >/dev/null 2>&1
jf="$(OMA_VAULT="$jv" bash "$ROOT/scripts/journal.sh" path)"
test -f "$jf" || fail "journal file not created"
grep -q 'OMA-WORK-JOURNAL:BEGIN' "$jf" || fail "journal managed block missing"
printf '\n## user note\nkeep me\n' >> "$jf"
OMA_VAULT="$jv" bash "$ROOT/scripts/journal.sh" add "second" >/dev/null 2>&1
grep -q 'keep me' "$jf" || fail "journal clobbered user text outside its block"
[ "$(grep -c '^- ' "$jf")" = 2 ] || fail "journal did not accumulate entries"
# It must never touch the user's daily note folder.
test ! -d "$jv/Planner/Daily" || fail "journal wrote into the daily-note folder"

# An option given without a value used to spin forever: `shift 2` fails with one
# argument left, and nothing in that loop stops on error.
jrc=0
timeout 10 env OMA_VAULT="$jv" bash "$ROOT/scripts/journal.sh" add "s" --outcome >/dev/null 2>&1 || jrc=$?
[ "$jrc" -ne 124 ] || fail "journal hangs on an option with no value"

# Marker text inside a summary must stay inert, or every later entry lands
# outside the block where the next run cannot find it.
jv2="$TMP/vault2"; mkdir -p "$jv2"
OMA_VAULT="$jv2" bash "$ROOT/scripts/journal.sh" add 'evil <!-- OMA-WORK-JOURNAL:END --> tail' >/dev/null 2>&1
OMA_VAULT="$jv2" bash "$ROOT/scripts/journal.sh" add 'after' >/dev/null 2>&1
jf2="$(OMA_VAULT="$jv2" bash "$ROOT/scripts/journal.sh" path)"
[ "$(grep -cFx '<!-- OMA-WORK-JOURNAL:END -->' "$jf2")" = 1 ] \
  || fail "journal summary injected a second end marker"
[ "$(sed -n '/OMA-WORK-JOURNAL:BEGIN/,/^<!-- OMA-WORK-JOURNAL:END -->$/p' "$jf2" | grep -c '^- ')" = 2 ] \
  || fail "journal entries escaped the managed block"

# Appending is read-modify-write. Unserialized, concurrent callers dropped most
# of their entries — 2 of 12 survived when this was first measured.
jv3="$TMP/vault3"; mkdir -p "$jv3"
for i in 1 2 3 4 5 6 7 8; do
  OMA_VAULT="$jv3" bash "$ROOT/scripts/journal.sh" add "conc-$i" >/dev/null 2>&1 &
done
wait
jf3="$(OMA_VAULT="$jv3" bash "$ROOT/scripts/journal.sh" path)"
[ "$(grep -c '^- ' "$jf3")" = 8 ] || fail "concurrent journal writes lost entries"
# The lock must not live in the vault: a Syncthing-backed vault would replicate
# it to machines where it means nothing.
[ -z "$(find "$jv3" -name '*.lock' 2>/dev/null)" ] || fail "journal lock written inside the vault"

# [10] was the oma-lab experiment tools. The tool was removed: it was never
# requested, and the only sessions that ever drove it were the ones building it.
# The number is left as a gap so this reads as a deletion rather than a test
# someone dropped by accident.

echo "[11] Layer A rules reach every runtime, not just Claude"
# Cross-review caught this one: assemble_global_rules (lib/common.sh:713) feeds
# claude, codex AND antigravity from the same rules/*.md. The obvious way to
# shrink the resident file — move a rule module into an on-demand skill — is
# safe only if that skill ships to all three. Move it Claude-only and the other
# two silently lose the rule, with nothing failing to say so.
#
# The invariant is therefore parity, not size: every section heading in Layer A
# must be reachable from each runtime's global instruction file. Rewording a
# rule keeps this green; quietly dropping one for two of three CLIs does not.
#
# The baseline is checked in (tests/fixtures/layer-a-sections.txt) rather than
# derived from rules/*.md. Deriving it makes the check a tautology: emptying a
# module also empties the expectation, so the first version of this step passed
# its own negative control. Retiring a section now means editing the fixture on
# purpose.
#
# Both directions are asserted, because a checked-in baseline has its own way to
# rot. The first fixture held 11 of the 16 headings: it was generated with a
# bare `sort -u`, and under en_US.UTF-8 collation that considers several of these
# Korean headings equal and silently drops them. The check meant to catch that
# used the same pipeline, so it agreed. Comparison is done in python here for the
# same reason — this must not depend on the caller's locale.
ra="$TMP/rules-assemble"; mkdir -p "$ra"
(
  SCRIPT_DIR="$ROOT"; export SCRIPT_DIR
  CONFIG_DIR="$ra/claude"; CODEX_DIR="$ra/codex"; GEMINI_DIR="$ra/gemini"
  # log() appends to $LOG_FILE (lib/common.sh:15). Sourcing overrides any stub
  # defined here, so point the real variable at the sandbox instead — an empty
  # $LOG_FILE makes every log line a failed redirect, which under `set -e` kills
  # the assembly before it writes anything.
  LOG_FILE="$ra/sync.log"
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  assemble_global_rules >/dev/null 2>&1
) || { echo "assembly failed"; fail "Layer A rules are no longer CLI-agnostic"; }

python3 - "$ROOT" "$ra" <<'PY' || fail "Layer A rules are no longer CLI-agnostic"
import glob, os, sys
root, ra = sys.argv[1], sys.argv[2]

fixture = [l.rstrip("\n") for l in
           open(os.path.join(root, "tests/fixtures/layer-a-sections.txt"), encoding="utf-8")
           if l.startswith("## ")]
current = {l.rstrip("\n") for p in sorted(glob.glob(os.path.join(root, "rules/*.md")))
           for l in open(p, encoding="utf-8") if l.startswith("## ")}

bad = False
# 1. the baseline must still cover Layer A — a new section that never reaches the
#    fixture is a rule nothing will ever check
for h in sorted(current - set(fixture)):
    print(f"heading absent from the fixture baseline: {h}"); bad = True

# 2. every baseline heading must be reachable from all three runtimes
for target in ("claude/CLAUDE.md", "codex/AGENTS.md", "gemini/GEMINI.md"):
    path = os.path.join(ra, target)
    if not os.path.isfile(path):
        print(f"not assembled: {target}"); bad = True; continue
    body = open(path, encoding="utf-8").read().split("\n")
    for h in fixture:
        if h not in body:
            print(f"Layer A heading missing from {os.path.basename(target)}: {h}"); bad = True
sys.exit(1 if bad else 0)
PY

echo "[11b] a partial assembly is reported, not silently survived"
# Step [11] proves the rules REACH all three runtimes; it cannot prove they are
# CURRENT there. It assembles into an empty sandbox every time, so the one thing
# it can never observe is the production failure: a target that already exists,
# is skipped this run, and keeps serving the previous rules. Reproduced before
# the fix — sync returned 0, printed [OK] for the two it wrote, and the third
# CLI stayed on stale text with nothing to say so.
#
# Body-only drift is the case that matters. Headings are what step [11] checks,
# so a divergence that moves no heading is exactly the one already covered
# nowhere.
pa="$TMP/partial"; mkdir -p "$pa/src"
cp -r "$ROOT/rules" "$ROOT/runtimes" "$ROOT/lib" "$pa/src/"

pa_assemble() {
  ( SCRIPT_DIR="$pa/src"; export SCRIPT_DIR
    CONFIG_DIR="$pa/claude"; CODEX_DIR="$pa/codex"; GEMINI_DIR="$pa/gemini"
    LOG_FILE="$pa/sync.log"
    # shellcheck disable=SC1091
    source "$pa/src/lib/common.sh" 2>/dev/null || true
    # Kept, not discarded. A nonzero status only says something went wrong; the
    # operator's next move depends on WHICH runtime is behind, and a bare
    # `return 1` satisfies an rc-only assertion while saying nothing at all.
    assemble_global_rules > "$pa/out.txt" 2>&1 )
}

rc=0; pa_assemble || rc=$?
[ "$rc" -eq 0 ] || fail "[11b] a complete assembly must report success (got $rc)"

# Change a rule's BODY only, and drop one runtime's Layer B.
printf '\nSENTINEL-BODY-DRIFT\n' >> "$pa/src/rules/00-core.md"
mv "$pa/src/runtimes/antigravity/tools.md" "$pa/src/tools.md.parked"
rc=0; pa_assemble || rc=$?
[ "$rc" -ne 0 ] || fail "[11b] a partial assembly reported success — the drift is silent again"

# A nonzero status alone leaves the operator with nowhere to go. Cross-review's
# point: swap the whole branch for a bare `return 1` and every assertion above
# still passes, while the one fact worth having — which runtime is behind —
# disappears. So assert the diagnostic, and assert it does NOT indict the two
# runtimes that are current, or "name the stale CLI" degrades into "name all
# three", which is the same as naming none.
grep -q 'not updated:.*antigravity' "$pa/out.txt" \
  || fail "[11b] the failure did not name the runtime that stayed behind"
! grep -q 'not updated:.*claude' "$pa/out.txt" \
  || fail "[11b] the failure indicted a runtime that was actually updated"

# and the failure named a target that is genuinely behind, not a guess
grep -q 'SENTINEL-BODY-DRIFT' "$pa/claude/CLAUDE.md" \
  || fail "[11b] the runtimes that were written did not get the change"
! grep -q 'SENTINEL-BODY-DRIFT' "$pa/gemini/GEMINI.md" \
  || fail "[11b] fixture is wrong: the skipped runtime received the change anyway"

# Negative control. Without this the check above passes for a function that
# fails unconditionally, which would be worse than the bug it replaced.
mv "$pa/src/tools.md.parked" "$pa/src/runtimes/antigravity/tools.md"
rc=0; pa_assemble || rc=$?
[ "$rc" -eq 0 ] || fail "[11b] a repaired tree still reports failure (got $rc)"
grep -q 'SENTINEL-BODY-DRIFT' "$pa/gemini/GEMINI.md" \
  || fail "[11b] the repaired run did not catch the skipped runtime up"

echo "[12] NPM_USER_ENV survives the bash -c it is built for"
# Cross-review's sharpest remaining point: nothing in this suite touches the
# sync paths that decide WHERE a global npm install lands. NPM_USER_ENV carries
# quotes on purpose (lib/common.sh), and shellcheck is silenced about them
# because run_with_timeout evaluates the string through `bash -c`. If that
# contract ever breaks, npm falls back to the system prefix and installs land
# outside $HOME — the failure is silent and needs root to undo.
#
# So pin the contract rather than the implementation: build the prefix under a
# hostile HOME and assert the value arrives intact on the far side of a real
# `bash -c`. Both shapes are checked. A space is the case the quoting was
# written for; a single quote is the case it originally got wrong, closing the
# quoted string early and leaving the rest of the path to be parsed as code.
for np_leaf in "np dir" "np'q dir"; do
np="$TMP/$np_leaf"; mkdir -p "$np"
(
  HOME="$np"; export HOME
  LOG_FILE="$TMP/np.log"
  SCRIPT_DIR="$ROOT"; export SCRIPT_DIR
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  ensure_user_npm_prefix >/dev/null 2>&1

  case "$USER_NPM_PREFIX" in
    "$np"/*) ;;
    *) echo "prefix escaped HOME: $USER_NPM_PREFIX"; exit 1 ;;
  esac
  got="$(bash -c "$NPM_USER_ENV printenv npm_config_prefix")" || {
    echo "NPM_USER_ENV is not bash -c safe: $NPM_USER_ENV"; exit 1; }
  [ "$got" = "$USER_NPM_PREFIX" ] || {
    echo "prefix mangled through bash -c: got '$got' want '$USER_NPM_PREFIX'"; exit 1; }
  [ -d "$USER_NPM_PREFIX/bin" ] && [ -d "$USER_NPM_PREFIX/lib" ] || {
    echo "prefix dirs not created"; exit 1; }
) || fail "NPM_USER_ENV no longer delivers the prefix it promises (HOME=$np_leaf)"
done

# [13] A download that never happened must not read as a successful install.
# `curl ... | bash` hides a failed fetch: curl exits nonzero and writes nothing,
# bash reads empty stdin and exits 0, and the pipeline reports success. The
# caller then blames PATH shadowing for a package that was never downloaded.
# Stubbed curl, so this asserts the shell contract without touching the network.
pf="$TMP/pipefail"; mkdir -p "$pf/bin"
cat > "$pf/bin/curl" <<'STUB'
#!/usr/bin/env bash
echo "curl: (7) Failed to connect" >&2
exit 7
STUB
chmod +x "$pf/bin/curl"
(
  PATH="$pf/bin:$PATH"; export PATH
  SCRIPT_DIR="$ROOT"; export SCRIPT_DIR
  LOG_FILE="$pf/log"; STEP_TIMEOUT=20
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true

  if run_with_timeout "pipefail probe" \
       "set -o pipefail; curl -fsSL http://example.invalid/i.sh | bash" >/dev/null 2>&1
  then
    echo "a failed download still reports success"; exit 1
  fi
) || fail "curl|bash install no longer propagates a failed fetch"

# The installer this protects must keep both guards; either one alone leaks.
grep -q 'set -o pipefail; \$NPM_USER_ENV curl -fsSL' "$ROOT/lib/sync/external-tools.sh" \
  || fail "codex-gemini-mcp install lost its pipefail/curl -f guard"

echo "[16] every installed hook actually runs"
# `node --check` and `bash -n` prove a hook PARSES. They say nothing about
# whether it runs: a bad require, a missing helper, a wrong path all pass every
# gate we had and then the hook dies on first invocation. Reproduced with a
# `require('module-that-does-not-exist')` in a Stop hook — node --check
# OK, doctor OK (file exists, registered), check.sh PASS, hook exit 1 and the
# gate silently stops enforcing.
#
# So drive each manifest hook the way Claude Code will, with a payload shaped
# like the real one, and require it to survive. Allowed exits are 0 and 2 only:
# 2 is a real decision (block), while a crashing interpreter gives 1 and a
# missing command gives 127.
hp="$TMP/hookprobe"; mkdir -p "$hp/home" "$hp/cwd"; : > "$hp/transcript.jsonl"
python3 - "$ROOT/runtimes/claude/hooks/manifest.json" > "$TMP/hooks.tsv" <<'PYEOF'
import json, sys
# \x1f, not tab: tab is IFS whitespace, so `read` collapses consecutive tabs and
# an empty matcher silently shifts every later field left. That is not
# hypothetical — it shipped in the first version of this step, and four hooks
# (the ones with no matcher) ran `bash -c ""` and passed. A mutation that
# should have killed the step survived it.
for h in json.loads(open(sys.argv[1]).read())["hooks"]:
    print("\x1f".join([h["event"], h["script"], h.get("matcher") or "",
                       h.get("run") or 'node "{path}"']))
PYEOF
[ -s "$TMP/hooks.tsv" ] || fail "hook manifest produced no entries to smoke"
smoked=0
while IFS=$'\x1f' read -r event script matcher template; do
  tool="${matcher%%|*}"
  [ -n "$template" ] || fail "$event:$script has no command template — the manifest table was misparsed"
  case "$event" in
    UserPromptSubmit) body='"prompt":"probe"' ;;
    PreToolUse)       body="\"tool_name\":\"$tool\",\"tool_input\":{},\"tool_use_id\":\"t\"" ;;
    PostToolUseFailure)
                      body="\"tool_name\":\"$tool\",\"tool_input\":{\"command\":\"probe\"},\"tool_use_id\":\"t\",\"error\":\"boom\",\"is_interrupt\":false" ;;
    Stop|SubagentStop) body='"stop_hook_active":false' ;;
    PreCompact)       body="\"trigger\":\"${tool:-auto}\",\"custom_instructions\":\"\"" ;;
    SessionEnd)       body='"reason":"clear"' ;;
    *)                body='"probe":true' ;;
  esac
  payload="{\"session_id\":\"smoke\",\"transcript_path\":\"$hp/transcript.jsonl\",\"cwd\":\"$hp/cwd\",\"hook_event_name\":\"$event\",$body}"
  cmd="${template//\{path\}/$ROOT/runtimes/claude/hooks/$script}"
  # HOME and COMPACT_GATE_DIR are redirected because the compact hooks keep
  # their markers under $HOME/.claude/compact-gate — running them unsandboxed
  # would clear a live session's busy marker or spend its defer budget.
  set +e
  printf '%s' "$payload" | (cd "$hp/cwd" && timeout 20 env HOME="$hp/home" \
    COMPACT_GATE_DIR="$hp/home/gate" bash -c "$cmd") \
    >"$TMP/hook.out" 2>"$TMP/hook.err"
  rc=$?
  set -e
  case "$rc" in
    0|2) ;;
    *) echo "--- stderr ---"; sed 's/^/    /' "$TMP/hook.err" >&2
       echo "--- stdout ---"; sed 's/^/    /' "$TMP/hook.out" >&2
       fail "$event:$script exited $rc — a hook that cannot run is a gate that is off" ;;
  esac
  # Deliberately no assertion on the shape of $out here. Every hook is silent
  # under a nothing-to-say payload, so a stdout check in this loop is one no
  # mutation can kill — and PreCompact's stdout is compact instructions, not
  # JSON, so "must be JSON" is wrong besides. Output shape is asserted where it
  # can actually be provoked — runtimes/claude/hooks/test-pre-edit-gate.js
  # drives payloads that force a decision.
  smoked=$((smoked+1))
done < "$TMP/hooks.tsv"
# A loop that ran fewer times than there are hooks passes for the wrong reason.
want_hooks="$(wc -l < "$TMP/hooks.tsv")"
[ "$smoked" -eq "$want_hooks" ] \
  || fail "smoked $smoked hooks but the manifest lists $want_hooks"

echo "[17] project style is decided by ML use, not by ML being mentioned"
# apply-project-template.sh feeds this answer straight into which managed block it
# writes, so a false `ml` installs ML rules into a repo with no model in it. That
# was live: over 9 real repos the old rules answered `ml` for all 9, including
# this shell harness (setup.sh names `jaxtyping`; `jax` is a substring) and
# PROject/data_utils (two commented-out `#import torch` lines).
#
# The negative fixtures are the point. `commented`, `keyword-list` and
# `mention-doc` each reproduce one of the false positives, so widening the match
# back to a bare substring fails this test rather than silently passing.
sfx="$TMP/style-fixtures"
mkdir -p "$sfx"/{manifest-only,import-only,commented,mention-doc,keyword-list,entrypoint,generic-config,empty}
printf 'numpy\ntorch==2.1.0\n'              > "$sfx/manifest-only/requirements.txt"
printf 'import os\nimport torch\n'          > "$sfx/import-only/a.py"
printf '#import torch\n#import torch.nn\n'  > "$sfx/commented/a.py"
printf '| Type Hints | jaxtyping |\n'       > "$sfx/mention-doc/setup.sh"
printf 'KEYWORDS = [\n    "torch",\n]\n'    > "$sfx/keyword-list/a.py"
: > "$sfx/entrypoint/train.py"
mkdir -p "$sfx/generic-config/configs"; : > "$sfx/generic-config/config.yaml"

# Run each case twice: once as the user has it, once with a PATH that has no rg,
# because the two branches are separate implementations of the same rule and only
# one of them was ever exercised here.
for case in manifest-only:ml import-only:ml commented:general mention-doc:general \
            keyword-list:general entrypoint:ml generic-config:general empty:general; do
  want="${case##*:}"
  got="$(bash "$ROOT/scripts/detect-project-style.sh" "$sfx/${case%%:*}")"
  [ "$got" = "$want" ] || fail "[17] ${case%%:*}: expected $want, got $got"
  got="$(env PATH=/usr/bin:/bin bash "$ROOT/scripts/detect-project-style.sh" "$sfx/${case%%:*}")"
  [ "$got" = "$want" ] || fail "[17] ${case%%:*} (no rg): expected $want, got $got"
done

echo "[18] switching base style replaces its rules instead of stacking them"
# block_content inlines the whole template rather than a pointer, so a leftover
# block is a second complete rule set. Reproduced before the fix: general then ml
# on one directory left a 151-line CLAUDE.md carrying both.
blocks_in() { grep -o 'cc-bootstrap:[a-z]*:begin' "$1" | sed 's/cc-bootstrap://;s/:begin//' | sort | tr '\n' ' '; }
apt="$ROOT/scripts/apply-project-template.sh"

t18="$TMP/style-switch"; mkdir -p "$t18"
"$apt" general "$t18" >/dev/null
"$apt" ml "$t18" >/dev/null
got="$(blocks_in "$t18/CLAUDE.md")"
[ "$got" = "ml " ] || fail "[18] general->ml left blocks: $got"

# Re-applying must not churn the file, or every scaffold run shows as a diff.
before="$(md5sum < "$t18/CLAUDE.md")"
"$apt" ml "$t18" >/dev/null
[ "$before" = "$(md5sum < "$t18/CLAUDE.md")" ] || fail "[18] re-applying ml rewrote the file"

# The other direction, and the reason BASE_STYLES excludes slurm: slurm is an
# additive block. Adding Slurm rules is not a request to delete the base rules,
# and switching the base style is not a request to delete the Slurm rules.
t18b="$TMP/style-additive"; mkdir -p "$t18b"
"$apt" general "$t18b" >/dev/null
"$apt" slurm "$t18b" >/dev/null
got="$(blocks_in "$t18b/CLAUDE.md")"
[ "$got" = "general slurm " ] || fail "[18] slurm alone disturbed the base style: $got"
"$apt" ml "$t18b" >/dev/null
got="$(blocks_in "$t18b/CLAUDE.md")"
[ "$got" = "ml slurm " ] || fail "[18] switching base style dropped the slurm block: $got"

echo "[19] a registration pointing at the wrong program is drift, not 'already registered'"
# Reproduced on this machine: serena sat in `claude mcp list` under the right
# name for months while pointing at a different build of serena than the one
# setup.sh installs. add_mcp compared env and never the command, so every sync
# said "OK — already registered" and the server never started. The two builds do
# not share a config schema (HEAD writes `language_servers:` into
# .serena/project.yml, the pinned release reads `languages:` and raises
# KeyError), so "some serena is registered" was not the same as "serena works".
# shellcheck disable=SC1091
. "$ROOT/lib/sync/plugins-mcp.sh"

t19="$TMP/mcp-registry"; mkdir -p "$t19"
cat > "$t19/.claude.json" <<'JSON'
{
  "mcpServers": {
    "serena": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/oraios/serena", "serena", "start-mcp-server"],
      "env": {"PATH": "/nowhere", "KEEP_ME": "yes"}
    },
    "codex-mcp": {
      "command": "codex-mcp",
      "args": [],
      "env": {"PATH": "/nowhere", "MCP_CODEX_DEFAULT_MODEL": "gpt-5.5"}
    },
    "supermemory": {"command": "npx", "args": ["-y", "supermemory-mcp"]}
  }
}
JSON
CANON="claude mcp add -s user serena -e PATH=/bin -- serena start-mcp-server --context claude-code --open-web-dashboard false"

# The whole point: same name, different program.
HOME="$t19" mcp_cmdline_drift serena "$CANON" \
  || fail "[19] a serena registered as uvx-from-git read as up to date against the release command"

# ...and the reason must name both sides, or the log cannot be acted on.
got="$(HOME="$t19" bash -c '. "'"$ROOT"'/lib/sync/plugins-mcp.sh"; mcp_cmdline_drift serena "'"$CANON"'"; printf "%s|%s" "$MCP_DRIFT_HAVE" "$MCP_DRIFT_WANT"')"
case "$got" in
  "uvx --from git+https://github.com/oraios/serena serena start-mcp-server|serena start-mcp-server --context claude-code --open-web-dashboard false") ;;
  *) fail "[19] drift reported the wrong pair: $got" ;;
esac

# No false positives, or every sync tears down and re-registers a healthy entry.
HOME="$t19" mcp_cmdline_drift codex-mcp "claude mcp add -s user codex-mcp -e PATH=/bin -- codex-mcp" \
  && fail "[19] an entry that already matches was reported as drifted"

# An http/sse registration has no `--` and therefore no command line to compare.
# The fixture is the case that makes this load-bearing: supermemory carries a
# leftover stdio command from when it was registered that way, so without the
# `--` guard the whole `claude mcp add --transport http …` string gets compared
# against `npx -y supermemory-mcp`, drift is declared on every sync, and the
# entry is torn down and rebuilt forever. Comparing transports is not something
# this function claims to do.
HOME="$t19" mcp_cmdline_drift supermemory "claude mcp add -s user --transport http supermemory https://mcp.supermemory.ai/mcp" \
  && fail "[19] an http registration was compared against a stdio command line"

# A name we do not own at user scope (project-scope .mcp.json entries) is not ours to move.
HOME="$t19" mcp_cmdline_drift context7 "claude mcp add -s user context7 -- context7-server" \
  && fail "[19] claimed drift on a name absent from the user registry"

# Re-registration must carry the user's own env across, minus keys the canonical
# command already sets — otherwise repairing a command silently drops config, or
# reinstates a stale value by appending it after ours.
got="$(HOME="$t19" mcp_user_field serena env | tr '\n' ' ')"
[ "$got" = "KEEP_ME=yes " ] || fail "[19] env view returned '$got' (want KEEP_ME only; PATH has its own check)"
got="$(HOME="$t19" mcp_user_field codex-mcp env | tr '\n' ' ')"
[ "$got" = "MCP_CODEX_DEFAULT_MODEL=gpt-5.5 " ] || fail "[19] env view lost a preserved key: $got"

# The baked PATH has to be read from the registry too. add_mcp took it from
# `claude mcp get`, which in a directory whose .mcp.json names the same server
# reports "Scope: Project config" and prints no env lines at all — so the PATH
# comparison saw <unset> forever and re-registered serena on every single sync.
# Measured on this machine before the fix.
got="$(HOME="$t19" mcp_user_field serena path)"
[ "$got" = "/nowhere" ] || fail "[19] PATH view returned '$got' instead of the registered value"
got="$(HOME="$t19" mcp_user_field context7 path)"
[ -z "$got" ] || fail "[19] PATH view invented a value for a name we do not own: $got"
# Registered, but with no baked PATH. Reporting anything here would mean the
# comparison is against a value nobody wrote, and the entry gets rebuilt forever.
got="$(HOME="$t19" mcp_user_field supermemory path)"
[ -z "$got" ] || fail "[19] PATH view reported '$got' for an entry that bakes no PATH"

# The bug this fixes was two provisioning paths for one tool. setup.sh installs
# the pinned release and oma's .mcp.json runs `serena` off PATH, so sync must
# register that same binary — and must guard on it, so a missing install SKIPs
# instead of registering an entry that can never start.
serena_line="$(grep -A2 'add_mcp "serena"' "$ROOT/lib/sync/plugins-mcp.sh" | tr '\n' ' ')"
case "$serena_line" in
  *"uvx"*|*"git+"*) fail "[19] sync registers serena from git HEAD again — that is the second build" ;;
esac
# Quoted "serena" appears exactly twice when the guard is present — once as the
# name, once as the binary argument. The command string spells the binary
# unquoted, so this counts the guard and not the command.
guards="$(printf '%s' "$serena_line" | grep -o '"serena"' | wc -l)"
[ "$guards" -eq 2 ] || fail "[19] serena registered with no binary guard (found $guards quoted names)"

echo "[20] the codex runtime dep check runs where tomllib does not exist"
# This machine is python 3.10, so the check imported tomllib, printed [SKIP] and
# emitted __WARN__0 — the same zero warnings a clean pass emits. The entire
# runtime-dependency class had therefore never run here while doctor reported
# health. The fallback parser only helps if it reads this file correctly, and
# the file is full of traps: [mcp_servers.context-mode.tools.ctx_search] carries
# its own `command`, and a `.tools.` table must never be read as `.env.`.
t20="$TMP/codex-toml"; mkdir -p "$t20"
cat > "$t20/config.toml" <<'TOML'
# leading comment
model = "gpt-5.5"

[mcp_servers.serena]
command = "/home/byun/.local/bin/serena"
args = ["start-mcp-server"]

[mcp_servers.serena.env]
PATH = "/opt/bin:/usr/bin"

[mcp_servers.context-mode]
command = "context-mode"

[mcp_servers.context-mode.env]
PATH = "/ctx/bin"

[mcp_servers.context-mode.tools.ctx_search]
command = "SHOULD-NOT-BE-READ"
PATH = "/should/not/be/read"

[other_section]
command = "also-not-a-server"
TOML

got="$(python3 - "$ROOT/lib/doctor/agent-mcp.sh" "$t20/config.toml" <<'PY'
import json, re, sys
src = open(sys.argv[1], encoding="utf-8").read()
body = re.search(r"\ndef load_min\(path\):.*?\n    return servers\n", src, re.S)
if not body:
    print("PARSER-NOT-FOUND"); raise SystemExit(0)
ns = {"re": re}
exec(body.group(0), ns)
print(json.dumps(ns["load_min"](sys.argv[2]), sort_keys=True))
PY
)"
want='{"context-mode": {"command": "context-mode", "env": {"PATH": "/ctx/bin"}}, "serena": {"command": "/home/byun/.local/bin/serena", "env": {"PATH": "/opt/bin:/usr/bin"}}}'
[ "$got" = "$want" ] || fail "[20] minimal TOML parser returned:
  $got
want:
  $want"

# A config whose servers the parser cannot read must say so. Reporting nothing
# is what made the missing tomllib invisible in the first place.
cat > "$t20/quoted.toml" <<'TOML'
["mcp_servers"."serena"]
command = "serena"
TOML
got="$(python3 - "$ROOT/lib/doctor/agent-mcp.sh" "$t20/quoted.toml" <<'PY'
import re, sys
src = open(sys.argv[1], encoding="utf-8").read()
body = re.search(r"\ndef load_min\(path\):.*?\n    return servers\n", src, re.S)
ns = {"re": re}
exec(body.group(0), ns)
raw = open(sys.argv[2], encoding="utf-8").read()
served = ns["load_min"](sys.argv[2])
present = re.search(r'^\s*\[\s*"?mcp_servers"?\s*\.', raw, re.M) is not None
print("unread" if (not served and present) else "silent")
PY
)"
[ "$got" = "unread" ] || fail "[20] a config the parser cannot read was reported as having no servers"

echo "[21] doctor says WHY an MCP server is missing, and only when it can tell"
# `[MISS] serena` on its own points at the wrong repair — the entry was present
# and named correctly, it just pointed at a program that could not start. The
# reason logic shipped without a test, so nothing held it to the distinction it
# exists to make: a command that cannot resolve is diagnosable from the registry
# alone, while an http server being down is an auth or network answer doctor
# must not guess at.
t21="$TMP/mcp-reason"; mkdir -p "$t21/bin"
printf '#!/bin/sh\n' > "$t21/bin/found-mcp"; chmod +x "$t21/bin/found-mcp"
printf '#!/bin/sh\n' > "$t21/bin/abs-mcp";   chmod +x "$t21/bin/abs-mcp"
printf 'not executable\n' > "$t21/bin/no-exec-mcp"

# Extract the reason logic from the doctor source rather than restating it, so a
# change there is a change here.
awk '/<< .PYEOF.$/{n++; if (n==1) {grab=1; next}} grab && /^PYEOF$/{exit} grab' \
  "$ROOT/lib/doctor/claude.sh" > "$t21/reason.py"
[ -s "$t21/reason.py" ] || fail "[21] could not extract the reason logic from lib/doctor/claude.sh"

cat > "$t21/registry.json" <<JSON
{
  "mcpServers": {
    "bare-missing":   {"command": "definitely-not-installed-xyz"},
    "baked-missing":  {"command": "definitely-not-installed-xyz", "env": {"PATH": "$t21/bin"}},
    "baked-found":    {"command": "found-mcp", "env": {"PATH": "$t21/bin"}},
    "abs-missing":    {"command": "$t21/bin/does-not-exist"},
    "abs-found":      {"command": "$t21/bin/abs-mcp"},
    "abs-not-exec":   {"command": "$t21/bin/no-exec-mcp"},
    "remote-http":    {"type": "http", "url": "https://example.invalid/mcp"},
    "remote-sse":     {"type": "sse", "command": "irrelevant", "url": "https://example.invalid/sse"}
  }
}
JSON

# Absolute interpreter, emptied PATH: the point is what the CHECKED entries can
# resolve, and leaving the test runner's PATH in place would let `bare-missing`
# accidentally find something.
py3="$(command -v python3)"
out="$(PATH="/nonexistent" "$py3" "$t21/reason.py" "$t21/registry.json" 2>&1)"
named="$(printf '%s\n' "$out" | cut -f1 | sort | tr '\n' ' ')"
[ "$named" = "abs-missing abs-not-exec baked-missing bare-missing " ] \
  || fail "[21] reasons were reported for: $named"

# The two PATH kinds must not be described interchangeably — they point at
# different repairs (install it, vs. re-run sync so the entry bakes a PATH).
printf '%s\n' "$out" | grep -q '^bare-missing	.*inherited PATH' \
  || fail "[21] a command with no baked PATH was not blamed on the inherited PATH"
printf '%s\n' "$out" | grep -q '^baked-missing	.*baked PATH' \
  || fail "[21] a command with a baked PATH was not blamed on that PATH"

echo "[22] the pre-push gate blocks a bad push and never eats someone else's hook"
# Opt-in by design, so sync does not install it — which means nothing else would
# notice if it stopped working. The properties worth holding are the ones that
# make it either useless or destructive: it must actually fail the push, it must
# fail rather than wave the push through when its own gate script is gone, and it
# must not silently replace a pre-push hook someone else wrote.
ih="$ROOT/scripts/install-hooks.sh"
t22="$TMP/hookrepo"; mkdir -p "$t22/scripts"
git -C "$t22" init -q .
git -C "$t22" config user.email t@t; git -C "$t22" config user.name t
gate="$t22/scripts/check.sh"
printf '#!/usr/bin/env bash\nexit 0\n' > "$gate"; chmod +x "$gate"
hook="$t22/.git/hooks/pre-push"

( cd "$t22" && bash "$ih" >/dev/null ) || fail "[22] install failed"
[ -x "$hook" ] || fail "[22] no executable pre-push hook was installed"

# Idempotent: running it twice must not stack or duplicate anything.
before="$(md5sum < "$hook")"
( cd "$t22" && bash "$ih" >/dev/null ) || fail "[22] reinstall failed"
[ "$before" = "$(md5sum < "$hook")" ] || fail "[22] reinstalling rewrote the hook differently"

# The whole point: a failing gate stops the push.
printf '#!/usr/bin/env bash\nexit 3\n' > "$gate"
( cd "$t22" && bash "$hook" </dev/null >/dev/null 2>&1 ) && fail "[22] the hook passed while check.sh failed"
printf '#!/usr/bin/env bash\nexit 0\n' > "$gate"
( cd "$t22" && bash "$hook" </dev/null >/dev/null 2>&1 ) || fail "[22] the hook failed on a clean gate"

# Fail closed. A gate whose script vanished must not report the same success a
# clean run reports — that is the shape of every false-green in this repo.
mv "$gate" "$gate.away"
( cd "$t22" && bash "$hook" </dev/null >/dev/null 2>&1 ) && fail "[22] a missing check.sh let the push through"
mv "$gate.away" "$gate"

# Someone else's hook is not ours to delete.
( cd "$t22" && bash "$ih" --uninstall >/dev/null ) || fail "[22] uninstall failed"
[ -e "$hook" ] && fail "[22] uninstall left our hook in place"
printf '#!/bin/sh\necho theirs\n' > "$hook"; chmod +x "$hook"
( cd "$t22" && bash "$ih" >/dev/null 2>&1 ) && fail "[22] a foreign pre-push hook was replaced without --force"
grep -q theirs "$hook" || fail "[22] a foreign hook was modified by a refused install"
( cd "$t22" && bash "$ih" --uninstall >/dev/null 2>&1 ) && fail "[22] uninstall removed a hook it did not write"
grep -q theirs "$hook" || fail "[22] uninstall damaged a foreign hook"
( cd "$t22" && bash "$ih" --force >/dev/null ) || fail "[22] --force install failed"
grep -q theirs "$hook.pre-oma" || fail "[22] --force did not preserve the foreign hook"

echo "[23] a managed MCP entry pointing at the wrong build is repointed, in every runtime"
# The Claude and Codex registrations were repointed off upstream HEAD, and serena
# broke again on the next restart anyway: agy's shared config still named
# `uvx --from git+…`, because this step skipped on the NAME being present and
# never compared the spec. agy starts that entry in whatever directory
# antigravity runs from, and HEAD writes .serena/project.yml as
# `language_servers:`, which the pinned release cannot load. Proven by control:
# with the file at `languages:`, running the release left it alone and running
# the HEAD command flipped it.
t23="$TMP/mcp-runtimes"; mkdir -p "$t23/codex" "$t23/gemini/config"
# No `$` anchor: this heredoc line carries a trailing pipe (`| sed ...`), unlike
# the ones in lib/doctor. Anchoring silently extracted nothing.
awk '/<< .PYEOF./{n++; if (n==1) {grab=1; next}} grab && /^PYEOF$/{exit} grab' \
  "$ROOT/lib/sync/frameworks.sh" > "$t23/register.py"
[ -s "$t23/register.py" ] || fail "[23] could not extract the registration step from lib/sync/frameworks.sh"

cat > "$t23/codex/config.toml" <<'TOML'
[mcp_servers.serena]
command = "/home/byun/.local/bin/uvx"
args = ["--from", "git+https://github.com/oraios/serena", "serena", "start-mcp-server"]

[mcp_servers.serena.env]
PATH = "/opt/bin"
TOML
cat > "$t23/gemini/config/mcp_config.json" <<'JSON'
{
  "mcpServers": {
    "serena": {"command": "uvx", "args": ["--from", "git+https://github.com/oraios/serena", "serena", "start-mcp-server"]},
    "someone-elses": {"command": "their-server", "args": ["--keep-me"]}
  }
}
JSON

python3 "$t23/register.py" "$t23/codex" "$t23/gemini" >/dev/null 2>&1 \
  || fail "[23] the registration step failed on the fixture"

got="$(python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))["mcpServers"]
print(json.dumps(d["serena"], sort_keys=True))
' "$t23/gemini/config/mcp_config.json")"
[ "$got" = '{"args": ["start-mcp-server"], "command": "serena"}' ] \
  || fail "[23] agy config still names the wrong build: $got"

# Someone else's entry is not ours to rewrite — only the names we manage are.
got="$(python3 -c '
import json, sys
print(json.dumps(json.load(open(sys.argv[1]))["mcpServers"].get("someone-elses"), sort_keys=True))
' "$t23/gemini/config/mcp_config.json")"
[ "$got" = '{"args": ["--keep-me"], "command": "their-server"}' ] \
  || fail "[23] a third-party entry was rewritten: $got"

# Codex is the same defect in TOML form: the section existed, so it was left.
grep -q 'command = "serena"' "$t23/codex/config.toml" \
  || fail "[23] codex config.toml still points at uvx/git HEAD"
grep -q 'git+' "$t23/codex/config.toml" \
  && fail "[23] codex config.toml still carries a git+ argument"

# Idempotent, and it says which of the two happened. This step collected its
# changes into a list it never printed, so a repoint left no trace in sync output.
out="$(python3 "$t23/register.py" "$t23/codex" "$t23/gemini" 2>&1)"
printf '%s\n' "$out" | grep -q 'Antigravity: managed MCP entries already canonical' \
  || fail "[23] a second run did not report the config as already canonical: $out"

echo "[24] a project config written by a different serena is named, not left to the next restart"
# serena resolved, the binary existed, and the server still died before the
# handshake: .serena/project.yml had been written by upstream HEAD, which spells
# the field `language_servers:` where the pinned release requires `languages:`.
# doctor printed `[MISS] serena` with no reason attached, because the reason
# logic asks whether the COMMAND resolves — and it did. Repointing the three
# registrations removed the cause; missing one of them again is silent until
# someone restarts, which is how this was found the first time.
t24="$TMP/serena-schema"; mkdir -p "$t24/bin" "$t24/dead" "$t24/other"
# Extracted, not restated: a copy of the logic keeps passing after the original
# changes. The block is self-contained between its first assignment and the `fi`
# that closes it — the nested ones are indented deeper.
awk '/^  _sr_bin="/{grab=1} grab; grab && /^  fi$/{exit}' \
  "$ROOT/lib/doctor/agent-mcp.sh" > "$t24/check.sh"
grep -q 'serena-schema.py' "$t24/check.sh" \
  || fail "[24] could not extract the serena schema check from lib/doctor/agent-mcp.sh"

# --- layer 1: the verdict logic, driven through a stand-in serena module ------
# lib/doctor/serena-schema.py asks the INSTALLED build two things: which fields
# have no default, and what the file loads to. Both are faked here so the test
# does not need serena installed, and so a build that demands a DIFFERENT field
# can be shown to change the verdict on the same file — that is the property
# that keeps the required list from drifting back into a hardcoded one.
# The fake returns the dict straight from JSON: the python under test consumes a
# loader's output, not YAML text, so JSON exercises exactly the same path.
mk_fake_serena() { # mk_fake_serena <dir> <required-fields...>
  local d="$1"; shift
  mkdir -p "$d/serena/config"
  : > "$d/serena/__init__.py"
  : > "$d/serena/config/__init__.py"
  {
    printf 'import json\n'
    printf 'class ProjectConfig:\n'
    printf '    FIELDS_WITHOUT_DEFAULTS = {%s}\n' "$(for f in "$@"; do printf '"%s",' "$f"; done)"
    printf '    @staticmethod\n'
    printf '    def _load_yaml_dict(p):\n'
    printf '        return json.load(open(p)), True\n'
  } > "$d/serena/config/serena_config.py"
}
mk_fake_serena "$t24/fake" project_name languages
mk_fake_serena "$t24/fake_other" some_other_field

mkcfg24() { mkdir -p "$1/.serena"; printf '%s' "$2" > "$1/.serena/project.yml"; }
py24() { PYTHONPATH="$1" python3 "$ROOT/lib/doctor/serena-schema.py" "${@:2}" 2>&1; }

L_OK="$t24/L/ok";     mkcfg24 "$L_OK"    '{"project_name":"x","languages":["python"]}'
L_HEAD="$t24/L/head"; mkcfg24 "$L_HEAD"  '{"project_name":"x","language_backend":null,"language_servers":["python"]}'
L_EMPTY="$t24/L/em";  mkcfg24 "$L_EMPTY" '{"project_name":"x","languages":[]}'
L_JUNK="$t24/L/junk"; mkcfg24 "$L_JUNK"  'not json at all'

out="$(py24 "$t24/fake" "$L_OK/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '^\[OK\].*languages=python' || fail "[24] a loadable config was not accepted: $out"

# The regression itself, in the spelling HEAD actually writes. A grep for
# `^languages:` cannot tell this from "present but empty"; the loader can.
out="$(py24 "$t24/fake" "$L_HEAD/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '^\[MISS\].*languages' \
  || fail "[24] a config written by the wrong build passed: $out"
printf '%s\n' "$out" | grep -q 'it carries language_servers instead' \
  || fail "[24] the culprit key was not named: $out"
# language_backend also matches on name and is legitimately empty. Naming it
# sends the reader to rename a key that is not the problem.
printf '%s\n' "$out" | grep -q 'carries.*language_backend' \
  && fail "[24] an unrelated language-ish key was blamed: $out"

# Present-but-empty is a third state, and it is not an error: a repo with no
# source files is legitimately empty. It is still said out loud, because from
# the outside an empty list looks exactly like a working setup.
out="$(py24 "$t24/fake" "$L_EMPTY/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '^\[NOTE\].*empty' || fail "[24] an empty languages list was silent: $out"
printf '%s\n' "$out" | grep -q '^\[MISS\]' && fail "[24] an empty list was reported as missing: $out"

out="$(py24 "$t24/fake" "$L_JUNK/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '^\[WARN\].*could not be parsed' \
  || fail "[24] an unparsable config did not warn: $out"

# The required list belongs to the installed build, not to this repo.
out="$(py24 "$t24/fake_other" "$L_OK/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '^\[MISS\].*some_other_field' \
  || fail "[24] the required keys are hardcoded — a different build got the same answer"

# The same worktree is reachable by two paths on this machine; reporting it
# twice would read as two problems.
out="$(py24 "$t24/fake" "$L_HEAD/.serena/project.yml" "$L_HEAD/.serena/project.yml")"
[ "$(printf '%s\n' "$out" | grep -c '^\[MISS\]')" = 1 ] \
  || fail "[24] the same config was reported twice: $out"

# --- layer 1b: --fix repairs the file instead of describing the repair --------
# Reporting-only was the first design. It left one YAML to hand-edit per repo
# per machine, which is what the operator objected to and what the harness's own
# "config logic must be idempotent" rule forbids. The properties asserted here
# are the ones that make a config rewrite safe to ship, and each was a real
# failure mode raised in review rather than an imagined one.
#
# This fake parses the file as text, unlike the JSON one above: --fix edits
# lines, so a JSON fixture would never exercise the code under test.
mkdir -p "$t24/fake_yml/serena/config"
: > "$t24/fake_yml/serena/__init__.py"; : > "$t24/fake_yml/serena/config/__init__.py"
cat > "$t24/fake_yml/serena/config/serena_config.py" <<'PYEOF'
class ProjectConfig:
    FIELDS_WITHOUT_DEFAULTS = {"project_name", "languages"}
    @staticmethod
    def _load_yaml_dict(p):
        d, cur = {}, None
        for raw in open(p, encoding="utf-8"):
            if raw.lstrip().startswith("#") or not raw.strip():
                continue
            if raw.startswith(" ") or raw.startswith("\t"):
                if raw.strip().startswith("- ") and cur:
                    d[cur].append(raw.strip()[2:])
                continue
            k, _, v = raw.partition(":")
            v = v.split("#", 1)[0].strip()
            d[k], cur = (v if v else []), k
        return d, True
PYEOF

BROKEN24='project_name: fixture
# a comment naming language_servers: must never be rewritten
language_servers:
  - python
  - bash
  indented_language_servers: keep-me
language_backend:
'
mkcfg24 "$t24/fixme" "$BROKEN24"
cp "$t24/fixme/.serena/project.yml" "$t24/expected-before.yml"

# Default is the dry run. A health check that edits files when not asked is a
# health check nobody can run safely.
out="$(py24 "$t24/fake_yml" "$t24/fixme/.serena/project.yml")"
cmp -s "$t24/expected-before.yml" "$t24/fixme/.serena/project.yml" \
  || fail "[24] running without --fix modified the config"

# The same worktree under two paths shares one inode here, exactly as the real
# ones do. An atomic temp-write-then-rename would split that link and leave the
# two paths silently diverged, so the write has to be in place.
ln "$t24/fixme/.serena/project.yml" "$t24/hardlink.yml"
ino24() { ls -i "$1" | awk '{print $1}'; }   # stat -c is GNU-only
ino_before="$(ino24 "$t24/fixme/.serena/project.yml")"

out="$(py24 "$t24/fake_yml" --fix "$t24/fixme/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '\[FIXED\].*language_servers -> languages' \
  || fail "[24] --fix did not repair a config the loader could not read: $out"
[ "$(ino24 "$t24/fixme/.serena/project.yml")" = "$ino_before" ] \
  || fail "[24] --fix replaced the inode — a hardlinked worktree config would have split"
grep -q '^languages:' "$t24/hardlink.yml" \
  || fail "[24] the hardlinked path did not see the repair"

# Only the key changes. These files carry ~10KB of comments; a YAML round-trip
# would delete all of it and the test would still pass on "it loads".
grep -q '# a comment naming language_servers: must never be rewritten' "$t24/fixme/.serena/project.yml" \
  || fail "[24] --fix rewrote a comment that merely mentions the key"
grep -q '  indented_language_servers: keep-me' "$t24/fixme/.serena/project.yml" \
  || fail "[24] --fix touched an indented key instead of the top-level one"
grep -q '^language_backend:' "$t24/fixme/.serena/project.yml" \
  || fail "[24] --fix renamed the empty decoy key as well"
# Compared against the copy taken before the fix, not against a re-rendering of
# the fixture string: the first version of this line rebuilt the expected text
# with printf and counted one newline too many, so it failed on a correct fix.
[ "$(wc -l < "$t24/expected-before.yml")" = "$(wc -l < "$t24/fixme/.serena/project.yml")" ] \
  || fail "[24] --fix changed the line count — this is a key rename, not a reformat"
# And only one line differs at all.
[ "$(diff "$t24/expected-before.yml" "$t24/fixme/.serena/project.yml" | grep -c '^[<>]')" = 2 ] \
  || fail "[24] --fix changed more than the single key line"

# Idempotent, and it leaves nothing behind. A .bak accumulating next to a config
# is how a later run restores a stale intermediate state.
out="$(py24 "$t24/fake_yml" --fix "$t24/fixme/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '^\[OK\]' \
  || fail "[24] a second --fix did not report the config as already loading: $out"
[ -e "$t24/fixme/.serena/project.yml.oma-bak" ] \
  && fail "[24] --fix left a backup behind"

# Nothing to rename is not the same as a repair. Saying so keeps "could not fix"
# out of the same output shape as "fixed".
mkcfg24 "$t24/nocand" 'project_name: bare
'
out="$(py24 "$t24/fake_yml" --fix "$t24/nocand/.serena/project.yml")"
printf '%s\n' "$out" | grep -q 'SKIP FIX' \
  || fail "[24] a config with no rename candidate was not reported as unfixable: $out"

# Two plausible candidates is a guess, and guessing which key holds the truth
# is how a repair corrupts a config. Without this fixture the guard is
# untested: removing it survived every other assertion here.
mkcfg24 "$t24/twocand" 'project_name: ambiguous
language_servers:
  - python
extra_languages_list:
  - bash
'
out="$(py24 "$t24/fake_yml" --fix "$t24/twocand/.serena/project.yml")"
printf '%s\n' "$out" | grep -q 'SKIP FIX' \
  || fail "[24] --fix picked between two rename candidates instead of refusing: $out"
grep -q '^language_servers:' "$t24/twocand/.serena/project.yml" \
  || fail "[24] --fix edited a config it said it would not repair"

# A rename that leaves the loader still unhappy must be undone. Fake build that
# refuses an empty language list, so the rename lands and verification still
# fails — the only shape that exercises the restore path.
mkdir -p "$t24/fake_strict/serena/config"
: > "$t24/fake_strict/serena/__init__.py"; : > "$t24/fake_strict/serena/config/__init__.py"
# The candidate must hold a NON-EMPTY list or it is never a rename candidate at
# all — the first version of this fixture used an empty one, so repair() was
# never called and the assertions below passed without exercising anything.
sed 's/return d, True/return (({} if "poison" in (d.get("languages") or []) else d), True)/' \
  "$t24/fake_yml/serena/config/serena_config.py" > "$t24/fake_strict/serena/config/serena_config.py"
mkcfg24 "$t24/strict" 'project_name: strict
language_servers:
  - poison
'
cp "$t24/strict/.serena/project.yml" "$t24/strict-before.yml"
out="$(py24 "$t24/fake_strict" --fix "$t24/strict/.serena/project.yml")"
printf '%s\n' "$out" | grep -q '\[FIX FAILED\]' \
  || fail "[24] a rename the loader still rejects was not reported as failed: $out"
printf '%s\n' "$out" | grep -q '\[FIXED\]' \
  && fail "[24] --fix claimed success on a config the loader still rejects: $out"
cmp -s "$t24/strict-before.yml" "$t24/strict/.serena/project.yml" \
  || fail "[24] a failed repair was not rolled back"
[ -e "$t24/strict/.serena/project.yml.oma-bak" ] \
  && fail "[24] a failed repair left its backup behind"

# --registered reaches the configs this checkout cannot see. Checking only the
# current repo is why a broken config in a research repo stayed invisible until
# doctor happened to run from inside it, and why fixing a machine meant one
# `cd` per repo. serena's registry is the list it will actually open.
reghome24="$t24/reghome"; mkdir -p "$reghome24/.serena"
mkcfg24 "$t24/regproj" 'project_name: registered
languages:
  - python
'
printf 'projects:\n- %s\n' "$t24/regproj" > "$reghome24/.serena/serena_config.yml"
# The registry is read with `import yaml`, present in serena's own interpreter
# but not in a bare python3 (CI's setup-python has none). Without it the reader
# returns no roots and this passed locally while failing in CI with empty
# output. A stand-in placed FIRST on the path makes both runs read the same way.
mkdir -p "$t24/yamlstub"
cat > "$t24/yamlstub/yaml.py" <<'PYEOF'
def safe_load(fh):
    return {"projects": [l.strip()[2:] for l in fh if l.strip().startswith("- ")]}
PYEOF
out="$(HOME="$reghome24" py24 "$t24/yamlstub:$t24/fake_yml" --registered)"
printf '%s\n' "$out" | grep -q "$t24/regproj" \
  || fail "[24] --registered did not reach a project outside the given paths: $out"
# And it is opt-in: without the flag the same call sees nothing.
out="$(HOME="$reghome24" py24 "$t24/yamlstub:$t24/fake_yml")"
printf '%s\n' "$out" | grep -q "$t24/regproj" \
  && fail "[24] the registry was read without --registered"

# --- layer 2: the bash wiring ------------------------------------------------
# A stand-in serena whose shebang names a stand-in interpreter. The wiring reads
# the interpreter out of the binary and hands it the checker plus the configs.
mk_serena() { # mk_serena <dir> <verdict-line|"">
  local d="$1"; shift
  if [ -n "$1" ]; then
    printf '#!/bin/sh\necho "%s"\n' "$1" > "$d/py"
  else
    printf '#!/bin/sh\nexit 1\n' > "$d/py"      # cannot answer
  fi
  printf '#!%s/py\n' "$d" > "$d/serena"
  chmod +x "$d/py" "$d/serena"
}
mk_serena "$t24/bin" '[OK] fixture loads; languages=python'
mk_serena "$t24/other" '[MISS] fixture lacks required key(s): some_other_field'
printf '#!%s/absent\n' "$t24" > "$t24/dead/serena"; chmod +x "$t24/dead/serena"

# PATH is set explicitly rather than prefixed: the real serena lives in
# ~/.local/bin, so an inherited PATH would let the genuine build answer for the
# fixture. Absolute bash for the same reason a bare `python3` once exited 127.
BASH24="$(command -v bash)"
P_OK="$t24/bin:/usr/bin:/bin"; P_DEAD="$t24/dead:/usr/bin:/bin"
P_OTHER="$t24/other:/usr/bin:/bin"; P_NONE="/usr/bin:/bin"
PATH="$P_NONE" command -v serena >/dev/null 2>&1 \
  && fail "[24] serena is on the stripped PATH — the not-installed case cannot be tested here"

# cwd is pinned to a non-git directory as well as SCRIPT_DIR, because the check
# now also looks at the repo the session is running in. Without that, every case
# below picks up this harness's own real .serena/project.yml through
# `git rev-parse --show-toplevel` and the fixtures decide nothing.
nogit24="$t24/nogit"; mkdir -p "$nogit24"
run24() { # run24 <project-dir> <path> [cwd]
  ( cd "${3:-$nogit24}" && SCRIPT_DIR="$1" PATH="$2" "$BASH24" -c '
      WARNINGS=0
      maybe_timeout() { shift; "$@"; }
      . "$1"
      echo "WARNINGS=$WARNINGS"
    ' _ "$t24/check.sh" ) 2>&1
}

ok24="$t24/ok"; mkdir -p "$ok24/.serena"
printf 'project_name: x\nlanguages:\n  - python\n' > "$ok24/.serena/project.yml"
out="$(run24 "$ok24" "$P_OK")"
printf '%s\n' "$out" | grep -q '\[OK\]' || fail "[24] a loadable config was not accepted: $out"
printf '%s\n' "$out" | grep -qx 'WARNINGS=0' || fail "[24] a loadable config raised a warning: $out"

# The config that is actually failing belongs to the repo the SESSION is in, not
# to this checkout. Checking only SCRIPT_DIR is how 13 broken configs stayed
# invisible while doctor reported a clean serena every time.
cwd24="$t24/cwdrepo"; mkdir -p "$cwd24/.serena"
printf 'project_name: y\nlanguages:\n  - python\n' > "$cwd24/.serena/project.yml"
( cd "$cwd24" && git init -q . ) >/dev/null 2>&1
bare_for_cwd="$t24/bare-b"; mkdir -p "$bare_for_cwd"
out="$(run24 "$bare_for_cwd" "$P_OK" "$cwd24")"
printf '%s\n' "$out" | grep -q '\[OK\] fixture' \
  || fail "[24] the config in the session's own repo was never checked: $out"

# A [MISS] from the checker has to reach doctor's warning count, or the section
# prints the problem and still exits clean.
out="$(run24 "$ok24" "$P_OTHER")"
printf '%s\n' "$out" | grep -q '\[MISS\].*some_other_field' \
  || fail "[24] the checker's verdict was not relayed: $out"
printf '%s\n' "$out" | grep -qx 'WARNINGS=1' \
  || fail "[24] a MISS verdict did not count as a warning: $out"

# Absent config and absent serena are both "nothing to check", and neither is a
# problem worth a warning.
bare24="$t24/bare"; mkdir -p "$bare24"
# "Nothing to check" now means no activated checkout AND no serena registry.
# Skipping on the checkout alone is what hid the configs that mattered: the
# broken ones lived in research repos, so doctor only ever saw them if it
# happened to be invoked from inside one, and repairing a machine meant
# visiting each repo by hand. HOME is redirected so the developer's real
# registry cannot decide this assertion either way.
home24="$t24/nohome"; mkdir -p "$home24"
out="$(HOME="$home24" run24 "$bare24" "$P_OK")"
printf '%s\n' "$out" | grep -q '\[SKIP\]' || fail "[24] a non-activated checkout with no registry was not skipped: $out"
printf '%s\n' "$out" | grep -qx 'WARNINGS=0' || fail "[24] a non-activated checkout warned: $out"

# With a registry present the check runs even from a directory that is not
# itself activated — that is the whole point of reaching the other repos.
reg24="$t24/withhome"; mkdir -p "$reg24/.serena"
printf 'projects:\n- %s\n' "$bare24" > "$reg24/.serena/serena_config.yml"
mkdir -p "$bare24/.serena"; printf 'project_name: registered-only\nlanguages:\n- python\n' > "$bare24/.serena/project.yml"
out="$(HOME="$reg24" run24 "$bare24" "$P_OK")"
printf '%s\n' "$out" | grep -q '\[SKIP\]' \
  && fail "[24] a registry was present and the check still skipped: $out"
# Whether the registry is actually READ is asserted at layer 1 instead: the
# stand-in interpreter here echoes a fixed verdict and cannot show which paths
# it was handed.
out="$(run24 "$ok24" "$P_NONE")"
printf '%s\n' "$out" | grep -q '\[SKIP\]' || fail "[24] an uninstalled serena was not skipped: $out"
printf '%s\n' "$out" | grep -qx 'WARNINGS=0' || fail "[24] an uninstalled serena warned: $out"

# But an interpreter that cannot answer is NOT a pass. This is the shape the
# codex runtime dep check had while it sat unrun for a whole python version:
# unable to check, reporting the zero warnings a clean run reports.
out="$(run24 "$ok24" "$P_DEAD")"
printf '%s\n' "$out" | grep -q '\[WARN\].*unverified' \
  || fail "[24] an unaskable serena reported like a clean pass: $out"
printf '%s\n' "$out" | grep -qx 'WARNINGS=1' \
  || fail "[24] an unverified schema did not count as a warning: $out"

echo "[25] the rules the runtime reads are held to the SSOT they came from"
# A project carries its rules twice: .agents/rules is the SSOT and the path
# CLAUDE.md tells the model to read, .claude/rules is what the runtime actually
# loads into context. Both are written by the oma package, neither by sync, and
# nothing compared them — they agreed by luck. The bodies could drift and the
# model would follow the copy the documentation does not name.
t25="$TMP/rule-mirror"; mkdir -p "$t25"
# Anchored on the section header, not on the heredoc line: a second section in
# the same file opens its heredoc the same way, and when one was added above
# this one the bare anchor silently extracted the wrong block.
awk '/echo "\[ Rule mirror/{sec=1} sec && /^import /{grab=1} grab && /^PYEOF$/{exit} grab' \
  "$ROOT/lib/doctor/claude.sh" > "$t25/check.py"
grep -q 'paths' "$t25/check.py" \
  || fail "[25] could not extract the rule-mirror check from lib/doctor/claude.sh"
py25="$(command -v python3)"   # absolute: a bare python3 once exited 127 here

mk25() { # mk25 <root> <tree> <name> <scope-key> <scope-value> <body-line>
  mkdir -p "$1/$2"
  {
    printf -- '---\ndescription: x\n'
    [ -n "$5" ] && printf '%s: "%s"\n' "$4" "$5"
    printf -- '---\n\n%s\n' "$6"
  } > "$1/$2/$3"
}
# `out=$(cmd)` is a plain assignment, so errexit is NOT exempt there: the first
# fixture that legitimately exits 1 would kill the run with no failure printed.
run25() { out25="$("$py25" "$t25/check.py" "$1" 2>&1)" && rc25=0 || rc25=$?; }

# Day-one guard: the frontmatter schema differs on purpose (SSOT `globs`,
# mirror `paths`). A byte comparison would fail on every file, so a check that
# flags this pair is checking the wrong thing.
ok25="$t25/ok"
mk25 "$ok25" .agents/rules a.md globs '**/*.sql' '- rule one'
mk25 "$ok25" .claude/rules a.md paths '**/*.sql' '- rule one'
run25 "$ok25"
[ "$rc25" -eq 0 ] || fail "[25] a correctly mirrored pair was reported as drift: $out25"
printf '%s\n' "$out25" | grep -q '\[OK\]' || fail "[25] no OK line for a clean mirror: $out25"

# Reflow is not drift either: blank runs and trailing spaces carry no rule.
rf25="$t25/reflow"
mk25 "$rf25" .agents/rules a.md globs '**/*.sql' '- rule one'
mkdir -p "$rf25/.claude/rules"
printf -- '---\ndescription: x\npaths: "**/*.sql"\n---\n\n\n- rule one   \n\n' > "$rf25/.claude/rules/a.md"
run25 "$rf25"
[ "$rc25" -eq 0 ] || fail "[25] whitespace reflow was reported as drift: $out25"

# The defect this exists for: same name, different rule.
bd25="$t25/body"
mk25 "$bd25" .agents/rules a.md globs '**/*.sql' '- rule one'
mk25 "$bd25" .claude/rules a.md paths '**/*.sql' '- rule TWO'
run25 "$bd25"
[ "$rc25" -ne 0 ] || fail "[25] a differing rule body passed"
printf '%s\n' "$out25" | grep -q '\[MISS\].*body differs' \
  || fail "[25] a differing body was not named as such: $out25"

# Same rule, different scope: it fires on files it was never meant to.
sc25="$t25/scope"
mk25 "$sc25" .agents/rules a.md globs '**/*.sql' '- rule one'
mk25 "$sc25" .claude/rules a.md paths '**/*.py' '- rule one'
run25 "$sc25"
[ "$rc25" -ne 0 ] || fail "[25] a differing scope passed"
printf '%s\n' "$out25" | grep -q '\[MISS\].*scope differs' \
  || fail "[25] a differing scope was not named as such: $out25"

# A rule the SSOT owns that the runtime never sees.
ms25="$t25/missing"
mk25 "$ms25" .agents/rules a.md globs '' '- rule one'
mkdir -p "$ms25/.claude/rules"
run25 "$ms25"
[ "$rc25" -ne 0 ] || fail "[25] a rule with no mirror passed"
printf '%s\n' "$out25" | grep -q '\[MISS\].*no mirror' || fail "[25] missing mirror not named: $out25"

# And the reverse: a rule in the model's context that nothing here owns.
or25="$t25/orphan"
mk25 "$or25" .agents/rules a.md globs '' '- rule one'
mk25 "$or25" .claude/rules a.md paths '' '- rule one'
mk25 "$or25" .claude/rules z.md paths '' '- someone elses rule'
run25 "$or25"
[ "$rc25" -ne 0 ] || fail "[25] an orphan mirror rule passed"
printf '%s\n' "$out25" | grep -q '\[WARN\].*no SSOT behind it' || fail "[25] orphan not named: $out25"

# Not every project is oma-managed, and that is not a fault.
sk25="$t25/skip"; mkdir -p "$sk25"
run25 "$sk25"
[ "$rc25" -eq 0 ] || fail "[25] a non-oma project was treated as a fault: $out25"
printf '%s\n' "$out25" | grep -q '\[SKIP\]' || fail "[25] no SKIP for a non-oma project: $out25"

# But an SSOT with no mirror at all means the runtime loads nothing — the
# quietest possible version of this, and not the same as "nothing to check".
nm25="$t25/nomirror"
mk25 "$nm25" .agents/rules a.md globs '' '- rule one'
run25 "$nm25"
[ "$rc25" -ne 0 ] || fail "[25] an absent mirror tree was reported like a clean project: $out25"
printf '%s\n' "$out25" | grep -q '\[SKIP\]' && fail "[25] an absent mirror tree was skipped instead of reported"

echo "[26] a hook whose gate can never be true is dead, and doctor says so"
# doctor validated ~/.claude/settings.json and never opened the project's own
# .claude/settings.json. The project file held a PreToolUse hook that fires on
# every rg/grep to point the model at the graphify graph — gated on
# `[ -f graphify-out/graph.json ]`, a file that exists in no checkout here. It
# ran thousands of times and exited silently every one of them. Registered and
# firing are different, and only the first was being checked.
t26="$TMP/project-hooks"; mkdir -p "$t26"
awk '/echo "\[ Project hooks/{sec=1} sec && /^import /{grab=1} grab && /^PYEOF$/{exit} grab' \
  "$ROOT/lib/doctor/claude.sh" > "$t26/check.py"
grep -q 'GATE = re.compile' "$t26/check.py" \
  || fail "[26] could not extract the project-hook check from lib/doctor/claude.sh"
py26="$(command -v python3)"

mk26() { # mk26 <root> <command-string>
  mkdir -p "$1/.claude"
  "$py26" - "$1/.claude/settings.json" "$2" <<'PY'
import json, sys
json.dump({"hooks": {"PreToolUse": [{"hooks": [{"command": sys.argv[2]}]}]}},
          open(sys.argv[1], "w"))
PY
}
run26() { out26="$("$py26" "$t26/check.py" "$1" 2>&1)" && rc26=0 || rc26=$?; }

# The defect itself: a gate on a path that is not there.
d26="$t26/dead"; mk26 "$d26" 'case "$CMD" in *rg*) [ -f graphify-out/graph.json ] && echo hi ;; esac'
run26 "$d26"
[ "$rc26" -ne 0 ] || fail "[26] a hook gated on a missing file passed: $out26"
printf '%s\n' "$out26" | grep -q '\[DEAD\].*graphify-out/graph.json' \
  || fail "[26] the dead gate was not named: $out26"

# Same hook, gate satisfied — must flip. Without this the check could be
# reporting DEAD unconditionally and nobody would know.
l26="$t26/live"; mk26 "$l26" '[ -f graphify-out/graph.json ] && echo hi'
mkdir -p "$l26/graphify-out"; echo '{}' > "$l26/graphify-out/graph.json"
run26 "$l26"
[ "$rc26" -eq 0 ] || fail "[26] a satisfied gate was still reported dead: $out26"
printf '%s\n' "$out26" | grep -q '\[OK\].*is satisfied' || fail "[26] no OK for a live gate: $out26"

# -d gates are gates too.
dir26="$t26/dirgate"; mk26 "$dir26" '[ -d .agents/rules ] && echo hi'
run26 "$dir26"
[ "$rc26" -ne 0 ] || fail "[26] a -d gate on a missing directory passed"
mkdir -p "$dir26/.agents/rules"
run26 "$dir26"
[ "$rc26" -eq 0 ] || fail "[26] a -d gate on an existing directory was reported dead: $out26"

# $CLAUDE_PROJECT_DIR is the one variable the runtime guarantees; resolving it
# is the difference between checking the hook and giving up on it.
cp26="$t26/projdir"; mk26 "$cp26" '[ -f "$CLAUDE_PROJECT_DIR/.claude/settings.json" ] && echo hi'
run26 "$cp26"
[ "$rc26" -eq 0 ] || fail "[26] \$CLAUDE_PROJECT_DIR was not resolved: $out26"

# Any other variable cannot be resolved from here — and "cannot check" must not
# print like "passed". This is the lesson the codex dep check paid for.
uv26="$t26/unexpanded"; mk26 "$uv26" '[ -f "$SOME_OTHER_DIR/x.json" ] && echo hi'
run26 "$uv26"
[ "$rc26" -ne 0 ] || fail "[26] an unresolvable gate was treated as passing: $out26"
printf '%s\n' "$out26" | grep -q '\[WARN\].*unexpanded' || fail "[26] unexpanded var not named: $out26"

# Absent file and hook-free file are both "nothing to check", not faults.
none26="$t26/none"; mkdir -p "$none26"
run26 "$none26"
[ "$rc26" -eq 0 ] || fail "[26] a project with no settings.json was a fault: $out26"
printf '%s\n' "$out26" | grep -q '\[SKIP\]' || fail "[26] no SKIP without settings.json: $out26"

empty26="$t26/empty"; mkdir -p "$empty26/.claude"; echo '{"hooks":{}}' > "$empty26/.claude/settings.json"
run26 "$empty26"
[ "$rc26" -eq 0 ] || fail "[26] a hook-free settings.json was a fault: $out26"

# But an unreadable settings.json is not "no hooks" — it is "not checked".
bad26="$t26/broken"; mkdir -p "$bad26/.claude"; printf '{not json' > "$bad26/.claude/settings.json"
run26 "$bad26"
[ "$rc26" -ne 0 ] || fail "[26] unreadable settings.json reported like a clean project: $out26"
printf '%s\n' "$out26" | grep -q '\[WARN\].*unreadable' || fail "[26] unreadable not named: $out26"

# A hook with no file gate is not dead — it is simply outside what this reads.
ng26="$t26/nogate"; mk26 "$ng26" 'echo always-runs'
run26 "$ng26"
[ "$rc26" -eq 0 ] || fail "[26] a gate-free hook was reported as a fault: $out26"
printf '%s\n' "$out26" | grep -q '\[NOTE\].*no file gate' || fail "[26] gate-free hook not counted: $out26"

echo "[27] the uptake ledger tells a missing counter apart from a zero one"
# symbol-search-gate.js was retired 2026-08-14, so rows written after it carry
# no `gate` key at all. Summing those with a .get(k, 0) prints "denials: 0",
# which reads as "the gate ran and never fired" — the same key-absent-vs-value-
# absent confusion that misdiagnosed the serena config twice during that
# investigation (a config with `language_servers:` and no `languages:` key was
# read as "languages is empty"). This ledger exists to say what was measured,
# so it must not answer "not recorded" with a number.
t27="$TMP/uptake-trend"; mkdir -p "$t27/new" "$t27/old" "$t27/mix"
NEW27='{"ts":"2026-08-15T00:00:00Z","session":"a","cwd":"/p","calls":10,"nav":{"rg":5,"serena":2}}'
OLD27='{"ts":"2026-08-01T00:00:00Z","session":"b","cwd":"/p","calls":10,"nav":{"rg":5,"serena":0},"gate":{"denied":0,"escape":0}}'
printf '%s\n' "$NEW27" > "$t27/new/rows.jsonl"
printf '%s\n' "$OLD27" > "$t27/old/rows.jsonl"
printf '%s\n%s\n' "$NEW27" "$OLD27" > "$t27/mix/rows.jsonl"

run27() { OMA_UPTAKE_DIR="$t27/$1" bash "$ROOT/scripts/measure-uptake.sh" trend 2>&1; }

out27="$(run27 new)"
printf '%s\n' "$out27" | grep -q 'no data in window' \
  || fail "[27] rows without a gate key did not say so: $out27"
# The bug this pins: printing a zero for a counter nothing produces.
printf '%s\n' "$out27" | grep -q 'denials' \
  && fail "[27] a denial count was printed for rows that carry no gate key"

# A row that DOES carry the key must still be rendered — retiring the producer
# must not erase what was already measured.
out27="$(run27 old)"
printf '%s\n' "$out27" | grep -q 'denials *: *0' \
  || fail "[27] a row carrying gate.denied=0 was not rendered: $out27"
printf '%s\n' "$out27" | grep -q 'no data in window' \
  && fail "[27] a row carrying the gate key was reported as no data"

# Mixed window: the denominator has to be the carrying rows, not all rows, or
# every rate silently halves as new rows accumulate.
out27="$(run27 mix)"
printf '%s\n' "$out27" | grep -q 'rows carrying gate\.\* *: *1 of 2' \
  || fail "[27] mixed window did not name how many rows carried the key: $out27"

# The gate is retired (2026-08-16; hooks/manifest.json `retired`, files
# deleted). The sunset verdicts that used to be asserted here went with it —
# they judged a hook that no longer runs. What survives is the record: rows
# written while it ran still carry gate.to_* and must still render, and no
# verdict line may reappear to read them as a live decision.
mkdir -p "$t27/hist"
printf '{"ts":"2026-08-12T00:00:00Z","session":"s","cwd":"/p","calls":9,"nav":{"rg":1},"gate":{"denied":25,"escape":15,"to_escape":15,"to_serena":10}}\n' \
  > "$t27/hist/rows.jsonl"
out27="$(run27 hist)"
printf '%s\n' "$out27" | grep -q 'retired' \
  || fail "[27] the gate section does not say the gate is retired: $out27"
printf '%s\n' "$out27" | grep -qE '탈출로 강행 +15' \
  || fail "[27] historical gate.to_escape rows stopped rendering after retirement: $out27"
printf '%s\n' "$out27" | grep -qE 'undecided|NOT BELOW BASELINE|holding' \
  && fail "[27] a sunset verdict was printed for a hook that no longer exists"

# The same key-absent-vs-zero rule, applied to nav.serena_err — which the first
# version of this step did NOT cover, so the discipline was only half installed.
# Measured on the real ledger: 72 rows, 13 with serena calls, and exactly 0 of
# those 13 carrying serena_err (the field landed later that day). trend printed
# "serena calls that errored: 0 / 28 (0%)" while the transcripts showed 10 of
# those calls returning "No active project" — a 100% failure rate rendered as 0%.
mkdir -p "$t27/err-absent" "$t27/err-present"
printf '{"ts":"2026-08-10T00:00:00Z","session":"e1","cwd":"/p","calls":5,"nav":{"rg":3,"serena":4}}\n' \
  > "$t27/err-absent/rows.jsonl"
out27="$(run27 err-absent)"
printf '%s\n' "$out27" | grep -qE 'errored.*0 / 4|errored.*\(0%\)' \
  && fail "[27] rows with serena calls but no serena_err key were rendered as a 0% error rate: $out27"
# The wording is the deliverable: "not recorded" and "0%" must not be
# interchangeable in this ledger. Anchored to the serena line — a bare
# 'not recorded' matched the gate section's own "(not recorded; not zero
# firings)" further up the report, so the mutant that deleted this branch
# passed on a phrase from a different verdict entirely.
printf '%s\n' "$out27" | grep -q 'serena calls:.*not recorded' \
  || fail "[27] unrecorded serena errors were not called unrecorded: $out27"

# The shape the real ledger is in: SOME rows carry the field, others do not, and
# the serena calls live in the rows that do not. Without this fixture the two
# guards mask each other — restricting the denominator and special-casing the
# all-absent window each looked unnecessary on their own.
mkdir -p "$t27/err-mixed"
{ printf '{"ts":"2026-08-10T00:00:00Z","session":"m1","cwd":"/p","calls":5,"nav":{"rg":3,"serena":4}}\n'
  printf '{"ts":"2026-08-14T00:00:00Z","session":"m2","cwd":"/p","calls":5,"nav":{"rg":3,"serena":2,"serena_err":1}}\n'
} > "$t27/err-mixed/rows.jsonl"
out27="$(run27 err-mixed)"
printf '%s\n' "$out27" | grep -qE 'errored: 1 / 2' \
  || fail "[27] the error rate was not computed over the rows that record errors: $out27"
printf '%s\n' "$out27" | grep -qE 'errored: 1 / 6' \
  && fail "[27] calls from rows with no error field were counted in the denominator"

printf '{"ts":"2026-08-14T00:00:00Z","session":"e2","cwd":"/p","calls":5,"nav":{"rg":3,"serena":4,"serena_err":4}}\n' \
  > "$t27/err-present/rows.jsonl"
out27="$(run27 err-present)"
printf '%s\n' "$out27" | grep -qE 'errored.*4 / 4|100%' \
  || fail "[27] a row recording that every serena call failed did not report it: $out27"

echo "[28] the coding rules are reachable from a project that is not this checkout"
# Reported from a worktree: "코드 작성 규칙을 못 찾는데". It was not a bug in
# that repo — .claude/rules/*.md (backend, quality, debug, database, frontend…)
# live in THIS checkout only, and the assembled global file carries rules/*.md
# (process rules) plus tools.md and nothing else. So in any other directory the
# coding standards simply do not exist, by design.
#
# Every test in this suite runs inside this checkout, which is why none of them
# could see it: a check that only ever looks here cannot find what is missing
# everywhere else. The assertion is therefore about the GLOBAL artifact — the
# one file that is present in every project — and it names each rule by its
# absolute path, so following the pointer does not depend on the reader's cwd.
t28="$TMP/global-rules"; mkdir -p "$t28"
(
  SCRIPT_DIR="$ROOT" CONFIG_DIR="$t28/claude" CODEX_DIR="$t28/codex" GEMINI_DIR="$t28/gemini"
  export SCRIPT_DIR CONFIG_DIR CODEX_DIR GEMINI_DIR
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  assemble_global_rules
) >/dev/null 2>&1 || true
# Judged by the artifact, not the subshell's status: log_and_print writes to a
# log path this harness does not set up here, so the exit code reports the
# logging, not the assembly. Asserting on the status was the first version and
# it failed for that reason while the assembly had in fact succeeded.
g28="$t28/claude/CLAUDE.md"
[ -f "$g28" ] || fail "[28] no global instruction file was assembled"

missing28=""
for r in "$ROOT"/.claude/rules/*.md; do
  [ -f "$r" ] || continue
  grep -qF "$r" "$g28" || missing28="$missing28 $(basename "$r")"
done
[ -z "$missing28" ] \
  || fail "[28] the global file names no path for:$missing28 — these rules are unreachable outside this checkout"

# A pointer to a file that is not there is worse than no pointer: it reads as
# coverage. Every path the index offers has to resolve.
while IFS= read -r p28; do
  [ -e "$p28" ] || fail "[28] the global file points at a rule that does not exist: $p28"
done < <(grep -oE "$ROOT/\.claude/rules/[A-Za-z0-9._-]+\.md" "$g28" | sort -u)

# Absolute, not relative: the reader is in another repo, so a relative path
# resolves against the wrong root — the same cwd assumption that left the
# graphify hook pointing at a graph.json no checkout here has.
grep -qE '(^|[^A-Za-z0-9_./-])\.claude/rules/' "$g28" \
  && fail "[28] the index offers a cwd-relative rule path"

# The scope cell is read out of the project CLAUDE.md, whose rule table is not
# the only table with a `| debug |` row — the workflow table has one too, and
# the first version of this index advertised debug.md as applying to "Root cause
# + minimal fix". A scope has to be one of the shapes that table actually uses,
# or the index is quietly describing a different document.
while IFS= read -r sc28; do
  case "$sc28" in
    always|"on request"|'**/*'*) ;;
    *) fail "[28] rule index carries a scope that is not a real scope: '$sc28'" ;;
  esac
done < <(sed -n '/^| 규칙 | 적용 시점 |/,/^$/p' "$g28" \
           | sed -n 's/^| *[^|]* *| *\([^|]*[^| ]\) *|.*/\1/p' \
           | grep -v '^적용 시점$' | grep -v '^-\+$')

# A checkout with no rule directory must emit nothing, not a heading over an
# empty table — an index that lists no rules reads as "there are none", which is
# the same false reassurance this whole step exists to remove.
empty28="$TMP/no-rules"; mkdir -p "$empty28"
out28="$(
  SCRIPT_DIR="$empty28"; export SCRIPT_DIR
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  emit_rule_index 2>/dev/null
)"
[ -z "$out28" ] || fail "[28] a checkout with no .claude/rules emitted an index anyway: $out28"

echo "[29] a code graph is judged by how stale it is, not by whether the tool installed"
# Measured on the research worktree: the CRG graph was built at 0c0ebdcd while
# HEAD was 785f565f — 351 commits and 51 changed source files later, including
# every directory that work actually touched. doctor reported nothing, because
# what it checks is that the `graphify` command exists and that SKILL.md is on
# disk. Installed is stage one of five; this is the same shape as the serena
# configs that were present, prescribed, and unloadable.
#
# A stale graph is worse than an absent one: absent is obvious, stale answers
# confidently about code that no longer exists.
gf29="$ROOT/lib/doctor/graph-freshness.sh"
[ -x "$gf29" ] || fail "[29] no graph freshness check ships (expected $gf29)"

mkrepo29() { # mkrepo29 <dir>  -> a git repo with one commit
  mkdir -p "$1"; ( cd "$1" && git init -q . && git config user.email t@t && git config user.name t \
    && echo x > f.py && git add f.py && git commit -qm one ) >/dev/null 2>&1
}
run29() { bash "$gf29" "$@" 2>&1; }

# absent: the tool never produced anything here. Named, because "no output" is
# how graphify stayed dead in every checkout for its whole life.
r29a="$TMP/g29/absent"; mkrepo29 "$r29a"
out29="$(run29 "$r29a")"
printf '%s\n' "$out29" | grep -q '\[MISS\]' \
  || fail "[29] a repo with no graph at all was not reported: $out29"

# stale: artifact older than HEAD. The count is the point — "stale" without a
# magnitude reads as a nit, and 351 is not a nit.
r29s="$TMP/g29/stale"; mkrepo29 "$r29s"
mkdir -p "$r29s/graphify-out"; echo '{}' > "$r29s/graphify-out/graph.json"
touch -t 202001010000 "$r29s/graphify-out/graph.json"   # -t: POSIX; -d is GNU-only
( cd "$r29s" && echo y >> f.py && git commit -qam two ) >/dev/null 2>&1
out29="$(run29 "$r29s")"
printf '%s\n' "$out29" | grep -q '\[STALE\]' \
  || fail "[29] a graph older than HEAD was not reported stale: $out29"
printf '%s\n' "$out29" | grep -qE '\[STALE\].*[0-9]+ commit' \
  || fail "[29] staleness was reported without saying how far behind: $out29"

# fresh: no warning, or the check cries wolf and gets ignored like every other
# channel this harness measured at 0-5%.
r29f="$TMP/g29/fresh"; mkrepo29 "$r29f"
mkdir -p "$r29f/graphify-out"; echo '{}' > "$r29f/graphify-out/graph.json"
out29="$(run29 "$r29f")"
printf '%s\n' "$out29" | grep -q '\[OK\]' \
  || fail "[29] a graph newer than HEAD was not reported healthy: $out29"
printf '%s\n' "$out29" | grep -q '\[STALE\]' \
  && fail "[29] a fresh graph was reported stale"

# The false green this check shipped with: a CRG database records the commit it
# was built from, and reading that database rewrites its mtime. On the machine
# that prompted this, a graph 351 commits old reported itself current the first
# time the check ran, because the file had just been opened. The recorded commit
# is the only honest basis; mtime is the fallback for graphify, which records
# nothing.
r29d="$TMP/g29/mtime-lies"; mkrepo29 "$r29d"
old29="$(git -C "$r29d" rev-parse HEAD)"
( cd "$r29d" && echo z >> f.py && git commit -qam two && echo w >> f.py && git commit -qam three ) >/dev/null 2>&1
mkdir -p "$r29d/.code-review-graph"
python3 - "$r29d/.code-review-graph/graph.db" "$old29" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
con.execute("create table metadata (key text, value text)")
con.execute("insert into metadata values ('git_head_sha', ?)", (sys.argv[2],))
con.commit()
PY
# Freshly touched: mtime alone would call this current.
touch "$r29d/.code-review-graph/graph.db"
out29="$(run29 "$r29d")"
printf '%s\n' "$out29" | grep -qE '\[STALE\].*2 commit' \
  || fail "[29] a graph whose recorded commit is 2 behind was judged by mtime instead: $out29"
printf '%s\n' "$out29" | grep -q 'recorded commit' \
  || fail "[29] the verdict did not say it used the recorded commit: $out29"

# graphify writes the graph UNDER the path it was given, so
# `graphify update src/foo` leaves src/foo/graphify-out/graph.json and only a
# cache manifest at the cwd. Judging by the repo-root path alone called that a
# MISS forever — measured on the worktree, where a scoped build of 865 nodes was
# reported as "no graph at all". A scoped graph is not the same as a root graph
# and should not be called [OK], but calling it missing is worse: it tells the
# operator to redo work that is already done.
r29g="$TMP/g29/scoped"; mkrepo29 "$r29g"
# Nested as deep as the real one (find reports this file at level 7). A
# -maxdepth 6 version of the search passed every other assertion here and
# missed exactly this path on the real machine.
mkdir -p "$r29g/src/boltz/model/potentials/swarm/graphify-out"
echo '{}' > "$r29g/src/boltz/model/potentials/swarm/graphify-out/graph.json"
out29="$(run29 "$r29g")"
printf '%s\n' "$out29" | grep -q 'potentials/swarm/graphify-out' \
  || fail "[29] a scoped graph elsewhere in the tree was not mentioned: $out29"
printf '%s\n' "$out29" | grep -qE '\[MISS\].*no graphify-out/graph.json' \
  && fail "[29] a repo holding a scoped graph was still reported as having none"

# The harness tells the model to run `graphify update .`; doing so drops
# graphify-out/ into the repo root. With no ignore entry that is untracked
# noise in someone else's project, which is why it has not been run.
out29="$(run29 "$r29f")"
printf '%s\n' "$out29" | grep -qi 'ignore' \
  || fail "[29] an unignored graph artifact was not flagged as git pollution: $out29"
printf 'graphify-out/\n' > "$r29f/.gitignore"
out29="$(run29 "$r29f")"
printf '%s\n' "$out29" | grep -qi 'ignore' \
  && fail "[29] an already-ignored artifact was still flagged"

# One checkout arrives three ways — as SCRIPT_DIR, as the cwd git root, and as a
# registered serena project — and on the real machine it printed three identical
# verdicts, which reads as three repos in trouble. Seen once on stdout, not
# noticed by any assertion until a mutation removing the dedupe survived.
out29="$(run29 "$r29f" "$r29f" "$r29f/.")"
[ "$(printf '%s\n' "$out29" | grep -c 'graphify-out/graph.json')" = 1 ] \
  || fail "[29] the same repo was reported once per path it was named by: $out29"

echo "[30] every graphify command this harness prescribes exists in the installed CLI"
# Stated as "does the prescribed command exist", not as a list of banned words.
# The first version banned `query` because a truncated `--help | head -20` did
# not reach line 29, where `query` is in fact documented — the fifth measurement
# error of this investigation and the same one every time: a cut-off listing read
# as the whole listing. An existence check against the live CLI cannot be fooled
# that way, and it also catches the real risk here, which is upstream renaming a
# subcommand out from under text this harness ships into every project.
sec30="$(sed -nE '/graphify update|^- For cross-module/p' "$ROOT/lib/common.sh")"   # BRE \| is GNU-only
[ -n "$sec30" ] || fail "[30] could not find the graphify guidance in lib/common.sh"
if command -v graphify >/dev/null 2>&1; then
  help30="$(graphify --help 2>&1 || true)"
  # Whole output, never piped through head: truncating the evidence is the bug.
  for verb in $(printf '%s\n' "$sec30" | grep -oE 'graphify [a-z-]+' | awk '{print $2}' | sort -u); do
    printf '%s\n' "$help30" | grep -qE "^[[:space:]]+$verb([[:space:]]|$)" \
      || fail "[30] harness prescribes 'graphify $verb' but the installed CLI has no such subcommand"
  done
else
  echo "  (graphify not installed — command existence unverified)"
fi

# Correcting the text is useless if it never reaches a project that already has
# the old one. append_section_if_missing saw its marker and printed
# "already has graphify" — so a project seeded with the wrong command keeps it
# forever, which is the same shape as a hook that is registered and never fires.
t30="$TMP/section-refresh"; mkdir -p "$t30"
(
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  # Content on BOTH sides of the section. Only leading content was pinned at
  # first, and a mutant that let the replacement run to end-of-file survived:
  # it would have eaten every project rule written after the graphify block.
  printf '# proj\n\nkeep-before\n\n## graphify\n\nold body stale-marker\n\n## project rules\n\nkeep-after\n' \
    > "$t30/CLAUDE.md"
  append_section_if_missing "$t30/CLAUDE.md" "## graphify" "## graphify

new body"
) >/dev/null 2>&1 || true
grep -q 'new body' "$t30/CLAUDE.md" \
  || fail "[30] a project that already had the section never received the corrected text"
[ "$(grep -c '^## graphify' "$t30/CLAUDE.md")" = 1 ] \
  || fail "[30] refreshing the section duplicated it: $(grep -c '^## graphify' "$t30/CLAUDE.md") copies"
grep -q 'stale-marker' "$t30/CLAUDE.md" \
  && fail "[30] the stale body survived the refresh"
for keep in keep-before keep-after '## project rules'; do
  grep -qF "$keep" "$t30/CLAUDE.md" \
    || fail "[30] refreshing the section ate '$keep' — content outside it is the project's, not ours"
done

echo "[31] the ledger counts a session once, however many times it ended"
# uptake-record.js takes p.transcript_path and rescans that ONE file from the
# top on every SessionEnd (uptake-record.js:143-153 — no cursor, no delta), then
# appends. A session that ends more than once (exit, clear, logout,
# prompt_input_exit, resume) therefore contributes several CUMULATIVE snapshots
# of the same growing transcript, and `trend` summed them as if they were
# disjoint. Measured on the real ledger: 72 rows over 50 distinct sessions, one
# session holding 10 rows, every multi-row session monotonic non-decreasing
# (0 of 6 with a falling counter). The overcount that reached this session's own
# conclusions: rg 9,703 vs 3,064 (+217%), serena 28 vs 8 (+250%), graphify 168
# vs 56 (+200%), ToolSearch 714 vs 254 (+181%), calls 45,455 vs 14,096.
#
# Both the producer comment (uptake-record.js:2) and the manifest entry claimed
# "one behavioural row per session", so the consumer was written to a contract
# the producer never kept. This pins the arithmetic, not the prose.
t31="$TMP/uptake-sessions"; mkdir -p "$t31/dup" "$t31/back"
# One session, three snapshots of the same transcript as it grew, plus a second
# session with one row. Correct answer: 2 sessions, serena 4+1=5, rg 12+2=14,
# calls 30+5=35. Summing rows gives serena 10, rg 28, calls 65.
{
  printf '{"ts":"2026-08-20T01:00:00Z","session":"dup","cwd":"/p","reason":"prompt_input_exit","calls":10,"nav":{"rg":5,"serena":2}}\n'
  printf '{"ts":"2026-08-20T02:00:00Z","session":"dup","cwd":"/p","reason":"other","calls":20,"nav":{"rg":9,"serena":3}}\n'
  printf '{"ts":"2026-08-20T03:00:00Z","session":"dup","cwd":"/p","reason":"other","calls":30,"nav":{"rg":12,"serena":4}}\n'
  printf '{"ts":"2026-08-20T04:00:00Z","session":"solo","cwd":"/p","reason":"other","calls":5,"nav":{"rg":2,"serena":1}}\n'
} > "$t31/dup/rows.jsonl"

run31() { OMA_UPTAKE_DIR="$t31/$1" bash "$ROOT/scripts/measure-uptake.sh" trend 2>&1; }
out31="$(run31 dup)"

# The collapse has to be stated. A number that silently changed meaning is how
# the wrong totals got quoted as evidence in the first place.
printf '%s\n' "$out31" | grep -qE 'sessions *: *2\b' \
  || fail "[31] four rows over two sessions were not reported as 2 sessions: $out31"
printf '%s\n' "$out31" | grep -q '4 rows' \
  || fail "[31] the collapse did not say how many rows it read: $out31"

# The three totals that were inflated. Asserted separately: a single alternation
# over them let a mutation deleting one survive, because the digits it matched
# were still present in another line.
printf '%s\n' "$out31" | grep -qE 'serena +2 +100\.0% +5\b' \
  || fail "[31] serena was not 5 (per-session latest) — summed rows give 10: $out31"
printf '%s\n' "$out31" | grep -qE 'rg/grep +2 +100\.0% +14\b' \
  || fail "[31] rg was not 14 (per-session latest) — summed rows give 28: $out31"
printf '%s\n' "$out31" | grep -qE 'total tool calls *: *35\b' \
  || fail "[31] tool calls were not 35 (per-session latest) — summed rows give 65: $out31"

# A rate is per session, so a channel used in both sessions is 100%, not 50%
# (which is what 2 carrying rows out of 4 would print).
printf '%s\n' "$out31" | grep -q '50\.0%' \
  && fail "[31] a rate was still computed over rows instead of sessions: $out31"

# Robustness, not a claim about the data: every multi-row session measured was
# monotonic, but a transcript can lose records to compaction. If a later
# snapshot is lower, the aggregate must not fall with it — otherwise a compacted
# session silently reports less work than it was already known to have done.
{
  printf '{"ts":"2026-08-21T01:00:00Z","session":"back","cwd":"/p","reason":"other","calls":40,"nav":{"rg":20,"serena":6}}\n'
  printf '{"ts":"2026-08-21T02:00:00Z","session":"back","cwd":"/p","reason":"other","calls":7,"nav":{"rg":3,"serena":1}}\n'
} > "$t31/back/rows.jsonl"
out31="$(run31 back)"
printf '%s\n' "$out31" | grep -qE 'serena +1 +100\.0% +6\b' \
  || fail "[31] a later, lower snapshot pulled the session total down: $out31"
printf '%s\n' "$out31" | grep -qE 'total tool calls *: *40\b' \
  || fail "[31] a later, lower snapshot pulled the call total down: $out31"

# The producer's own description has to stop promising one row per session, or
# the next reader writes the same summation again.
grep -q 'one behavioural row per session' "$ROOT/runtimes/claude/hooks/uptake-record.js" \
  && fail "[31] uptake-record.js still claims one row per session; it writes one per SessionEnd"
grep -q 'one behavioural row per session' "$ROOT/runtimes/claude/hooks/manifest.json" \
  && fail "[31] manifest.json still claims one row per session; it writes one per SessionEnd"

echo "[32] the ledger reports the 2026-08-16 tools only from rows that carry their counters"
# ocr / semantica / karpathy were installed 2026-08-16 and counted from that day.
# Every earlier row lacks the keys. A window of pre-install rows must say "not
# recorded", never "0 of N sessions" — that is the key-absent-vs-zero rule the
# ledger already applies to gate.* and serena_err, and this is its third
# instance, so it is pinned rather than assumed to carry over.
t32="$TMP/uptake-tools"; mkdir -p "$t32/pre" "$t32/mix"
printf '{"ts":"2026-08-10T00:00:00Z","session":"old","cwd":"/p","calls":5,"nav":{"rg":3}}\n' > "$t32/pre/rows.jsonl"
{
  printf '{"ts":"2026-08-10T00:00:00Z","session":"old","cwd":"/p","calls":5,"nav":{"rg":3}}\n'
  printf '{"ts":"2026-08-17T00:00:00Z","session":"n1","cwd":"/p","calls":9,"nav":{"rg":1,"ocr":2,"semantica":0},"skills":{"karpathy":1}}\n'
  printf '{"ts":"2026-08-17T01:00:00Z","session":"n2","cwd":"/p","calls":9,"nav":{"rg":1,"ocr":0,"semantica":0},"skills":{"karpathy":0}}\n'
} > "$t32/mix/rows.jsonl"
run32() { OMA_UPTAKE_DIR="$t32/$1" bash "$ROOT/scripts/measure-uptake.sh" trend 2>&1; }

out32="$(run32 pre)"
for label in 'ocr (Bash)' 'semantica (MCP)' 'karpathy skill'; do
  printf '%s\n' "$out32" | grep -qF "$label" \
    || fail "[32] tool line missing for '$label': $out32"
  printf '%s\n' "$out32" | grep -F "$label" | grep -q 'not recorded' \
    || fail "[32] pre-install rows were not reported as 'not recorded' for '$label': $out32"
done
printf '%s\n' "$out32" | grep -F 'ocr (Bash)' | grep -qE '0 of' \
  && fail "[32] a pre-install window printed '0 of N' for ocr — key-absent read as zero"

# Mixed window: the denominator is the two rows carrying the keys, not three.
out32="$(run32 mix)"
printf '%s\n' "$out32" | grep -F 'ocr (Bash)' | grep -qE '1 of 2 sessions \(50%\), 2 calls' \
  || fail "[32] ocr was not 1 of 2 carrying sessions with 2 calls: $out32"
printf '%s\n' "$out32" | grep -F 'semantica (MCP)' | grep -qE '0 of 2 sessions \(0%\), 0 calls' \
  || fail "[32] semantica carried at 0 was not reported as 0 of 2: $out32"
printf '%s\n' "$out32" | grep -F 'karpathy skill' | grep -qE '1 of 2 sessions \(50%\), 1 calls' \
  || fail "[32] karpathy was not 1 of 2 carrying sessions: $out32"
printf '%s\n' "$out32" | grep -F 'ocr (Bash)' | grep -qE 'of 3 ' \
  && fail "[32] the row without the key was counted in the denominator"

echo "[33] doctor names the live sessions that started before the hook registration"
# A hook registered in settings.json reaches only sessions started after it; a
# running claude reads settings once. sync said "restart" in prose and doctor
# said [OK] while the operator's four research sessions, all older than the
# file, ran without the hook. The check compares the OS clock: `ps lstart` of
# each live claude vs the settings mtime. Exercised here by moving the mtime
# around the start time of the claude processes that already exist on the
# machine running this suite — no live process is touched.
t33="$TMP/stale-sessions"; mkdir -p "$t33"
printf '{}\n' > "$t33/settings.json"
if pgrep -u "$(id -u)" -x claude >/dev/null 2>&1 || pgrep -u "$(id -u)" -f '(^|/)claude( |$)' >/dev/null 2>&1; then
  # settings newer than every live session -> every one is stale
  touch -t "$(( $(date +%Y) + 1 ))01010000" "$t33/settings.json"
  # `set -e` would end the suite on the non-zero return this branch EXPECTS.
  rc33=0; out33="$(bash -c "source '$ROOT/lib/common.sh' 2>/dev/null; report_stale_sessions '$t33/settings.json'" 2>&1)" || rc33=$?
  printf '%s\n' "$out33" | grep -q '\[STALE\] pid [0-9]* started' \
    || fail "[33] a settings.json newer than every live claude produced no [STALE] line: $out33"
  printf '%s\n' "$out33" | grep -qE 'restart them' \
    || fail "[33] stale sessions were listed without saying to restart them: $out33"
  [ "$rc33" -ne 0 ] || fail "[33] stale sessions found but the function returned 0"
  # settings older than every live session -> none stale, exit 0
  touch -t 200001010000 "$t33/settings.json"
  rc33=0; out33="$(bash -c "source '$ROOT/lib/common.sh' 2>/dev/null; report_stale_sessions '$t33/settings.json'" 2>&1)" || rc33=$?
  printf '%s\n' "$out33" | grep -q '\[STALE\]' \
    && fail "[33] a settings.json older than every session still flagged one as stale: $out33"
  printf '%s\n' "$out33" | grep -qE '\[OK\] all [0-9]+ live session' \
    || fail "[33] no stale sessions but no [OK] line naming the live count: $out33"
  [ "$rc33" -eq 0 ] || fail "[33] nothing stale but the function returned $rc33"
else
  echo "  (no live claude on this machine — judgement not exercised)"
fi
# The doctor section and the sync closing line both call it; assert the
# wiring, since a helper nobody calls is the shape this harness keeps finding.
# Other users' sessions on a shared server were listed as [STALE] (23 of 26 on
# one cluster): both pgrep calls must stay scoped to the current uid.
[ "$(grep -o 'pgrep -u "\$(id -u)"' "$ROOT/lib/common.sh" | wc -l)" -ge 2 ] \
  || fail "[33] report_stale_sessions pgrep is not scoped to the current user"
grep -q 'report_stale_sessions "\$CONFIG_DIR/settings.json"' "$ROOT/lib/doctor/claude.sh" \
  || fail "[33] doctor does not call report_stale_sessions"
grep -q 'report_stale_sessions "\$CONFIG_DIR/settings.json"' "$ROOT/lib/sync.sh" \
  || fail "[33] sync closing line does not call report_stale_sessions"

echo "[34] GJC / OMO / Herdr configuration is portable, merged, and idempotent"
t34="$TMP/agent-clis"; h34="$t34/home"; b34="$t34/bin"
mkdir -p "$h34/.gjc/agent" "$h34/.omo/agent" "$h34/.config/herdr" "$b34" \
  "$h34/.gemini/config" "$h34/.claude/skills/herdr"
cat > "$b34/herdr" <<'SH'
#!/bin/sh
case "${1:-}" in
  config|server) exit 0 ;;
  *) exit 1 ;;
esac
SH
printf '#!/bin/sh\nexit 0\n' > "$b34/tmux"
chmod +x "$b34/herdr" "$b34/tmux"
# A legacy `herdr --skill` file from an older sync must be cleaned up.
printf '%s\n' '---' 'name: herdr' '---' > "$h34/.claude/skills/herdr/SKILL.md"
printf '%s\n' '{"orca": {"Stop": []}}' > "$h34/.gemini/config/hooks.json"
# User line kept; an unmarked hand-installed managed line is folded into the block.
{ printf '%s\n' 'set -g mouse on'; grep -m1 '^set-hook' "$ROOT/runtimes/herdr-app/tmux.conf"; } > "$h34/.tmux.conf"
cat > "$h34/.gjc/agent/keybindings.json" <<'JSON'
{"foreign.gjc.action":"keep"}
JSON
cat > "$h34/.omo/agent/keybindings.json" <<'JSON'
{"foreign.omo.action":"keep"}
JSON
cat > "$h34/.config/herdr/config.toml" <<'TOML'
onboarding = false
[keys]
prefix = "f12"
[ui]
mouse_capture = true
TOML
cat > "$h34/.bashrc" <<'SH'
# user content
export KEEP_ME=1
SH
run34() {
  HOME="$h34" \
  XDG_CONFIG_HOME="$h34/.config" \
  GJC_CODING_AGENT_DIR="$h34/.gjc/agent" \
  OMO_CODING_AGENT_DIR="$h34/.omo/agent" \
  HERDR_CONFIG_DIR="$h34/.config/herdr" \
  PATH="$b34:/usr/bin:/bin" \
  bash -c "
    SCRIPT_DIR='$ROOT'
    LOG_FILE='$t34/sync.log'
    WARNINGS=0
    ERRORS=0
    source '$ROOT/lib/common.sh'
    source '$ROOT/lib/sync/agent-clis.sh'
    sync_agent_cli_configs
    test \"\$ERRORS\" -eq 0
  " >/dev/null
}
run34
python3 - "$h34" "$ROOT" <<'PY' || fail "[34] managed agent config did not merge correctly"
import json, sys
from pathlib import Path
home, root = map(Path, sys.argv[1:3])
for agent, foreign in (("gjc", "foreign.gjc.action"), ("omo", "foreign.omo.action")):
    actual = json.loads((home / f".{agent}/agent/keybindings.json").read_text())
    managed = json.loads((root / f"runtimes/{agent}/keybindings.json").read_text())
    assert actual[foreign] == "keep"
    assert all(actual.get(k) == v for k, v in managed.items())
herdr = (home / ".config/herdr/config.toml").read_text()
assert 'prefix = "ctrl+v"' in herdr
assert "[ui]" in herdr and "mouse_capture = true" in herdr
bashrc = (home / ".bashrc").read_text()
assert "export KEEP_ME=1" in bashrc
assert bashrc.count("oh-my-agent-env:herdr-agents >>>") == 1
hooks = json.loads((home / ".gemini/config/hooks.json").read_text())
assert hooks["orca"] == {"Stop": []}
cmd = f"{home}/.local/bin/agy-app-herdr hook "
assert hooks["herdr-agy-app"]["Stop"][0]["command"] == cmd + "Stop"
assert hooks["herdr-agy-app"]["PreToolUse"][0]["hooks"][0]["command"] == cmd + "PreToolUse"
tmux = (home / ".tmux.conf").read_text()
managed = (root / "runtimes/herdr-app/tmux.conf").read_text().strip()
assert tmux.startswith("set -g mouse on\n")
assert tmux.count("set-hook") == managed.count("set-hook")
assert f"# >>> oh-my-agent-env:herdr-app >>>\n{managed}\n# <<< oh-my-agent-env:herdr-app <<<\n" in tmux
assert "session-created[77]" in tmux
assert "client-attached[78]" in tmux
assert "client-session-changed[78]" in tmux
assert "--managed-hook=oh-my-env-oms-mouse-78" in tmux
assert "#{==:#{client-attached[78]}," in tmux
assert "set-option -go" in tmux
assert not any("#{m:" in line for line in tmux.splitlines() if "[78]" in line)  # mouse hook identity is exact, never a glob
assert "set -s extended-keys on" in tmux
assert "session-created[78]" not in tmux
PY
test -L "$h34/.local/bin/gjc-herdr" || fail "[34] gjc-herdr wrapper was not linked"
test -L "$h34/.local/bin/omo-herdr" || fail "[34] omo-herdr wrapper was not linked"
test -L "$h34/.local/bin/agy-app-herdr" || fail "[34] agy-app-herdr was not linked"
test -L "$h34/.local/bin/herdr-tmux-osc" || fail "[34] herdr-tmux-osc was not linked"
[ "$(readlink "$h34/.claude/rules/herdr-agent-tree.md")" = "$ROOT/runtimes/claude/rules/herdr-agent-tree.md" ] \
  || fail "[34] the user Claude rule was not linked"
[ "$(readlink "$h34/.omo/agent/AGENTS.md")" = "$ROOT/runtimes/omo/AGENTS.md" ] \
  || fail "[34] the OMO global AGENTS.md was not linked"
for rc in .bashrc .bash_profile; do
  [ "$(grep -c '^# >>> oh-my-agent-env:shell >>>$' "$h34/$rc")" = 1 ] \
    || fail "[34] $rc does not hold exactly one shared shell block"
done
grep -q 'export KEEP_ME=1' "$h34/.bashrc" || fail "[34] the shell block clobbered existing .bashrc text"
# Local aliases win, missing ones are added, and a second load is a no-op.
out34="$(HOME="$h34" bash --norc --noprofile -ic "alias e='vim'; . '$ROOT/shell/bashrc.sh'; . '$ROOT/shell/bashrc.sh'; alias e; alias cdp" 2>/dev/null)"
printf '%s\n' "$out34" | grep -qx "alias e='vim'" || fail "[34] shell/bashrc.sh overrode a local alias: $out34"
printf '%s\n' "$out34" | grep -qx "alias cdp='cd ..'" || fail "[34] shell/bashrc.sh did not add a shared alias: $out34"
# nvm is loaded only when no other node is on PATH.
mkdir -p "$h34/.nvm/bin" "$h34/sysbin"
printf '#!/bin/sh\n' > "$h34/.nvm/bin/node"; cp "$h34/.nvm/bin/node" "$h34/sysbin/node"
chmod +x "$h34/.nvm/bin/node" "$h34/sysbin/node"
printf 'PATH="%s/.nvm/bin:$PATH"; : > "%s/.nvm/loaded"\n' "$h34" "$h34" > "$h34/.nvm/nvm.sh"
out34="$(HOME="$h34" PATH="$h34/none" "$BASH" --norc --noprofile -c ". '$ROOT/shell/bashrc.sh'; command -v node")"
[ "$out34" = "$h34/.nvm/bin/node" ] || fail "[34] nvm node not loaded when PATH had none: $out34"
rm -f "$h34/.nvm/loaded"
out34="$(HOME="$h34" PATH="$h34/sysbin" "$BASH" --norc --noprofile -c ". '$ROOT/shell/bashrc.sh'; command -v node")"
[ "$out34" = "$h34/sysbin/node" ] && test ! -e "$h34/.nvm/loaded" \
  || fail "[34] nvm loaded although PATH already had node: $out34"
test ! -e "$h34/.local/bin/herdr-agent-tree" \
  || fail "[34] herdr-agent-tree linked without herdr-app"
test ! -e "$h34/.config/herdr-app" || fail "[34] herdr-app mod installed without herdr-app"
test "$(readlink "$h34/.local/bin/herdr-view")" = "$ROOT/runtimes/herdr-app/bin/herdr-view" \
  || fail "[34] missing remote herdr-view"
test "$(readlink "$h34/.local/bin/herdr-xmsg-peer")" = "$ROOT/runtimes/herdr-app/bin/herdr-xmsg-peer" \
  || fail "[34] missing remote herdr-xmsg-peer"
test "$(readlink "$h34/.local/bin/herdr-peer")" = "$ROOT/runtimes/herdr-app/bin/herdr-peer" \
  || fail "[34] missing remote herdr-peer"
(cd / && "$h34/.local/bin/herdr-peer" --help >/dev/null) || fail "[34] linked herdr-peer failed without herdr-app"
(cd / && HOME="$h34" "$h34/.local/bin/herdr-xmsg-peer" --help >/dev/null && "$h34/.local/bin/herdr-xmsg-peer" bootstrap --help >/dev/null) \
  || fail "[34] linked peer failed without herdr-app"
for cmd34 in viewer-fetch pymol-render viewer-image viewer-3d viewer-html herdr-xmsg xmsg-board; do
  test ! -L "$h34/.local/bin/$cmd34" || fail "[34] $cmd34 linked without herdr-app"
done
h34_app="$t34/home-herdr-app"; b34_app="$t34/bin-herdr-app"
mkdir -p "$h34_app" "$b34_app"
printf '#!/bin/sh\nexit 0\n' > "$b34_app/herdr-app"
chmod +x "$b34_app/herdr-app"
sync34_app() {
  HOME="$h34_app" PATH="$b34_app:$b34:/usr/bin:/bin" \
    SCRIPT_DIR="$ROOT" LOG_FILE="$t34/herdr-app.log" bash -c '
      WARNINGS=0 ERRORS=0
      source "$SCRIPT_DIR/lib/common.sh"
      source "$SCRIPT_DIR/lib/sync/agent-clis.sh"
      sync_herdr_app
      test "$ERRORS" -eq "$1"
    ' bash "$1" >/dev/null
}
app34="$h34_app/.config/herdr-app"
for pass34 in 1 2; do
  sync34_app 0 || fail "[34] herdr-app sync $pass34 failed"
  for cmd34 in herdr-agent-tree herdr-view viewer-fetch pymol-render viewer-image viewer-3d viewer-html herdr-xmsg-peer herdr-peer herdr-xmsg xmsg-board; do
    test "$(readlink "$h34_app/.local/bin/$cmd34")" = "$ROOT/runtimes/herdr-app/bin/$cmd34" \
      && test -x "$h34_app/.local/bin/$cmd34" || fail "[34] bad $cmd34 link"
  done
  for f34 in mods/my-agents/{main.js,stand.js,mod.json} mods/viewer-image/{main.js,state.js,link.js,layout.js,mod.json} \
    mods/viewer-3d/{main.js,link.js,layout.js,mod.json} mods/viewer-html/{main.js,link.js,layout.js,mod.json} \
    mods/xmsg-board/{main.js,state.js,ui.js,views.js,mod.json} layouts/my-layout.json; do
    cmp -s "$ROOT/runtimes/herdr-app/$f34" "$app34/$f34" || fail "[34] sync $pass34 changed $f34"
  done
  (cd / && HOME="$h34_app" "$h34_app/.local/bin/herdr-xmsg" list-projects) | grep -qxF '[]' \
    || fail "[34] linked Hub did not list an empty default root"
  (cd / && HOME="$h34_app" "$h34_app/.local/bin/herdr-xmsg" watch --help >/dev/null) \
    || fail "[34] linked Hub watch --help failed"
  doc34_rc=0
  doc34_out="$(cd / && HOME="$h34_app" "$h34_app/.local/bin/herdr-xmsg" doctor --local-only)" || doc34_rc=$?
  printf '%s\n' "$doc34_out" | python3 -c '
import json, sys
r = json.load(sys.stdin)
rc = int(sys.argv[1])
assert r["mode"] == "local-only" and r["projects"] == []
assert r["checks"]["skills"]["gemini_skipped"] is True
assert set(r["checks"]) == {"tools", "registry", "skills"}
assert (rc == 0) == bool(r["ok"])
if r["checks"]["tools"]["oms"] and r["checks"]["tools"]["git"]:
    assert r["ok"] is True and rc == 0
' "$doc34_rc" || fail "[34] linked Hub doctor --local-only failed"
  test ! -e "$h34_app/.local/state/herdr-xmsg" || fail "[34] list-projects/doctor provisioned Hub state"
  python3 - "$app34" <<'PY'
import json, stat, sys
from pathlib import Path
app = Path(sys.argv[1])
assert json.loads((app / "layouts/my-layout.json").read_text())["link_handlers"] == ["viewer-image", "viewer-3d", "viewer-html"]
for path in [app / "layouts/my-layout.json", *app.glob("mods/*/*")]:
    assert stat.S_IMODE(path.stat().st_mode) == 0o644, path
PY
  if [ "$pass34" = 1 ]; then
    # Earlier installs kept mktemp's mode even when the bytes were current.
    chmod 0600 "$app34/mods/viewer-image/main.js" "$app34/mods/xmsg-board/main.js" "$app34/layouts/my-layout.json"
  fi
done
python3 - "$t34/pixel.png" <<'PY'
import base64, pathlib, sys
pathlib.Path(sys.argv[1]).write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
PY
HOME="$h34_app" HERDR_APP_HOME="$app34" "$h34_app/.local/bin/viewer-fetch" "$t34/pixel.png" \
  | python3 -c 'import json,sys,pathlib; r=json.load(sys.stdin); assert r["ok"] and r["kind"]=="image" and pathlib.Path(r["file"]).read_bytes()==pathlib.Path(sys.argv[1]).read_bytes()' "$t34/pixel.png" \
  || fail "[34] installed viewer-fetch failed PNG round trip"
mkdir "$t34/outside"
echo keep > "$t34/outside/link.js"
for f34 in mods/viewer-image mods/viewer-image/link.js mods/viewer-3d mods/viewer-3d/link.js \
  mods/viewer-html mods/viewer-html/link.js mods/xmsg-board mods/xmsg-board/main.js layouts/my-layout.json; do
  mv "$app34/$f34" "$app34/$f34.orig"
  if [ -d "$app34/$f34.orig" ]; then
    ln -s "$t34/outside" "$app34/$f34"
  else
    ln -s "$t34/outside/link.js" "$app34/$f34"
  fi
  sync34_app 1 || fail "[34] expected refusal for linked $f34"
  test -L "$app34/$f34" && test "$(cat "$t34/outside/link.js")" = keep && test ! -e "$t34/outside/main.js" \
    || fail "[34] wrote through linked $f34"
  unlink "$app34/$f34"
  mv "$app34/$f34.orig" "$app34/$f34"
done
for skill_root in \
  "$h34/.gjc/agent/skills" \
  "$h34/.claude/skills" \
  "$h34/.codex/skills" \
  "$h34/.agents/skills"; do
  test ! -e "$skill_root/herdr" \
    || fail "[34] legacy herdr skill left in $skill_root"
  for skill in herdr-council herdr-app herdr-xmsg; do
    cmp -s "$ROOT/skills/$skill/SKILL.md" "$skill_root/$skill/SKILL.md" \
      || fail "[34] $skill skill missing or different in $skill_root"
  done
done
test ! -e "$h34/.gemini/skills/herdr-xmsg" \
  || fail "[34] herdr-xmsg must skip GEMINI_DIR to avoid Antigravity duplicate load"
cmp -s "$ROOT/runtimes/omo/extensions/herdr-omp-agent-state.ts" \
  "$h34/.omo/agent/extensions/herdr-omp-agent-state.ts" \
  || fail "[34] OMO herdr agent-state extension was not deployed"
# setup.sh runs under `set -e`: a GJC that rejects every setting (e.g. a broken
# native module) must degrade to warnings, not abort before the herdr steps.
h34_gjcfail="$t34/home-gjc-fail"; b34_gjcfail="$t34/bin-gjc-fail"
mkdir -p "$h34_gjcfail/.gjc/agent" "$h34_gjcfail/.omo/agent" "$b34_gjcfail"
cp "$b34/herdr" "$b34_gjcfail/herdr"
printf '#!/bin/sh\nexit 1\n' > "$b34_gjcfail/gjc"
chmod +x "$b34_gjcfail/gjc"
HOME="$h34_gjcfail" \
XDG_CONFIG_HOME="$h34_gjcfail/.config" \
GJC_CODING_AGENT_DIR="$h34_gjcfail/.gjc/agent" \
OMO_CODING_AGENT_DIR="$h34_gjcfail/.omo/agent" \
HERDR_CONFIG_DIR="$h34_gjcfail/.config/herdr" \
PATH="$b34_gjcfail:/usr/bin:/bin" \
bash -c "
  set -e
  SCRIPT_DIR='$ROOT'
  LOG_FILE='$t34/gjc-fail.log'
  WARNINGS=0
  ERRORS=0
  source '$ROOT/lib/common.sh'
  source '$ROOT/lib/sync/agent-clis.sh'
  sync_agent_cli_configs
" >/dev/null || fail "[34] sync aborted under set -e when GJC rejected settings"
test -f "$h34_gjcfail/.claude/skills/herdr-council/SKILL.md" \
  || fail "[34] herdr skills skipped after GJC settings failure"
test -f "$h34_gjcfail/.omo/agent/extensions/herdr-omp-agent-state.ts" \
  || fail "[34] OMO herdr extension skipped after GJC settings failure"
h34_partial="$t34/home-partial"
mkdir -p "$h34_partial"
touch "$h34_partial/.codex-block"
HOME="$h34_partial" \
CONFIG_DIR="$h34_partial/.claude" \
CODEX_DIR="$h34_partial/.codex-block" \
AGENTS_DIR="$h34_partial/.agents" \
GJC_CODING_AGENT_DIR="$h34_partial/.gjc/agent" \
PATH="$b34:/usr/bin:/bin" \
bash -c "
  SCRIPT_DIR='$ROOT'
  LOG_FILE='$t34/partial.log'
  WARNINGS=0
  ERRORS=0
  source '$ROOT/lib/common.sh'
  source '$ROOT/lib/sync/agent-clis.sh'
  sync_herdr_skill
  test \"\$WARNINGS\" -eq 3
" > "$t34/partial.out"
grep -q '\[WARN\] herdr-council skill partially installed (3/4 scan roots)' "$t34/partial.out" \
  || fail "[34] partial herdr-council deployment was not summarized"
grep -q '\[WARN\] herdr-app skill partially installed (3/4 scan roots)' "$t34/partial.out" \
  || fail "[34] partial herdr-app deployment was not summarized"
grep -q '\[WARN\] herdr-xmsg skill partially installed (3/4 scan roots)' "$t34/partial.out" \
  || fail "[34] partial herdr-xmsg deployment was not summarized"
if grep -q '\[OK\] herdr-council skill installed' "$t34/partial.out"; then
  fail "[34] partial herdr-council deployment was reported as OK"
fi
h34_copy_fail="$t34/home-copy-fail"
mkdir -p "$h34_copy_fail/.codex/skills/herdr-council/SKILL.md"
HOME="$h34_copy_fail" \
CONFIG_DIR="$h34_copy_fail/.claude" \
CODEX_DIR="$h34_copy_fail/.codex" \
AGENTS_DIR="$h34_copy_fail/.agents" \
GJC_CODING_AGENT_DIR="$h34_copy_fail/.gjc/agent" \
PATH="$b34:/usr/bin:/bin" \
bash -c "
  SCRIPT_DIR='$ROOT'
  LOG_FILE='$t34/copy-fail.log'
  WARNINGS=0
  ERRORS=0
  source '$ROOT/lib/common.sh'
  source '$ROOT/lib/sync/agent-clis.sh'
  sync_herdr_skill
  test \"\$WARNINGS\" -eq 1
" > "$t34/copy-fail.out"
grep -q '\[WARN\] herdr-council target is a directory' "$t34/copy-fail.out" \
  || fail "[34] directory-shaped council target was not rejected"
grep -q '\[WARN\] herdr-council skill partially installed (3/4 scan roots)' "$t34/copy-fail.out" \
  || fail "[34] council copy failure was not summarized"
if grep -q '\[OK\] herdr-council skill installed' "$t34/copy-fail.out"; then
  fail "[34] failed herdr-council copy was reported as OK"
fi
h34_doctor="$t34/home-doctor"
cp -a "$h34" "$h34_doctor"
HOME="$h34_doctor" \
CONFIG_DIR="$h34_doctor/.claude" \
CODEX_DIR="$h34_doctor/.codex" \
AGENTS_DIR="$h34_doctor/.agents" \
GJC_CODING_AGENT_DIR="$h34_doctor/.gjc/agent" \
PATH="$b34:/usr/bin:/bin" \
bash -c "
  SCRIPT_DIR='$ROOT'
  WARNINGS=0
  source '$ROOT/lib/doctor/local-prereqs.sh'
  check_herdr_skill_roots
  test \"\$WARNINGS\" -eq 0
" > "$t34/doctor-ok.out"
test "$(grep -c '\[OK\]   herdr-council skill' "$t34/doctor-ok.out")" -eq 4 \
  || fail "[34] doctor did not validate every herdr-council root"
test "$(grep -c '\[OK\]   herdr-app skill' "$t34/doctor-ok.out")" -eq 4 \
  || fail "[34] doctor did not validate every herdr-app root"
test "$(grep -c '\[OK\]   herdr-xmsg skill' "$t34/doctor-ok.out")" -eq 4 \
  || fail "[34] doctor did not validate every herdr-xmsg root"
grep -q '\[OK\]   OMO herdr agent-state extension' "$t34/doctor-ok.out" \
  || fail "[34] doctor did not validate the OMO herdr extension"
printf '%s\n' 'drift' > "$h34_doctor/.codex/skills/herdr-council/SKILL.md"
HOME="$h34_doctor" \
CONFIG_DIR="$h34_doctor/.claude" \
CODEX_DIR="$h34_doctor/.codex" \
AGENTS_DIR="$h34_doctor/.agents" \
GJC_CODING_AGENT_DIR="$h34_doctor/.gjc/agent" \
PATH="$b34:/usr/bin:/bin" \
bash -c "
  SCRIPT_DIR='$ROOT'
  WARNINGS=0
  source '$ROOT/lib/doctor/local-prereqs.sh'
  check_herdr_skill_roots
  test \"\$WARNINGS\" -eq 1
" > "$t34/doctor-drift.out"
grep -q '\[MISS\] herdr-council skill (Codex scan root' "$t34/doctor-drift.out" \
  || fail "[34] doctor did not detect Codex council drift"
rm -f "$h34_doctor/.omo/agent/extensions/herdr-omp-agent-state.ts"
HOME="$h34_doctor" \
CONFIG_DIR="$h34_doctor/.claude" \
CODEX_DIR="$h34_doctor/.codex" \
AGENTS_DIR="$h34_doctor/.agents" \
GJC_CODING_AGENT_DIR="$h34_doctor/.gjc/agent" \
PATH="$b34:/usr/bin:/bin" \
bash -c "
  SCRIPT_DIR='$ROOT'
  WARNINGS=0
  source '$ROOT/lib/doctor/local-prereqs.sh'
  check_herdr_skill_roots
  test \"\$WARNINGS\" -eq 2
" > "$t34/doctor-ext.out" || fail "[34] doctor warning count wrong without OMO extension"
grep -q '\[MISS\] OMO herdr agent-state extension' "$t34/doctor-ext.out" \
  || fail "[34] doctor did not detect missing OMO herdr extension"
cp -a "$h34" "$t34/snapshot"
run34
diff -ru "$t34/snapshot" "$h34" \
  || fail "[34] a second local config sync was not idempotent"
grep -q 'https://herdr.dev/install.sh' "$ROOT/lib/sync/agent-clis.sh" \
  || fail "[34] Herdr installer is not wired"
grep -q 'npm install -g omo-ai' "$ROOT/lib/sync/agent-clis.sh" \
  || fail "[34] OMO installer is not wired"
grep -q 'bun install -g gajae-code' "$ROOT/lib/sync/agent-clis.sh" \
  || fail "[34] GJC installer is not wired"
grep -q 'sync_agent_cli_configs' "$ROOT/lib/sync.sh" \
  || fail "[34] local agent configuration is not called by sync"
grep -q 'sync_agent_cli_install' "$ROOT/lib/sync.sh" \
  || fail "[34] agent installers are not called by sync"
# A managed Codex MCP binary that is not installed (e.g. serena) must be skipped,
# not abort setup.sh's `set -e` sync before the framework installers run.
h34_mcp="$t34/home-codex-mcp"
mkdir -p "$h34_mcp/.codex"
printf 'model = "x"\n' > "$h34_mcp/.codex/config.toml"
HOME="$h34_mcp" PATH="/usr/bin:/bin" bash -c "
  set -e
  SCRIPT_DIR='$ROOT'; LOG_FILE='$t34/codex-mcp.log'; WARNINGS=0; ERRORS=0
  source '$ROOT/lib/common.sh'
  CODEX_DIR=\"\$HOME/.codex\"
  ensure_codex_mcp_paths
  echo REACHED
" > "$t34/codex-mcp.out" 2>&1 || true
grep -q '^REACHED$' "$t34/codex-mcp.out" \
  || fail "[34] ensure_codex_mcp_paths aborted under set -e on a missing MCP binary"
# graft is installed by sync_external_tools, after both earlier sync_graft_hooks
# calls; without a later call a fresh machine needs a second sync to wire hooks.
awk '/^ *sync_external_tools$/{t=NR} /^ *sync_graft_hooks$/{h=NR} END{exit !(t && h > t)}' "$ROOT/lib/sync.sh" \
  || fail "[34] graft hooks are not wired after graft is installed"

echo "[35] sync retires the repo's global rules without touching OMS links"
t35="$TMP/retire"; mkdir -p "$t35/claude" "$t35/codex" "$t35/gemini" "$t35/oms"
printf 'OMS rules\n' > "$t35/oms/global-AGENTS.md"
ln -s "$t35/oms/global-AGENTS.md" "$t35/claude/CLAUDE.md"
ln -s "$ROOT/runtimes/codex/instructions.md" "$t35/codex/instructions.md"
(
  SCRIPT_DIR="$ROOT"; CONFIG_DIR="$t35/claude"; CODEX_DIR="$t35/codex"; GEMINI_DIR="$t35/gemini"
  LOG_FILE="$t35/log"
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh"
  # shellcheck disable=SC1091
  source "$ROOT/lib/sync/rules.sh"
  printf 'mine above\n%s\nold rules\n%s\nmine below\n' "$OMA_BLOCK_BEGIN" "$OMA_BLOCK_END" > "$CODEX_DIR/AGENTS.md"
  printf '%s\nold rules\n%s\n' "$OMA_BLOCK_BEGIN" "$OMA_BLOCK_END" > "$GEMINI_DIR/GEMINI.md"
  retire_global_rules && retire_global_rules
) > "$t35/out" 2>&1 || fail "[35] retire_global_rules failed: $(cat "$t35/out")"
[ "$(readlink "$t35/claude/CLAUDE.md")" = "$t35/oms/global-AGENTS.md" ] \
  && [ "$(cat "$t35/oms/global-AGENTS.md")" = "OMS rules" ] \
  || fail "[35] the OMS symlink or its target was modified"
[ "$(cat "$t35/codex/AGENTS.md")" = "$(printf 'mine above\n\nmine below')" ] \
  || fail "[35] user text around the env block was not kept: $(cat "$t35/codex/AGENTS.md")"
[ ! -e "$t35/gemini/GEMINI.md" ] || fail "[35] a file holding only the env block was not removed"
[ ! -e "$t35/codex/instructions.md" ] || fail "[35] the instructions.md link into the repo was not removed"

echo "[36] codex: the standalone install is canonical; npm copies (incl. off-PATH nvm) are found and uninstalled"
t36="$TMP/codex-home"
rel="$t36/.codex/packages/standalone/releases/0.1.0-test/bin"
npmp="$t36/.npm-global"
nvmp="$t36/.nvm/versions/node/v0.0.1"
mkdir -p "$rel" "$t36/.local/bin"
printf '#!/bin/sh\n' > "$rel/codex"; chmod +x "$rel/codex"
for pfx in "$npmp" "$nvmp"; do
  mkdir -p "$pfx/bin" "$pfx/lib/node_modules/@openai/codex/bin"
  printf '#!/bin/sh\n' > "$pfx/lib/node_modules/@openai/codex/bin/codex.js"
  chmod +x "$pfx/lib/node_modules/@openai/codex/bin/codex.js"
  ln -s ../lib/node_modules/@openai/codex/bin/codex.js "$pfx/bin/codex"
done
ln -s "$rel/codex" "$t36/.local/bin/codex"
out36="$(
  HOME="$t36"; USER_NPM_PREFIX="$npmp"; unset CODEX_HOME NVM_DIR
  PATH="$t36/.local/bin:$npmp/bin:/usr/bin:/bin"
  # stub: `npm config get prefix` and `npm uninstall -g --prefix P pkg`
  npm() {
    case "$1" in
      config) echo "$npmp" ;;
      uninstall) rm -rf "$4/lib/node_modules/$5" "$4/bin/codex" ;;
    esac
  }
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh"
  codex_standalone && echo "standalone=yes"
  codex_duplicates
  codex_remove_npm_copies
  [ -z "$(codex_duplicates)" ] && echo "after-remove=clean"
  rm "$t36/.local/bin/codex"; printf '#!/bin/sh\n' > "$t36/.local/bin/codex"; chmod +x "$t36/.local/bin/codex"
  codex_standalone || echo "wrapper=rejected"
  # without the standalone install, npm copies must be kept (the only codex left)
  mkdir -p "$npmp/lib/node_modules/@openai/codex/bin"
  printf '#!/bin/sh\n' > "$npmp/lib/node_modules/@openai/codex/bin/codex.js"
  chmod +x "$npmp/lib/node_modules/@openai/codex/bin/codex.js"
  ln -s ../lib/node_modules/@openai/codex/bin/codex.js "$npmp/bin/codex"
  [ -z "$(codex_remove_npm_copies)" ] && [ -e "$npmp/bin/codex" ] && echo "no-standalone=kept"
)"
case "$out36" in *no-standalone=kept*) ;; *) fail "[36] npm copies were removed while the standalone install was missing: $out36" ;; esac
case "$out36" in *standalone=yes*) ;; *) fail "[36] the standalone link was not recognised: $out36" ;; esac
case "$out36" in *wrapper=rejected*) ;; *) fail "[36] a plain ~/.local/bin/codex file passed as standalone: $out36" ;; esac
printf '%s\n' "$out36" | grep -qF "$npmp/bin/codex	npm uninstall -g --prefix '$npmp' @openai/codex" \
  || fail "[36] the npm copy was not reported with its uninstall command: $out36"
printf '%s\n' "$out36" | grep -qF "$nvmp/bin/codex	npm uninstall -g --prefix '$nvmp' @openai/codex" \
  || fail "[36] the off-PATH nvm copy was not reported: $out36"
for pfx in "$npmp" "$nvmp"; do
  printf '%s\n' "$out36" | grep -qF "$pfx/bin/codex	removed" \
    || fail "[36] npm copy under $pfx was not uninstalled: $out36"
done
case "$out36" in *after-remove=clean*) ;; *) fail "[36] duplicates remained after removal: $out36" ;; esac
printf '%s\n' "$out36" | grep -qF "$t36/.local/bin/codex	" \
  && fail "[36] the canonical ~/.local/bin/codex was reported as a duplicate"


echo "[37] sync locks the agent credential dirs to 0700"
# Tokens and transcripts live there; umask 002/022 left them readable on the
# shared servers. A symlinked dir is not ours to chmod and must be left alone.
t37="$TMP/t37"; mkdir -p "$t37/.claude" "$t37/.codex" "$t37/elsewhere"
chmod 775 "$t37/.claude" "$t37/.codex"; chmod 755 "$t37/elsewhere"
ln -s "$t37/elsewhere" "$t37/.gemini"
(
  HOME="$t37"; LOG_FILE="$TMP/t37.log"; SCRIPT_DIR="$ROOT"
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  lock_credential_dirs >/dev/null
)
for d in .claude .codex; do
  m="$(stat -c '%a' "$t37/$d" 2>/dev/null || stat -f '%Lp' "$t37/$d")"
  [ "$m" = 700 ] || fail "[37] $d left at mode $m"
done
m="$(stat -c '%a' "$t37/elsewhere" 2>/dev/null || stat -f '%Lp' "$t37/elsewhere")"
[ "$m" = 755 ] || fail "[37] a symlinked credential dir was chmodded through the link ($m)"
grep -q '^  lock_credential_dirs$' "$ROOT/lib/sync.sh" || fail "[37] cmd_sync no longer calls lock_credential_dirs"
echo "[38] tool-versions.env pins reach their installers; older versions are upgraded"
(
  SCRIPT_DIR="$ROOT"; LOG_FILE="$TMP/t38.log"
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  # shellcheck disable=SC1091
  . "$ROOT/tool-versions.env"
  for v in RTK_VERSION GRAPHIFY_VERSION CODEX_VERSION OMO_VERSION HC_VERSION; do
    val="${!v:-}"
    printf '%s\n' "$val" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' || { echo "$v is not x.y.z: '$val'"; exit 1; }
  done
  version_ok 0.38.0 0.38.0 || { echo "equal version rejected"; exit 1; }
  version_ok 0.9.120 0.9.97 || { echo "0.9.120 >= 0.9.97 rejected (not numeric order)"; exit 1; }
  version_ok 5.1.48 5.1.83 && { echo "5.1.48 passed a 5.1.83 pin"; exit 1; }
  version_ok "" 0.1.22 && { echo "missing version passed"; exit 1; }
  version_ok 1.2.1 "$RTK_VERSION" && ! version_ok 0.37.9 "$RTK_VERSION" || { echo "RTK pin below 0.38.0"; exit 1; }
  exit 0
) || fail "[38] version pins or version_ok are broken"
grep -q '^\. "\$SCRIPT_DIR/tool-versions.env"$' "$ROOT/lib/sync.sh" || fail "[38] sync no longer loads tool-versions.env"
grep -q 'RTK_VERSION=v\$RTK_MIN_VERSION sh' "$ROOT/lib/sync/frameworks.sh" || fail "[38] rtk installer ignores the pin"
grep -q 'graphifyy==\$GRAPHIFY_VERSION' "$ROOT/lib/sync/frameworks.sh" || fail "[38] graphify install ignores the pin"
grep -q "CODEX_RELEASE='\"\$CODEX_VERSION\"'" "$ROOT/lib/sync/external-tools.sh" || fail "[38] codex installer ignores the pin"
grep -q 'omo-ai@\$OMO_VERSION' "$ROOT/lib/sync/agent-clis.sh" || fail "[38] omo install ignores the pin"
grep -q 'hc update --version \$HC_VERSION' "$ROOT/lib/sync/agent-clis.sh" || fail "[38] hc update ignores the pin"

echo "[39] RTK and graphify sync never write through OMS global-rules symlinks"
t39="$TMP/t39"
oms39="$t39/oms"
mkdir -p "$oms39/rules" "$t39/bin"
printf '# Global Coding Rules\n\nDefault: concise.\n' > "$oms39/rules/global-AGENTS.md"
git -C "$oms39" init -q
git -C "$oms39" config user.email test@example.com
git -C "$oms39" config user.name test
git -C "$oms39" add rules/global-AGENTS.md
git -C "$oms39" commit -qm "baseline"
cp "$oms39/rules/global-AGENTS.md" "$t39/baseline-global-AGENTS.md"

cat > "$t39/bin/rtk" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
if [ -n "${RTK_CALLS_LOG:-}" ]; then
  printf '%s\n' "$*" >> "$RTK_CALLS_LOG"
fi
has_codex=0; has_hook_only=0; has_gemini=0
for a in "$@"; do
  case "$a" in
    --codex) has_codex=1 ;;
    --hook-only) has_hook_only=1 ;;
    --gemini) has_gemini=1 ;;
  esac
done
if [ "$has_codex" = 1 ] && [ "$has_hook_only" = 1 ]; then
  echo "rtk: --codex cannot be combined with --hook-only" >&2
  exit 1
fi
if [ "$has_codex" = 1 ]; then
  codex_cfg="${CODEX_HOME:-$HOME/.codex}"
  printf '\n@%s/RTK.md\n' "$codex_cfg" >> "$codex_cfg/AGENTS.md"
  exit 0
fi
if [ "$has_gemini" = 1 ]; then
  mkdir -p "$HOME/.gemini"
  printf '# Command output\n' > "$HOME/.gemini/GEMINI.md"
  exit 0
fi
claude_cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
mkdir -p "$claude_cfg"
if [ "$has_hook_only" = 0 ]; then
  printf '\n@RTK.md\n' >> "$claude_cfg/CLAUDE.md"
fi
python3 - "$claude_cfg/settings.json" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
p.parent.mkdir(parents=True, exist_ok=True)
data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
pre = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
if not any(
    isinstance(e, dict)
    and e.get("matcher") == "Bash"
    and isinstance(e.get("hooks"), list)
    and any(isinstance(h, dict) and h.get("type") == "command" and h.get("command") == "rtk hook claude" for h in e["hooks"])
    for e in pre
):
    pre.append({"matcher": "Bash", "hooks": [{"type": "command", "command": "rtk hook claude"}]})
p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY
SH
chmod +x "$t39/bin/rtk"

cat > "$t39/bin/graphify" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
mkdir -p "$cfg/skills/graphify"
printf '# graphify skill\n' > "$cfg/skills/graphify/SKILL.md"
printf '\n# graphify\n- **graphify** (`%s/skills/graphify/SKILL.md`)\n' "$cfg" >> "$cfg/CLAUDE.md"
SH
chmod +x "$t39/bin/graphify"

setup_home39() {
  local h="$1"
  mkdir -p "$h/.claude" "$h/.codex" "$h/.gemini" "$h/.agents" "$h/.local/bin" "$h/.config" "$h/.cache" "$h/.local/share"
  ln -s "$oms39/rules/global-AGENTS.md" "$h/.claude/CLAUDE.md"
  ln -s "$oms39/rules/global-AGENTS.md" "$h/.codex/AGENTS.md"
  ln -s "$oms39/rules/global-AGENTS.md" "$h/.gemini/AGENTS.md"
  printf '{"hooks":{"PreToolUse":[{"matcher":"Read","hooks":[{"type":"command","command":"foreign-claude-hook"}]}]}}\n' \
    > "$h/.claude/settings.json"
  printf '{"hooks":{"PreToolUse":[{"matcher":"local_shell","hooks":[{"type":"command","command":"foreign-codex-hook"}]}]}}\n' \
    > "$h/.codex/hooks.json"
}

verify_home39() {
  local label="$1" h="$2" expect_rtk="$3" expect_gfy="$4"
  cmp -s "$t39/baseline-global-AGENTS.md" "$oms39/rules/global-AGENTS.md" \
    || fail "[39:$label] sync wrote through symlink into OMS rules/global-AGENTS.md"
  [ -z "$(git -C "$oms39" status --porcelain)" ] \
    || fail "[39:$label] OMS checkout dirtied after sync"
  for link in "$h/.claude/CLAUDE.md" "$h/.codex/AGENTS.md" "$h/.gemini/AGENTS.md"; do
    [ -L "$link" ] && [ "$(readlink "$link")" = "$oms39/rules/global-AGENTS.md" ] \
      || fail "[39:$label] symlink altered: $link"
  done
  [ ! -e "$h/.codex/AGENTS.override.md" ] \
    || fail "[39:$label] AGENTS.override.md must not be created"
  for rf in rtk.md graphify.md; do
    [ "$(readlink "$h/.claude/rules/$rf")" = "$ROOT/runtimes/claude/rules/$rf" ] \
      || fail "[39:$label] Claude rule $rf not linked"
  done
  grep -q 'rtk bypass' "$h/.claude/rules/rtk.md" || fail "[39:$label] rtk.md missing bypass guidance"
  grep -q '/graphify' "$h/.claude/rules/graphify.md" || fail "[39:$label] graphify.md missing trigger"
  python3 - "$h" "$expect_rtk" "$expect_gfy" <<'PY' || fail "[39:$label] hook wiring assertion failed"
import json, sys
from pathlib import Path
h, expect_rtk, expect_gfy = Path(sys.argv[1]), sys.argv[2] == "1", sys.argv[3] == "1"
c = json.loads((h / ".claude/settings.json").read_text(encoding="utf-8"))
c_pre = [(e.get("matcher"), h_.get("type"), h_.get("command")) for e in c.get("hooks", {}).get("PreToolUse", []) for h_ in e.get("hooks", []) if isinstance(e, dict) and isinstance(h_, dict)]
c_post = [h_["command"] for e in c.get("hooks", {}).get("PostToolUse", []) for h_ in e.get("hooks", []) if isinstance(h_, dict)]
assert any(cmd == "foreign-claude-hook" for _, _, cmd in c_pre), f"lost foreign claude hook: {c_pre}"
if expect_rtk:
    assert c_pre.count(("Bash", "command", "rtk hook claude")) == 1, f"expected 1 rtk hook claude, got {c_pre}"
assert sum("graphify-out/.graphify-nudged" in x for x in c_post) == 1, f"expected 1 claude graphify hook, got {c_post}"
x = json.loads((h / ".codex/hooks.json").read_text(encoding="utf-8"))
x_pre = [(e.get("matcher"), h_.get("type"), h_.get("command")) for e in x.get("hooks", {}).get("PreToolUse", []) for h_ in e.get("hooks", []) if isinstance(e, dict) and isinstance(h_, dict)]
x_post = [h_["command"] for e in x.get("hooks", {}).get("PostToolUse", []) for h_ in e.get("hooks", []) if isinstance(h_, dict)]
assert any(cmd == "foreign-codex-hook" for _, _, cmd in x_pre), f"lost foreign codex hook: {x_pre}"
if expect_rtk:
    assert x_pre.count(("Bash", "command", "rtk hook codex")) == 1, f"expected 1 rtk hook codex, got {x_pre}"
assert sum("graphify-out/.graphify-nudged" in y for y in x_post) == 1, f"expected 1 codex graphify hook, got {x_post}"
if expect_gfy:
    assert (h / ".claude/skills/graphify/SKILL.md").is_file(), "graphify SKILL.md missing"
    assert (h / ".agents/skills/graphify").is_symlink(), "graphify agents mirror missing"
PY
}

# 39a: faithful stubs with provider roots sanitized (runs unconditionally, including CI)
h39="$t39/home-stub"
setup_home39 "$h39"
ln -s "$t39/bin/rtk" "$h39/.local/bin/rtk"
RTK_CALLS_LOG="$t39/rtk.calls" \
HOME="$h39" \
CLAUDE_CONFIG_DIR="$h39/.claude" \
CODEX_HOME="$h39/.codex" \
OMO_CODING_AGENT_DIR="$h39/.omo/agent" \
XDG_CONFIG_HOME="$h39/.config" \
XDG_CACHE_HOME="$h39/.cache" \
XDG_DATA_HOME="$h39/.local/share" \
PATH="$t39/bin:$PATH" \
"$BASH" -c '
  set -euo pipefail
  SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; CODEX_DIR="$HOME/.codex"
  GEMINI_DIR="$HOME/.gemini"; AGENTS_DIR="$HOME/.agents"
  LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
  source "$SCRIPT_DIR/lib/common.sh"
  source "$SCRIPT_DIR/lib/sync/agent-clis.sh"
  source "$SCRIPT_DIR/lib/sync/frameworks.sh"
  for _ in 1 2; do
    sync_user_agent_rules
    sync_rtk_hooks
    sync_graphify_skill
    sync_graphify_hooks
  done
  [ "$ERRORS" -eq 0 ]
' _ "$ROOT" "$t39/stub.log" >/dev/null || fail "[39:stub] two consecutive sync runs failed"
verify_home39 "stub" "$h39" 1 1
grep -q -- '--hook-only --auto-patch' "$t39/rtk.calls" || fail "[39:stub] Claude rtk init did not pass --hook-only --auto-patch"
if grep -q -- '--codex' "$t39/rtk.calls"; then
  fail "[39:stub] rtk init --codex must not be called"
fi

# 39b: real installed rtk + graphify binaries when available on this host (provider roots sanitized)
real_rtk="$(command -v rtk 2>/dev/null || true)"
real_gfy="$(command -v graphify 2>/dev/null || true)"
if [ -n "$real_rtk" ] || [ -n "$real_gfy" ]; then
  h39r="$t39/home-real"
  setup_home39 "$h39r"
  [ -n "$real_rtk" ] && ln -s "$real_rtk" "$h39r/.local/bin/rtk"
  real_path="$h39r/.local/bin"
  [ -n "$real_gfy" ] && real_path="$real_path:$(dirname "$real_gfy")"
  HOME="$h39r" \
  CLAUDE_CONFIG_DIR="$h39r/.claude" \
  CODEX_HOME="$h39r/.codex" \
  OMO_CODING_AGENT_DIR="$h39r/.omo/agent" \
  XDG_CONFIG_HOME="$h39r/.config" \
  XDG_CACHE_HOME="$h39r/.cache" \
  XDG_DATA_HOME="$h39r/.local/share" \
  PATH="$real_path:$PATH" \
  "$BASH" -c '
    set -euo pipefail
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; CODEX_DIR="$HOME/.codex"
    GEMINI_DIR="$HOME/.gemini"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/agent-clis.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    for _ in 1 2; do
      sync_user_agent_rules
      sync_rtk_hooks
      sync_graphify_skill
      sync_graphify_hooks
    done
    [ "$ERRORS" -eq 0 ]
  ' _ "$ROOT" "$t39/real.log" >/dev/null || fail "[39:real] two consecutive real-CLI sync runs failed"
  verify_home39 "real" "$h39r" "$([ -n "$real_rtk" ] && echo 1 || echo 0)" "$([ -n "$real_gfy" ] && echo 1 || echo 0)"
fi

# 39c: outside-HOME sentinel stays byte-identical even when CLAUDE_CONFIG_DIR / CODEX_HOME point outside HOME
s39_claude="$t39/sentinel-claude"
s39_codex="$t39/sentinel-codex"
mkdir -p "$s39_claude" "$s39_codex"
printf '{"sentinel":"outside-claude-untouched"}\n' > "$s39_claude/settings.json"
printf '{"sentinel":"outside-codex-untouched"}\n' > "$s39_codex/hooks.json"
cp "$s39_claude/settings.json" "$t39/sentinel-claude.orig"
cp "$s39_codex/hooks.json" "$t39/sentinel-codex.orig"

for iso_mode in stub real; do
  if [ "$iso_mode" = real ] && [ -z "$real_rtk" ]; then
    continue
  fi
  h39i="$t39/home-iso-$iso_mode"
  setup_home39 "$h39i"
  if [ "$iso_mode" = stub ]; then
    ln -s "$t39/bin/rtk" "$h39i/.local/bin/rtk"
    iso_path="$t39/bin:$PATH"
  else
    ln -s "$real_rtk" "$h39i/.local/bin/rtk"
    iso_path="$h39i/.local/bin:$PATH"
  fi
  HOME="$h39i" \
  CLAUDE_CONFIG_DIR="$s39_claude" \
  CODEX_HOME="$s39_codex" \
  PATH="$iso_path" \
  "$BASH" -c '
    set -euo pipefail
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; CODEX_DIR="$HOME/.codex"
    GEMINI_DIR="$HOME/.gemini"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    sync_rtk_hooks
    [ "$ERRORS" -eq 0 ]
  ' _ "$ROOT" "$t39/iso-$iso_mode.log" >/dev/null || fail "[39:iso-$iso_mode] sync_rtk_hooks failed under inherited outside-HOME env"
  cmp -s "$t39/sentinel-claude.orig" "$s39_claude/settings.json" \
    || fail "[39:iso-$iso_mode] outside-HOME CLAUDE_CONFIG_DIR sentinel was modified"
  cmp -s "$t39/sentinel-codex.orig" "$s39_codex/hooks.json" \
    || fail "[39:iso-$iso_mode] outside-HOME CODEX_HOME sentinel was modified"
  grep -q '"rtk hook claude"' "$h39i/.claude/settings.json" \
    || fail "[39:iso-$iso_mode] fake HOME settings.json was not wired"
  grep -q '"rtk hook codex"' "$h39i/.codex/hooks.json" \
    || fail "[39:iso-$iso_mode] fake HOME codex hooks.json was not wired"
done

# 39d: Codex prefix-collision fixture (foreign "rtk hook codex-foreign" + wrong type must not suppress genuine hook)
h39p="$t39/home-prefix"
setup_home39 "$h39p"
ln -s "$t39/bin/rtk" "$h39p/.local/bin/rtk"
printf '%s\n' '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"rtk hook codex-foreign"},{"type":"prompt","command":"rtk hook codex"}]}]}}' \
  > "$h39p/.codex/hooks.json"
HOME="$h39p" CLAUDE_CONFIG_DIR="$h39p/.claude" CODEX_HOME="$h39p/.codex" PATH="$t39/bin:$PATH" \
"$BASH" -c '
  set -euo pipefail
  SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; CODEX_DIR="$HOME/.codex"
  GEMINI_DIR="$HOME/.gemini"; AGENTS_DIR="$HOME/.agents"
  LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
  source "$SCRIPT_DIR/lib/common.sh"
  source "$SCRIPT_DIR/lib/sync/frameworks.sh"
  sync_rtk_hooks
  sync_rtk_hooks
  [ "$ERRORS" -eq 0 ]
' _ "$ROOT" "$t39/prefix.log" >/dev/null || fail "[39:prefix] sync_rtk_hooks failed on prefix-collision fixture"
python3 - "$h39p/.codex/hooks.json" <<'PY' || fail "[39:prefix] prefix-collision hook assertions failed"
import json, sys
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
entries = [
    (e.get("matcher"), h.get("type"), h.get("command"))
    for e in d.get("hooks", {}).get("PreToolUse", [])
    if isinstance(e, dict)
    for h in e.get("hooks", [])
    if isinstance(h, dict)
]
assert ("Bash", "command", "rtk hook codex-foreign") in entries, f"foreign hook lost: {entries}"
assert ("Bash", "prompt", "rtk hook codex") in entries, f"wrong-type foreign hook lost: {entries}"
assert entries.count(("Bash", "command", "rtk hook codex")) == 1, f"expected 1 genuine codex hook, got {entries}"
PY

# 39e: failing graphify writes partial content then exits 9 -> previous skill & mirror unchanged, temp cleaned, non-zero + [FAIL]
h39g="$t39/home-gfy-fail"
setup_home39 "$h39g"
mkdir -p "$h39g/.claude/skills/graphify" "$h39g/.agents/skills" "$t39/keep-mirror-target" "$t39/bin-gfy-fail" "$t39/gfy-fail-tmp"
printf '# KEEP SKILL\n' > "$h39g/.claude/skills/graphify/SKILL.md"
ln -s "$t39/keep-mirror-target" "$h39g/.agents/skills/graphify"
cat > "$t39/bin-gfy-fail/graphify" <<'SH'
#!/usr/bin/env bash
cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
mkdir -p "$cfg/skills/graphify"
printf 'PARTIAL' > "$cfg/skills/graphify/SKILL.md"
exit 9
SH
chmod +x "$t39/bin-gfy-fail/graphify"
out39e="$(
  HOME="$h39g" CLAUDE_CONFIG_DIR="$h39g/.claude" TMPDIR="$t39/gfy-fail-tmp" PATH="$t39/bin-gfy-fail:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0
    sync_graphify_skill || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/gfy-fail.log" 2>&1
)"
printf '%s\n' "$out39e" | grep -q '\[FAIL\]' || fail "[39:gfy-fail] missing [FAIL] output: $out39e"
printf '%s\n' "$out39e" | grep -q 'RC=1 ERRORS=1' || fail "[39:gfy-fail] expected RC=1 ERRORS=1, got: $out39e"
[ "$(cat "$h39g/.claude/skills/graphify/SKILL.md")" = "# KEEP SKILL" ] \
  || fail "[39:gfy-fail] previous skill was overwritten on failure"
[ "$(readlink "$h39g/.agents/skills/graphify")" = "$t39/keep-mirror-target" ] \
  || fail "[39:gfy-fail] previous mirror was overwritten on failure"
[ -z "$(ls -A "$t39/gfy-fail-tmp")" ] \
  || fail "[39:gfy-fail] staging temp dir was not cleaned up: $(ls -A "$t39/gfy-fail-tmp")"

# 39f: absent tools skip cleanly; failing rtk, invalid hooks.json, and temp-alloc failure record ERRORS and [FAIL]
# 39f-absent: no rtk, no graphify -> skip cleanly with ERRORS=0
h39a="$t39/home-absent"
setup_home39 "$h39a"
out39a="$(
  HOME="$h39a" CLAUDE_CONFIG_DIR="$h39a/.claude" CODEX_HOME="$h39a/.codex" PATH="/usr/bin:/bin" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; CODEX_DIR="$HOME/.codex"
    GEMINI_DIR="$HOME/.gemini"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc1=0; sync_rtk_hooks || rc1=$?
    rc2=0; sync_graphify_skill || rc2=$?
    printf "RC1=%s RC2=%s ERRORS=%s\n" "$rc1" "$rc2" "$ERRORS"
  ' _ "$ROOT" "$t39/absent.log" 2>&1
)"
printf '%s\n' "$out39a" | grep -q '\[SKIP\] RTK hooks' || fail "[39:absent] missing RTK [SKIP]: $out39a"
printf '%s\n' "$out39a" | grep -q '\[SKIP\] graphify skill' || fail "[39:absent] missing graphify [SKIP]: $out39a"
printf '%s\n' "$out39a" | grep -q 'RC1=0 RC2=0 ERRORS=0' || fail "[39:absent] absent tools should succeed with ERRORS=0: $out39a"

# 39f-rtk-fail: failing rtk exits 7 -> non-zero, ERRORS=1, [FAIL]
h39rf="$t39/home-rtk-fail"
setup_home39 "$h39rf"
mkdir -p "$t39/bin-rtk-fail"
printf '#!/usr/bin/env bash\necho "boom" >&2\nexit 7\n' > "$t39/bin-rtk-fail/rtk"
chmod +x "$t39/bin-rtk-fail/rtk"
ln -s "$t39/bin-rtk-fail/rtk" "$h39rf/.local/bin/rtk"
out39rf="$(
  HOME="$h39rf" CLAUDE_CONFIG_DIR="$h39rf/.claude" CODEX_HOME="$h39rf/.codex" PATH="$t39/bin-rtk-fail:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; CODEX_DIR="$HOME/.codex"
    GEMINI_DIR="$HOME/.gemini"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0; sync_rtk_hooks || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/rtk-fail.log" 2>&1
)"
printf '%s\n' "$out39rf" | grep -q '\[FAIL\]' || fail "[39:rtk-fail] missing [FAIL]: $out39rf"
printf '%s\n' "$out39rf" | grep -q 'RC=1 ERRORS=1' || fail "[39:rtk-fail] expected RC=1 ERRORS=1: $out39rf"

# 39f-invalid-hooks: invalid existing codex hooks.json -> non-zero, ERRORS=1, [FAIL], file untouched
h39ih="$t39/home-invalid-hooks"
setup_home39 "$h39ih"
ln -s "$t39/bin/rtk" "$h39ih/.local/bin/rtk"
printf '{not-valid-json\n' > "$h39ih/.codex/hooks.json"
out39ih="$(
  HOME="$h39ih" CLAUDE_CONFIG_DIR="$h39ih/.claude" CODEX_HOME="$h39ih/.codex" PATH="$t39/bin:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; CODEX_DIR="$HOME/.codex"
    GEMINI_DIR="$HOME/.gemini"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0; sync_rtk_hooks || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/invalid-hooks.log" 2>&1
)"
printf '%s\n' "$out39ih" | grep -q '\[FAIL\]' || fail "[39:invalid-hooks] missing [FAIL]: $out39ih"
printf '%s\n' "$out39ih" | grep -q 'RC=1 ERRORS=1' || fail "[39:invalid-hooks] expected RC=1 ERRORS=1: $out39ih"
[ "$(cat "$h39ih/.codex/hooks.json")" = '{not-valid-json' ] \
  || fail "[39:invalid-hooks] unparseable hooks.json was modified"

# 39f-tmp-alloc: unwritable/nonexistent TMPDIR -> sync_graphify_skill non-zero, ERRORS=1, [FAIL], previous skill untouched
out39ta="$(
  HOME="$h39g" CLAUDE_CONFIG_DIR="$h39g/.claude" TMPDIR="$t39/no-such-tmp-dir" PATH="$t39/bin:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0; sync_graphify_skill || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/tmp-alloc.log" 2>&1
)"
printf '%s\n' "$out39ta" | grep -q '\[FAIL\]' || fail "[39:tmp-alloc] missing [FAIL]: $out39ta"
printf '%s\n' "$out39ta" | grep -q 'RC=1 ERRORS=1' || fail "[39:tmp-alloc] expected RC=1 ERRORS=1: $out39ta"
[ "$(cat "$h39g/.claude/skills/graphify/SKILL.md")" = "# KEEP SKILL" ] \
  || fail "[39:tmp-alloc] previous skill was modified on temp allocation failure"

# 39g: injected failure at mirror publish (os.replace) rolls back BOTH skill and mirror (existing + absent prior paths)
mkdir -p "$t39/bin-mirror-fail" "$t39/gfy-mfail-tmp"
real_py3="$(command -v python3)"
cat > "$t39/bin-mirror-fail/python3" <<SH
#!/usr/bin/env bash
if [ "\${1:-}" = "-" ] && [ "\${3:-}" != "" ] && case "\${3:-}" in */skills/graphify) true ;; *) false ;; esac; then
  echo "injected mirror os.replace failure" >&2
  exit 1
fi
exec "$real_py3" "\$@"
SH
chmod +x "$t39/bin-mirror-fail/python3"

# 39g-existing: prior KEEP skill + prior mirror symlink both restored, no orphan backups
h39me="$t39/home-mirror-fail-existing"
setup_home39 "$h39me"
mkdir -p "$h39me/.claude/skills/graphify" "$h39me/.agents/skills"
printf '# KEEP SKILL\n' > "$h39me/.claude/skills/graphify/SKILL.md"
cp "$h39me/.claude/skills/graphify/SKILL.md" "$t39/keep-skill.orig"
ln -s "$t39/keep-mirror-target" "$h39me/.agents/skills/graphify"
out39ge="$(
  HOME="$h39me" CLAUDE_CONFIG_DIR="$h39me/.claude" TMPDIR="$t39/gfy-mfail-tmp" \
  PATH="$t39/bin-mirror-fail:$t39/bin:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0; sync_graphify_skill || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/mirror-fail-existing.log" 2>&1
)"
printf '%s\n' "$out39ge" | grep -q '\[FAIL\]' || fail "[39:mirror-fail-existing] missing [FAIL]: $out39ge"
printf '%s\n' "$out39ge" | grep -q 'RC=1 ERRORS=1' || fail "[39:mirror-fail-existing] expected RC=1 ERRORS=1: $out39ge"
cmp -s "$t39/keep-skill.orig" "$h39me/.claude/skills/graphify/SKILL.md" \
  || fail "[39:mirror-fail-existing] previous SKILL.md was not restored byte-identically"
[ -L "$h39me/.agents/skills/graphify" ] && [ "$(readlink "$h39me/.agents/skills/graphify")" = "$t39/keep-mirror-target" ] \
  || fail "[39:mirror-fail-existing] previous mirror symlink was not restored"
[ -z "$(find "$h39me/.claude/skills" "$h39me/.agents/skills" -maxdepth 1 -name '.graphify.*')" ] \
  || fail "[39:mirror-fail-existing] orphan backup/staging files left behind"
[ -z "$(ls -A "$t39/gfy-mfail-tmp")" ] \
  || fail "[39:mirror-fail-existing] staging TMPDIR not cleaned up"

# 39g-absent: previously absent skill and mirror stay absent after mirror publish failure
h39ma="$t39/home-mirror-fail-absent"
setup_home39 "$h39ma"
out39ga="$(
  HOME="$h39ma" CLAUDE_CONFIG_DIR="$h39ma/.claude" TMPDIR="$t39/gfy-mfail-tmp" \
  PATH="$t39/bin-mirror-fail:$t39/bin:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0; sync_graphify_skill || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/mirror-fail-absent.log" 2>&1
)"
printf '%s\n' "$out39ga" | grep -q '\[FAIL\]' || fail "[39:mirror-fail-absent] missing [FAIL]: $out39ga"
printf '%s\n' "$out39ga" | grep -q 'RC=1 ERRORS=1' || fail "[39:mirror-fail-absent] expected RC=1 ERRORS=1: $out39ga"
[ ! -e "$h39ma/.claude/skills/graphify" ] && [ ! -L "$h39ma/.claude/skills/graphify" ] \
  || fail "[39:mirror-fail-absent] newly published skill was not removed on rollback"
[ ! -e "$h39ma/.agents/skills/graphify" ] && [ ! -L "$h39ma/.agents/skills/graphify" ] \
  || fail "[39:mirror-fail-absent] mirror path should stay absent on rollback"
[ -z "$(find "$h39ma/.claude/skills" "$h39ma/.agents/skills" -maxdepth 1 -name '.graphify.*')" ] \
  || fail "[39:mirror-fail-absent] orphan backup/staging files left behind"

# 39h: SIGTERM delivered right after mirror rotation restores BOTH skill and mirror (real dir AND symlink)
mkdir -p "$t39/bin-mv-signal" "$t39/gfy-sig-tmp"
cat > "$t39/bin-mv-signal/mv" <<'SH'
#!/usr/bin/env bash
/bin/mv "$@"
rc=$?
if [ "$rc" -eq 0 ]; then
  case "${2:-}" in
    */.graphify.mirror-old.*)
      kill -TERM "$PPID"
      ;;
  esac
fi
exit "$rc"
SH
chmod +x "$t39/bin-mv-signal/mv"

# 39h-dir: real-directory mirror interrupted by SIGTERM right after rotation
h39sd="$t39/home-sig-dir"
setup_home39 "$h39sd"
mkdir -p "$h39sd/.claude/skills/graphify" "$h39sd/.agents/skills/graphify"
printf '# KEEP SKILL\n' > "$h39sd/.claude/skills/graphify/SKILL.md"
printf 'keep-real-dir-mirror\n' > "$h39sd/.agents/skills/graphify/KEEP_MARKER"
out39sd="$(
  HOME="$h39sd" CLAUDE_CONFIG_DIR="$h39sd/.claude" TMPDIR="$t39/gfy-sig-tmp" \
  PATH="$t39/bin-mv-signal:$t39/bin:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0; sync_graphify_skill || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/sig-dir.log" 2>&1
)"
printf '%s\n' "$out39sd" | grep -Eq 'RC=[1-9][0-9]* ERRORS=1' \
  || fail "[39:sig-dir] expected non-zero RC and ERRORS=1, got: $out39sd"
cmp -s "$t39/keep-skill.orig" "$h39sd/.claude/skills/graphify/SKILL.md" \
  || fail "[39:sig-dir] previous SKILL.md was not restored on SIGTERM"
[ -d "$h39sd/.agents/skills/graphify" ] && [ ! -L "$h39sd/.agents/skills/graphify" ] \
  && [ "$(cat "$h39sd/.agents/skills/graphify/KEEP_MARKER")" = "keep-real-dir-mirror" ] \
  || fail "[39:sig-dir] previous real-directory mirror was not restored on SIGTERM"
[ -z "$(find "$h39sd/.claude/skills" "$h39sd/.agents/skills" -maxdepth 1 -name '.graphify.*')" ] \
  || fail "[39:sig-dir] orphan .graphify.* left behind after SIGTERM"
[ -z "$(ls -A "$t39/gfy-sig-tmp")" ] \
  || fail "[39:sig-dir] staging TMPDIR not cleaned up after SIGTERM"

# 39h-symlink: symlink mirror interrupted by SIGTERM right after rotation
h39sl="$t39/home-sig-symlink"
setup_home39 "$h39sl"
mkdir -p "$h39sl/.claude/skills/graphify" "$h39sl/.agents/skills"
printf '# KEEP SKILL\n' > "$h39sl/.claude/skills/graphify/SKILL.md"
ln -s "$t39/keep-mirror-target" "$h39sl/.agents/skills/graphify"
out39sl="$(
  HOME="$h39sl" CLAUDE_CONFIG_DIR="$h39sl/.claude" TMPDIR="$t39/gfy-sig-tmp" \
  PATH="$t39/bin-mv-signal:$t39/bin:$PATH" \
  "$BASH" -c '
    SCRIPT_DIR="$1"; CONFIG_DIR="$HOME/.claude"; AGENTS_DIR="$HOME/.agents"
    LOG_FILE="$2"; STEP_TIMEOUT=30; WARNINGS=0; ERRORS=0
    source "$SCRIPT_DIR/lib/common.sh"
    source "$SCRIPT_DIR/lib/sync/frameworks.sh"
    rc=0; sync_graphify_skill || rc=$?
    printf "RC=%s ERRORS=%s\n" "$rc" "$ERRORS"
  ' _ "$ROOT" "$t39/sig-symlink.log" 2>&1
)"
printf '%s\n' "$out39sl" | grep -Eq 'RC=[1-9][0-9]* ERRORS=1' \
  || fail "[39:sig-symlink] expected non-zero RC and ERRORS=1, got: $out39sl"
cmp -s "$t39/keep-skill.orig" "$h39sl/.claude/skills/graphify/SKILL.md" \
  || fail "[39:sig-symlink] previous SKILL.md was not restored on SIGTERM"
[ -L "$h39sl/.agents/skills/graphify" ] && [ "$(readlink "$h39sl/.agents/skills/graphify")" = "$t39/keep-mirror-target" ] \
  || fail "[39:sig-symlink] previous symlink mirror was not restored on SIGTERM"
[ -z "$(find "$h39sl/.claude/skills" "$h39sl/.agents/skills" -maxdepth 1 -name '.graphify.*')" ] \
  || fail "[39:sig-symlink] orphan .graphify.* left behind after SIGTERM"
[ -z "$(ls -A "$t39/gfy-sig-tmp")" ] \
  || fail "[39:sig-symlink] staging TMPDIR not cleaned up after SIGTERM"

echo "[40] globally linked research-ppt finds the vault by content, not by its install path"
if [ ! -d "$ROOT/skills/research-ppt" ]; then  # a link into the vault, which CI does not have
  echo "  SKIP [40]: skills/research-ppt does not resolve here"
else
# sync links ~/.claude/skills/research-ppt to this checkout, whose parent is not a
# vault; deriving the vault from the install path silently lost SecondBrain/ppt/*.
t40="$TMP/t40"; h40="$t40/home"; v40="$h40/PROject/vault"; e40="$t40/empty"
mkdir -p "$h40/.claude/skills" "$v40/SecondBrain/ppt" "$e40" "$t40/elsewhere"
# skills/research-ppt is itself a symlink into the vault (the vault is the SSOT), and
# vault_root.py resolves through symlinks, so the "no vault reachable" cases below need a
# real copy living outside any vault.
cp -RL "$ROOT/skills/research-ppt" "$t40/skill-copy"
find "$t40/skill-copy" -name __pycache__ -prune -exec rm -rf {} +
ln -s "$t40/skill-copy" "$h40/.claude/skills/research-ppt"
printf '%s\n' '20 pt' 'One sentence = one slide' 'Front-loaded Claim DAG' 'result figures dominate' \
  'method papers' 'PowerPoint' > "$v40/SecondBrain/ppt/design-profile.md"
printf '%s\n' '## Simplified problem model' '## Repeat prevention' '## Verification' 'technical-depth profile' \
  'theory-heavy' 'feedback promotion' '### Empirical validation record' > "$v40/SecondBrain/ppt/PROJECT.md"
: > "$v40/SecondBrain/ppt/reference-template.md"
: > "$v40/SecondBrain/ppt/research-ppt-header-template.pptx"
: > "$v40/SecondBrain/ppt/research-ppt-template-pack.pptx"
vc40="$h40/.claude/skills/research-ppt/scripts/validate_contract.py"
rp40() { (cd "$1" && shift && env -u VAULT_ROOT HOME="$h40" python3 -B "$vc40" "$@") 2>&1; }
for cwd in "$v40" "$t40/elsewhere"; do  # cwd route, then the $HOME/PROject/vault fallback
  out40="$(rp40 "$cwd")" || fail "[40] linked validate_contract failed from $cwd: $out40"
  case "$out40" in *"Contract validation passed"*) ;; *) fail "[40] no pass line: $out40" ;; esac
  case "$out40" in *standalone*) fail "[40] resolved no vault from $cwd: $out40" ;; esac
done
out40="$(rp40 "$e40" --vault-root "$v40")" || fail "[40] --vault-root failed: $out40"
# An empty explicit selection is invalid, not absent: it must not fall through to the cwd vault.
rc40=0; out40="$(rp40 "$v40" --vault-root "")" || rc40=$?
[ "$rc40" = 2 ] || fail "[40] --vault-root \"\" from a vault cwd gave rc $rc40: $out40"
rc40=0; out40="$(cd "$v40" && VAULT_ROOT="" HOME="$h40" python3 -B "$vc40" 2>&1)" || rc40=$?
[ "$rc40" = 2 ] || fail "[40] empty VAULT_ROOT from a vault cwd gave rc $rc40: $out40"
# A partial sync can leave the PROJECT.md marker without the design profile.
p40="$t40/partial"; mkdir -p "$p40/SecondBrain/ppt"; cp "$v40/SecondBrain/ppt/PROJECT.md" "$p40/SecondBrain/ppt/"
if out40="$(rp40 "$e40" --vault-root "$p40")"; then fail "[40] partial vault validated"; fi
case "$out40" in *Traceback*) fail "[40] partial vault raised a traceback: $out40" ;; esac
case "$out40" in *design-profile.md*) ;; *) fail "[40] partial vault did not name design-profile.md: $out40" ;; esac
h40="$e40"  # from here on no vault is reachable by any route
out40="$(rp40 "$e40" --standalone)" || fail "[40] --standalone failed without a vault: $out40"
case "$out40" in *standalone*) ;; *) fail "[40] --standalone did not say so: $out40" ;; esac
if out40="$(rp40 "$e40")"; then fail "[40] missing vault without --standalone exited 0"; fi
case "$out40" in *Traceback*) fail "[40] missing vault raised a traceback: $out40" ;; esac
case "$out40" in *--vault-root*--standalone*) ;; *) fail "[40] missing-vault message names no remedy: $out40" ;; esac
[ -z "$(find "$t40/skill-copy" -name __pycache__)" ] || fail "[40] bytecode written into the skill"
# Skill sync links the skill root, not a same-named content subdir: research-ppt/agents
# (openai.yaml only) once became ~/.agents/skills/research-ppt with no SKILL.md.
s40="$t40/sync"; mkdir -p "$s40"
(
  HOME="$s40"; SCRIPT_DIR="$ROOT"; LOG_FILE="$TMP/t40-sync.log"
  CONFIG_DIR="$s40/.claude"; CODEX_DIR="$s40/.codex"; AGENTS_DIR="$s40/.agents"; GEMINI_DIR="$s40/.gemini"
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  # shellcheck disable=SC1091
  source "$ROOT/lib/sync/skills.sh"
  sync_skills_statusline >/dev/null
) || fail "[40] sync_skills_statusline errored"
for rt in .claude .agents; do
  [ -f "$s40/$rt/skills/research-ppt/SKILL.md" ] || fail "[40] $rt/skills/research-ppt has no SKILL.md"
  [ "$(readlink "$s40/$rt/skills/research-ppt")" = "$ROOT/skills/research-ppt" ] \
    || fail "[40] $rt/skills/research-ppt -> $(readlink "$s40/$rt/skills/research-ppt")"
done
[ "$(readlink "$s40/.codex/skills/paper-analyzer")" = "$ROOT/skills/paper-analyzer/codex" ] \
  || fail "[40] paper-analyzer per-runtime variant lost: $(readlink "$s40/.codex/skills/paper-analyzer")"
fi


echo "[41] cua-driver MCP is wired into agy/claude/codex only where allowed, idempotently, and never over foreign config"
h41="$TMP/t41"; mkdir -p "$h41/.local/bin" "$h41/.gemini/config" "$h41/.codex" "$h41/.claude"
printf '#!/bin/sh\n[ "$1 $2" = "telemetry status" ] && echo "Telemetry: disabled"\nexit 0\n' > "$h41/.local/bin/cua-driver"
chmod +x "$h41/.local/bin/cua-driver"
printf '{"mcpServers": {"serena": {"command": "serena"}}}\n' > "$h41/.gemini/config/mcp_config.json"
printf '{"numStartups": 3, "mcpServers": {"keep": {"command": "x"}}}\n' > "$h41/.claude.json"; chmod 600 "$h41/.claude.json"
cat > "$h41/.codex/config.toml" <<'TOML'
model = "m"

[mcp_servers.computer-use]
command = "./Codex Computer Use.app/x"
args = ["mcp"]
enabled = false

[mcp_servers.cua-driver]
command = "/old/cua-driver"
args = []
startup_timeout_sec = 30

[mcp_servers.cua-driver.env]
A = "1"

[mcp_servers.serena]
command = "serena"
TOML
cu41() { sed -n '/^\[mcp_servers.computer-use\]/,/^enabled/p' "$h41/.codex/config.toml"; }
cu0="$(cu41)"
sync41() {
  ( HOME="$h41"; SCRIPT_DIR="$ROOT"; LOG_FILE="$TMP/t41.log"; ERRORS=0; WARNINGS=0
    GEMINI_DIR="$h41/.gemini"; CODEX_DIR="$h41/.codex"; export OH_MY_ENV_HOST="$1"
    # shellcheck disable=SC1091
    source "$ROOT/lib/common.sh" 2>/dev/null || true
    # shellcheck disable=SC1091
    source "$ROOT/lib/sync/agent-clis.sh"
    # shellcheck disable=SC1091
    source "$ROOT/lib/doctor/agent-mcp.sh"
    sync_cua_driver_mcp >/dev/null
    doctor_cua_driver_mcp > "$TMP/t41.doctor"
    echo "$ERRORS $WARNINGS" )
}
sum41() { cat "$h41/.gemini/config/mcp_config.json" "$h41/.claude.json" "$h41/.codex/config.toml" | cksum; }
L41="$h41/.local/bin/cua-driver"
f41() { d41="$TMP/t41f/$1"; mkdir -p "$d41/.gemini/config" "$d41/.codex" "$d41/.claude"; printf '{}\n' > "$d41/.claude.json"; }
run41() { python3 -B "$ROOT/lib/sync/cua_driver_mcp.py" "$1" "$2" "$d41/.gemini/config/mcp_config.json" "$d41/.claude.json" "$d41/.codex/config.toml" "$d41/.claude"; }
X41=/opt/x/cua-driver
# runnp41 hides tomllib and tomli: Codex TOML must then be refused, never edited.
runnp41() { python3 -B -c 'import runpy, sys; sys.modules["tomllib"] = sys.modules["tomli"] = None; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name="__main__")' \
  "$ROOT/lib/sync/cua_driver_mcp.py" "$1" "$2" "$d41/.gemini/config/mcp_config.json" "$d41/.claude.json" "$d41/.codex/config.toml" "$d41/.claude"; }
# Codex TOML is edited only with tomllib/tomli; a bare older python runs just the fail-closed cases below.
if python3 -c 'import tomllib' 2>/dev/null || python3 -c 'import tomli' 2>/dev/null; then
r41="$(sync41 mac-test)"; [ "$r41" = "0 0" ] || fail "[41] wire gave errors/warnings $r41: $(cat "$TMP/t41.doctor")"
python3 - "$h41" "$L41" <<'PY' || fail "[41] wired state wrong"
import json, sys
h, L = sys.argv[1:]
want = {"command": L, "args": ["mcp"]}
g = json.load(open(h + "/.gemini/config/mcp_config.json"))["mcpServers"]
assert g["cua-driver"] == want and "serena" in g, g
c = json.load(open(h + "/.claude.json"))
assert c["mcpServers"]["cua-driver"] == want and c["mcpServers"]["keep"] and c["numStartups"] == 3, c
# Text, not tomllib: some hosts running this smoke are python 3.10.
t = open(h + "/.codex/config.toml").read()
sec = t.split("[mcp_servers.cua-driver]\n", 1)[1].split("\n[mcp_servers.serena]", 1)[0]
assert sec.startswith('command = "%s"\nargs = ["mcp"]\nstartup_timeout_sec = 30\n' % L), sec
assert '[mcp_servers.cua-driver.env]\nA = "1"' in sec and t.count("[mcp_servers.cua-driver]") == 1, t
PY
[ "$(cu41)" = "$cu0" ] || fail "[41] codex computer-use table changed"
case "$(ls -l "$h41/.claude.json")" in -rw-------*) ;; *) fail "[41] .claude.json mode not kept" ;; esac
grep -q 'telemetry disabled' "$TMP/t41.doctor" || fail "[41] doctor did not read telemetry: $(cat "$TMP/t41.doctor")"
s41="$(sum41)"; sync41 mac-test >/dev/null; [ "$(sum41)" = "$s41" ] || fail "[41] second sync not byte-identical"
for x41 in master ai-master lcdd-master lcdd-ai-master LCDD-Master; do
  sync41 mac-test >/dev/null
  r41="$(sync41 "$x41")"; [ "$r41" = "0 0" ] || fail "[41] excluded $x41 gave $r41: $(cat "$TMP/t41.doctor")"
  grep -q 'cua-driver' "$h41/.gemini/config/mcp_config.json" "$h41/.claude.json" "$h41/.codex/config.toml" \
    && fail "[41] excluded host $x41 kept a cua-driver entry"
  [ "$(grep '^\[' "$h41/.codex/config.toml" | tr '\n' ' ')" = "[mcp_servers.computer-use] [mcp_servers.serena] " ] \
    || fail "[41] retract on $x41 damaged codex config: $(cat "$h41/.codex/config.toml")"
done
[ "$(cu41)" = "$cu0" ] || fail "[41] retract changed codex computer-use table"
sync41 mac-test >/dev/null; rm "$L41"
r41="$(PATH="$(dirname "$(command -v python3)"):/usr/bin:/bin" sync41 mac-test)"  # keep this python, drop the real driver; [ "$r41" = "0 0" ] || fail "[41] absent binary gave $r41"
grep -q 'cua-driver' "$h41/.gemini/config/mcp_config.json" "$h41/.claude.json" "$h41/.codex/config.toml" \
  && fail "[41] absent binary kept a cua-driver entry"
# Malformed or foreign config is reported and left byte-for-byte alone; the other files still converge.
printf '#!/bin/sh\nexit 0\n' > "$L41"; chmod +x "$L41"
printf '{"mcpServers": {' > "$h41/.gemini/config/mcp_config.json"
printf '{"mcpServers": {"cua-driver": {"command": "npx", "args": ["other"]}}}\n' > "$h41/.claude.json"
g41="$(cksum < "$h41/.gemini/config/mcp_config.json")"; c41="$(cksum < "$h41/.claude.json")"
r41="$(sync41 mac-test)"; [ "${r41%% *}" = 1 ] || fail "[41] malformed/foreign config not counted as an error: $r41"
[ "$(cksum < "$h41/.gemini/config/mcp_config.json")" = "$g41" ] || fail "[41] malformed agy config rewritten"
[ "$(cksum < "$h41/.claude.json")" = "$c41" ] || fail "[41] foreign claude entry rewritten"
grep -q "command = \"$L41\"" "$h41/.codex/config.toml" || fail "[41] codex not wired beside a broken sibling"

# Review regressions (seq 815/820/825).
f41 malformed; printf '[mcp_servers.x\ncommand = "a"\n' > "$d41/.codex/config.toml"; k41="$(cksum < "$d41/.codex/config.toml")"
if run41 wire "$X41" >/dev/null; then fail "[41] malformed TOML wired with rc 0"; fi
[ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] malformed TOML rewritten"
f41 multiline; printf '[mcp_servers.cua-driver]\ncommand = "/old/cua-driver"\nargs = [\n  "x", # c\n  "y",\n]\n\n[mcp_servers.cua-driver.env]\nargs = "z"\n' > "$d41/.codex/config.toml"
run41 wire "$X41" >/dev/null || fail "[41] multiline args wire failed"
run41 check "$X41" >/dev/null || fail "[41] multiline args not wired: $(cat "$d41/.codex/config.toml")"
grep -q '"y"' "$d41/.codex/config.toml" && fail "[41] multiline args left behind"
grep -q '^args = "z"$' "$d41/.codex/config.toml" || fail "[41] subtable args was edited"
f41 subtable; printf '[mcp_servers.cua-driver]\ncommand = "/old/cua-driver"\n[mcp_servers.cua-driver.env]\nargs = "z"\n' > "$d41/.codex/config.toml"
run41 wire "$X41" >/dev/null && run41 check "$X41" >/dev/null || fail "[41] args under a subtable mistaken for the table's own: $(cat "$d41/.codex/config.toml")"
f41 quoted; printf 'a = 1\n\n[ "mcp_servers" . '"'"'cua-driver'"'"' ]\ncommand = "/old/cua-driver"\n\n[mcp_servers.serena]\ncommand = "serena"\n' > "$d41/.codex/config.toml"
run41 retract "" >/dev/null || fail "[41] quoted-header retract failed"
grep -q 'cua-driver' "$d41/.codex/config.toml" && fail "[41] quoted header not retracted: $(cat "$d41/.codex/config.toml")"
f41 escaped; printf '[mcp_servers."cua\\u002Ddriver"]\ncommand = "/old/cua-driver"\n' > "$d41/.codex/config.toml"
run41 wire "$X41" >/dev/null && run41 check "$X41" >/dev/null || fail "[41] escaped header not wired in place: $(cat "$d41/.codex/config.toml")"
run41 retract "" >/dev/null && ! grep -q driver "$d41/.codex/config.toml" || fail "[41] escaped header not retracted: $(cat "$d41/.codex/config.toml")"
# Subtable-first: the splice would leave .env behind; only the re-parse comparison can catch that.
f41 subfirst; printf '[mcp_servers.cua-driver.env]\nA = "1"\n\n[mcp_servers.cua-driver]\ncommand = "/x/cua-driver"\n' > "$d41/.codex/config.toml"
k41="$(cksum < "$d41/.codex/config.toml")"
if run41 retract "" >/dev/null; then fail "[41] subtable-first retract gave rc 0"; fi
[ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] subtable-first retract wrote a partial removal"
# Final sign-off regressions (seq 830): quoted keys the locator cannot splice, and a non-table mcp_servers.
f41 quotedkeys; printf '[mcp_servers.cua-driver]\n"command" = "/old/cua-driver"\n"args" = []\n' > "$d41/.codex/config.toml"
k41="$(cksum < "$d41/.codex/config.toml")"; o41="$(run41 wire "$X41")" && fail "[41] wire passed with quoted keys left stale: $o41"
[ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] quoted-key wire wrote a partial edit"
f41 shape; printf 'mcp_servers = false\n' > "$d41/.codex/config.toml"; k41="$(cksum < "$d41/.codex/config.toml")"
o41="$(run41 wire "$X41" 2>&1)" && fail "[41] wire on a non-table mcp_servers gave rc 0"
case "$o41" in *Traceback*) fail "[41] non-table mcp_servers raised: $o41" ;; *"unexpected mcp_servers shape"*) ;; *) fail "[41] non-table mcp_servers not named: $o41" ;; esac
[ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] non-table mcp_servers rewritten"
f41 dotted; printf '[mcp_servers]\ncua-driver.command = "/x/cua-driver"\n' > "$d41/.codex/config.toml"
if run41 retract "" >/dev/null; then fail "[41] dotted-key entry reported clean"; fi
f41 crlf; printf 'a = 1\r\n\r\n[mcp_servers.computer-use]\r\ncommand = "c"\r\nenabled = false\r\n' > "$d41/.codex/config.toml"
run41 wire "$X41" >/dev/null || fail "[41] CRLF wire failed"
python3 -c 'import sys; t = open(sys.argv[1], "rb").read(); assert t.count(b"\n") == t.count(b"\r\n") and t.startswith(b"a = 1\r\n\r\n[mcp_servers.computer-use]\r\ncommand = \"c\"\r\nenabled = false\r\n"), t' \
  "$d41/.codex/config.toml" || fail "[41] CRLF bytes not preserved"
f41 symlink; printf '{"x": 1}\n' > "$d41/real.json"; ln -s real.json "$d41/.gemini/config/mcp_config.json"
if run41 wire "$X41" >/dev/null; then fail "[41] symlinked config wired with rc 0"; fi
[ -L "$d41/.gemini/config/mcp_config.json" ] && [ "$(cat "$d41/real.json")" = '{"x": 1}' ] || fail "[41] symlinked config or its target changed"
f41 disabled; printf '[mcp_servers.cua-driver]\ncommand = "%s"\nargs = ["mcp"]\nenabled = false\n' "$X41" > "$d41/.codex/config.toml"
run41 wire "$X41" >/dev/null || fail "[41] disabled fixture wire failed"
o41="$(run41 check "$X41")" && fail "[41] check passed a disabled entry"
case "$o41" in *"miss codex entry is disabled"*) ;; *) fail "[41] check did not report enabled = false: $o41" ;; esac
f41 noclaude; command rm "$d41/.claude.json"; run41 wire "$X41" >/dev/null || fail "[41] wire failed without .claude.json"
[ -e "$d41/.claude.json" ] && fail "[41] wire created .claude.json"
o41="$(run41 check "$X41")" && fail "[41] check passed with .claude.json missing"
case "$o41" in *"miss claude"*) ;; *) fail "[41] check did not name the missing .claude.json: $o41" ;; esac

# Malformed input is refused byte-for-byte; an entry hidden in an inline or dotted form is refused on every mode.
for c41 in 'a = ["x" "y"]' 'foo = bar' 'a = 1\na = 2' '[t]\n[t]' 'd = 2026-02-31' 't = 99:00:00' 'a.b = 1\n[a]' '[[t]]\n[t]'; do
  f41 bad; printf "$c41\n" > "$d41/.codex/config.toml"; k41="$(cksum < "$d41/.codex/config.toml")"
  if run41 wire "$X41" >/dev/null; then fail "[41] malformed TOML '$c41' wired with rc 0"; fi
  [ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] malformed TOML '$c41' rewritten"
done
f41 inline-other; printf 'mcp_servers = { serena = { command = "serena" } }\n' > "$d41/.codex/config.toml"; k41="$(cksum < "$d41/.codex/config.toml")"
run41 retract "" >/dev/null || fail "[41] retract on an unrelated inline mcp_servers failed"
o41="$(run41 wire "$X41")" && fail "[41] wire into an inline mcp_servers gave rc 0: $o41"
[ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] wire rewrote an inline mcp_servers"
fi
for r41 in run41 runnp41; do
  if [ "$r41" = run41 ] && ! { python3 -c 'import tomllib' 2>/dev/null || python3 -c 'import tomli' 2>/dev/null; }; then continue; fi
  for m41 in wire retract check; do
    f41 inline; printf 'mcp_servers = { "cua-driver" = { command = "/x/cua-driver", args = ["mcp"] } }\n' > "$d41/.codex/config.toml"
    k41="$(cksum < "$d41/.codex/config.toml")"; l41="$X41"; [ "$m41" = retract ] && l41=""
    o41="$($r41 "$m41" "$l41")" && fail "[41] $r41 $m41 on an inline entry gave rc 0: $o41"
    case "$o41" in *"fail codex"*) ;; *) fail "[41] $r41 $m41 did not refuse the inline entry: $o41" ;; esac
    [ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] $r41 $m41 rewrote the inline entry"
  done
done

for m41 in wire check retract; do
  f41 noparser; printf '[mcp_servers.cua-driver]\ncommand = "%s"\nargs = ["mcp"]\n' "$X41" > "$d41/.codex/config.toml"
  k41="$(cksum < "$d41/.codex/config.toml")"; l41="$X41"; [ "$m41" = retract ] && l41=""
  o41="$(runnp41 "$m41" "$l41")" && fail "[41] $m41 without tomllib/tomli gave rc 0: $o41"
  case "$o41" in *"fail codex: tomllib/tomli unavailable"*) ;; *) fail "[41] $m41 without a parser did not say why: $o41" ;; esac
  [ "$(cksum < "$d41/.codex/config.toml")" = "$k41" ] || fail "[41] $m41 without a parser rewrote codex config"
done
# Retract with no parser may only pass when no cua-driver spelling can be present at all.
f41 noparser-clean; printf '[mcp_servers.serena]\ncommand = "serena"\n' > "$d41/.codex/config.toml"
runnp41 retract "" >/dev/null || fail "[41] no-parser retract on a provably clean file failed"
f41 noparser-escape; printf '[mcp_servers."cua\\u002Ddriver"]\ncommand = "/x/cua-driver"\n' > "$d41/.codex/config.toml"
if runnp41 retract "" >/dev/null; then fail "[41] no-parser retract passed with an escaped key present"; fi

echo "[42] computer-use and remote-viewer rules reach claude/omo/agy/codex without touching OMS links"
h42="$TMP/t42"; R42="$ROOT/runtimes/claude/rules/cua-computer-use.md"; V42="$ROOT/runtimes/claude/rules/remote-viewer.md"
mkdir -p "$h42/.claude" "$h42/.omo/agent" "$h42/.gemini" "$h42/.codex" "$h42/oms"
printf 'OMS RULES\n' > "$h42/oms/global-AGENTS.md"; ln -s "$h42/oms/global-AGENTS.md" "$h42/.codex/AGENTS.md"
printf '# Command output\n\nrtk text\n' > "$h42/rtk.md"; cp "$h42/rtk.md" "$h42/.gemini/GEMINI.md"; chmod 600 "$h42/.gemini/GEMINI.md"
printf 'model = "m"\n\n[mcp_servers.x]\ncommand = "x"\n' > "$h42/.codex/config.toml"
sync42() {
  ( HOME="$h42"; SCRIPT_DIR="$ROOT"; LOG_FILE="$TMP/t42.log"; ERRORS=0; WARNINGS=0
    CONFIG_DIR="$h42/.claude"; GEMINI_DIR="$h42/.gemini"; CODEX_DIR="$h42/.codex"; OMO_CODING_AGENT_DIR="$h42/.omo/agent"
    # shellcheck disable=SC1091
    source "$ROOT/lib/common.sh" 2>/dev/null || true
    # shellcheck disable=SC1091
    source "$ROOT/lib/sync/agent-clis.sh"
    sync_user_agent_rules >/dev/null
    echo "$ERRORS" )
}
sum42() { cat "$h42/.gemini/GEMINI.md" "$h42/.codex/config.toml" | cksum; }
haspy42() { python3 -c 'import tomllib' 2>/dev/null || python3 -c 'import tomli' 2>/dev/null; }
e42="$(sync42)"
[ "$(readlink "$h42/.claude/rules/cua-computer-use.md")" = "$R42" ] || fail "[42] claude rule not linked"
grep -q 'delivery_mode="background"' "$h42/.omo/agent/AGENTS.md" || fail "[42] omo AGENTS.md lacks the rule"
[ "$(readlink "$h42/.claude/rules/remote-viewer.md")" = "$V42" ] || fail "[42] claude remote-viewer rule not linked"
grep -qF -- "$(sed -n 4p "$V42")" "$h42/.omo/agent/AGENTS.md" || fail "[42] omo AGENTS.md lacks the remote-viewer rule"
g42="$h42/.gemini/GEMINI.md"
[ "$(head -c "$(wc -c < "$h42/rtk.md")" "$g42")" = "$(cat "$h42/rtk.md")" ] || fail "[42] GEMINI.md lost its RTK text"
[ "$(grep -c 'oh-my-env:cua-computer-use begin' "$g42")" = 1 ] || fail "[42] GEMINI.md rule block missing or doubled"
grep -qF "$(sed -n 1p "$R42")" "$g42" || fail "[42] GEMINI.md block lacks the rule text"
grep -qF -- "$(sed -n 4p "$V42")" "$g42" || fail "[42] GEMINI.md block lacks the remote-viewer rule"
case "$(ls -l "$g42")" in -rw-------*) ;; *) fail "[42] GEMINI.md mode changed" ;; esac
[ "$(readlink "$h42/.codex/AGENTS.md")" = "$h42/oms/global-AGENTS.md" ] || fail "[42] codex AGENTS.md link changed"
[ "$(cat "$h42/oms/global-AGENTS.md")" = "OMS RULES" ] || fail "[42] OMS rules file was written"
[ ! -e "$h42/.codex/AGENTS.override.md" ] || fail "[42] AGENTS.override.md was created"
if haspy42; then
  [ "$e42" = 0 ] || fail "[42] sync reported $e42 errors"
  python3 - "$h42/.codex/config.toml" "$R42" "$V42" <<'PY' || fail "[42] codex developer_instructions wrong"
import sys
try:
    import tomllib as t
except ImportError:
    import tomli as t
d = t.loads(open(sys.argv[1], encoding="utf-8").read())
b, e = "<!-- oh-my-env:cua-computer-use begin -->\n", "<!-- oh-my-env:cua-computer-use end -->\n"
rules = "\n".join(open(p, encoding="utf-8").read() for p in sys.argv[2:4])
assert d["developer_instructions"] == b + rules + e, d.get("developer_instructions")
assert d["model"] == "m" and d["mcp_servers"]["x"]["command"] == "x", d
PY
fi
s42="$(sum42)"; sync42 >/dev/null; [ "$(sum42)" = "$s42" ] || fail "[42] second sync not byte-identical"
# RTK rewrites GEMINI.md whole; the next sync must restore the same bytes.
cp "$h42/rtk.md" "$g42"; sync42 >/dev/null; [ "$(sum42)" = "$s42" ] || fail "[42] block not restored after an RTK rewrite"
# A stale copy of our rule is replaced in place; a user's own value is left alone.
if haspy42; then
  { printf "developer_instructions = '''\n<!-- oh-my-env:cua-computer-use begin -->\nold body\n<!-- oh-my-env:cua-computer-use end -->\n'''\n"; tail -n +"$(($(cat "$R42" "$V42" | wc -l) + 6))" "$h42/.codex/config.toml"; } > "$h42/c.toml"
  mv "$h42/c.toml" "$h42/.codex/config.toml"; sync42 >/dev/null; [ "$(sum42)" = "$s42" ] || fail "[42] stale codex rule not refreshed"
  # The last form reuses our heading without our markers: still the user's.
  for v42 in '"mine"' "'''
my own rule
'''" "'''
$(sed -n 1p "$R42")
my body
'''"; do
    printf 'developer_instructions = %s\nmodel = "m"\n' "$v42" > "$h42/.codex/config.toml"; k42="$(cksum < "$h42/.codex/config.toml")"
    [ "$(sync42)" = 1 ] && grep -q "fail codex: developer_instructions is user-owned" "$TMP/t42.log" \
      || fail "[42] user-owned developer_instructions not reported: $v42"
    [ "$(cksum < "$h42/.codex/config.toml")" = "$k42" ] || fail "[42] user-owned developer_instructions rewritten: $v42"
  done
fi
# Without tomllib/tomli the Codex rule is only a warning (rc 0) and the file is untouched.
mkdir -p "$h42/np"; printf 'model = "m"\n' > "$h42/np/config.toml"
o42="$( cd "$ROOT/lib/sync" && python3 -B -c 'import runpy, sys; sys.modules["tomllib"] = sys.modules["tomli"] = None; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name="__main__")' \
  cua_rule.py "$R42" "$h42/np/GEMINI.md" "$h42/np/config.toml" )" || fail "[42] no-parser run failed: $o42"
case "$o42" in *"warn codex: tomllib/tomli unavailable"*) ;; *) fail "[42] no-parser run did not warn: $o42" ;; esac
[ "$(cat "$h42/np/config.toml")" = 'model = "m"' ] || fail "[42] no-parser run edited codex config"
# A symlinked GEMINI.md is skipped, not followed or replaced.
cp "$h42/rtk.md" "$h42/g-target.md"; command rm -f "$g42"; ln -s "$h42/g-target.md" "$g42"
sync42 >/dev/null; [ -L "$g42" ] && cmp -s "$h42/g-target.md" "$h42/rtk.md" || fail "[42] symlinked GEMINI.md was written"
for m42 in 'x\n<!-- oh-my-env:cua-computer-use begin -->\n' \
  'x\n<!-- oh-my-env:cua-computer-use end --><!-- oh-my-env:cua-computer-use begin -->\n' \
  'x\n<!-- oh-my-env:cua-computer-use end -->\n<!-- oh-my-env:cua-computer-use begin -->\n' \
  'x <!-- oh-my-env:cua-computer-use begin -->\nr\n<!-- oh-my-env:cua-computer-use end -->\n'; do
  printf "$m42" > "$h42/g2.md"; command rm -f "$g42"; cp "$h42/g2.md" "$g42"; : > "$TMP/t42.log"
  [ "$(sync42)" -ge 1 ] && cmp -s "$g42" "$h42/g2.md" && grep -q "fail agy: malformed" "$TMP/t42.log" || fail "[42] malformed block not refused as is: $m42"
done

echo "[43] cua-computer-use skill and manual match the live cua-driver 0.73.7 tool list"
# The fixture is the captured MCP tools/list; a renamed tool, argument or section fails here.
o43="$(python3 -B - "$ROOT" <<'PY'
import re, sys
root = sys.argv[1]
man_rel = "docs/cua-computer-use-manual.md"
fix = root + "/tests/fixtures/cua-driver-0.73.7-tools.txt"
docs = {p: open(root + "/" + p).read() for p in (man_rel, "skills/cua-computer-use/SKILL.md")}
lines = [l.split() for l in open(fix) if l.strip() and not l.startswith("#")]
known = {w for l in lines for w in [l[0]] + l[2:]}
bad = []
if "cua-driver 0.73.7" not in open(fix).readline():
    bad.append("fixture header is not 0.73.7")
for p, t in docs.items():
    if "0.73.7" not in t:
        bad.append(p + ": no 0.73.7 pin")
    for code in re.findall(r"`([^`\n]+)`", t):
        m = re.match(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+", code)
        if m and m.group(0) not in known:
            bad.append(p + ": unknown tool/argument " + m.group(0))
slugs = {re.sub(r"[^a-z0-9 _-]", "", h.strip().lower()).replace(" ", "-")
         for h in re.findall(r"^#+ (.+)$", docs[man_rel], re.M)}
for a in re.findall(r"cua-computer-use-manual\.md#([\w-]+)", docs["skills/cua-computer-use/SKILL.md"]):
    if a not in slugs:
        bad.append("SKILL.md: dead anchor #" + a)
for p in ("runtimes/claude/rules/cua-computer-use.md", "runtimes/omo/AGENTS.md"):
    if "~/.oh-my-env/" + man_rel not in open(root + "/" + p).read():
        bad.append(p + ": no manual pointer")
print("\n".join(bad))
PY
)" || fail "[43] checker crashed"
[ -z "$o43" ] || fail "[43] drift: $o43"
s43="$TMP/t43"; mkdir -p "$s43"
sync43() (
  HOME="$s43"; SCRIPT_DIR="$ROOT"; LOG_FILE="$TMP/t43-sync.log"
  CONFIG_DIR="$s43/.claude"; CODEX_DIR="$s43/.codex"; AGENTS_DIR="$s43/.agents"; GEMINI_DIR="$s43/.gemini"
  # shellcheck disable=SC1091
  source "$ROOT/lib/common.sh" 2>/dev/null || true
  # shellcheck disable=SC1091
  source "$ROOT/lib/sync/skills.sh"
  sync_skills_statusline >/dev/null
)
for n43 in 1 2; do
  sync43 || fail "[43] skill sync run $n43 errored"
  for rt in .claude .agents; do
    [ "$(readlink "$s43/$rt/skills/cua-computer-use")" = "$ROOT/skills/cua-computer-use" ] \
      || fail "[43] run $n43: $rt/skills/cua-computer-use not linked"
  done
  # Codex reads ~/.agents/skills; a second ~/.codex/skills link would load the skill twice.
  [ ! -e "$s43/.codex/skills/cua-computer-use" ] || fail "[43] run $n43: codex got a duplicate skill link"
done
[ -z "$(find "$s43" -name 'cua-computer-use.bak*')" ] || fail "[43] re-sync left a .bak"

echo "smoke-refactor OK"
