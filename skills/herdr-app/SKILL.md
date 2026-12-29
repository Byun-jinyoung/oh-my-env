---
name: herdr-app
description: >
  Inspect and control terminals and agent sessions in herdr-app (the Herdr Mac
  app with the `hc` core CLI): list sessions, start a peer/sub-agent with
  `hc run`, read or send keys, give it a tab, and check the status the sidebar
  shows (working, idle, done, blocked: Needs you). Use when the user mentions
  Herdr, herdr-app, hc, a Herdr tab/space/sidebar, or asks to start, inspect or
  stop another agent session through Herdr. Do not start sessions merely
  because parallelism could help.
---

# herdr-app

Herdr is herdr-app (Mac GUI) plus the `hc` core CLI, which every machine has.
The old `herdr` 0.8 CLI is legacy: use it only when `HERDR_ENV=1` is set.

## First, always check (never answer "unavailable" before this)

```sh
command -v hc && hc ls --json          # live terminals: address, name, agent, status, parent
echo "${HC_TERMINAL_ID:-not in a herdr terminal}"   # this session's own address
command -v herdr-app && herdr-app status  # Mac only: app, layout, machines, errors
```

`HC_TERMINAL_ID`, `HC_TERMINAL_SOCKET`, `HC_SCOPE` mark a herdr terminal.
`HERDR_ENV` is not set by herdr-app; its absence does not mean Herdr is missing.

## Sessions

```sh
hc run --bg --name <name> -- <command>    # child of this terminal (parent recorded)
hc get <addr>                             # one terminal, incl. status {state, kind, app}
hc keys <addr> <keys...>                  # send keys (e.g. `esc`, `enter`)
hc kill <addr> && hc rm <addr>            # stop, then remove the record
```

- `--name`: `a-z 0-9 - _`, 1-32 chars, unique among live terminals.
- Started from outside the main terminal: add `--parent <main addr>`. Never `--no-parent`
  for a peer. A child ends with its parent unless `--outlive-parent`.
- Remote machines (`hc run --on <machine>`) have `hc` only: no `herdr-app`.

## Tabs and the sidebar tree (Mac)

A peer must be (1) a child of main in the tree, (2) in its own tab, (3) shown once.
After starting peers, create their tabs on the Mac with:

```sh
herdr-agent-tree              # dry run
herdr-agent-tree --apply      # keep/move every Main group's sub-agents into their own tabs (--main ADDR to limit)
# opt-in only: --switch-layout, --adopt --only PEER, --move-across-spaces; exit 2 on bad arguments
```

Source and test live in the vault repo at `herdr/agent-tree/`; `runtimes/herdr-app/bin/herdr-agent-tree` is the byte-identical deployed copy (refresh by copying, then `cmp`).

- Layout must be `my-layout` (the `my-agents` mod draws children only under the parent).
  Switch with `herdr-app do layout.switch '{"name":"my-layout"}'`, then
  `herdr-app do layout.show '{"id":"sidebar"}'`. Never hide the sidebar.
- `space.select` takes JSON only: `herdr-app do space.select '{"id":"<space id>"}'`.
- Never `terminal.park` while the goal is tree + tab: it removes the tab.
- The agent cannot see the sidebar; ask the user to confirm what it shows.

## Status reporting (what makes the sidebar right)

Agents report state with OSC 7501 after asking the terminal `OSC 7501;?`.

- agy-cli / claude / codex in a herdr terminal: native, nothing to do.
- Inside tmux (OMS panel main): tmux drops the query, so `herdr-tmux-osc` (tmux hooks
  in `~/.tmux.conf`) pipes each panel main pane, answers the query and relays the
  reports. It covers agents started after the pipe; restart an older agent.
- OMS panel mouse (bridge in `~/.tmux.conf`, hook index `78`): OMS docs state
  session `mouse on`, but OMS currently sets it only when opening orchestrator
  windows (`docs/TERMINAL-PANEL.md:2697` drift). `client-attached`/`client-session-changed`
  run `herdr-tmux-osc mouse` (exact managed helper path + args match; foreign
  hooks already at index `78` are refused), atomically setting session-local
  `mouse on` via `set-option -o` only when `@oms_panel_repo` is non-empty,
  session env `OMS_PANEL_SESSION == #{session_name}`, and local `mouse` is unset,
  recording `@oms_panel_mouse_bridge=was-unset` on changed sessions only (global
  `mouse` and root bindings untouched).
  Rollback (persistent): `setup.sh sync` rewrites `~/.tmux.conf` and runs
  `herdr-tmux-osc install` unconditionally, so run (1) `herdr-tmux-osc uninstall-mouse`
  first (while the bridge helper link still exists) to remove only owned `[78]`
  hooks and atomically unset `mouse` only on sessions still `on` with
  `@oms_panel_mouse_bridge=was-unset` (preserving C1/OMS/pre-existing/later
  explicit choices; never run a blanket `set-option -u`), then (2) revert the
  C3 commits in the `oh-my-env` source and run `setup.sh sync` (`[77]` stays).
- agy-app (Antigravity desktop): `agy-app-herdr` keeps a stand-in terminal named
  `agy-app` fed by agy hooks (`~/.gemini/config/hooks.json`, group `herdr-agy-app`).
  App tool-approval waits show as working (agy has no permission hook).

Check: `hc get <addr>` status, `herdr-app ls` (pane, space), `herdr-app status`.

## Rich Media, HTML & 3D Viewers

Viewers reuse one right `pane.split` per role and accept local paths or remote `<machine>:<path>` (`lcdd-local`, `lcdd-ai-master`, `lcdd-server`).

- **Mac-only commands**: `viewer-image`, `viewer-3d`, `viewer-html`, `viewer-pdf`, `pymol-render`, and `viewer-fetch` run only on the Mac (where `herdr-app` lives). Never invoke them on a remote Linux server.
- **From a remote Linux server session (`lcdd-*`)**: run `herdr-view <file>` (never `viewer-html`/`viewer-image`/`viewer-3d`). It sets `herdr.view` via `hc label` so the Mac `viewer-view` block mod automatically opens the file in the right pane of that terminal's working space/tab (and prints a Cmd-clickable fallback link).

```sh
viewer-image <path | machine:path>                             # Mac-only: Native GPUI image (0 Chrome RAM)
viewer-3d <pdb|cif|mmcif|gif | machine:path>                   # Mac-only: In-pane Mol* 3D / animated GIF (--stats, --quit)
viewer-html <html|htm | machine:path> [--no-assets|--assets] \
  [--watch|--no-watch] [--allow-net]                           # Mac-only: Interactive HTML & 16:9 slides (Live Reload, keys, --stats, --quit)
pymol-render <pdb|cif|mmcif> [--on <m> --cwd <dir>] \
  [--preset cartoon|surface|plddt|pocket|orbit90] [--open [--open-via image|3d]]
viewer-fetch [--on <m> --cwd <dir>] [--cache-subdir image|pymol|remote] [--max-px 4096] <path | machine:path>
viewer-pdf [--on <m> --cwd <dir>] [--page N] <path | machine:path>  # Mac-only: one PDF page as PNG
herdr-view [--print] <files...>                                # Remote & local: auto-open in that terminal's space/tab + print Cmd-clickable link
```

- **Cmd-click routing**: `my-layout.json` registers 3 disjoint `link_handlers: ["viewer-image", "viewer-3d", "viewer-html"]` (images -> `viewer-image`; 3D structures/GIF -> `viewer-3d`; `.html`/`.htm` -> `viewer-html`).
- **Smart split & ratio controls**: `viewer-html`, `viewer-image`, and `viewer-3d` pick `right` or `down` split automatically to minimize empty space (flipping when the alternate split gains >=15% content area) and resize via `pane.resize` while preserving minimum terminal space (65% viewer cap). Toolbars expose `⇅`/`⇄` (flip split), `Ratio` (re-fit), and `⤢` (`pane.zoom`).
- **`viewer-html` features**: 30 px toolbar (`◀`/`▶`, `Fill`/`16:9` slide fit, `↻`, `Live`/`Net` badges), full keyboard forwarding (`Arrow*`/`Space`/`Home`/`End` + `<input>` typing, `Cmd-R`/`F5` reload), local auto Live Reload (`fs.watch`, `--no-watch` opt-out) + remote `--watch` (2 s mtime poll), local sibling assets ON by default (`--no-assets` opt-out; remote `--assets` opt-in), and opt-in `--allow-net` (`https:` CDNs only inside opaque sandbox).
- **Safety & cache**: `.pml` and `.pse` execution is blocked; HTML runs in an opaque-origin sandbox (offline by default); `viewer-cache/{remote,pymol,image,copies}` uses bounded LRU eviction without touching `3d/` or `html/` active frames or symlinks; `viewer-3d` and `viewer-html` shut down headless Chrome after idle grace (`--quit` stops immediately).

## Quota and go-to

```sh
herdr-usage [--refresh] [--pretty] [--no-write]                  # quotas per seat as JSON; --no-write writes nothing
herdr-usage launch --account <claude|codex>:<id> -- <cmd> [...]  # run a CLI under that seat
```

- `cmd-shift-u` opens the Agent Usage dialog; the `usage-side` rail in `my-layout` shows the same seats. `stale` = measurement older than 10 minutes.
- `cmd-g` opens the go-to picker: jump to a terminal, ordered by what needs attention; `cmd-p` (shipped picker) is unchanged.

## CPU cap on shared hosts

Usable CPU counts are per login node (the server Herdr terminals run on): lcdd-local 6 of 12 CPUs (`0-5`), lcdd-server and lcdd-ai-master 10 of 24, lcdd-master 10 of 48 (`0-9`). Herdr terminals are kept on that subset. It is a guard, not a sandbox: it covers terminals opened after it is applied, not existing terminals, their tmux servers, or work started from them.
To size workers read `nproc` or `len(os.sched_getaffinity(0))`; never `os.cpu_count()` (it ignores the cap). Source and usage: vault `herdr/cpu-cap/`; `runtimes/herdr-app/bin/herdr-cpu-cap` is the byte-identical copy and is not installed by sync.

## Managed files

All of the above is installed by oh-my-env `setup.sh sync` from
`runtimes/herdr-app/`; edit there, not in the installed copies. Files that
also exist in the vault `herdr/` tree (viewers, xmsg, usage, go-to,
agent-tree) are edited in the vault first and copied here byte-identically.
Per-feature guides, specs and the current handoff: vault `herdr/README.md`.
