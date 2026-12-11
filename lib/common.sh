# oh-my-env: shared helpers (sourced by setup.sh)
# Not standalone — relies on globals defined in setup.sh:
#   SCRIPT_DIR, CONFIG_DIR, CODEX_DIR, AGENTS_DIR, GEMINI_DIR,
#   LOG_FILE, STEP_TIMEOUT, USER_NPM_PREFIX (set by ensure_user_npm_prefix).
# Contains: log, log_and_print, maybe_timeout, run_with_timeout,
#   ensure_user_npm_prefix, make_link, verify_codex_gemini_mcp,
#   cleanup_upstream_codex_gemini_mcp,
#   mcp_spawn_check,
#   append_section_if_missing, ensure_line_in_file,
#   ensure_codex_multi_agent, ensure_codex_context_mode,
#   write_graphify_project_config,
#   assemble_global_rules, report_stale_sessions.
# shellcheck shell=bash   # sourced fragment: no shebang by design

log() {
  local msg
  msg="[$(date '+%H:%M:%S')] $*"
  echo "$msg" >> "$LOG_FILE"
}

log_and_print() {
  local msg="$*"
  echo "$msg"
  log "$msg"
}

# Run a command with a wall-clock timeout if `timeout`/`gtimeout` is available,
# otherwise run without one. macOS has neither by default, so naive
# `timeout 30 ...` calls would exit 127 every time.
maybe_timeout() {
  local secs="$1"; shift
  if command -v timeout &>/dev/null; then timeout "$secs" "$@"
  elif command -v gtimeout &>/dev/null; then gtimeout "$secs" "$@"
  else "$@"
  fi
}

# Run command with timeout (if available) and logging
run_with_timeout() {
  local label="$1"
  shift
  log "START: $label — cmd: $*"
  local start_time
  start_time=$(date +%s)
  local output

  # Check for timeout or gtimeout
  local timeout_cmd=""
  if command -v timeout &>/dev/null; then
    timeout_cmd="timeout $STEP_TIMEOUT"
  elif command -v gtimeout &>/dev/null; then
    timeout_cmd="gtimeout $STEP_TIMEOUT"
  fi

  if output=$($timeout_cmd bash -c "$*" 2>&1); then
    local elapsed=$(( $(date +%s) - start_time ))
    log "OK: $label (${elapsed}s)"
    echo "$output"
    return 0
  else
    local exit_code=$?
    local elapsed=$(( $(date +%s) - start_time ))
    if [ $exit_code -eq 124 ]; then
      log "TIMEOUT: $label after ${STEP_TIMEOUT}s"
      log_and_print "    [TIMEOUT] $label (>${STEP_TIMEOUT}s) — see $LOG_FILE"
    else
      log "FAIL: $label (exit=$exit_code, ${elapsed}s)"
      log "  output: $output"
      log_and_print "    [FAIL] $label (exit=$exit_code) — see $LOG_FILE"
    fi
    return $exit_code
  fi
}

# Decide a user-owned npm global prefix and export it for all subsequent
# `npm install -g` calls (and child processes like the fork install.sh).
#
# Policy goal (multi-user server isolation):
#   This machine may be a shared host where MY tools and credentials must
#   not be visible/executable to OTHER users on the box. Anything written
#   under /usr/local, /opt, or /usr is by default readable+executable by
#   everyone (mode 0755 on macOS Homebrew; system paths on Linux servers).
#   So we keep everything under $HOME with a mode that excludes group+other.
#
# What this protects:
#   - codex-mcp / antigravity-mcp binaries + their node_modules tree
#     (provider configs, hardcoded model defaults, anything the package
#     ships).
#   - @openai/codex CLI binary tree.
#   - Indirectly: any future package that this script installs globally.
#
# Out of scope (NOT protected by this function — handled elsewhere/by user):
#   - Credential dirs: ~/.codex, ~/.gemini, ~/.claude — lock_credential_dirs
#     below sets them to 0700.
#
# Decision rule for prefix location:
#   - If `npm config get prefix` is already under $HOME (covers nvm, volta,
#     asdf, or a previously-configured ~/.npm-global), respect it.
#   - Otherwise pick $HOME/.npm-global (the npm-documented per-user default).
#
# Side effects:
#   - mkdir -p <prefix>/{bin,lib} (idempotent).
#   - chmod 700 on the prefix root + bin + lib so other users on a shared
#     host cannot list, read, or exec what we install. macOS default umask
#     0022 would leave them 0755 (world-readable+exec) otherwise.
#   - Exports USER_NPM_PREFIX (used by callers to build env strings).
#   - Exports NPM_USER_ENV: a literal "VAR=VAL VAR=VAL" prefix safe to prepend
#     to any `bash -c "..."` payload (run_with_timeout uses bash -c).
#   - Does NOT modify ~/.npmrc — we keep the user's global npm config alone
#     and instead pass the prefix via env per-invocation.
ensure_user_npm_prefix() {
  local cur=""
  if command -v npm &>/dev/null; then
    cur="$(npm config get prefix 2>/dev/null)"
  fi
  case "$cur" in
    "$HOME"/*) USER_NPM_PREFIX="$cur" ;;
    *)         USER_NPM_PREFIX="$HOME/.npm-global" ;;
  esac
  mkdir -p "$USER_NPM_PREFIX/bin" "$USER_NPM_PREFIX/lib" 2>/dev/null || true
  # Lock owner-only so other users on a shared server can't `ls`, read, or
  # exec what's inside. Idempotent. Only applied if we own the dir (skip if
  # somehow another uid created it — let user inspect).
  if [ -w "$USER_NPM_PREFIX" ] && [ "$(stat -c '%u' "$USER_NPM_PREFIX" 2>/dev/null || stat -f '%u' "$USER_NPM_PREFIX" 2>/dev/null)" = "$(id -u)" ]; then
    chmod 700 "$USER_NPM_PREFIX" "$USER_NPM_PREFIX/bin" "$USER_NPM_PREFIX/lib" 2>/dev/null || true
  fi
  # Env string prepended to npm invocations. npm_config_prefix is the official
  # npm env override (docs.npmjs.com/cli/v10/using-npm/config). Quoting the
  # value handles paths with spaces; the assignment must be bash-c safe.
  # Consumed by run_with_timeout, which passes it to `bash -c` — the quoting is
  # honoured there, not by word splitting here.
  # printf %q rather than wrapping in single quotes by hand: a hand-rolled
  # 'value' is correct for spaces and wrong for a value containing a quote,
  # which closes the string early and leaves bash -c parsing the rest of the
  # path as code. %q emits a form that is safe to re-read as bash input for
  # every character, so the guarantee no longer depends on which characters
  # happen to appear in $HOME.
  # shellcheck disable=SC2089
  printf -v NPM_USER_ENV 'npm_config_prefix=%q' "$USER_NPM_PREFIX"
  # shellcheck disable=SC2090
  export USER_NPM_PREFIX NPM_USER_ENV
  log "  USER_NPM_PREFIX=$USER_NPM_PREFIX (npm reported: ${cur:-<unset>}, mode locked to 0700)"
}

# The agent CLIs keep tokens and session transcripts in these dirs, and a
# umask of 002/022 leaves them group/world-readable on shared servers. Lock
# them to 0700 on every sync. Symlinks and dirs owned by another uid are left
# alone (doctor still reports them). Same list as the doctor check in
# lib/doctor/local-prereqs.sh.
lock_credential_dirs() {
  local d mode uid
  uid="$(id -u)"
  for d in "$HOME/.claude" "$HOME/.codex" "$HOME/.gemini" "$HOME/.config/codex"; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    [ "$(stat -c '%u' "$d" 2>/dev/null || stat -f '%u' "$d" 2>/dev/null)" = "$uid" ] || continue
    mode="$(stat -c '%a' "$d" 2>/dev/null || stat -f '%Lp' "$d" 2>/dev/null)"
    [ "$mode" = "700" ] && continue
    if chmod 700 "$d" 2>/dev/null; then
      log_and_print "  [FIX] $d mode $mode -> 700 (owner-only tokens/sessions)"
    else
      log_and_print "  [WARN] could not chmod 700 $d (mode $mode)"
    fi
  done
}

make_link() {
  local src="$1" dst="$2"
  if [ -L "$dst" ]; then rm "$dst"
  elif [ -e "$dst" ]; then mv "$dst" "${dst}.bak.$(date +%s)"; echo "    [BACKUP] $dst"
  fi
  mkdir -p "$(dirname "$dst")"
  ln -s "$src" "$dst"
  log_and_print "    [LINK] $(basename "$dst") → $src"
}

# Codex CLI: the one supported install is the official standalone installer
# (openai/codex README, "Installing and running Codex CLI"). It links
# ~/.local/bin/codex into $CODEX_HOME/packages/standalone/releases/, the layout
# `oms update --tools` recognises and refreshes with `codex update`.
# shellcheck disable=SC2034  # read by lib/sync and lib/doctor, sourced after this file
CODEX_INSTALL_CMD='curl -fsSL https://chatgpt.com/codex/install.sh | sh'

# version_ok CUR PIN: CUR is set and not older than PIN (sort -V order).
version_ok() {
  [ -n "$1" ] && [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" = "$2" ]
}

# Succeeds when ~/.local/bin/codex is the standalone installer's link.
codex_standalone() {
  local target home
  target="$(readlink -f "$HOME/.local/bin/codex" 2>/dev/null)" || return 1
  home="$(readlink -f "${CODEX_HOME:-$HOME/.codex}" 2>/dev/null)" || return 1
  case "$target" in
    "$home/packages/standalone/releases/"*/bin/codex) [ -x "$target" ] ;;
    *) return 1 ;;
  esac
}

# Prints "<path><TAB><removal command>" for every other codex on PATH or in a
# known npm/nvm/system bin dir. codex_remove_npm_copies acts on the npm ones.
codex_duplicates() {
  local canon seg p real cmd seen=" "
  canon="$(readlink -f "$HOME/.local/bin/codex" 2>/dev/null)"
  while IFS= read -r seg; do
    p="$seg/codex"
    [ -n "$seg" ] && [ "$p" != "$HOME/.local/bin/codex" ] && [ -x "$p" ] || continue
    real="$(readlink -f "$p" 2>/dev/null || echo "$p")"
    [ "$real" = "$canon" ] && continue
    case "$seen" in *" $real "*) continue ;; esac
    seen="$seen$real "
    case "$real" in
      */lib/node_modules/@openai/codex/*)
        cmd="npm uninstall -g --prefix '${real%%/lib/node_modules/*}' @openai/codex" ;;
      */Caskroom/codex/*) cmd="brew uninstall --cask codex" ;;
      */.bun/*) cmd="bun remove -g @openai/codex" ;;
      *) cmd="rm '$p'" ;;
    esac
    case "$cmd" in brew*) ;; *) [ -w "${p%/codex}" ] || cmd="sudo $cmd" ;; esac
    printf '%s\t%s\n' "$p" "$cmd"
  done <<EOF
${USER_NPM_PREFIX:+$USER_NPM_PREFIX/bin}
$(npm config get prefix 2>/dev/null)/bin
$HOME/.npm-global/bin
/usr/local/bin
/opt/homebrew/bin
/usr/bin
$(printf '%s' "$PATH" | tr ':' '\n')
$(for seg in "${NVM_DIR:-$HOME/.nvm}"/versions/node/*/bin; do printf '%s\n' "$seg"; done)
EOF
}

# npm is not a supported codex install (it shadows the standalone one by PATH
# order), so every user-writable npm copy is uninstalled. Prints
# "<path><TAB>removed|failed"; sudo-only copies stay in codex_duplicates' report.
# Does nothing until the standalone install exists, so a failed install never
# leaves the machine without a working codex.
codex_remove_npm_copies() {
  local p cmd real
  codex_standalone || return 0
  codex_duplicates | while IFS="$(printf '\t')" read -r p cmd; do
    case "$cmd" in "npm uninstall"*) ;; *) continue ;; esac
    real="$(readlink -f "$p" 2>/dev/null || echo "$p")"
    if npm uninstall -g --prefix "${real%%/lib/node_modules/*}" @openai/codex >/dev/null 2>&1 \
       && [ ! -e "$p" ]; then
      printf '%s\tremoved\n' "$p"
    else
      printf '%s\tfailed\n' "$p"
    fi
  done
}

# Verify Byun-jinyoung fork of codex-gemini-mcp is installed (not upstream).
# Fork distinguishing facts (vs donghae0414 upstream):
#   - bin: codex-mcp + antigravity-mcp  (upstream: codex-mcp + gemini-mcp)
#   - dist/providers/antigravity.js exists with antigravity-specific flags
#   - dist/providers/codex.js retains session_id resume support
# Past failure modes guarded against:
#   1. JS entry files missing +x bit → "Permission denied" → auto-fixed via chmod
#   2. Upstream donghae0414 installed in place of fork → detected via feature grep
#   3. Dangling /usr/bin symlink (target deleted/renamed) → readlink -f resolves nothing
#   4. Pre-2026-06-18 fork still ships gemini-mcp bin → forces reinstall by missing antigravity-mcp
# Returns 0 on healthy fork install, 1 if reinstall needed.
# Side effects: chmod +x on entry files (auto-repair, idempotent).
verify_codex_gemini_mcp() {
  local bin entry dist_dir
  for bin in codex-mcp antigravity-mcp; do
    command -v "$bin" &>/dev/null || return 1
    entry="$(readlink -f "$(command -v "$bin")")"
    [ -f "$entry" ] || return 1
    [ -x "$entry" ] || chmod +x "$entry" 2>/dev/null || return 1
  done
  # entry path: <dist>/mcp/{codex,antigravity}-stdio-entry.js
  entry="$(readlink -f "$(command -v codex-mcp)")"
  dist_dir="$(dirname "$(dirname "$entry")")"
  # Fork-only features (Byun-jinyoung): session_id resume + antigravity provider.
  # Feature-grep is more robust than file-existence because upstream could
  # rename files; the actual invocation signature (session_id, --conversation)
  # is what makes the fork behave correctly.
  grep -q 'session_id' "$dist_dir/providers/codex.js" 2>/dev/null || return 1
  grep -q '"--conversation"' "$dist_dir/providers/antigravity.js" 2>/dev/null || return 1
  return 0
}

# Detect & remove upstream donghae0414 install (and stale system-wide symlinks)
# so the fork install can land cleanly. Idempotent: only acts when upstream
# markers are present. Never touches the fork's own install.
# Side effects: npm uninstall -g per detected prefix; warns about root-owned
# system paths (/usr/bin, /usr/lib/node_modules) that require sudo.
cleanup_upstream_codex_gemini_mcp() {
  local prefix pkg_dir warn_sys=0
  # 1. npm-prefix-managed installs (no sudo needed for user-prefix; system
  #    prefix may require sudo — npm itself surfaces the error).
  local prefixes=()
  local p
  # USER_NPM_PREFIX first — that's where this script writes. Always scan it
  # even if `npm config get prefix` reports something else.
  for p in "$USER_NPM_PREFIX" "$(npm config get prefix 2>/dev/null)" "/usr/local" "/opt/homebrew" "$HOME/.npm-global"; do
    [ -n "$p" ] || continue
    # de-dup
    local _dup=0 _q
    for _q in "${prefixes[@]}"; do [ "$_q" = "$p" ] && _dup=1 && break; done
    [ "$_dup" = "0" ] && prefixes+=("$p")
  done
  for prefix in "${prefixes[@]}"; do
    pkg_dir="$prefix/lib/node_modules/@donghae0414/codex-gemini-mcp"
    if [ -d "$pkg_dir" ]; then
      # Confirm it's upstream (has providers/gemini.js); never delete the fork
      if [ -f "$pkg_dir/dist/providers/gemini.js" ] && [ ! -f "$pkg_dir/dist/providers/antigravity.js" ]; then
        log_and_print "    [cleanup] uninstalling upstream @donghae0414/codex-gemini-mcp from $prefix"
        run_with_timeout "npm uninstall upstream ($prefix)" \
          "npm uninstall -g --prefix '$prefix' @donghae0414/codex-gemini-mcp" \
          | tail -2
        local uninstall_rc=${PIPESTATUS[0]}
        if [ "$uninstall_rc" -ne 0 ] || [ -d "$pkg_dir" ]; then
          log_and_print "    [cleanup] [WARN] upstream uninstall failed at $prefix (rc=$uninstall_rc); fork may be shadowed on PATH"
          if [[ "$prefix" == /usr/* ]] || [[ "$prefix" == /opt/* ]]; then
            log_and_print "      Try: sudo npm uninstall -g --prefix '$prefix' @donghae0414/codex-gemini-mcp"
          fi
        fi
      fi
    fi
  done
  # 2. Root-owned system-wide leftovers (legacy: /usr/lib/node_modules + /usr/bin).
  #    These are NOT under user npm prefix and require sudo to remove.
  if [ -d "/usr/lib/node_modules/@donghae0414/codex-gemini-mcp" ]; then
    warn_sys=1
    log_and_print "    [cleanup] [SUDO NEEDED] /usr/lib/node_modules/@donghae0414/codex-gemini-mcp present"
    log_and_print "      Remove manually: sudo rm -rf /usr/lib/node_modules/@donghae0414"
  fi
  for sym in /usr/bin/codex-mcp /usr/bin/gemini-mcp /usr/bin/antigravity-mcp; do
    if [ -L "$sym" ]; then
      local tgt
      tgt="$(readlink -f "$sym" 2>/dev/null)"
      # Stale (target gone) OR pointing into /usr/lib/node_modules (legacy system install)
      if [ ! -e "$tgt" ] || [[ "$tgt" == /usr/lib/node_modules/* ]]; then
        warn_sys=1
        log_and_print "    [cleanup] [SUDO NEEDED] stale symlink $sym → ${tgt:-<dangling>}"
        log_and_print "      Remove manually: sudo rm $sym"
      fi
    fi
  done
  [ "$warn_sys" = "1" ] && \
    log_and_print "    [cleanup] system-wide leftovers must be removed before fork can win on PATH"
  return 0
}

# Smoke test: spawn MCP binary, confirm "started on stdio" handshake.
# Catches runtime errors that pass static integrity check (e.g. missing dep, bad shebang).
mcp_spawn_check() {
  local bin="$1"
  command -v "$bin" &>/dev/null || return 1
  maybe_timeout 3 "$bin" </dev/null 2>&1 | head -1 | grep -q 'started on stdio'
}

# Write $section into $file under $marker, replacing an existing copy.
#
# This used to stop at "already has graphify" the moment it saw the marker, so a
# project seeded once kept that text forever. That mattered: the section told
# the model to run `graphify query`, a subcommand the CLI has never had, and
# there was no path by which a correction could reach a project that already had
# the wrong line. A section nobody can fix is worse than one nobody wrote.
#
# Replacement runs from the marker to the next top-level heading, so anything
# before or after the section survives — the file belongs to the project, not
# to this harness.
append_section_if_missing() {
  local file="$1" marker="$2" section="$3"
  mkdir -p "$(dirname "$file")"
  if [ -f "$file" ] && grep -qF "$marker" "$file"; then
    # ERE, ENVIRON and a bare `p`: BSD sed/awk (macOS) reject BRE `\|`, `{p}`
    # and a multi-line `awk -v`, which left the section stale while saying OK.
    if [ "$(sed -nE "/^$(printf '%s' "$marker" | sed 's/[][\.*^$/+?(){}|]/\\&/g')\$/,/^#{1,2} /p" "$file" \
           | grep -cF -- "$(printf '%s' "$section" | sed -n '3p')")" -gt 0 ] 2>/dev/null; then
      echo "    [OK] $(basename "$file") graphify section is current"
      return 0
    fi
    local tmp="$file.oma-sec.tmp"
    if OMA_SEC_M="$marker" OMA_SEC_S="$section" awk '
      BEGIN { m = ENVIRON["OMA_SEC_M"]; sec = ENVIRON["OMA_SEC_S"] }
      $0 == m && !done { print sec; skip = 1; done = 1; next }
      skip && /^#/ && $0 != m { skip = 0 }
      !skip
    ' "$file" > "$tmp" && mv "$tmp" "$file"; then
      echo "    [OK] $(basename "$file") graphify section refreshed"
    else
      rm -f "$tmp"
      echo "    [WARN] $(basename "$file") graphify section could not be refreshed"
    fi
  elif [ -f "$file" ]; then
    printf '\n%s\n' "$section" >> "$file"
    echo "    [OK] Added graphify section to $file"
  else
    printf '%s\n' "$section" > "$file"
    echo "    [OK] Created $file with graphify section"
  fi
}

ensure_line_in_file() {
  local file="$1" line="$2"
  mkdir -p "$(dirname "$file")"
  if [ -f "$file" ] && grep -qxF "$line" "$file"; then
    echo "    [OK] $line already in $file"
  else
    printf '%s\n' "$line" >> "$file"
    echo "    [OK] Added $line to $file"
  fi
}

ensure_codex_multi_agent() {
  if ! command -v python3 &>/dev/null; then
    log_and_print "    [SKIP] python3 not available"
    return
  fi
  python3 - "$CODEX_DIR" << 'PYEOF' | sed 's/^/    /'
import re, sys
from pathlib import Path

codex_dir = Path(sys.argv[1])
cfg = codex_dir / "config.toml"
cfg.parent.mkdir(parents=True, exist_ok=True)
content = cfg.read_text() if cfg.exists() else ""

features_re = re.compile(r"(?ms)^\[features\]\n(?P<body>.*?)(?=^\[|\Z)")
match = features_re.search(content)
if match:
    body = match.group("body")
    if re.search(r"(?m)^multi_agent\s*=\s*true\s*$", body):
        print(f"[OK] Codex: multi_agent already enabled in {cfg.name}")
    elif re.search(r"(?m)^multi_agent\s*=", body):
        start, end = match.span("body")
        body = re.sub(r"(?m)^multi_agent\s*=.*$", "multi_agent = true", body)
        content = content[:start] + body + content[end:]
        cfg.write_text(content)
        print(f"[OK] Codex: set multi_agent = true in {cfg.name}")
    else:
        insert_at = match.end("body")
        content = content[:insert_at] + "multi_agent = true\n" + content[insert_at:]
        cfg.write_text(content)
        print(f"[OK] Codex: added multi_agent = true to {cfg.name}")
else:
    prefix = "\n" if content and not content.endswith("\n") else ""
    content += f"{prefix}\n[features]\nmulti_agent = true\n"
    cfg.write_text(content)
    print(f"[OK] Codex: created [features] multi_agent in {cfg.name}")
PYEOF
}

ensure_codex_context_mode() {
  if ! command -v node &>/dev/null; then
    log_and_print "    [SKIP] node not available"
    return
  fi
  # Codex spawns MCP servers / hooks with its own inherited PATH (the codex npm
  # wrapper does NOT build a login-shell PATH). On machines where context-mode
  # lives only in a user npm prefix (e.g. ~/.npm-global/bin on Linux) that dir is
  # often absent from codex's spawn PATH, so a bare `command = "context-mode"`
  # entry fails with ENOENT and the MCP never starts (hooks likewise). macOS
  # happened to work only because context-mode resolved under /usr/local/bin.
  # Fix: bake the ABSOLUTE context-mode path into config.toml + hooks, and inject
  # a PATH env (incl. node's dir, for the `#!/usr/bin/env node` shebang). Resolved
  # fresh every sync so it self-heals across machines. We do targeted TOML/JSON
  # edits (never `codex mcp add/remove`) to preserve user-added subsections like
  # [mcp_servers.context-mode.tools.*].
  local _cm_bin _node_bin _cm_dir _node_dir _baked _d
  _cm_bin="$(command -v context-mode 2>/dev/null)"
  if [ -z "$_cm_bin" ]; then
    log_and_print "    [SKIP] context-mode not on PATH — cannot wire Codex context-mode"
    return
  fi
  _node_bin="$(command -v node 2>/dev/null)"
  _cm_dir="$(dirname "$_cm_bin")"
  _node_dir="$(dirname "$_node_bin")"
  _baked="$_cm_dir"
  for _d in "$_node_dir" /usr/local/bin /usr/bin /bin; do
    [ -n "$_d" ] || continue
    case ":$_baked:" in *":$_d:"*) ;; *) _baked="$_baked:$_d" ;; esac
  done
  CM_BIN="$_cm_bin" CM_PATH="$_baked" node << 'JSEOF' | sed 's/^/    /'
const fs = require("fs");
const os = require("os");
const path = require("path");

const cmBin = process.env.CM_BIN || "context-mode";
const bakedPath = process.env.CM_PATH || "";

const codexDir = path.join(os.homedir(), ".codex");
fs.mkdirSync(codexDir, { recursive: true });

// ---- config.toml: set absolute command + env.PATH on [mcp_servers.context-mode],
//      preserving every other table (incl. .tools.* subsections). ----
const cfg = path.join(codexDir, "config.toml");
let content = fs.existsSync(cfg) ? fs.readFileSync(cfg, "utf8") : "";
let lines = content.length ? content.split("\n") : [];

const MAIN = "mcp_servers.context-mode";
const ENVT = "mcp_servers.context-mode.env";
const desiredCmd = `command = "${cmBin}"`;
const desiredPath = `PATH = "${bakedPath}"`;

const isHeader = (l) => /^\s*\[/.test(l);
const headerName = (l) => { const m = l.match(/^\s*\[(.+?)\]\s*$/); return m ? m[1].trim() : null; };
const bodyEndFrom = (start) => { for (let i = start; i < lines.length; i++) if (isHeader(lines[i])) return i; return lines.length; };

let changed = false;
let mainIdx = lines.findIndex((l) => headerName(l) === MAIN);

if (mainIdx === -1) {
  if (content.length && !content.endsWith("\n")) lines.push("");
  lines.push("", `[${MAIN}]`, desiredCmd, "", `[${ENVT}]`, desiredPath);
  changed = true;
} else {
  // command line inside the main table body
  let end = bodyEndFrom(mainIdx + 1);
  let cmdLine = -1;
  for (let i = mainIdx + 1; i < end; i++) if (/^\s*command\s*=/.test(lines[i])) { cmdLine = i; break; }
  if (cmdLine === -1) { lines.splice(mainIdx + 1, 0, desiredCmd); changed = true; }
  else if (lines[cmdLine].trim() !== desiredCmd) { lines[cmdLine] = desiredCmd; changed = true; }

  // ensure [..env] table with PATH
  let envIdx = lines.findIndex((l) => headerName(l) === ENVT);
  if (envIdx === -1) {
    const insAt = bodyEndFrom(mainIdx + 1);
    lines.splice(insAt, 0, `[${ENVT}]`, desiredPath, "");
    changed = true;
  } else {
    let eend = bodyEndFrom(envIdx + 1);
    let pLine = -1;
    for (let i = envIdx + 1; i < eend; i++) if (/^\s*PATH\s*=/.test(lines[i])) { pLine = i; break; }
    if (pLine === -1) { lines.splice(envIdx + 1, 0, desiredPath); changed = true; }
    else if (lines[pLine].trim() !== desiredPath) { lines[pLine] = desiredPath; changed = true; }
  }
}

if (changed) {
  fs.writeFileSync(cfg, lines.join("\n").replace(/^\n+/, "").replace(/\n+$/, "") + "\n");
  console.log("[OK] Codex: context-mode MCP command(abs)+env.PATH set in config.toml");
} else {
  console.log("[OK] Codex: context-mode MCP command+env.PATH already correct");
}

// ---- hooks.json: wrap each command with /usr/bin/env PATH=... <abs> so the
//      hook executable + its node shebang resolve regardless of codex spawn PATH.
const hooksPath = path.join(codexDir, "hooks.json");
let data = {};
if (fs.existsSync(hooksPath)) {
  try {
    data = JSON.parse(fs.readFileSync(hooksPath, "utf8"));
  } catch {
    const backup = `${hooksPath}.bak.${Date.now()}`;
    fs.copyFileSync(hooksPath, backup);
    console.log(`[WARN] Codex: hooks.json invalid; backed up to ${backup}`);
    data = {};
  }
}
data.hooks = data.hooks || {};
const mkCmd = (tok) => `/usr/bin/env PATH=${bakedPath} ${cmBin} hook codex ${tok}`;
const wanted = {
  PreToolUse: {
    token: "pretooluse",
    matcher: "local_shell|shell|shell_command|exec_command|container.exec|Bash|Shell|grep_files|mcp__plugin_context-mode_context-mode__ctx_execute|mcp__plugin_context-mode_context-mode__ctx_execute_file|mcp__plugin_context-mode_context-mode__ctx_batch_execute",
  },
  PostToolUse: { token: "posttooluse" },
  SessionStart: { token: "sessionstart" },
  UserPromptSubmit: { token: "userpromptsubmit" },
  Stop: { token: "stop" },
};
for (const [event, spec] of Object.entries(wanted)) {
  const existing = Array.isArray(data.hooks[event]) ? data.hooks[event] : [];
  // Remove ANY prior context-mode hook for this event (bare or wrapped) by its
  // stable marker, so re-running upgrades old entries instead of duplicating.
  const marker = `hook codex ${spec.token}`;
  const filtered = existing.filter((entry) => !JSON.stringify(entry).includes(marker));
  const entry = { hooks: [{ type: "command", command: mkCmd(spec.token) }] };
  if (spec.matcher) entry.matcher = spec.matcher;
  filtered.push(entry);
  data.hooks[event] = filtered;
}
fs.writeFileSync(hooksPath, JSON.stringify(data, null, 2) + "\n");
console.log("[OK] Codex: context-mode hooks set (env-wrapped, abs path) in hooks.json");
// ~/.codex/AGENTS.md is assembled by assemble_global_rules (Layer A + Layer B);
// context-mode routing lives in runtimes/codex/tools.md.
JSEOF
}

ensure_codex_mcp_paths() {
  # Same root cause as the context-mode fix, generalized to the other Codex-side
  # managed MCP servers: Codex spawns MCP servers with its inherited process PATH
  # (no login-shell PATH). serena (command=uvx), code-review-graph, and
  # antigravity-mcp (which itself shells out to `agy`) live in ~/.local/bin or
  # ~/.npm-global/bin — often absent from Codex's spawn PATH, so a bare command
  # fails to start the server (or antigravity starts but hits `agy` ENOENT).
  # Set an ABSOLUTE command + [..env] PATH on each, preserving args / .tools.*
  # subsections / other servers. Created if absent (antigravity-mcp). Idempotent,
  # resolved fresh each sync. context-mode is handled by ensure_codex_context_mode.
  command -v node &>/dev/null || { log_and_print "    [SKIP] node not available — codex MCP PATH hardening"; return; }
  local _seg _baked="" _node_dir=""
  command -v node &>/dev/null && _node_dir="$(dirname "$(command -v node)")"
  for _seg in "$HOME/.local/bin" "$HOME/.npm-global/bin" "${USER_NPM_PREFIX:+$USER_NPM_PREFIX/bin}" "$_node_dir" /usr/local/bin /opt/homebrew/bin /usr/bin /bin; do
    [ -n "$_seg" ] || continue
    case ":$_baked:" in *":$_seg:"*) ;; *) _baked="${_baked:+$_baked:}$_seg" ;; esac
  done
  # name:lookup-binary for each managed server. serena resolves to serena, not
  # uvx: `uvx --from git+…` built upstream HEAD, a second build of the same tool
  # sharing one .serena/project.yml with the release setup.sh installs, and their
  # config schemas disagree (HEAD `language_servers:` vs release `languages:`).
  # Hardening the wrong command to an absolute path only made it resolve better.
  local _specs="" _pair _name _bin _abs
  for _pair in "serena:serena" "code-review-graph:code-review-graph" "antigravity-mcp:antigravity-mcp"; do
    _name="${_pair%%:*}"; _bin="${_pair##*:}"
    # `|| true`: a missing binary is expected (fallback below); without it the
    # failed substitution aborts setup.sh's `set -e` sync here.
    _abs="$(command -v "$_bin" 2>/dev/null)" || true
    # Fallback: the sync shell's PATH may lack ~/.local/bin even though _baked
    # includes it — probe the baked dirs so we still harden the server.
    if [ -z "$_abs" ]; then
      local _bd
      IFS=':' read -ra _bd <<<"$_baked"
      for _seg in "${_bd[@]}"; do [ -x "$_seg/$_bin" ] && { _abs="$_seg/$_bin"; break; }; done
    fi
    [ -n "$_abs" ] && _specs="${_specs}${_name}	${_abs}
"
  done
  [ -n "$_specs" ] || { log_and_print "    [SKIP] no codex-managed MCP binaries resolvable"; return; }
  CMCP_PATH="$_baked" CMCP_SPECS="$_specs" node << 'JSEOF' | sed 's/^/    /'
const fs = require("fs");
const os = require("os");
const path = require("path");

const baked = process.env.CMCP_PATH || "";
const specs = (process.env.CMCP_SPECS || "").split("\n").map((l) => l.trim()).filter(Boolean)
  .map((l) => { const [name, cmd] = l.split("\t"); return { name, cmd }; });

const cfg = path.join(os.homedir(), ".codex", "config.toml");
let content = fs.existsSync(cfg) ? fs.readFileSync(cfg, "utf8") : "";
let lines = content.length ? content.split("\n") : [];

const isHeader = (l) => /^\s*\[/.test(l);
const headerName = (l) => { const m = l.match(/^\s*\[(.+?)\]\s*$/); return m ? m[1].trim() : null; };
const bodyEndFrom = (start) => { for (let i = start; i < lines.length; i++) if (isHeader(lines[i])) return i; return lines.length; };

let changed = false;
for (const { name, cmd } of specs) {
  const MAIN = `mcp_servers.${name}`;
  const ENVT = `mcp_servers.${name}.env`;
  const dCmd = `command = "${cmd}"`;
  const dPath = `PATH = "${baked}"`;
  let mi = lines.findIndex((l) => headerName(l) === MAIN);
  if (mi === -1) {
    if (lines.length && lines[lines.length - 1].trim() !== "") lines.push("");
    lines.push(`[${MAIN}]`, dCmd, "", `[${ENVT}]`, dPath, "");
    changed = true;
    continue;
  }
  let end = bodyEndFrom(mi + 1);
  let ci = -1;
  for (let i = mi + 1; i < end; i++) if (/^\s*command\s*=/.test(lines[i])) { ci = i; break; }
  if (ci === -1) { lines.splice(mi + 1, 0, dCmd); changed = true; }
  else if (lines[ci].trim() !== dCmd) { lines[ci] = dCmd; changed = true; }

  let ei = lines.findIndex((l) => headerName(l) === ENVT);
  if (ei === -1) {
    const insAt = bodyEndFrom(mi + 1);
    lines.splice(insAt, 0, `[${ENVT}]`, dPath, "");
    changed = true;
  } else {
    let ee = bodyEndFrom(ei + 1);
    let pi = -1;
    for (let i = ei + 1; i < ee; i++) if (/^\s*PATH\s*=/.test(lines[i])) { pi = i; break; }
    if (pi === -1) { lines.splice(ei + 1, 0, dPath); changed = true; }
    else if (lines[pi].trim() !== dPath) { lines[pi] = dPath; changed = true; }
  }
}

if (changed) {
  fs.writeFileSync(cfg, lines.join("\n").replace(/^\n+/, "").replace(/\n+$/, "") + "\n");
  console.log("[OK] Codex: managed MCP command(abs)+env.PATH hardened (" + specs.map((s) => s.name).join(", ") + ")");
} else {
  console.log("[OK] Codex: managed MCP command+env.PATH already correct");
}
JSEOF
}

write_graphify_project_config() {
  local project_path="$1"
  local graphify_section='## graphify

This project has a graphify knowledge graph at graphify-out/.

Rules:
- Before answering architecture or codebase questions, read graphify-out/GRAPH_REPORT.md for god nodes and community structure
- If graphify-out/wiki/index.md exists, navigate it instead of reading raw files
- For cross-module "how does X relate to Y" questions, prefer `graphify query "<question>"`, `graphify path "<A>" "<B>"`, or `graphify explain "<concept>"` over grep — these traverse the graph'\''s EXTRACTED + INFERRED edges instead of scanning files
- After modifying code files in this session, run `graphify update .` to keep the graph current (AST-only, no API cost)'

  # graft runs alongside graphify: same "prefer the graph over raw grep/read"
  # contract, but the structural graph self-refreshes (~3ms, $0, no key) before
  # every query, so it never goes stale the way graphify-out/graph.json does when
  # an in-place `graphify update` is refused. Header-keyed so it is idempotent
  # next to the graphify section above.
  local graft_section='## graft

Prefer graft over raw grep/rg/full-file read for code exploration — ~1/10 the tokens, and it refreshes the structural graph (~3ms, $0, no key) before every query so answers reflect uncommitted edits.

- `graft ask "<task>"` — ranked nodes with file:line and source inlined; usually the whole answer, no follow-up read.
- `graft grep "<regex>"` — exhaustive search grouped by enclosing symbol (use instead of rg for code).
- `graft skeleton <file>` — every signature, no bodies: the API surface for ~1/10 the tokens.
- `graft callers <symbol>` — references; `-d N` walks the transitive blast radius, `--direction out` lists callees.
- `graft map` — token-budgeted repo orientation for an unfamiliar tree.
- The graph lives in graft/ (git-ignored, regenerable); `graft build` rebuilds it. `graft build --deep` adds LLM summaries (needs a provider key).
- Uptake is reinforced by graft hooks (Claude/Codex/GJC); there is no graft MCP — use the `graft` CLI above.'

  echo "[6] Graphify project integration"
  append_section_if_missing "$project_path/AGENTS.md" "## graphify" "$graphify_section"
  append_section_if_missing "$project_path/CLAUDE.md" "## graphify" "$graphify_section"
  append_section_if_missing "$project_path/AGENTS.md" "## graft" "$graft_section"
  append_section_if_missing "$project_path/CLAUDE.md" "## graft" "$graft_section"

  echo "[6a] graft structural graph"
  if command -v graft >/dev/null 2>&1; then
    if ( cd "$project_path" && graft build >/dev/null 2>&1 ); then
      echo "    [OK] graft build (structural, \$0) — graft/ is git-ignored, self-refreshing"
    else
      echo "    [WARN] graft build failed in $project_path (not a git repo, or graft error)"
    fi
  else
    echo "    [SKIP] graft not installed — run setup.sh sync to install it"
  fi

  # NOTE: the per-project graphify uptake hooks that used to be written here
  # (project/.codex/hooks.json + project/.claude/settings.json, PreToolUse) were
  # removed. They only printed "Read GRAPH_REPORT.md" and had NO update trigger, so
  # the graph they pointed at went stale the moment code changed (stale-blind). The
  # replacement is global and freshness-aware: sync_graphify_hooks (lib/sync/
  # agent-clis.sh) installs a PostToolUse hook into ~/.claude + ~/.codex that nudges
  # `graphify update .` after edits, and GJC's pre/search.ts graphify-nudge does the
  # same on its search surface. Both fire in every repo, not just projects set up here.

  echo "[7] Graphify ignore rules"
  for line in ".git/" ".obsidian/" ".claude/" ".codex/" ".serena/" ".code-review-graph/" "graphify-out/" "node_modules/" ".DS_Store" "*.tmp" "*.log"; do
    ensure_line_in_file "$project_path/.graphifyignore" "$line"
  done
}

# Replace the oh-my-env-managed region of a file with fresh content,
# preserving everything the user wrote outside the markers.
#   $1 = target file   $2 = file holding the generated body
# Before this existed, assembly was `{ ... } > "$target"` — a truncating write
# over ~/.claude/CLAUDE.md, ~/.codex/AGENTS.md and ~/.gemini/GEMINI.md, so any
# personal note added to a CLI's global memory was destroyed on the next sync
# with no backup. A target that predates the markers is backed up once, then
# adopted, so the old content stays recoverable instead of vanishing.
# Markers keep the pre-rename name (oh-my-agent-env): files on every machine
# already carry it, and a new name would insert a second block.
OMA_BLOCK_BEGIN="<!-- oh-my-agent-env:begin — generated by setup.sh sync; edits inside are overwritten -->"
OMA_BLOCK_END="<!-- oh-my-agent-env:end -->"
# Exit status: 0 the target now carries the current block (freshly written, or
# already byte-identical); 3 the target was left exactly as it was and is
# therefore STALE. Every branch returning 3 refuses on purpose — a shredded
# global memory file is unrecoverable while a stale one is not — but the
# refusal has to be audible. While all of them returned 0, a sync printed
# success with one CLI still serving rules the other two had already retired,
# and nothing anywhere said so.
write_managed_block() {
  local target="$1" body="$2" rc
  # Without python3 the only fallback available in pure shell is a truncating
  # redirect, which is exactly the data loss this function exists to prevent.
  # Leaving the file stale is recoverable; overwriting it is not.
  if ! command -v python3 &>/dev/null; then
    log_and_print "    [SKIP] python3 missing — $target left unchanged (would truncate)"
    return 3
  fi
  python3 - "$target" "$body" "$OMA_BLOCK_BEGIN" "$OMA_BLOCK_END" << 'PYEOF' | sed 's/^/    /'
import os, shutil, sys, tempfile, time
from pathlib import Path

target, body_path, begin, end = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
body_text = body_path.read_text(encoding="utf-8").rstrip()

# A body containing either marker would make the NEXT run split in the wrong
# place and shred the file. Refuse instead: leaving the target stale is
# recoverable, silently corrupting a CLI's global memory file is not.
if begin in body_text or end in body_text:
    print(f"[WARN] generated body contains a managed-block marker — {target.name} left unchanged")
    sys.exit(3)

block = f"{begin}\n{body_text}\n{end}\n"

old = target.read_text(encoding="utf-8") if target.exists() else ""

# Exactly one marker means the file was hand-edited or half-written. Treating
# that as "no markers" would move the visible content into a backup and leave
# the live file holding only the generated block. Refuse and let a human look.
if (begin in old) != (end in old):
    print(f"[WARN] {target.name} has a broken managed block (one marker only) — left unchanged")
    sys.exit(3)

if begin in old and end in old:
    head, rest = old.split(begin, 1)
    _, tail = rest.split(end, 1)
    new = head + block.rstrip("\n") + tail
else:
    if old.strip():
        bak = target.with_name(f"{target.name}.bak.{int(time.time())}")
        shutil.copyfile(target, bak)
        print(f"[BACKUP] {bak.name} (pre-marker content preserved)")
    new = block

if old == new:
    sys.exit(0)
fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.")
tmp = Path(tmp_name)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(new)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)
except BaseException:
    tmp.unlink(missing_ok=True)
    raise
PYEOF
  # The body is piped through sed to indent it, so `$?` here is sed's status —
  # always 0 — and reading it would discard every refusal python just reported.
  rc=${PIPESTATUS[0]}
  return "$rc"
}

# Assemble each CLI's global instruction file from:
#   Layer A — rules/*.md          (shared, CLI-agnostic coding rules, SRP modules
#                                  concatenated in filename order: 00, 10, ... 70)
#   Layer B — runtimes/<cli>/tools.md  (CLI-specific tool guidance)
# Regenerated on every sync; idempotent. No @-include — concatenated so it
# works regardless of per-CLI include support.
# Layer C — an index of the coding rules, by absolute path.
#
# Reported from a worktree: "코드 작성 규칙을 못 찾는데". Not a bug in that repo.
# .claude/rules/*.md — backend, quality, debug, database, frontend, commit — live
# in this checkout only, and Layer A carries rules/*.md (how to work) plus
# tools.md. So outside this repo the coding standards did not exist at all, and
# no test here could notice: every test runs inside the checkout, and a check
# that only looks where the files are cannot see where they are not.
#
# An index rather than the content. Inlining all thirteen would add ~22KB to a
# file that is resident in every session of every project, most of which will
# never touch a database or an .arb. The index is ~1KB and names the trigger, so
# the file is read when it applies. Note this is NOT the on-demand skill channel
# measured at 0-5% uptake — that number is about Skill() calls; this text is
# resident, the same channel as the rules above it, which are followed.
#
# Absolute paths because the reader is in another repo: a relative path resolves
# against their cwd, which is the mistake that left the graphify hook gated on a
# graph.json no checkout here has.
emit_rule_index() {
  local dir="$SCRIPT_DIR/.claude/rules" f
  ls "$dir"/*.md >/dev/null 2>&1 || return 0
  printf '\n# 코드 작성 규칙 — 파일 위치 (Layer C)\n\n'
  printf '아래 규칙은 이 파일에 인라인되어 있지 않다. 해당 작업을 할 때 경로를 읽는다.\n'
  printf '어느 프로젝트에서 작업하든 경로는 그대로 유효하다 (절대 경로).\n\n'
  printf '| 규칙 | 적용 시점 | 경로 |\n|---|---|---|\n'
  for f in "$dir"/*.md; do
    [ -f "$f" ] || continue
    # Title from the file's own H1 so the index cannot drift from the rule; the
    # scope column is read from the project CLAUDE.md table where one exists.
    local name title scope
    name="$(basename "$f" .md)"
    title="$(sed -n 's/^# *//p' "$f" | head -1)"
    # The path cell must name .agents/rules/, or the workflows table matches
    # first: it carries a `| debug |` row too, and the index then advertised
    # debug.md's scope as "Root cause + minimal fix".
    scope="$(sed -n "s#^| *$name *| *\`[^\`]*\.agents/rules/[^\`]*\` *| *\([^|]*\).*#\1#p" \
      "$SCRIPT_DIR/CLAUDE.md" 2>/dev/null | head -1 | sed 's/[[:space:]]*$//')"
    printf '| %s | %s | %s |\n' "${title:-$name}" "${scope:-on request}" "$f"
  done
}

assemble_global_rules() {
  local rules_dir="$SCRIPT_DIR/rules"
  if [ ! -d "$rules_dir" ] || ! ls "$rules_dir"/*.md >/dev/null 2>&1; then
    log_and_print "    [WARN] Layer A missing ($rules_dir/*.md) — skipping global rule assembly"
    return
  fi
  local cli dir tools target stale=""
  for cli in claude codex antigravity; do
    tools="$SCRIPT_DIR/runtimes/$cli/tools.md"
    case "$cli" in
      claude)      dir="$CONFIG_DIR"; target="$CONFIG_DIR/CLAUDE.md" ;;
      codex)       dir="$CODEX_DIR";  target="$CODEX_DIR/AGENTS.md" ;;
      antigravity) dir="$GEMINI_DIR"; target="$GEMINI_DIR/GEMINI.md" ;;
    esac
    if [ ! -f "$tools" ]; then
      log_and_print "    [WARN] $cli Layer B missing ($tools) — skipping"
      stale="$stale $cli"
      continue
    fi
    mkdir -p "$dir"
    { cat "$rules_dir"/*.md; emit_rule_index; printf '\n'; cat "$tools"; } > "$dir/.oma-assembled.tmp"
    # [OK] used to print unconditionally, including on the runs where
    # write_managed_block had just refused to touch the file. The line a human
    # reads to decide the sync worked was the line least able to tell them.
    if write_managed_block "$target" "$dir/.oma-assembled.tmp"; then
      log_and_print "    [OK] $target (Layer A rules/ + $cli tools)"
    else
      log_and_print "    [STALE] $target NOT updated — $cli still serves the previous rules"
      stale="$stale $cli"
    fi
    rm -f "$dir/.oma-assembled.tmp"
  done
  # Skipping one CLI while the other two advance is the whole failure class:
  # the harness assembles one rule set for three targets, so a partial sync
  # leaves them disagreeing about what the rules are. Reported, not silent.
  [ -z "$stale" ] || {
    log_and_print "    [FAIL] rules diverged across CLIs — not updated:$stale"
    return 1
  }
}

# A hook registered in settings.json reaches a session only if that session
# started AFTER the registration; a running claude reads settings once. Found
# live 2026-08-16: serena-attach.js was registered at 19:25, all four of the
# operator's research sessions had started at 18:25, doctor printed [OK] for
# the hook, and the operator reported "it does not work in the worktree". Both
# were true. sync already said "Restart Claude Code to apply" in prose — the
# 0-5% channel — so this names the sessions instead: cwd and start time for
# every live claude older than the file, compared on the OS clock (`ps lstart`
# vs the settings mtime), which is what settled the report above.
# Prints one line per stale session; returns 1 if any, 0 otherwise. Called from
# doctor and from the end of sync (the moment the file just changed).
report_stale_sessions() {
  local settings="$1" reg stale=0 live=0 pid args start start_e cwd
  command -v ps >/dev/null 2>&1 || { echo "  (ps unavailable — not checked)"; return 0; }
  [ -f "$settings" ] || { echo "  (no $settings — not checked)"; return 0; }
  # GNU first, then the BSD spelling: macOS has only the latter, and a silent 0
  # here made every session look current there.
  reg="$(stat -c %Y "$settings" 2>/dev/null || stat -f %m "$settings" 2>/dev/null || echo 0)"
  while IFS= read -r pid; do
    [ -n "$pid" ] || continue
    args="$(ps -o args= -p "$pid" 2>/dev/null)"
    # The claude CLI itself, not its MCP/plugin children (node ..., uvx ...).
    case "$args" in claude|claude\ *|*/claude|*/claude\ *) ;; *) continue ;; esac
    live=$((live+1))
    # Keep producer and parser on the same locale. Korean `ps lstart` output
    # (for example "금 9월 ...") is not accepted by GNU date and previously
    # made every live session look current.
    start="$(LC_ALL=C ps -o lstart= -p "$pid" 2>/dev/null)"
    start_e="$(LC_ALL=C date -d "$start" +%s 2>/dev/null \
      || LC_ALL=C date -j -f '%a %b %e %T %Y' "$start" +%s 2>/dev/null || echo 0)"
    if [ "$start_e" -gt 0 ] && [ "$start_e" -lt "$reg" ]; then
      cwd="$(readlink "/proc/$pid/cwd" 2>/dev/null || echo '?')"
      echo "  [STALE] pid $pid started $(date -d "@$start_e" +%H:%M 2>/dev/null || date -r "$start_e" +%H:%M) < settings.json $(date -d "@$reg" +%H:%M 2>/dev/null || date -r "$reg" +%H:%M) — ${cwd/#$HOME/~}"
      stale=$((stale+1))
    fi
  # Own sessions only: on a shared server other users' claude processes are
  # neither restartable nor bound by this settings.json.
  done < <({ pgrep -u "$(id -u)" -x claude 2>/dev/null; pgrep -u "$(id -u)" -f '(^|/)claude( |$)' 2>/dev/null; } | sort -un)
  if [ "$stale" -gt 0 ]; then
    echo "         $stale of $live live session(s) will not run hooks registered after they started — restart them (/exit, then resume)"
    return 1
  elif [ "$live" -gt 0 ]; then
    echo "  [OK] all $live live session(s) started after the current settings.json"
  else
    echo "  (no live claude session found)"
  fi
  return 0
}


# Script basenames listed in the Claude hook manifest, one per line.
# The manifest (runtimes/claude/hooks/manifest.json) is the SSOT shared by the
# symlink step and the settings.json registration step. Falls back to a glob
# that excludes test fixtures if the manifest or python3 is unavailable, so a
# degraded environment still installs hooks rather than silently installing none.
hook_manifest_scripts() {
  local manifest="$SCRIPT_DIR/runtimes/claude/hooks/manifest.json"
  if [ -f "$manifest" ] && command -v python3 &>/dev/null; then
    python3 -c '
import json, sys
for h in json.load(open(sys.argv[1]))["hooks"]:
    print(h["script"])
' "$manifest" 2>/dev/null && return 0
  fi
  local f
  for f in "$SCRIPT_DIR/runtimes/claude/hooks/"*.js; do
    [ -f "$f" ] || continue
    case "$(basename "$f")" in test-*) continue ;; esac
    basename "$f"
  done
}

# Names the repo used to ship. Unlike hook_manifest_scripts there is no glob
# fallback: guessing which absent file was once ours could delete a hook another
# tool installed under a name we happen to recognise. No manifest, no pruning.
hook_manifest_retired() {
  local manifest="$SCRIPT_DIR/runtimes/claude/hooks/manifest.json"
  [ -f "$manifest" ] || return 0
  command -v python3 &>/dev/null || return 0
  python3 -c '
import json, sys
for name in json.load(open(sys.argv[1])).get("retired", []):
    print(name)
' "$manifest" 2>/dev/null || return 0
}

# Reconcile the rules-enforcement hooks into Claude's global settings.json from
# the manifest. Declarative, not append-only: every entry that points at a hook
# script THIS REPO owns is rebuilt from the manifest, so a renamed, dropped or
# hand-edited entry converges instead of lingering forever. Entries pointing at
# anything we do not own (rtk, gsd-*, context-mode-cache-heal.mjs, user-added)
# are never inspected or moved. Idempotent: a second run is a byte-for-byte
# no-op and writes nothing. The hook SCRIPTS are symlinked by cmd_sync's
# [2] Claude hooks step, which reads the same manifest.
ensure_rules_enforcement_hooks() {
  command -v python3 &>/dev/null || { log_and_print "    [SKIP] python3 missing — rules-enforcement hooks"; return; }
  python3 - "$CONFIG_DIR" "$SCRIPT_DIR/runtimes/claude/hooks" << 'PYEOF' | sed 's/^/    /'
import json, os, shutil, sys, tempfile
from pathlib import Path

config_dir = Path(sys.argv[1])
repo_hooks = Path(sys.argv[2])
settings = config_dir / "settings.json"
hooks_dir = config_dir / "hooks"
manifest_path = repo_hooks / "manifest.json"

try:
    manifest = json.loads(manifest_path.read_text())
    want = manifest["hooks"]
except (OSError, ValueError, KeyError) as exc:
    print(f"[WARN] hook manifest unreadable ({exc}) — skipping registration")
    sys.exit(0)

want_settings = manifest.get("settings") or {}
if not isinstance(want_settings, dict):
    print("[WARN] manifest 'settings' is not an object — ignoring")
    want_settings = {}

# "Ours" = the command invokes one of OUR installed hook paths. Scoped to the
# manifest plus explicitly retired names — not to every file the repo ships, so
# the test fixture is never treated as a live hook to prune.
#
# The match is on the full path `<hooks_dir>/<script>`, not on the directory and
# the basename independently. Those two conditions checked separately make
#   node "<hooks_dir>/foreign-wrapper.mjs" --note bash-size-guard.js
# look like ours and get deleted: it sits in the dir and mentions our basename,
# while invoking something else entirely. $CONFIG_DIR/hooks is shared with
# foreign hooks (context-mode-cache-heal.mjs, gsd-*.js) that we must never touch.
owned = {h["script"] for h in want if isinstance(h, dict) and "script" in h}
owned |= {str(name) for name in manifest.get("retired", [])}
owned_paths = {f"{hooks_dir}/{name}" for name in owned}

def is_ours(group):
    if not isinstance(group, dict):
        return False
    for entry in group.get("hooks", []):
        if not isinstance(entry, dict):
            continue
        cmd = str(entry.get("command", ""))
        if any(path in cmd for path in owned_paths):
            return True
    return False

if settings.exists():
    try:
        data = json.loads(settings.read_text())
    except json.JSONDecodeError:
        print("[WARN] settings.json unparseable — skipping rules-enforcement hooks (edit manually)")
        sys.exit(0)
else:
    data = {}

before = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True)

hooks = data.setdefault("hooks", {})
if not isinstance(hooks, dict):
    print("[WARN] settings.json 'hooks' is not an object — skipping")
    sys.exit(0)

# 1. Drop every group we own; foreign groups keep their position.
for event, arr in list(hooks.items()):
    if not isinstance(arr, list):
        continue
    hooks[event] = [g for g in arr if not is_ours(g)]

# 2. Re-add from the manifest, in manifest order.
missing = []
for item in want:
    event, matcher, script = item["event"], item.get("matcher"), item["script"]
    if not (repo_hooks / script).is_file():
        missing.append(script)
        continue
    # `run` lets a manifest entry express what `node "<path>"` cannot: a bash
    # script, an env prefix, a subcommand argument. Omitted for every JS hook,
    # which keeps the default and the existing settings.json byte-identical.
    template = item.get("run") or 'node "{path}"'
    command = template.replace("{path}", f"{hooks_dir}/{script}")
    hook = {"type": "command", "command": command}
    # `async` / `timeout` pass through when the manifest names them. serena-attach
    # is the first async hook: it waits ~3s on a serena answer and must not hold
    # every Bash call for that. Omitted for every other hook, which keeps their
    # settings.json entries byte-identical to before.
    for opt in ("async", "timeout"):
        if opt in item:
            hook[opt] = item[opt]
    group = {"hooks": [hook]}
    if matcher:
        group = {"matcher": matcher, **group}
    hooks.setdefault(event, []).append(group)

# 3. Remove event keys we emptied and nobody else uses.
for event in [e for e, arr in hooks.items() if isinstance(arr, list) and not arr]:
    del hooks[event]

# 4. Apply the runtime options the hooks were sized against. Top-level scalars
# only: these sit beside user-owned keys like `env` and `permissions`, and this
# reconciler must never rewrite a key the manifest does not name.
for key, value in want_settings.items():
    data[key] = value
# One deliberate exception: a per-model modelSettings.<model>.autoCompactWindow
# overrides the top-level one, so the window the compact gate is sized against
# only holds if existing per-model values follow it. Only entries that already
# carry the key change; other per-model keys stay and no entries are added.
if "autoCompactWindow" in want_settings and isinstance(data.get("modelSettings"), dict):
    for entry in data["modelSettings"].values():
        if isinstance(entry, dict) and "autoCompactWindow" in entry:
            entry["autoCompactWindow"] = want_settings["autoCompactWindow"]

after = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True)
if missing:
    print(f"[WARN] manifest lists missing script(s): {', '.join(missing)}")

if before == after:
    print(f"[OK] rules-enforcement hooks reconciled ({len(want)} in manifest, no change)")
else:
    # Backup holds the immediately-previous state, refreshed on every real
    # change. A write-once backup goes stale after the first sync and then
    # restores a version from months ago; timestamped copies accumulate forever.
    bak = settings.parent / (settings.name + ".bak.rules-enforcement")
    if settings.exists():
        shutil.copyfile(settings, bak)
        print(f"[BACKUP] {bak.name}")
    # Atomic: a crash or full disk mid-write must not leave settings.json
    # truncated — Claude Code would then start with no hooks at all.
    fd, tmp_name = tempfile.mkstemp(dir=str(settings.parent), prefix=".settings.json.")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, settings)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    print(f"[OK] rules-enforcement hooks reconciled ({len(want)} in manifest, settings.json updated)")
PYEOF
}
