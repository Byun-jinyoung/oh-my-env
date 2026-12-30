# oh-my-env

One-command Claude Code environment setup for multiple machines.

## Quick Start

```bash
git clone https://github.com/Byun-jinyoung/oh-my-env.git
cd oh-my-env
bash setup.sh
```

## What It Installs

| Component | Description |
|---|---|
| **codex-gemini-mcp** (fork) | MCP servers `codex-mcp` + `antigravity-mcp` with multi-turn `session_id` resume (Gemini provider removed 2026-06-18) |
| **my-statusline.mjs** | Custom statusline (omc-free, OMC-style bars): `Model: \| branch: \| 5h/wk usage bars \| session \| ctx` — renders from the cc-alchemy usage cache + transcript |
| **Global agent rules** | Not installed: OMS (`~/.oh-my-setting`) owns `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`. `sync` removes the rule block earlier versions wrote; `rules/*.md` stays here for reference only |
| **User agent rules** | `runtimes/claude/rules/*.md` → `~/.claude/rules/`, `runtimes/omo/AGENTS.md` → OMO agent dir (herdr, RTK, and graphify rules loaded beside OMS) |
| **Shared shell** | `shell/bashrc.sh`, sourced from a marker block in `~/.bashrc` and `~/.bash_profile`; adds only aliases a machine has not defined. Machine-only lines and secrets stay outside the block |
| **Herdr + GJC + OMO** | Installs all three CLIs and merges portable Herdr recognition, Emacs keybindings, aliases, and the GJC `claude-custom` profile (`anthropic/claude-opus-4-8` by default) |
| **oh-my-agent (oma)** | Per-project multi-agent harness (first-fluke/oh-my-agent), installed via `setup.sh oma <path>` |
| **Graphify** | Knowledge graph CLI (`graphifyy` package, `graphify` command), Claude/Codex skills, and project hooks |

## Directory Structure

```
oh-my-env/
├── setup.sh                              # Entry: globals, .env source, dispatcher, small cmd_*
├── lib/                                  # setup.sh helpers (sourced after globals)
│   ├── common.sh                         #   shared helpers (log, link, MCP verify/cleanup, codex hooks, ...)
│   ├── sync.sh                           #   cmd_sync orchestrator, stable phase order
│   ├── sync/
│   │   ├── core.sh                       #   Claude commands/hooks
│   │   ├── rules.sh                      #   Codex/Gemini dirs + retire old global rules
│   │   ├── skills.sh                     #   registry.yaml skill links + statusline
│   │   ├── agent-clis.sh                 #   Herdr/GJC/OMO install + portable config merge
│   │   ├── external-tools.sh             #   context-mode, Codex CLI, fork install
│   │   ├── plugins-mcp.sh                #   Claude plugins + Claude MCP registration
│   │   └── frameworks.sh                 #   Codex/Antigravity MCPs, Serena, GSD/RTK/Graphify/CRG/codegraph
│   ├── doctor.sh                         #   cmd_doctor loader
│   └── doctor/
│       ├── local-prereqs.sh              #   npm prefix, state dirs, CLI tools, symlinks
│       ├── claude.sh                     #   Claude plugins + Claude MCP surfaces
│       ├── codex-integrity.sh            #   codex-gemini-mcp fork and codex CLI integrity
│       ├── agent-mcp.sh                  #   Codex/Antigravity MCP and context-mode checks
│       ├── frameworks.sh                 #   managed skills, GSD, RTK, Graphify, CRG
│       └── main.sh                       #   cmd_doctor orchestration
├── ui/statusline/
│   └── my-statusline.mjs                 # Custom statusline (omc-free; reuses cc-alchemy-statusline)
├── runtimes/
│   ├── claude/commands/                  # Claude Code slash commands
│   │   ├── analyze-paper.md
│   │   └── debate-loop.md
│   ├── claude/hooks/                     # Rules-enforcement hooks (see below)
│   │   ├── manifest.json                 #   SSOT: which hooks install AND register
│   │   └── *.js                          #   one file per enforced rule
│   ├── codex/
│   │   ├── instructions.md               # old Codex rules (reference only)
│   │   └── tools.md                      # Codex tool guidance
│   ├── herdr/                             # Herdr config + GJC/OMO recognition wrappers
│   ├── herdr-app/                         # herdr-app status helpers, agy hooks, tmux relay, mod/layout
│   ├── omo/                               # OMO keybindings, settings, Herdr state extension
│   └── antigravity/
│       ├── tools.md                      # Antigravity (agy) tool guidance
│       └── skills/
├── gjc/                                  # GJC config bundle (top-level): keybindings, default-profile,
│                                          #   settings.conf, hooks/ (attitude-gate) — deployed to ~/.gjc by `setup.sh sync`
├── rules/                                # SRP-split global rule modules (Layer A)
├── skills/                               # Shared oh-my-env skills (codebase-scan, triangle-review, ...)
├── scripts/                              # Helper shell scripts
│   ├── check.sh                          #   verification gate (lint + tests); CI runs this
│   ├── journal.sh                        #   Obsidian work-journal entries
│   └── ...                               #   apply-project-template, snapshot, ...
└── tests/
    ├── smoke-refactor.sh                 # Source graph, isolated HOME, hook contract, journal
    └── fixtures/layer-a-sections.txt  # checked-in Layer A baseline for step [11]
```

`setup.sh` is intentionally kept as the stable user-facing entrypoint. The
`sync` and `doctor` loaders preserve command names while domain files make
runtime parity easier to review: setup mutating domains and diagnostic domains
are now visible in the file tree instead of being hidden in monolithic scripts.

## Rules Enforcement

Global prose rules now come from OMS. `rules/*.md` (and `assemble_global_rules`)
are kept for reference but no longer installed; the sections below describe how
they worked while they were. Hooks are not a hard rule gate either: Hooks enforce only signals they can observe directly, such as the
destination path, payload size, file size, and service state.

`runtimes/claude/hooks/manifest.json` is the single source of truth: it decides
both which hook files get symlinked into `~/.claude/hooks/` and which entries get
reconciled into `~/.claude/settings.json`. Adding a hook means adding one entry
there. Anything absent from the manifest is neither installed nor registered.

The two lists used to be maintained separately, and they drifted: three hooks
shipped as files that nothing ever called, on every machine whose `settings.json`
had not been hand-edited. `tests/smoke-refactor.sh` step [7] now fails if a
shipped hook is missing from the manifest, and `setup.sh doctor` reports any hook
that is registered but dead.

Registration is a reconcile, not an append. Entries pointing at a script this
repo ships are rebuilt from the manifest, so a renamed or retired hook converges
instead of lingering; everything else in `settings.json` — `rtk`, `gsd-*`,
`context-mode-cache-heal.mjs`, anything you added — is never inspected or moved.

## Verification

```bash
scripts/check.sh              # lint + tests — run before committing
scripts/check.sh --lint-only  # bash -n, node --check, JSON parse, shellcheck
scripts/check.sh --no-lint    # smoke suite + hook fixtures
```

CI (`.github/workflows/test.yml`) runs the same entry point, with lint and tests
as separate jobs so one lint failure cannot hide every test result. `shellcheck`
is required in CI and skipped with a notice locally.

The smoke suite sandboxes `HOME`, `XDG_*`, `TMPDIR` and git config into one temp
root, so running it never touches your real `~/.claude` or vault.

## Where a Rule Should Live

Rules sit in one of two places, and they are not interchangeable: resident
(`~/.claude/CLAUDE.md`, assembled from `rules/*.md` + `tools.md`) or on-demand
(a skill, loaded only if something calls `Skill`). The former per-turn copy was
retired after 2,397 duplicate injections across 79 sessions: repetition added
context pressure but no independent authority or enforcement.

```bash
scripts/measure-uptake.sh     # reads ~/.claude/projects, prints aggregates only
```

The obvious way to shrink the resident file is to push rules into skills, but
raw session prevalence is not an adoption metric: a session where no skill
applied looks the same as one where a relevant skill was ignored. The script
therefore reports explicit opportunity/attempt/delivery/consumption stages where
a trusted producer exists and labels older session totals as legacy context.

Historical ToDo usage remains visible, but its Stop gate was retired: any old
ToDo call or assistant-authored marker could satisfy it, so it measured ceremony
rather than a current task lifecycle.

`tests/smoke-refactor.sh` step [11] guards the related trap: `rules/*.md` feeds
Claude, Codex *and* Antigravity, so a module moved into a Claude-only skill
silently drops the rule for the other two.

## Work Journal

```bash
scripts/journal.sh add "what happened" --outcome done --evidence "scripts/check.sh"
scripts/journal.sh path          # today's file
```

Writes to `$OMA_VAULT/Planner/Agent-Journal/YYYY-MM-DD.md` (`OMA_VAULT` defaults
to `~/PROject/vault`) — a dedicated file, never the Templater-owned daily note.
The entry links to `[[YYYY-MM-DD]]` so it surfaces in that day's backlinks
without writing into it. Journalling is fail-open: it warns and exits 0 rather
than blocking whatever called it.

## Prerequisites

- Node.js >= 20
- git, npm
- Claude Code CLI
- (Optional) Antigravity (agy): see https://antigravity.google.com — gemini-cli successor
- Codex CLI: installed by `setup.sh sync` with the official installer, `curl -fsSL https://chatgpt.com/codex/install.sh | sh` (other copies are reported by `setup.sh doctor`)

## Herdr, GJC, and OMO

`setup.sh sync` installs Herdr, OMO, Bun, and GJC when missing, then applies the
tracked configuration under `runtimes/{herdr,omo}` and the top-level `gjc/` bundle. The sync:

- merges only managed keybinding IDs into `~/.gjc/agent/keybindings.json` and
  `~/.omo/agent/keybindings.json`, preserving unrelated user bindings;
- sets Herdr's prefix to `Ctrl+V` while preserving other
  `~/.config/herdr/config.toml` sections;
- links `gjc-herdr` and `omo-herdr` into `~/.local/bin` and installs an
  idempotent managed alias block in `~/.bashrc`;
- sets GJC's default model profile to `claude-custom`, whose primary model is
  `anthropic/claude-opus-4-8`;
- applies `runtimes/gjc/settings.conf` via `gjc config set`, and deploys the `runtimes/gjc/hooks/`
  attitude-gate hooks to `~/.gjc/agent/hooks/pre/` (inert until opted in via
  `~/.gjc/agent/hooks/attitude-gate.json`);
- copies `runtimes/omo/extensions/herdr-omp-agent-state.ts` into
  `${OMO_CODING_AGENT_DIR:-$HOME/.omo/agent}/extensions/`, including before
  OMO's first launch. Re-running sync refreshes the same managed file;
- installs `skills/herdr-app` and `skills/herdr-council` into the GJC, Claude,
  Codex and OMO skill roots, and removes the `herdr` skill older syncs generated
  from the legacy `herdr --skill`;
- applies `runtimes/herdr-app/` (herdr-app sidebar status): links
  `agy-app-herdr`, `herdr-tmux-osc` and `herdr-peer` into `~/.local/bin`, merges the
  `herdr-agy-app` group into `~/.gemini/config/hooks.json` (other groups kept),
  adds a marked block to `~/.tmux.conf` so agents in OMS panel mains report
  OSC 7501 through tmux (index `77`) and session-local `mouse on` is enabled on
  OMS panel sessions as a bridge while OMS itself sets `mouse on` only when
  opening orchestrator windows (`docs/TERMINAL-PANEL.md:2697` drift; index `78`
  on `client-attached`/`client-session-changed`, exact managed helper identity
  matching refusing foreign `[78]` hooks, gated on non-empty `@oms_panel_repo`
  and session env `OMS_PANEL_SESSION == #{session_name}`, applied atomically
  with `set-option -o` only when local `mouse` is unset and recorded with
  `@oms_panel_mouse_bridge=was-unset` — global `mouse` and root key bindings
  untouched; persistent rollback: first run `herdr-tmux-osc uninstall-mouse`
  (while the bridge helper link is still present) to remove only owned `[78]`
  hooks and atomically unset `mouse` exclusively on bridge-marked `was-unset`
  sessions still `on` — preserving C1/OMS/user/later explicit choices rather
  than a blanket `set-option -u` — then revert the C3 commits in the
  `oh-my-env` source and run `setup.sh sync` because sync unconditionally
  runs `herdr-tmux-osc install`, leaving `[77]` intact),
  and on a Mac with `herdr-app` also links `herdr-agent-tree` and copies the
  `my-agents` mod and `my-layout` layout.

Network installation is skipped by `setup.sh sync --skip-network`, but all
local configuration still applies. Re-run normal `setup.sh sync` after
installing a previously missing CLI.

### OMO with the new herdr-core + herdr-app

The installer above manages **legacy Herdr**; it does not install the new
`herdr-core`/`herdr-app` pair. Install that pair and OMO separately before the
steps below. Put this repository's updated files on the machine **running OMO**
(the remote machine for an SSH-backed space), not just the machine showing the app.
Credentials remain local and are not part of this integration.

One shared extension handles both hosts:

| Host | Detection | State transport | Reported identity |
|---|---|---|---|
| New core/app | `HC_TERMINAL_ID` + `HC_TERMINAL_SOCKET` | OSC 7501 to the controlling terminal | `pi` |
| Legacy Herdr | `HERDR_ENV=1` + socket + pane ID | `pane.report_agent` over its socket | `omo` |
| Neither | No matching host environment | Disabled | None |

The app recognizes Claude/Codex through its program table and reported `app` name;
the core stores the program's explicit OSC status, not a guess from screen text.
OMO reuses its existing working/idle, approval, question, and retry handlers.
For the new core it emits `state=...:app=pi`; this selects the app's built-in Pi
identity without modifying or restarting the app/core. Reports go to `/dev/tty`
(`CONOUT$` on Windows), since OMO redirects stdout/stderr to its debug log.
Shutdown sends `state=clear`, so a returned shell does not retain the Pi status.

Apply the normal local configuration sync:

```bash
cd ~/.oh-my-env
bash setup.sh sync --skip-network
```

To deploy **only this integration**, without changing other agent settings:

```bash
cd ~/.oh-my-env
agent_dir="${OMO_CODING_AGENT_DIR:-$HOME/.omo/agent}"
mkdir -p "$agent_dir/extensions"
cp runtimes/omo/extensions/herdr-omp-agent-state.ts "$agent_dir/extensions/"
```

In a new app/core terminal run `omo` normally; no `exec -a omp` or legacy
`omo-herdr` wrapper is needed. An already-running OMO must finish its response,
then run `/reload`. Do not set legacy `HERDR_ENV` manually to enable the new host.
`OMO_CODING_AGENT_DIR` must match the directory used by that OMO launch.

Verify from that terminal (the binary may also be named `hc`):

```bash
herdr-core get "$HC_TERMINAL_ID" --json
herdr-core ls --json
```

Expect `reported: true`, `status.app: "pi"` in `get`, and `agent: "pi"` in `ls`.
State is `idle` at the prompt, `working` during a response, or `blocked` when
input/approval is required. `status: null` means reporting has not started:
check the extension location, host environment, `/reload`, and extension errors.
If core cannot find `omo`, launch it by the absolute path returned by
`command -v omo` in the user's shell; the core service can have a different PATH.

Regression checks (isolated HOME; no model calls or network):

```bash
bun test tests/herdr-core-state.test.ts
bash -n lib/sync/agent-clis.sh
```

Verified on Linux with herdr-core 0.1.16 and OMO 5.1.48: real OMO startup,
current-session reload, Pi working/idle reports, and clear on normal exit.
Cross-OS execution and the remote desktop's rendered pixels were not verified.

## Project Graphify Setup

`setup.sh sync` installs the global Graphify CLI and links the managed skill into Claude Code and Codex-compatible `~/.agents/skills`.

For each project, run:

```bash
bash setup.sh init-project /path/to/project
```

This appends the Graphify guidance section to `AGENTS.md` and `CLAUDE.md`, installs `.codex/hooks.json` and `.claude/settings.json` hooks, and creates `.graphifyignore` defaults.

## oma (oh-my-agent) Setup

Install/refresh the per-project multi-agent harness:

```bash
bash setup.sh oma /path/to/project   # default: current dir; idempotent
```

This first ensures the **full-pipeline prerequisites** (idempotent, step `[0]`), then runs `bunx oh-my-agent@latest install`:

- **oma CLI + serena** — oma workflows (e.g. `ultrawork`) shell out to the `oma` CLI (`state:emit` / `state:verify` / `agent:spawn`) and to the **serena** MCP server (`.mcp.json` uses `command: serena`). Without both on `PATH` the workflow files load but the full pipeline can't run. `setup.sh oma` installs them into per-user prefixes — `bun add -g oh-my-agent` (→ `~/.bun/bin/oma`) and `uv tool install serena-agent` (→ `~/.local/bin/serena`). No sudo; reversible via `bun remove -g oh-my-agent` / `uv tool uninstall serena-agent`. Set `OMA_SKIP_DEPS=1` to skip (e.g. offline). `~/.bun/bin` and `~/.local/bin` must be on `PATH` so Claude Code can spawn them.
- **`.agents/oma-config.yaml` is a managed file** — `setup.sh oma` overwrites it from `templates/oma/oma-config.yaml` on every run. This is the single source of truth (cross-machine reproducibility, no drift). **To change config, edit `templates/oma/oma-config.yaml`** (tracked) and re-run — do not hand-edit the generated copy, it is overwritten.
- **workflow activation is explicit-only** — `setup.sh oma` removes OMA's project `UserPromptSubmit` keyword-routing hook without removing installed workflow skills or OMA's `PreToolUse`/`Stop` state hooks. Run a workflow through its explicit slash command or by naming it in the prompt; ordinary keywords do not activate one.
- **tracked project instructions are protected** — OMA rewrites root `CLAUDE.md` and `.claude/settings.json`. `setup.sh oma` refuses before installation when either file is tracked; a deliberate migration must set `OMA_ALLOW_TRACKED_PROJECT_FILES=1`.
- **statusline** — oma points the project statusLine at its own `hud.ts`. `setup.sh oma` re-pins our unified statusline in `.claude/settings.local.json` (gitignored, outranks project `settings.json`), so it wins and survives every oma re-link. Always install oma via `setup.sh oma` (not `bunx` directly) to keep this pin.

oma's generated tree (`.agents/`, vendor `.claude/*`, `.mcp.json`) is gitignored; only `templates/oma/oma-config.yaml` is tracked.

## Related Repos

- [codex-gemini-mcp (fork)](https://github.com/Byun-jinyoung/codex-gemini-mcp) — `codex-mcp` + `antigravity-mcp` with session resume + multi-turn
- [oh-my-agent](https://github.com/first-fluke/oh-my-agent) — per-project multi-agent harness (installed via `setup.sh oma <path>`)
