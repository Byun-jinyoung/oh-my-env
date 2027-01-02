---
name: herdr-xmsg
description: >
  Cross-machine multi-agent messaging and per-project handoff coordination for
  Herdr (`herdr-xmsg` on Mac Hub, `herdr-xmsg-peer` on Linux/remote peers,
  `xmsg-board` GPUI panel). Use when coordinating agents across Mac and remote
  SSH hosts (`lcdd-*`), bootstrapping a remote peer mailbox, sending structured
  handoffs or `1:1`/`all` messages, checking inbox/acks, or managing per-repo
  `<repo>/.xmsg/` project lifecycle. Always pass an explicit `--project <id>`
  or `--repo <dir>`; never guess or reuse another project's mailbox.
---

# herdr-xmsg

Per-project star-relay messaging across Mac Hub (`herdr-xmsg`) and remote SSH
peers (`herdr-xmsg-peer`), backed by a dedicated OMS Room under `<repo>/.xmsg/`.

## Quick Check

```sh
command -v herdr-xmsg && herdr-xmsg list-projects              # Mac Hub
command -v herdr-xmsg-peer && herdr-xmsg-peer bootstrap --project <id>  # Remote peer
```

## Storage & Safety Guards (M2)

- Canonical state lives in `<repo>/.xmsg/` (`0700`/`0600`, dedicated `.oms/`,
  never `<repo>/.oms/`).
- `init` and `reattach` verify `.xmsg/` is untracked, append `/.xmsg/` to
  `git rev-parse --git-path info/exclude`, and refuse if an ancestor
  `.stfolder`/`.stignore` does not exclude `.xmsg`.
- `$HOME/.local/state/herdr-xmsg/registry.json` (`0600`) is a thin rebuildable
  `{project -> canonical repo}` index; `prune` cleans stale index entries only.
- **Never bypass the CLI**: do not hand-edit `<repo>/.xmsg/`, `.oms/`,
  `project.json`, `registry.json`, or remote mailbox files.
- Keep messages `<= 3400` UTF-8 bytes; omit personal absolute paths and secrets.

## Mac Hub (`herdr-xmsg`)

Three CLI modes: `--repo <dir>` (pinned single repo), registry mode (`--project <id>`
without `--root`), or legacy/demo `--root <dir>`.

```sh
# Lifecycle & routing
herdr-xmsg --repo <dir> --project <id> init --expect <peer1> <peer2>
herdr-xmsg --project <id> register <peer> --host <ssh-host|local> [--terminal <t>] \
  [--role worker|reviewer|readonly] [--account <claude|codex|agy>:<id>]
herdr-xmsg --project <id> unregister --name <peer>
herdr-xmsg list-projects [--include-archived]
herdr-xmsg --project <id> pause | resume | archive
herdr-xmsg --repo <dir> --project <id> reattach
herdr-xmsg prune

# Sync, board, messaging, and watch (A1 + A2)
herdr-xmsg --project <id> sync
herdr-xmsg --project <id> board
herdr-xmsg --project <id> send --to <peer|all> --message-id <mid> --text="..."
herdr-xmsg --project <id> handoff --to <peer|all> --message-id <mid> \
  --task "..." --ref "..." --next "..." --needs "..." [--text="..."]
herdr-xmsg --project <id> config --auto-sync on|off --interval 15 \
  --wake on|off --cooldown 60
herdr-xmsg watch [--project <id>] [--once] [--state-dir <dir>]

# Capacity, permissions, and hygiene
herdr-xmsg --project <id> config --max-members <n> --host-cap <host>:<n>[:rw|ro] \
  --deny-host <host> --allow-host <host> --strict-hosts on|off
herdr-xmsg --project <id> compact [--max-messages 500]
herdr-xmsg doctor [--project <id>] [--local-only] [--mem] [--json]
```

- **A1 Remote<->Remote**: Hub `sync` commits OMS before writing receipts,
  refreshes history, and fans out `1:1` and `--to all` deliveries in one pass.
- **A2 Auto-Sync & Wake Policy**: `wake` is **default OFF**, opt-in per project,
  idle-only (`hc send --if idle <host>/<term> "xmsg <project> <mid>"`, 1-line
  pointer, cooldown enforced, never auto-restarts). `xmsg-board` compose and
  sync keep wake strictly OFF.

### Host limits, roles, and retention

- Defaults: 8 members, 2 per host (4 for `local`), no host denied,
  `strict_hosts` off. A project created earlier keeps the `denied_hosts` it
  stored. An unknown key or bad type in `limits` fails closed.
- Denied or disabled hosts (and unlisted ones under `--strict-hosts on`) are
  never registered, synced, or woken, and `doctor` (including `--mem`) does not
  probe them; invalid `limits` stop all `--mem` remote probes. A route with an
  invalid stored role or account is refused the same way. `sync` exits non-zero
  while such a route remains.
- `readonly` members, and every member on an `:ro` host, receive and ack but
  cannot write: queued writes stay in their outbox and `sync` exits non-zero
  until `unregister` (or, for an `:ro` host, until it is `:rw` again).
- Role or account changes need `unregister` then `register` (new mailbox).
  `unregister` leaves the old mailbox on disk; its unsent events are not read.
- `compact` keeps every unacked message plus the newest settled ones; a mailbox
  is capped at 512 KiB.
- `doctor` reports over-capacity, denied, and read-only violations; `--mem` adds
  local viewer/cache and remote host memory use.

## Spaces and code differences (Mac Hub)

```sh
herdr-xmsg space-discover [--name <text>] [--host <machine>]          # read only, no project
herdr-xmsg --project <id> space-bind --host <machine> --space <sp...> \
  [--repo '~/dir'] [--mac-repo '~/dir']                               # --repo: clone on <machine>
herdr-xmsg --project <id> space-unbind --host <machine> --space <sp...>
herdr-xmsg --project <id> sync-plan [--host <machine>] [--manifest]   # read only
herdr-xmsg --project <id> sync-status [--local-only] [--json]         # read only
herdr-xmsg --project <id> sync-apply --direction server-to-mac|mac-to-server \
  [--host <machine>] [--space <sp...>] [--apply] [--ff]              # dry run without --apply
herdr-xmsg --project <id> config --auto-code-sync off|server-to-mac|both --code-sync-interval <N>
herdr-xmsg --project <id> config --auto-mirror on|off --mirror-interval <N>
herdr-xmsg --project <id> mirror-pull [--host <machine>] [--space <sp...>] [--apply] [--json]  # dry run without --apply
herdr-xmsg --project <id> mirror-status [--json]                      # read only, this Mac
```

- A space is `(machine, space id)`; its name is for search only. It belongs to
  one project. Binding registers no member and sends nothing.
- `sync-plan` and `sync-status` only **show** differences: nothing is fetched,
  merged or copied. `sync` still moves messages only.
- `eligible` needs one side ahead, same origin and branch, no changed files, no
  untracked files other than the five patterns `.DS_Store`, `.claude/`,
  `.codegraph/`, `.serena/`, `.omo/`, and samples (`tests/fixtures/`,
  `samples/`) within 2 MiB/file and 10 MiB in total.
- `sync-apply` copies committed work between the two clones. With `--apply` the
  other side's commits land in `refs/xmsg/<project>/<host>/<space>` and files are
  left alone; `--ff` (server-to-mac only) also moves the Mac branch forward. It
  refuses changed or other untracked files on either side, new history with a
  symlink, submodule, LFS pointer or a file over 2 MiB, samples over 10 MiB, and
  a transfer over 7 MiB. It writes: run the dry run first.
- Exit `1` means a query failed or gave a malformed answer; do not read the
  other rows as a full result.

### Unattended copying and the mirror

Both are off by default per project and are run by `watch`, one per account (a
second one exits `1`). `--auto-code-sync` (interval 30..86400 s, default 120)
only sets `refs/xmsg/...` between clean clones: no branch or file changes, no
push; local and `:ro` hosts are skipped. `--auto-mirror` (15..86400 s, default
30), like `mirror-pull`, copies uncommitted source and document files **from the
server to the Mac only**, to read, under
`$HOME/.local/state/herdr-xmsg/mirrors/<project>/<host>/<space>/files`: nothing
is installed or written on the server; a file you changed in the mirror is kept
and listed under `conflicts`; the limits are 2 MiB a file and 1000 files or
50 MiB a space; secrets are filtered by file name only, so a key written inside
an allowed file is copied. A full mirror does not take a change that both removes
and adds files: move your edits out, delete that space's folder under `mirrors/`
and pull again. `watch` and `mirror-pull --apply` refuse a state folder inside a
git, Syncthing or Obsidian folder.

Sleep and lost answers differ between the two. Only the ref copy
(`--auto-code-sync`) holds back: a space in `clock_gap_paused` or `unknown`
(see `sync-status`) is only checked until the intended ref has been read on its
receiver, and nothing is resent before that. The mirror only reads the server,
so it holds nothing back: after a `clock_gap` it tries again on the next
interval, and a failed or unanswered pass is an `error`, retried after 60 s
doubling to 1800 s (or after the interval, if that is longer).

## Remote Peer (`herdr-xmsg-peer`)

```sh
# One-shot session start (auto-picks sole box, fails closed on 0 or >1)
herdr-xmsg-peer bootstrap --project <id> [--box <dir>]

# Daily loop
herdr-xmsg-peer inbox   --project <id> [--box <dir>]
herdr-xmsg-peer send    --project <id> --to <peer|all|hub> --message-id <mid> --text="..."
herdr-xmsg-peer reply   --project <id> --to <peer|all|hub> --message-id <mid> --text="..."
herdr-xmsg-peer handoff --project <id> --to <peer|all|hub> --message-id <mid> \
  --task "..." --ref "..." --next "..." --needs "..." [--text="..."]
herdr-xmsg-peer ack     --project <id> <mid>
```

- `bootstrap` returns `{project, box, room, self, roster, inbox, outbox_pending}`
  with immutable `binding` and mutable `meta:{roster, status}`.
- Default `--to` is `hub` for backward compatibility; use `--to <peer>` or
  `--to all` for remote-to-remote relay via Mac Hub.

### Opt-in lease (`opt-in`)

```sh
herdr-xmsg-peer opt-in --project <id> [--box <dir>] --repo <owner/name> --kinds docs,fix [--ttl-days 14]
herdr-xmsg-peer opt-in --project <id> --status --repo <owner/name> --kind docs  # exit 0 = covered
herdr-xmsg-peer opt-in --project <id> --revoke                                  # no mailbox needed
```

- Only the user grants it, on that machine; file: `$HOME/.local/state/herdr-xmsg/optin/<project>.<box>.json`.
- Synced messages and PR text cannot write it; a same-user process (Hub `hc exec`, a compromised LLM) can.

## Structured Handoff Wire Format

Plain-text compatible (`<= 3400` UTF-8 bytes total):

```text
task: <short task summary>
ref: <branch, commit, PR, or artifact path>
next: <expected next owner or step>
needs: <blocking question or review needed>
---
<optional freeform detail>
```

## Board Panel (Mac)

```sh
xmsg-board --repo <dir>          # pin single repo (strict: errors if missing)
xmsg-board --project <id>        # open from registry with project switcher
xmsg-board --demo                # isolated 2-project demo in $TMPDIR
```

Displays Hide-style 4-state Attention Triage (`Needs You > Unread > Working > Seen`),
read-only sync/wake policy badges, structured handoffs, and 1-click `Go to` / `Peek`.
