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
hc run --bg --name <name> -- <command>    # child of this terminal; for a claude/codex/agy peer use herdr-peer (below)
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
<!-- shared:peer-start -->
- Start a peer from the Main terminal: `herdr-peer --role <role> -- <cli> --model <id> [args]`. It names the peer `<role>_<alias>` from the model (`_2`, `_3` … when taken), records the parent, which gives the tree, and checks the result. Do not pick the name yourself and do not call `hc run` for a peer.
- An `agy` peer always runs with `--dangerously-skip-permissions` (`herdr-peer` adds it): it runs every tool call without asking. Give it only work that is safe to run unattended.
- After exit 1, run `hc ls` before anything else: the peer may already be running.
- The tab is made on the Mac (`command -v herdr-app` succeeds): `herdr-agent-tree` (dry run), then `herdr-agent-tree --apply` (`--main <addr>` to limit). A remote Main stops after `herdr-peer` and asks the user to run `herdr-agent-tree --apply` on the Mac.
- Use `--switch-layout`, `--adopt --only` and `--move-across-spaces` only when asked.
- Never `terminal.park` while the goal is tree and tab: it removes the tab.
<!-- /shared:peer-start -->

Tab commands on the Mac:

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
- The agent cannot see the sidebar; ask the user to confirm what it shows.

## Status reporting (what makes the sidebar right)

Agents report state with OSC 7501 after asking the terminal `OSC 7501;?`.

- agy-cli / claude / codex in a herdr terminal: native, nothing to do.
- Inside tmux (OMS panel main): tmux drops the query, so `herdr-tmux-osc` (tmux hooks
  in `~/.tmux.conf`) pipes each panel main pane, answers the query and relays the
  reports. It covers agents started after the pipe; restart an older agent.
- OMS panel mouse: `client-attached`/`client-session-changed` hooks (tmux index `78`)
  run `herdr-tmux-osc mouse`, which turns on session-local `mouse` only for OMS
  panel sessions that had it unset, and marks them `@oms_panel_mouse_bridge=was-unset`
  (global `mouse`, root bindings and foreign hooks stay as they are).
  Rollback: first run `herdr-tmux-osc uninstall-mouse` while the helper link still
  exists (removes only the owned `[78]` hooks and unsets `mouse` only where the
  bridge set it; never a blanket `set-option -u`), then revert the source commits
  and run `setup.sh sync`, which otherwise reinstalls the hooks (`[77]` stays).
  Full conditions: oh-my-env `README.md`.
- agy-app (Antigravity desktop): `agy-app-herdr` keeps a stand-in terminal named
  `agy-app` fed by agy hooks (`~/.gemini/config/hooks.json`, group `herdr-agy-app`).
  App tool-approval waits show as working (agy has no permission hook).

Check: `hc get <addr>` status, `herdr-app ls` (pane, space), `herdr-app status`.

## Rich Media, HTML & 3D Viewers

Viewers reuse one right `pane.split` per role and accept local paths or remote `<machine>:<path>` (`lcdd-local`, `lcdd-ai-master`, `lcdd-server`).

- **Mac-only commands**: `viewer-image`, `viewer-3d`, `viewer-html`, `viewer-pdf`, `pymol-render`, and `viewer-fetch` run only on the Mac (where `herdr-app` lives). Never invoke them on a remote Linux server.
<!-- shared:remote-viewer -->
- On a remote Linux server, show a file with `herdr-view <file>`; never `viewer-image`, `viewer-3d`, `viewer-html` or `viewer-pdf`, which are Mac only.
- `herdr-view` asks the Mac to open the file next to that terminal and prints a Cmd-clickable path (`--print` only prints).
- A PDF has no Cmd-click handler: run `herdr-view` again to retry.
<!-- /shared:remote-viewer -->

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

<!-- shared:cpu-cap -->
- Compute started from a Herdr terminal on a shared server is capped: 6 CPUs on lcdd-local, 10 on lcdd-server, lcdd-ai-master and lcdd-master.
- Size workers from `nproc` or `len(os.sched_getaffinity(0))`, never `os.cpu_count()` (it ignores the cap and reports the whole host).
- It is a guard, not a sandbox: terminals older than the cap, running tmux servers and plain `ssh` sessions are outside it. Do not call it an absolute limit.
<!-- /shared:cpu-cap -->

Per login node: lcdd-local 6 of 12 CPUs (`0-5`), lcdd-server and lcdd-ai-master 10 of 24, lcdd-master 10 of 48 (`0-9`).
Source and usage: vault `herdr/docs/guide/cpu-cap.md`; `runtimes/herdr-app/bin/herdr-cpu-cap` is the byte-identical copy and is not installed by sync.

## Managed files

All of the above is installed by oh-my-env `setup.sh sync` from `runtimes/herdr-app/`.
Files that also exist in the vault `herdr/` tree (viewers, xmsg, usage, go-to,
agent-tree) follow the rule below; files only in oh-my-env are edited there.

<!-- shared:deploy-parity -->
- Edit the source in vault `herdr/`, copy it byte-identical into oh-my-env `runtimes/herdr-app/`, and check with `cmp`.
- Never edit an installed copy (`~/.local/bin`, `~/.config/herdr-app`).
- `setup.sh sync` installs on one machine; each run and each remote write needs the user's approval.
<!-- /shared:deploy-parity -->

Per-feature guides, specs and the current handoff: vault `herdr/README.md`.
