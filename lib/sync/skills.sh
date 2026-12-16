# oh-my-env: sync domain - skills.sh
# Sourced by lib/sync.sh; not standalone.
# shellcheck shell=bash   # sourced fragment: no shebang by design

sync_claude_statusline() {
  local sl_src="$SCRIPT_DIR/ui/statusline/my-statusline.mjs"
  [ -f "$sl_src" ] || return 0
  local -a claude_homes=("$CONFIG_DIR")
  if command -v python3 &>/dev/null; then
    local extra_home
    while IFS= read -r extra_home; do
      [ -n "$extra_home" ] && claude_homes+=("$extra_home")
    done < <(python3 - "$CONFIG_DIR" << 'PYEOF'
import json, os, sys
primary = os.path.realpath(sys.argv[1])
home = os.path.expanduser("~")
xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
cfg_root = xdg if os.path.isabs(xdg) else os.path.join(home, ".config")
seen = {primary}
sources = [
    (os.path.join(cfg_root, "oh-my-setting", "provider-accounts.claude.json"), lambda d: d.get("accounts")),
    (os.path.join(cfg_root, "oh-my-setting", "provider-accounts.json"), lambda d: (d.get("providers") or {}).get("claude", {}).get("accounts")),
]
for path, pick in sources:
    if not os.path.isfile(path) or os.path.islink(path):
        continue
    try:
        rows = pick(json.load(open(path, encoding="utf-8")))
    except Exception:
        continue
    if not isinstance(rows, list):
        continue
    for row in rows:
        h = row.get("home") if isinstance(row, dict) else None
        if not isinstance(h, str) or not os.path.isabs(h) or os.path.islink(h) or not os.path.isdir(h):
            continue
        rp = os.path.realpath(h)
        if rp not in seen:
            seen.add(rp)
            print(h)
PYEOF
    )
  fi

  local cdir _sl_cmd
  for cdir in "${claude_homes[@]}"; do
    if [ ! -L "$cdir/hud" ]; then
      mkdir -p "$cdir/hud"
      make_link "$sl_src" "$cdir/hud/my-statusline.mjs"
    fi
    if [ "$cdir" = "$HOME/.claude" ]; then
      _sl_cmd='node $HOME/.claude/hud/my-statusline.mjs'
    else
      _sl_cmd="node $cdir/hud/my-statusline.mjs"
    fi
    python3 - "$cdir/settings.json" "$_sl_cmd" << 'PYEOF'
import json, os, sys, tempfile
p, cmd = sys.argv[1], sys.argv[2]
if os.path.islink(p):
    print(f"    [WARN] {p} is a symlink; statusLine skipped"); sys.exit(0)
try:
    d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
except Exception as e:
    print(f"    [WARN] {p} unreadable ({e}); statusLine not set"); sys.exit(0)
if not isinstance(d, dict):
    print(f"    [WARN] {p} is not a JSON object; statusLine not set"); sys.exit(0)
want = {"type": "command", "command": cmd}
if d.get("statusLine") == want:
    print(f"    [OK] statusLine already registered ({p})"); sys.exit(0)
d["statusLine"] = want
os.makedirs(os.path.dirname(p), exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), suffix=".tmp")
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump(d, f, indent=2, ensure_ascii=False); f.write("\n")
os.replace(tmp, p)
print(f"    [OK] statusLine registered ({p}) -> {cmd}")
PYEOF
  done
}

# [5][6] Shared skills (registry.yaml) + statusline
sync_skills_statusline() {
  # Shared skills (from registry.yaml)
  echo "[5] Shared skills"
  if [ -f "$SCRIPT_DIR/skills/registry.yaml" ] && command -v python3 &>/dev/null; then
    python3 << PYEOF
import sys, os
try:
    import yaml
except ImportError:
    yaml = None

registry_path = "$SCRIPT_DIR/skills/registry.yaml"
if yaml:
    with open(registry_path) as f:
        reg = yaml.safe_load(f)
else:
    print("    [WARN] PyYAML missing. Using minimal registry parser.")
    reg = {}
    current = None
    with open(registry_path) as f:
        for raw in f:
            line = raw.split("#", 1)[0].rstrip()
            if not line:
                continue
            if not line.startswith(" ") and line.endswith(":"):
                current = line[:-1]
                reg[current] = {}
            elif current and line.strip().startswith("path:"):
                reg[current]["path"] = line.split(":", 1)[1].strip()
            elif current and line.strip().startswith("runtimes:"):
                value = line.split(":", 1)[1].strip()
                reg[current]["runtimes"] = [x.strip() for x in value.strip("[]").split(",") if x.strip()]
dirs = {"claude": "$CONFIG_DIR/skills", "codex": "$CODEX_DIR/skills", "agents": "$AGENTS_DIR/skills", "antigravity": "$GEMINI_DIR/skills"}
for name, info in reg.items():
    for rt in info.get("runtimes", []):
        if rt not in dirs: continue
        # A per-runtime variant is a subdir holding its own SKILL.md (paper-analyzer/codex);
        # any other same-named subdir (research-ppt/agents = openai.yaml) is skill content.
        src = os.path.join("$SCRIPT_DIR", info["path"])
        if os.path.isfile(os.path.join(src, rt, "SKILL.md")): src = os.path.join(src, rt)
        dst = os.path.join(dirs[rt], name)
        os.makedirs(dirs[rt], exist_ok=True)
        if os.path.islink(dst): os.remove(dst)
        elif os.path.exists(dst): os.rename(dst, dst+".bak")
        os.symlink(src, dst)
        print(f"    [LINK] {rt}/{name} → {src}")

# Prune stale oh-my-env symlinks no longer in the registry, so that
# dropping a runtime from registry.yaml self-cleans on every machine.
# Only oh-my-env-managed symlinks are removed; real dirs / foreign
# links are left untouched.
skills_root = os.path.realpath(os.path.join("$SCRIPT_DIR", "skills"))
desired = {(rt, name) for name, info in reg.items()
           for rt in info.get("runtimes", []) if rt in dirs}
for rt, d in dirs.items():
    if not os.path.isdir(d): continue
    for entry in os.listdir(d):
        p = os.path.join(d, entry)
        if not os.path.islink(p): continue
        if os.path.realpath(p).startswith(skills_root) and (rt, entry) not in desired:
            os.remove(p)
            print(f"    [PRUNE] {rt}/{entry} (stale)")
PYEOF
  fi

  # [5b] Remove the oma-lab launcher this repo used to install. The tool was
  # never asked for and never used outside the sessions that built it, so it is
  # gone — but a symlink already on PATH would outlive the removal and resolve
  # to nothing, so sync takes it back down.
  echo "[5b] Prune retired lab launcher"
  if [ -L "$HOME/.local/bin/oma-lab" ]; then
    rm -f "$HOME/.local/bin/oma-lab"
    log_and_print "    [PRUNE] \$HOME/.local/bin/oma-lab (retired)"
  fi

  # Statusline
  echo "[6] Statusline"
  sync_claude_statusline
}
