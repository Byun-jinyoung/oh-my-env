# oh-my-env: sync domain - frameworks.sh
# Sourced by lib/sync.sh; not standalone.
# shellcheck shell=bash   # sourced fragment: no shebang by design

# [9b][9c][10] Codex/Antigravity MCP entries, Serena hardening, frameworks (GSD/RTK/Graphify/CRG/codegraph)
sync_agent_mcp_frameworks() {
  # [9b] Codex / Antigravity MCP registration (for triangle-review + codebase-scan)
  # serena와 code-review-graph는 ~/.codex/config.toml과
  # ~/.gemini/config/mcp_config.json에 별도 등록되어야 함
  # (claude mcp add는 Claude Code에만 등록됨; agy CLI/IDE는 ~/.gemini/config/
  # mcp_config.json을 shared MCP source of truth로 본다 — top-level
  # ~/.gemini/settings.json mcpServers는 안 본다.)
  log_and_print "[9b] Codex/Antigravity MCP entries"
  if command -v python3 &>/dev/null; then
    python3 - "$CODEX_DIR" "$GEMINI_DIR" << 'PYEOF' | sed 's/^/    /'
import json, os, sys
from pathlib import Path

codex_dir, gemini_dir = sys.argv[1], sys.argv[2]

# External MCPs needed by triangle-review + codebase-scan
WANTED = {
    # The pinned release on PATH, not upstream HEAD. setup.sh cmd_oma [0]
    # installs it with `uv tool install serena-agent` and oma's .mcp.json runs
    # `serena`, so registering `uvx --from git+…` here made Codex start a SECOND
    # build of the same tool against the SAME .serena/project.yml — and the two
    # schemas have diverged. HEAD writes `language_servers:`; the release reads
    # `languages:` and raises KeyError before the handshake, and oma's own bridge
    # tests `/^languages:/m` and skips the project. So one Codex session was
    # enough to disconnect serena for Claude and oma both.
    "serena": {
        "command": "serena",
        "args": ["start-mcp-server"],
    },
    "code-review-graph": {
        "command": "code-review-graph",
        "args": ["serve"],
    },
    "context-mode": {
        "command": "context-mode",
    },
    # graft is intentionally absent from WANTED: its code-graph reaches
    # claude/codex/gjc through hooks (agent-clis.sh sync_graft_hooks +
    # graft-nudge), not an MCP server. The Codex [mcp_servers.graft] retract
    # below strips any entry a previous sync wrote. agy stays out of scope.
}

# --- Codex (TOML, ~/.codex/config.toml) ---
# (Note: ensure_codex_context_mode handles context-mode in Codex specifically)
codex_cfg = Path(codex_dir) / "config.toml"
codex_cfg.parent.mkdir(parents=True, exist_ok=True)
if not codex_cfg.exists():
    codex_cfg.write_text("")
    print(f"[CREATE] {codex_cfg}")
content = codex_cfg.read_text()

def has_codex_section(name):
    return f"[mcp_servers.{name}]" in content

added_codex = []
for name, spec in WANTED.items():
    if name == "context-mode": continue # Handled by ensure_codex_context_mode
    if has_codex_section(name):
        continue
    block = [f"\n[mcp_servers.{name}]",
             f'command = "{spec["command"]}"',
             "args = [" + ", ".join(f'"{a}"' for a in spec["args"]) + "]",
             ""]
    content += "\n".join(block)
    added_codex.append(name)

# Heal a section that already exists but names the other build. has_codex_section
# proves only that the NAME is taken — the same blind spot add_mcp had on the
# Claude side — so without this the `uvx --from git+…` entry written by earlier
# syncs outlives the fix above forever, and one Codex session is enough to put
# .serena/project.yml back into the schema neither the release nor oma can read.
healed = []
if "git+https://github.com/oraios/serena" in content:
    out, in_serena = [], False
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_serena = stripped == "[mcp_servers.serena]"
        elif in_serena and stripped.startswith("args") and "git+" in stripped:
            line = 'args = ["start-mcp-server"]'
            healed.append("args")
        elif in_serena and stripped.startswith("command") and "uvx" in stripped:
            line = 'command = "serena"'
            healed.append("command")
        out.append(line)
    if healed:
        content = "\n".join(out) + ("\n" if content.endswith("\n") else "")

# Retract the graft MCP from Codex: uptake now comes from the global graft hooks
# (~/.codex/hooks.json via agent-clis.sh sync_graft_hooks), not an MCP server.
# Strip any [mcp_servers.graft] section a previous sync wrote so every already-
# provisioned machine converges, not just fresh ones.
removed_codex = []
if "[mcp_servers.graft]" in content:
    kept, in_graft = [], False
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_graft = stripped == "[mcp_servers.graft]"
        if in_graft:
            continue
        kept.append(line)
    content = "\n".join(kept) + ("\n" if content.endswith("\n") else "")
    removed_codex.append("graft")

if added_codex or healed or removed_codex:
    codex_cfg.write_text(content)
    what = []
    if added_codex:
        what.append("added " + ", ".join(added_codex))
    if removed_codex:
        what.append("retracted graft MCP (superseded by graft hooks)")
    if healed:
        what.append("repointed serena from git HEAD to the pinned release (" + ", ".join(healed) + ")")
    print(f"[OK] Codex: {'; '.join(what)} in {codex_cfg.name}")
else:
    print(f"[OK] Codex: serena + code-review-graph already in {codex_cfg.name}")

# --- Antigravity (shared MCP config at ~/.gemini/config/mcp_config.json) ---
# agy CLI and Antigravity IDE both read this file as the global/shared
# source of truth for MCP servers (per official Antigravity docs and
# verified via /mcp output). ~/.gemini/settings.json mcpServers (the
# pre-2026-05-19 gemini-cli location) is NOT picked up by agy.
# Hooks below still write to ~/.gemini/settings.json because context-mode's
# hook system was built for the gemini-cli hook schema; that's a separate
# concern from MCP routing.
agy_mcp_cfg = Path(gemini_dir) / "config" / "mcp_config.json"
agy_mcp_cfg.parent.mkdir(parents=True, exist_ok=True)
agy_data = {}
if agy_mcp_cfg.exists() and agy_mcp_cfg.stat().st_size > 0:
    try:
        agy_data = json.loads(agy_mcp_cfg.read_text())
    except json.JSONDecodeError:
        print(f"[WARN] {agy_mcp_cfg} unparseable — skipping mcp register (back up + edit manually)")
        agy_data = None

# settings.json is still loaded for the hooks block that follows
gemini_cfg = Path(gemini_dir) / "settings.json"
gemini_cfg.parent.mkdir(parents=True, exist_ok=True)
if gemini_cfg.exists():
    try:
        data = json.loads(gemini_cfg.read_text())
    except json.JSONDecodeError:
        print(f"[WARN] {gemini_cfg} unparseable — skipping (back up + edit manually)")
        sys.exit(0)
else:
    data = {}

# Dynamic path resolution for context-mode
import subprocess, os
def get_cm_paths():
    try:
        npm_root = subprocess.check_output(["npm", "root", "-g"], text=True).strip()
        bundle_path = os.path.join(npm_root, "context-mode", "cli.bundle.mjs")
        bin_path = subprocess.check_output(["which", "context-mode"], text=True).strip()
        if os.path.exists(bundle_path):
            return bundle_path, bin_path
    except:
        pass
    return None, "context-mode"

cm_path, cm_bin = get_cm_paths()

added_gemini = []
repointed_gemini = []
if agy_data is not None:
    mcp_servers = agy_data.setdefault("mcpServers", {})

    # Step 1: preserve any third-party mcpServers that were in the legacy
    # ~/.gemini/settings.json. Merge them into the new shared location BEFORE
    # stripping the legacy key, so user-managed entries (e.g. agentmemory)
    # don't get lost. oh-my-env-managed entries (WANTED below) win on
    # conflict — they always reflect the canonical spec.
    legacy_mcp = data.get("mcpServers", {}) if isinstance(data, dict) else {}
    preserved = []
    for name, spec in legacy_mcp.items():
        if name not in mcp_servers:
            mcp_servers[name] = spec
            preserved.append(name)

    # Step 2: apply oh-my-env's WANTED entries (overwrites legacy entries
    # of the same name with the canonical spec).
    for name, spec in WANTED.items():
        # Force update context-mode to ensure absolute path integrity
        if name == "context-mode" and cm_path:
            new_spec = {"command": "node", "args": [cm_path]}
            if mcp_servers.get(name) != new_spec:
                mcp_servers[name] = new_spec
                added_gemini.append(name)
            continue

        # Compare the spec, not just the name. Skipping on the name alone is how
        # a serena registered as `uvx --from git+…` outlived every sync here:
        # the entry existed, so nothing ever looked at what it pointed to. agy
        # reads this file, so that stale entry kept starting upstream HEAD in
        # whatever directory antigravity was invoked from — and HEAD rewrites
        # .serena/project.yml into `language_servers:`, which the pinned release
        # cannot load. Measured: this file still named git HEAD after the Claude
        # and Codex registrations were repointed, and the project config came
        # back in HEAD's schema the next time antigravity ran.
        #
        # context-mode above already needed its own forced update for exactly
        # this reason. Generalizing it is what Step 2's own comment has claimed
        # happens since it was written.
        if mcp_servers.get(name) == spec:
            continue
        if name in mcp_servers:
            repointed_gemini.append(name)
        else:
            added_gemini.append(name)
        mcp_servers[name] = spec

    agy_mcp_cfg.write_text(json.dumps(agy_data, indent=2))

    # Say so. This side collected added_gemini and never printed it, so every
    # change agy's shared config received was invisible in sync output — the
    # Codex branch a few lines up reports its equivalent.
    if added_gemini:
        print(f"[OK] Antigravity: added {', '.join(added_gemini)} to config/mcp_config.json")
    if repointed_gemini:
        print(f"[OK] Antigravity: repointed {', '.join(repointed_gemini)} to the canonical spec in config/mcp_config.json")
    if not added_gemini and not repointed_gemini:
        print("[OK] Antigravity: managed MCP entries already canonical in config/mcp_config.json")

    # Step 3: strip the now-redundant mcpServers from the legacy settings.json.
    # agy and Antigravity IDE don't read this location for MCPs anyway; leaving
    # the entries there is misleading on doctor output and on future debugging.
    if legacy_mcp:
        del data["mcpServers"]
        moved_label = (", ".join(legacy_mcp.keys())) or "(none)"
        if preserved:
            print(f"[OK] preserved third-party mcpServers ({', '.join(preserved)}) during migration")
        print(f"[OK] migrated mcpServers ({moved_label}) out of {gemini_cfg.name} into config/mcp_config.json")

# --- Strip oh-my-env-managed gemini-cli hooks from legacy settings.json ---
# agy does not read settings.json hooks (verified: 0 fires across agy logs;
# import_manifest excludes hooks). The Gemini CLI does still read this file,
# but the user's policy is full transition to agy. So we stop writing
# context-mode gemini-cli hooks here and selectively strip any we previously
# wrote. Third-party hook entries (e.g., RTK's rtk-hook-gemini.sh) are
# preserved — the mcpServers regression taught us not to nuke the whole key.
hooks_data = data.get("hooks", {})
stripped = []
if isinstance(hooks_data, dict):
    for event in list(hooks_data.keys()):
        wrappers = hooks_data.get(event, [])
        if not isinstance(wrappers, list):
            continue
        new_wrappers = []
        for w in wrappers:
            if not isinstance(w, dict):
                new_wrappers.append(w)
                continue
            hs = w.get("hooks", [])
            kept = [h for h in hs
                    if not (isinstance(h, dict)
                            and "context-mode hook gemini-cli" in str(h.get("command", "")))]
            if not kept:
                # entire wrapper was a oh-my-env entry — drop it
                stripped.append(f"{event}")
                continue
            if len(kept) != len(hs):
                w["hooks"] = kept
                stripped.append(f"{event}(partial)")
            new_wrappers.append(w)
        if new_wrappers:
            hooks_data[event] = new_wrappers
        else:
            del hooks_data[event]
    if not hooks_data:
        data.pop("hooks", None)

# Write back if mcpServers strip OR hooks strip changed anything
if bool(legacy_mcp) or stripped:
    gemini_cfg.write_text(json.dumps(data, indent=2, ensure_ascii=False))

if stripped:
    print(f"[OK] stripped oh-my-env-managed gemini-cli hooks ({', '.join(stripped)}) from settings.json — agy ignores them; gemini-cli still reads any remaining hooks")
elif not legacy_mcp:
    print("[OK] Gemini: settings.json already clean")
PYEOF
  else
    log_and_print "    [SKIP] python3 not available"
  fi
  if command -v context-mode &>/dev/null; then
    ensure_codex_context_mode
  else
    log_and_print "    [WARN] context-mode missing. Install Node package first: npm install -g context-mode"
  fi
  # Harden the other Codex-side managed MCPs (serena/code-review-graph/antigravity-mcp)
  # with absolute command + env PATH so they resolve under Codex's spawn PATH.
  ensure_codex_mcp_paths

  # [9c] Serena hardening — disable browser auto-launch on MCP start
  # Dashboard stays enabled (useful for debugging via http://localhost:24282/dashboard/),
  # but no browser tab is auto-opened each time serena MCP boots.
  log_and_print "[9c] Serena hardening (web_dashboard_open_on_launch=false)"
  if [ -f "$SERENA_CONFIG" ] && command -v python3 &>/dev/null; then
    python3 - "$SERENA_CONFIG" << 'PYEOF' | sed 's/^/    /'
import sys
from pathlib import Path
try:
    import yaml
except ImportError:
    print("[WARN] PyYAML missing — skipping. pip install pyyaml")
    sys.exit(0)

path = Path(sys.argv[1])
config = yaml.safe_load(path.read_text()) or {}
if config.get("web_dashboard_open_on_launch") is False:
    print("[OK] web_dashboard_open_on_launch already false")
else:
    # Preserve comments by doing a targeted line edit instead of full yaml.dump
    text = path.read_text()
    if "web_dashboard_open_on_launch:" in text:
        new = []
        for line in text.splitlines():
            if line.startswith("web_dashboard_open_on_launch:"):
                new.append("web_dashboard_open_on_launch: false")
            else:
                new.append(line)
        path.write_text("\n".join(new) + ("\n" if text.endswith("\n") else ""))
    else:
        with path.open("a") as f:
            f.write("\nweb_dashboard_open_on_launch: false\n")
    print("[OK] Set web_dashboard_open_on_launch: false")
PYEOF
  else
    log_and_print "    [SKIP] $SERENA_CONFIG not found or python3 missing"
  fi

  # [9d] serena project-server as a user service
  # serena-attach.js queries this server on every rg definition lookup and exits
  # silently when the connect is refused, so a server nobody restarted turns the
  # hook into a no-op that reports nothing at all. Every latency number this
  # repo has recorded for that hook was measured against a server started by
  # hand; there was nothing to bring it back after a reboot.
  #
  # Copied, not symlinked like the hooks: systemd treats a symlink inside its
  # unit directory as enablement state, so a link pointing into this checkout
  # makes `enable`/`disable` mean something other than what they say. The cost
  # is that `git pull` alone does not update it - doctor compares the bytes and
  # says so.
  log_and_print "[9d] serena project-server (systemd --user)"
  _sps_src="$SCRIPT_DIR/runtimes/systemd/serena-project-server.service"
  _sps_dir="$HOME/.config/systemd/user"
  _sps_dst="$_sps_dir/serena-project-server.service"
  if ! command -v systemctl &>/dev/null || ! systemctl --user show-environment &>/dev/null; then
    log_and_print "    [SKIP] no systemd --user session on this host"
  elif [ ! -x "$HOME/.local/bin/serena" ]; then
    log_and_print "    [SKIP] serena not at ~/.local/bin/serena (the unit's ExecStart)"
  elif [ ! -f "$_sps_src" ]; then
    log_and_print "    [WARN] unit missing from checkout: $_sps_src"
  else
    mkdir -p "$_sps_dir"
    if [ -f "$_sps_dst" ] && cmp -s "$_sps_src" "$_sps_dst"; then
      log_and_print "    [OK] unit already current"
    else
      cp "$_sps_src" "$_sps_dst" && log_and_print "    [OK] installed $_sps_dst"
    fi
    systemctl --user daemon-reload &>/dev/null || true
    if systemctl --user enable serena-project-server.service &>/dev/null; then
      log_and_print "    [OK] enabled (starts at login)"
    else
      log_and_print "    [WARN] enable failed - run: systemctl --user enable serena-project-server.service"
    fi
    # Starting is conditional on the port being free. A project-server someone
    # launched by hand already holds 24225, and starting the unit on top of it
    # produces a bind failure that Restart=always then retries forever. Report
    # the collision instead of fighting it or killing a process this script did
    # not start.
    if systemctl --user is-active --quiet serena-project-server.service; then
      log_and_print "    [OK] running under systemd"
    elif (echo > /dev/tcp/127.0.0.1/24225) &>/dev/null; then
      log_and_print "    [WARN] 24225 held by an unmanaged process - unit is enabled but idle."
      log_and_print "           Hand over with: pkill -f 'serena start-project-server' && systemctl --user start serena-project-server"
    elif systemctl --user start serena-project-server.service &>/dev/null; then
      log_and_print "    [OK] started"
    else
      log_and_print "    [WARN] start failed - systemctl --user status serena-project-server"
    fi
  fi

  # [10] Frameworks
  log_and_print "[10] Frameworks"
  export PATH="$HOME/.local/bin:$PATH"

  # GSD
  # Detect via either old commands/ path or current skills/ layout (GSD restructured upstream).
  if ls "$CONFIG_DIR/commands/gsd"* &>/dev/null 2>&1 || ls -d "$CONFIG_DIR/skills/gsd-"* &>/dev/null 2>&1; then
    log_and_print "    [OK] GSD already installed"
  else

    log_and_print "    Installing GSD (npx get-shit-done-cc)..."
    # GSD installs by running bin/install.js which copies .md files to ~/.claude/commands/
    # npx is the official method; --yes prevents interactive prompt; stdin from /dev/null prevents hang
    run_with_timeout "GSD install" "npx --yes get-shit-done-cc@latest < /dev/null" | tail -3 || {
      # Fallback: download tarball and run install.js directly
      log_and_print "    [WARN] npx failed, trying manual install..."
      run_with_timeout "GSD manual install" \
        "cd /tmp && npm pack get-shit-done-cc@latest < /dev/null && tar xzf get-shit-done-cc-*.tgz && node package/bin/install.js && rm -rf package get-shit-done-cc-*.tgz" \
        | tail -3 || true
    }
  fi
  # RTK (cross-platform: macOS + Linux)
  # rtk >= 0.38 is REQUIRED: that's when `rtk hook claude` (the hook command the
  # init + doctor logic below expect) was introduced. An older binary already on
  # PATH (e.g. 0.31, which writes a different hook form) must be UPGRADED, not
  # just skipped — otherwise `rtk init -g` keeps installing the old hook form and
  # the doctor RTK-hook check WARNs forever. rtk has no self-update subcommand,
  # so re-running the upstream install.sh is the upgrade path.
  RTK_BIN="$HOME/.local/bin/rtk"
  RTK_MIN_VERSION="${RTK_VERSION:-0.38.0}"  # pinned in tool-versions.env
  # Returns 0 if "$1" >= RTK_MIN_VERSION (sort -V: lowest of {min,ver} == min ⇒ ver>=min).
  rtk_version_ok() {
    local ver="$1"
    [ -n "$ver" ] || return 1
    [ "$(printf '%s\n%s\n' "$RTK_MIN_VERSION" "$ver" | sort -V | head -1)" = "$RTK_MIN_VERSION" ]
  }
  rtk_install_upstream() {
    run_with_timeout "RTK install" \
      "curl -fsSL https://raw.githubusercontent.com/rtk-ai/rtk/master/install.sh | RTK_VERSION=v$RTK_MIN_VERSION sh" \
      | tail -3 || true
    export PATH="$HOME/.local/bin:$PATH"
  }
  if [ -x "$RTK_BIN" ]; then
    _rtk_cur="$("$RTK_BIN" --version 2>/dev/null | awk '{print $2}')"
    if rtk_version_ok "$_rtk_cur"; then
      log_and_print "    [OK] RTK $_rtk_cur (>= $RTK_MIN_VERSION)"
    else
      log_and_print "    RTK ${_rtk_cur:-unknown} < $RTK_MIN_VERSION — upgrading (need 'rtk hook claude' form)..."
      rtk_install_upstream
      _rtk_new="$(rtk --version 2>/dev/null | awk '{print $2}')"
      if rtk_version_ok "$_rtk_new"; then
        log_and_print "    [OK] RTK upgraded: $_rtk_new"
      else
        log_and_print "    [WARN] RTK still ${_rtk_new:-unknown} after upgrade (need >= $RTK_MIN_VERSION). See https://github.com/rtk-ai/rtk"
      fi
    fi
  else
    log_and_print "    Installing RTK..."
    rtk_install_upstream
    if command -v rtk &>/dev/null; then
      log_and_print "    [OK] RTK installed: $(rtk --version 2>/dev/null)"
    else
      log_and_print "    [WARN] RTK install failed. See https://github.com/rtk-ai/rtk"
    fi
  fi
  sync_rtk_hooks || log_and_print "    [FAIL] RTK hook sync reported errors"
  # Graphify — package name is graphifyy; CLI command is graphify.
  # The graphify CLI is the source of truth for ~/.claude/skills/graphify/SKILL.md
  # (each machine's graphifyy version differs — repo-level SKILL.md would drift).
  export PATH="$HOME/.local/bin:$PATH"
  # Version of the uv-managed install; empty when graphify came from elsewhere
  # (pip, pipx), which is then left as is.
  _gfy_cur="$(uv tool list 2>/dev/null | awk '$1=="graphifyy"{sub(/^v/,"",$2); print $2}')"
  if command -v graphify &>/dev/null && { [ -z "$_gfy_cur" ] || version_ok "$_gfy_cur" "$GRAPHIFY_VERSION"; }; then
    log_and_print "    [OK] Graphify CLI ${_gfy_cur:+$_gfy_cur }installed ($(command -v graphify))"
  elif command -v uv &>/dev/null; then
    # A dangling ~/.local/bin/graphify (uv tool removed, link left) is invisible
    # to `command -v` yet makes uv refuse with "Executable already exists".
    if [ -L "$HOME/.local/bin/graphify" ] && [ ! -e "$HOME/.local/bin/graphify" ]; then
      rm -f "$HOME/.local/bin/graphify"
      log_and_print "    [FIX] removed dangling ~/.local/bin/graphify symlink"
    fi
    log_and_print "    Installing Graphify $GRAPHIFY_VERSION (uv tool install graphifyy)${_gfy_cur:+, replacing $_gfy_cur}..."
    run_with_timeout "Graphify install (uv)" "uv tool install --force graphifyy==$GRAPHIFY_VERSION < /dev/null" \
      | tail -2 || true
    _gfy_cur="$(uv tool list 2>/dev/null | awk '$1=="graphifyy"{sub(/^v/,"",$2); print $2}')"
    if command -v graphify &>/dev/null && version_ok "$_gfy_cur" "$GRAPHIFY_VERSION"; then
      log_and_print "    [OK] Graphify $_gfy_cur installed: $(command -v graphify)"
    else
      log_and_print "    [WARN] Graphify install via uv failed — see $LOG_FILE"
    fi
  else
    log_and_print "    [WARN] Graphify missing. Install uv first, then run: uv tool install graphifyy==$GRAPHIFY_VERSION"
  fi
  sync_graphify_skill || log_and_print "    [FAIL] graphify skill sync reported errors"
  # code-review-graph (CRG) — required by triangle-review + codebase-scan
  # CRG requires Python >=3.10. Use `uv tool install` for isolated env that works
  # regardless of system Python version. Fall back to pip3 only when uv missing.
  if command -v code-review-graph &>/dev/null; then
    log_and_print "    [OK] CRG $(code-review-graph --version 2>&1 | head -1)"
  elif command -v uv &>/dev/null; then
    log_and_print "    Installing code-review-graph (uv tool)..."
    run_with_timeout "CRG install (uv)" "uv tool install code-review-graph < /dev/null" \
      | tail -2 || true
    if command -v code-review-graph &>/dev/null; then
      log_and_print "    [OK] CRG installed: $(code-review-graph --version 2>&1 | head -1)"
    else
      log_and_print "    [WARN] CRG install via uv failed — see $LOG_FILE"
    fi
  else
    log_and_print "    [WARN] CRG missing. Install uv first, or pip3 install --user code-review-graph (Python>=3.10)"
  fi

  # codegraph — used by codebase-scan skill for symbol-level queries via MCP.
  # Node-based; install through npm into the user-owned prefix that
  # ensure_user_npm_prefix established at the top of doctor/sync.
  if command -v codegraph &>/dev/null; then
    log_and_print "    [OK] codegraph $(codegraph --version 2>&1 | head -1)"
  elif command -v npm &>/dev/null; then
    log_and_print "    Installing codegraph (npm -g)..."
    run_with_timeout "codegraph install (npm)" "npm i -g @colbymchenry/codegraph < /dev/null" \
      | tail -2 || true
    if command -v codegraph &>/dev/null; then
      log_and_print "    [OK] codegraph installed: $(codegraph --version 2>&1 | head -1)"
    else
      log_and_print "    [WARN] codegraph install via npm failed — see $LOG_FILE"
    fi
  else
    log_and_print "    [WARN] codegraph missing. Install Node.js + npm, then: npm i -g @colbymchenry/codegraph"
  fi
}

# Wire RTK hooks for Claude, Codex, and Gemini without writing through OMS-managed
# global rules symlinks (~/.claude/CLAUDE.md, ~/.codex/AGENTS.md).
sync_rtk_hooks() {
  local config_dir="${CONFIG_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}}"
  local codex_dir="${CODEX_DIR:-${CODEX_HOME:-$HOME/.codex}}"
  local gemini_dir="${GEMINI_DIR:-$HOME/.gemini}"
  local rtk_bin="${RTK_BIN:-$HOME/.local/bin/rtk}"
  local rtk_cmd=""
  if [ -x "$rtk_bin" ]; then
    rtk_cmd="$rtk_bin"
  elif command -v rtk >/dev/null 2>&1; then
    rtk_cmd="$(command -v rtk)"
  fi

  if [ -z "$rtk_cmd" ]; then
    log_and_print "    [SKIP] RTK hooks — rtk CLI not found"
    return 0
  fi

  local had_error=0 out="" rc=0

  # Claude RTK hook integrity.
  # rtk >= 0.38 registers PreToolUse[Bash] -> { "type": "command", "command": "rtk hook claude" }
  # in settings.json. Per `rtk init --help`, `--hook-only` ("Hook only, no RTK.md")
  # patches settings.json without appending `@RTK.md` to ~/.claude/CLAUDE.md (an
  # OMS symlink). Export CLAUDE_CONFIG_DIR="$config_dir" explicitly so rtk targets
  # the exact directory verified below. Claude gets RTK prose via runtimes/claude/rules/rtk.md.
  out=""
  rc=0
  out="$(CLAUDE_CONFIG_DIR="$config_dir" PATH="$(dirname "$rtk_cmd"):$PATH" \
    run_with_timeout "RTK init -g (hook-only)" "rtk init -g --hook-only --auto-patch < /dev/null")" || rc=$?
  if [ -n "$out" ]; then
    printf '%s\n' "$out" | tail -3 | sed 's/^/    /'
  fi
  if [ "$rc" -ne 0 ]; then
    log_and_print "    [FAIL] RTK init -g (hook-only) failed (exit $rc)"
    had_error=1
  fi

  if ! command -v python3 >/dev/null 2>&1; then
    log_and_print "    [FAIL] python3 missing — cannot verify/wire RTK hooks"
    had_error=1
  else
    out=""
    rc=0
    out="$(python3 - "$config_dir/settings.json" << 'PYEOF'
import json, sys
from pathlib import Path

p = Path(sys.argv[1])
if not p.exists():
    print(f"[FAIL] {p} missing — RTK Claude hook not wired")
    sys.exit(1)
try:
    data = json.loads(p.read_text(encoding="utf-8"))
except Exception as e:
    print(f"[FAIL] {p} unparseable ({e})")
    sys.exit(1)
if not isinstance(data, dict):
    print(f"[FAIL] {p} root is not a JSON object")
    sys.exit(1)
hooks = data.get("hooks", {})
pre = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else []
if not isinstance(pre, list):
    print(f"[FAIL] {p} hooks.PreToolUse is not a list")
    sys.exit(1)
wired = any(
    isinstance(e, dict)
    and e.get("matcher") == "Bash"
    and isinstance(e.get("hooks"), list)
    and any(
        isinstance(h, dict)
        and h.get("type") == "command"
        and h.get("command") == "rtk hook claude"
        for h in e["hooks"]
    )
    for e in pre
)
if wired:
    print("[OK] RTK hook wired (rtk hook claude)")
    sys.exit(0)
print("[FAIL] RTK hook not in settings.json — run `rtk init -g --hook-only --auto-patch` manually")
sys.exit(1)
PYEOF
    )" || rc=$?
    if [ -n "$out" ]; then
      printf '%s\n' "$out" | sed 's/^/    /'
    fi
    if [ "$rc" -ne 0 ]; then
      had_error=1
    fi

    # Codex RTK hook.
    # Per `rtk init --help`, `--codex` targets "PreToolUse hook + AGENTS.md + RTK.md"
    # and rejects `--hook-only` (`rtk: --codex cannot be combined with --hook-only`).
    # Calling `rtk init -g --codex` appends `@<HOME>/.codex/RTK.md` through the OMS
    # symlink ~/.codex/AGENTS.md, dirtying ~/.oh-my-setting. Wire the PreToolUse
    # hook directly into hooks.json instead; never touch AGENTS.md or create
    # AGENTS.override.md (which shadows OMS rules).
    out=""
    rc=0
    out="$(python3 - "$codex_dir/hooks.json" << 'PYEOF'
import json, os, sys, tempfile
from pathlib import Path

p = Path(sys.argv[1])
if p.is_symlink():
    print(f"[FAIL] {p} is a symlink — refusing to write Codex RTK hook through symlink")
    sys.exit(1)
p.parent.mkdir(parents=True, exist_ok=True)
if p.exists():
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[FAIL] {p} unparseable ({e}) — Codex RTK hook not wired")
        sys.exit(1)
    if not isinstance(data, dict):
        print(f"[FAIL] {p} root is not a JSON object — Codex RTK hook not wired")
        sys.exit(1)
else:
    data = {}
hooks = data.setdefault("hooks", {})
if not isinstance(hooks, dict):
    print(f"[FAIL] {p} hooks is not an object — Codex RTK hook not wired")
    sys.exit(1)
pre = hooks.setdefault("PreToolUse", [])
if not isinstance(pre, list):
    print(f"[FAIL] {p} hooks.PreToolUse is not a list — Codex RTK hook not wired")
    sys.exit(1)
wired = any(
    isinstance(e, dict)
    and e.get("matcher") == "Bash"
    and isinstance(e.get("hooks"), list)
    and any(
        isinstance(h, dict)
        and h.get("type") == "command"
        and h.get("command") == "rtk hook codex"
        for h in e["hooks"]
    )
    for e in pre
)
if wired:
    print("[OK] Codex RTK hook wired (rtk hook codex)")
    sys.exit(0)
pre.append({
    "matcher": "Bash",
    "hooks": [{"type": "command", "command": "rtk hook codex"}],
})
fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".hooks.json.")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=2) + "\n")
    if p.exists():
        os.chmod(tmp, p.stat().st_mode & 0o777)
    os.replace(tmp, p)
except Exception:
    if os.path.exists(tmp):
        os.unlink(tmp)
    raise
print("[OK] Codex RTK hook wired (rtk hook codex)")
PYEOF
    )" || rc=$?
    if [ -n "$out" ]; then
      printf '%s\n' "$out" | sed 's/^/    /'
    fi
    if [ "$rc" -ne 0 ]; then
      had_error=1
    fi
  fi

  # Gemini RTK init.
  # OMS symlinks ~/.gemini/AGENTS.md, not GEMINI.md; guard GEMINI.md in case it is symlinked.
  if [ -L "$gemini_dir/GEMINI.md" ]; then
    log_and_print "    [WARN] $gemini_dir/GEMINI.md is a symlink — skipping RTK init Gemini"
  else
    out=""
    rc=0
    out="$(PATH="$(dirname "$rtk_cmd"):$PATH" \
      run_with_timeout "RTK init Gemini" "rtk init -g --gemini --auto-patch < /dev/null")" || rc=$?
    if [ -n "$out" ]; then
      printf '%s\n' "$out" | tail -1 | sed 's/^/    /'
    fi
    if [ "$rc" -ne 0 ]; then
      log_and_print "    [FAIL] RTK init Gemini failed (exit $rc)"
      had_error=1
    fi
    # rtk rewrites GEMINI.md whole; put the computer-use rule block back.
    if declare -F sync_cua_rule_blocks >/dev/null; then sync_cua_rule_blocks; fi
  fi

  if [ "$had_error" -ne 0 ]; then
    ERRORS=$(( ${ERRORS:-0} + 1 ))
    return 1
  fi
  return 0
}

# Sync the Claude graphify skill from the installed CLI without writing through
# ~/.claude/CLAUDE.md (an OMS symlink).
sync_graphify_skill() {
  # `graphify install --help` exposes only `[--project] [--strict] [--platform P|P]`
  # with no flag to skip CLAUDE.md registration (`--platform claude` always writes
  # `# graphify` into CLAUDE.md). Stage into a private scratch dir (never symlinked
  # into live skills before success), validate SKILL.md, then publish skill+mirror
  # as one transaction: keep both previous backups until both destinations succeed,
  # and restore both on any error or signal (Bash 3.2-safe).
  if ! command -v graphify >/dev/null 2>&1; then
    log_and_print "    [SKIP] graphify skill — graphify CLI not found"
    return 0
  fi
  local config_dir="${CONFIG_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}}"
  local agents_dir="${AGENTS_DIR:-$HOME/.agents}"
  local sub_rc=0
  (
    committed=0
    stage=""
    pub_new=""
    live_skill="$config_dir/skills/graphify"
    skill_old=""
    skill_had_prev=0
    skill_touching=0
    mirror_dst="$agents_dir/skills/graphify"
    mirror_tmp=""
    mirror_old=""
    mirror_had_prev=0
    mirror_touching=0

    cleanup_graphify_stage() {
      local rc=$?
      trap - EXIT HUP INT TERM
      local rb_err=0
      if [ "$committed" -eq 0 ]; then
        # Roll back mirror first (reverse order of publication).
        if [ -n "${mirror_old:-}" ] && { [ -e "$mirror_old" ] || [ -L "$mirror_old" ]; }; then
          if [ -e "$mirror_dst" ] || [ -L "$mirror_dst" ]; then
            if ! rm -rf "$mirror_dst"; then
              log_and_print "    [FAIL] graphify rollback — failed to remove partial mirror $mirror_dst (backup kept at $mirror_old)"
              rb_err=1
            fi
          fi
          if [ ! -e "$mirror_dst" ] && [ ! -L "$mirror_dst" ]; then
            if ! mv "$mirror_old" "$mirror_dst"; then
              log_and_print "    [FAIL] graphify rollback — failed to restore mirror from $mirror_old to $mirror_dst (backup kept at $mirror_old)"
              rb_err=1
            fi
          fi
        elif [ "$mirror_touching" -eq 1 ] && [ "$mirror_had_prev" -eq 0 ]; then
          if [ -e "$mirror_dst" ] || [ -L "$mirror_dst" ]; then
            if ! rm -rf "$mirror_dst"; then
              log_and_print "    [FAIL] graphify rollback — failed to remove newly created mirror $mirror_dst"
              rb_err=1
            fi
          fi
        fi

        # Roll back skill.
        if [ -n "${skill_old:-}" ] && { [ -e "$skill_old" ] || [ -L "$skill_old" ]; }; then
          if [ -e "$live_skill" ] || [ -L "$live_skill" ]; then
            if ! rm -rf "$live_skill"; then
              log_and_print "    [FAIL] graphify rollback — failed to remove partial skill $live_skill (backup kept at $skill_old)"
              rb_err=1
            fi
          fi
          if [ ! -e "$live_skill" ] && [ ! -L "$live_skill" ]; then
            if ! mv "$skill_old" "$live_skill"; then
              log_and_print "    [FAIL] graphify rollback — failed to restore skill from $skill_old to $live_skill (backup kept at $skill_old)"
              rb_err=1
            fi
          fi
        elif [ "$skill_touching" -eq 1 ] && [ "$skill_had_prev" -eq 0 ]; then
          if [ -e "$live_skill" ] || [ -L "$live_skill" ]; then
            if ! rm -rf "$live_skill"; then
              log_and_print "    [FAIL] graphify rollback — failed to remove newly created skill $live_skill"
              rb_err=1
            fi
          fi
        fi
      fi

      if [ -n "${stage:-}" ] && [ -e "$stage" ]; then rm -rf "$stage"; fi
      if [ -n "${pub_new:-}" ] && [ -e "$pub_new" ]; then rm -rf "$pub_new"; fi
      if [ -n "${mirror_tmp:-}" ] && { [ -e "$mirror_tmp" ] || [ -L "$mirror_tmp" ]; }; then rm -f "$mirror_tmp"; fi
      if [ "$rb_err" -ne 0 ] && [ "$rc" -eq 0 ]; then
        exit 1
      fi
      return "$rc"
    }
    trap cleanup_graphify_stage EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    stage="$(mktemp -d "${TMPDIR:-/tmp}/oh-my-env-graphify.XXXXXX" 2>/dev/null)" || {
      log_and_print "    [FAIL] graphify skill — failed to allocate staging dir"
      exit 1
    }
    mkdir -p "$stage/.claude/skills" || {
      log_and_print "    [FAIL] graphify skill — failed to prepare staging dir"
      exit 1
    }

    gfy_out=""
    gfy_rc=0
    gfy_out="$(HOME="$stage" CLAUDE_CONFIG_DIR="$stage/.claude" \
      run_with_timeout "graphify install (claude)" "graphify install --platform claude < /dev/null")" || gfy_rc=$?
    if [ -n "$gfy_out" ]; then
      printf '%s\n' "$gfy_out" | sed 's/^/    /'
    fi
    if [ "$gfy_rc" -ne 0 ]; then
      log_and_print "    [FAIL] graphify install (claude) failed (exit $gfy_rc) — previous skill and mirror unchanged"
      exit 1
    fi

    staged_skill="$stage/.claude/skills/graphify"
    if [ ! -d "$staged_skill" ] || [ ! -f "$staged_skill/SKILL.md" ] || [ ! -s "$staged_skill/SKILL.md" ] || [ -L "$staged_skill/SKILL.md" ]; then
      log_and_print "    [FAIL] graphify install produced invalid SKILL.md — previous skill and mirror unchanged"
      exit 1
    fi

    mkdir -p "$config_dir/skills" || {
      log_and_print "    [FAIL] graphify skill — failed to create $config_dir/skills"
      exit 1
    }
    pub_new="$(mktemp -d "$config_dir/skills/.graphify.new.XXXXXX" 2>/dev/null)" || {
      log_and_print "    [FAIL] graphify skill — failed to allocate publish staging dir"
      exit 1
    }
    cp -Rp "$staged_skill/." "$pub_new/" || {
      log_and_print "    [FAIL] graphify skill — failed to copy staged skill"
      exit 1
    }
    if [ ! -f "$pub_new/SKILL.md" ] || [ ! -s "$pub_new/SKILL.md" ]; then
      log_and_print "    [FAIL] graphify skill — staged copy missing SKILL.md"
      exit 1
    fi

    # Stage the mirror symlink before mutating either live destination.
    mkdir -p "$agents_dir/skills" || {
      log_and_print "    [FAIL] graphify skill — failed to create $agents_dir/skills"
      exit 1
    }
    mirror_tmp="$agents_dir/skills/.graphify.link.$$"
    rm -f "$mirror_tmp"
    ln -s "$live_skill" "$mirror_tmp" || {
      mirror_tmp=""
      log_and_print "    [FAIL] graphify skill — failed to create staging mirror link"
      exit 1
    }

    # Rotate previous skill (kept until both skill and mirror succeed).
    if [ -L "$live_skill" ] || [ -e "$live_skill" ]; then
      skill_had_prev=1
      skill_old="$config_dir/skills/.graphify.old.$$"
      rm -rf "$skill_old" || {
        skill_old=""
        log_and_print "    [FAIL] graphify skill — failed to clear stale backup path"
        exit 1
      }
      mv "$live_skill" "$skill_old" || {
        log_and_print "    [FAIL] graphify skill — failed to rotate previous skill"
        exit 1
      }
    fi
    skill_touching=1
    mv "$pub_new" "$live_skill" || {
      log_and_print "    [FAIL] graphify skill — failed to publish new skill"
      exit 1
    }
    pub_new=""

    # Rotate previous mirror (real dir, symlink, or file) and publish new mirror.
    if [ -L "$mirror_dst" ] || [ -e "$mirror_dst" ]; then
      mirror_had_prev=1
      mirror_old="$agents_dir/skills/.graphify.mirror-old.$$"
      rm -rf "$mirror_old" || {
        mirror_old=""
        log_and_print "    [FAIL] graphify skill — failed to clear stale mirror backup path"
        exit 1
      }
      mv "$mirror_dst" "$mirror_old" || {
        log_and_print "    [FAIL] graphify skill — failed to rotate previous mirror"
        exit 1
      }
    fi
    mirror_touching=1
    if command -v python3 >/dev/null 2>&1; then
      if ! python3 - "$mirror_tmp" "$mirror_dst" << 'PYEOF'
import os, sys
os.replace(sys.argv[1], sys.argv[2])
PYEOF
      then
        log_and_print "    [FAIL] graphify skill — failed to atomically publish mirror symlink"
        exit 1
      fi
      mirror_tmp=""
    else
      mv "$mirror_tmp" "$mirror_dst" || {
        log_and_print "    [FAIL] graphify skill — failed to publish mirror symlink"
        exit 1
      }
      mirror_tmp=""
    fi

    # Commit transaction: only now delete backups.
    committed=1
    if [ -n "$skill_old" ] && { [ -e "$skill_old" ] || [ -L "$skill_old" ]; }; then
      rm -rf "$skill_old" || {
        log_and_print "    [FAIL] graphify skill — failed to remove old skill backup $skill_old"
        exit 1
      }
    fi
    if [ -n "$mirror_old" ] && { [ -e "$mirror_old" ] || [ -L "$mirror_old" ]; }; then
      rm -rf "$mirror_old" || {
        log_and_print "    [FAIL] graphify skill — failed to remove old mirror backup $mirror_old"
        exit 1
      }
    fi
    log_and_print "    [OK] graphify mirrored to $mirror_dst"
  ) || sub_rc=$?
  if [ "$sub_rc" -ne 0 ]; then
    ERRORS=$(( ${ERRORS:-0} + 1 ))
    return "$sub_rc"
  fi
  return 0
}
