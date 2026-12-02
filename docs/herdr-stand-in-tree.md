# agy-app Stand-in Tree Failure Analysis & Prevention

## 1. Symptom & Timeline

- **Symptom**: Seven Boltz-MRR sub-terminals on `lcdd-local` (`t13g`, `t13h`, `t13j`, `t13k`, `t13m`, `t13n`, `t13p`) unravelled into un-nested top-level sidebar rows in Herdr.
- **Structure**: All seven sub-terminals have core `parent = lcdd-local/t135` (`mrr-main-ide`, now a bash shell; the real MRR main runs in the Antigravity desktop app). `lcdd-local/t135` carried a manually set label `herdr.stand=t13f` pointing to the remote `agy-app` stand-in (`agy-app-herdr serve`).
- **Timeline**:
  1. `2026-11-28 ~15:33-15:57`: `lcdd-local` rebooted (`herdr-core` started at `15:34`). At `15:57:18`, `agy-app-herdr up` on `lcdd-local` replaced `t12z` with `t13f` (no local `herdr-app`, so no tab). The tree worked only after `t13f` was also manually kept as tab `agy-app` in the Boltz-MRR space (`keep: true`).
  2. `2026-11-29 ~14:11`: Mac rebooted (no local `agy-app-herdr serve` PID).
  3. `2026-11-29 16:48:06`: Mac `agy-app-herdr up` logged `up: lcdd-local/t13f has no serve; replacing` (`~/.local/state/agy-app-herdr/log:7-9`), killed and removed remote `lcdd-local/t13f`, and started local `t7b`.
  4. `2026-11-29 16:50:17`: `lcdd-local` `agy-app-herdr up` started `t13w` with no `"replacing"` line (because `t13f` had already been removed by Mac) and no tab (`herdr-app unavailable, no tab`).
  5. `my-agents` dropped the `herdr.stand` mapping because `t13f` no longer existed (and `t13w` had no pane), un-nesting all seven MRR sub-terminals.
  6. **Temporary fix (superseded in rollout)**: `hc label lcdd-local/t135 herdr.stand=t13w` plus keeping `lcdd-local/t13w` as tab `agy-app` in the Boltz-MRR space — later superseded by `herdr.stand=name:agy-app` after PR #15 merged (`0f850ba`); user visually confirmed the sidebar on `2026-12-02` (see Section 5).

## 2. Verified Root Causes (Facts vs Inferences)

### H2: Cross-machine deletion by Mac `agy-app-herdr up` `[FACT]`
Two distinct paths in `runtimes/herdr-app/bin/agy-app-herdr` operate on remote `machine/...` addresses without filtering to local addresses (`'/' not in addr`):
1. **Live stand-in replacement path**:
   - `find()` (`runtimes/herdr-app/bin/agy-app-herdr:206-211`) scans `hc ls --json` for `name == 'agy-app'` and `state == 'live'`, matching remote `lcdd-local/t13f`.
   - `serving()` (`runtimes/herdr-app/bin/agy-app-herdr:135-141`) reads only the local `~/.local/state/agy-app-herdr/pid` file.
   - When Mac had no local `serve` PID (`serving() == False`), `up()` (`runtimes/herdr-app/bin/agy-app-herdr:237-243`) ran `hc kill lcdd-local/t13f` and `hc rm lcdd-local/t13f`.
2. **Non-live cleanup path**:
   - `up()` (`runtimes/herdr-app/bin/agy-app-herdr:245-248`) also iterates every non-live `agy-app` record in `hc ls --json` and runs `hc rm` without excluding remote addresses.

### H3: Stand-in address churn on reboot / core restart `[FACT + bounded INFERENCE]`
- Kept terminal panes have `keep: true` (`~/.config/herdr-app/AGENTS.md:139-142,149-150`); after a core crash or reboot, core recovers the terminal as a shell at the same address and never re-runs the original command.
- The next `agy-app-herdr up` sees local `serving() == False`, replaces the terminal, and allocates a new address (observed on `lcdd-local`: `t12z -> t13f` on `2026-11-28 15:57:18`), breaking any address-valued `herdr.stand` label.

### H4: Pane-less remote stand-in `[FACT]`
- Remote hosts lack `herdr-app`, so `up()` logs `herdr-app unavailable, no tab` (`runtimes/herdr-app/bin/agy-app-herdr:262-266`) and leaves the remote stand-in without a pane.
- `runtimes/herdr-app/mods/my-agents/main.js:49-50,244-245,266-273,290-293` build `this.listed` solely from `agents()` (which omits pane-less terminals) and require `this.listed.has(to)` for both `herdr.stand` mapping and sub-agent nesting.

## 3. Rejected Hypotheses, Residual Unknowns & Excluded Scope

- **H1 (prior PTY `SIGHUP` death of `t13f`) — not needed**: Mac H2 is sufficient on its own.
  - `[FACT]` Live `hc get lcdd-local/t13w --json` reports `"keep": true` (adopting a terminal as a tab via `terminal.keep` sets `keep: true`, `~/.config/herdr-app/AGENTS.md:139,149-150`), correcting an earlier `keep: false` assumption for kept stand-ins.
  - `[FACT]` Under `keep: true`, ordinary program exit closes the terminal (`AGENTS.md:138,142`), whereas core loss or signal death (`hc --help` `keep`) recovers into a live shell.
  - `[INFERENCE]` Because no `lcdd-local` core restart occurred between `2026-11-28 15:57` and `2026-11-29 16:48` and `lcdd-local` logged no `"replacing"` line before `16:50:17`, `t13f`'s `serve` was most likely still running until Mac killed it at `16:48:06`.
- **Residual unknowns**:
  1. A silent signal death of `t13f` during an idle gap with zero hooks prior to `2026-11-29 16:48:06` cannot be ruled out from logs (the removed terminal record is gone).
  2. The exact caller that invoked `up` on `lcdd-local` at `2026-11-28 15:57:18` is unknown.
- **Excluded scope**: offline `agy-app` reproduction, memory/inotify issues, unrelated spaces, OMS source, shipped Herdr mods/layouts, restarting live sessions.

## 4. Agreed End Conditions & L2 Decision Record (3/3 Consensus)

- **Agreed end conditions**:
  - `E1`: Primary evidence explains `t13f` replacement/deletion (superseding the earlier prior-death premise), `t13w` risk, and current un-nesting (facts vs inferences labeled).
  - `E2`: L2 3-way consensus covers stand-in replacement/deletion (H2), address churn (H3), and pane-less remote stand-ins (H4) within hard constraints.
  - `E3`: Scoped fix and tests in `oh-my-env` on a feature branch (one drafts, one reviews; no default-branch commit), checks green.
  - `E4'`: Feature-branch PR opened (no merge) with `docs/` analysis/design/fix records; post-merge sync to Mac + `lcdd-local`, local graph refresh (`graft`, `graphify`, `oms graph project` — all git-ignored local indexes scoped strictly to `oh-my-env`, never the vault) on `master` after merge + pull per 3/3 decision (`main-e4-decision`), L5 docs final pass, and user visual confirmation of the Boltz-MRR sidebar.
  - `E5'`: Regression tests cover (a) H2 — local `up()` never matches, `hc kill`s, or `hc rm`s any remote `machine/...` address (`find()` and non-live cleanup), and (b) the L2-chosen mechanisms for H3 and H4; `herdr-app check` passes when `my-agents` is modified.
  - `L1-1` (CLOSED), `L1-2'` (temp-fix risk + user sidebar confirmation), `L1-3` (Known/Unknown/Needs-Verification/Excluded classified).
- **H2 decision**: Enforce a local-address predicate (`'/' not in addr`) right before every `hc kill` and `hc rm` in both `find()` (`agy-app-herdr:206-211` -> `:238-243`) and non-live cleanup (`:245-248`), with regression tests for both paths plus local replacement compatibility.
- **H3 decision**: Extract pure resolver logic into `runtimes/herdr-app/mods/my-agents/stand.js`, imported by `main.js` and deployed by `lib/sync/agent-clis.sh:241` (asserted in `tests/smoke-refactor.sh`):
  - Unprefixed `herdr.stand=<addr>` retains legacy exact-address semantics.
  - `herdr.stand=name:<name>` matches only a single (`matches.length === 1`) same-machine, live, non-ended, root (`!k.parent`) terminal with `k.name === <name>`; `0` or `>1` matches fail closed (no stand-in). `rawParent()`/`herdr.parent` in the stand loop is deferred.
  - `stand.js` returns structured diagnostics; `main.js` emits an immediate deduplicated `notify({ level: "warning" })` on `>1` ambiguity and malformed empty `name:` (`invalid`), guarded by `!checking()`. Under H4, reviewer-accepted persistent `0`-match `name:` labels emit one deduplicated warning after a bounded 30s grace period (`MISSING_STAND_GRACE_MS = 30000`, cleared on resolution), and unplaceable pane-less stand-ins emit an immediate deduplicated `no_space` warning.
  - Post-merge rollout relabel applied on `lcdd-local/t135`: `hc label lcdd-local/t135 herdr.stand=name:agy-app` (see Section 5).
- **H4 — Status: user approved tree-only self-heal (2026-11-30); automatic tab recreation out of scope**:
  - User confirmed that after churn the sidebar tree recovers automatically, the 7 sub-agents keep their own tabs, the `agy-app` stand-in row appears without a tab and opens via `terminal.peek`, and the `mods/spaces` status dot reflects only the 7 kept sub-agents (automatic tab recreation is out of scope).
  - Implemented in `runtimes/herdr-app/mods/my-agents/stand.js` and `main.js`: synthesize one pane-less virtual root row in `list` + `this.listed`, keep a separate `paneBacked` set so `pane.focus` vs `terminal.peek` and `setAgentOrder` behave accurately, enforce fail-closed explicit `herdr.stand` labels (no same-tab fallback when explicit label fails), derive space from the labelled parent's pane with first pane-backed child fallback (failing closed with `no_space` rather than fabricating a space ID), keep Grouped space headers unsplit, and defer `rawParent()`.

## 5. Rollout record

- **PR merge (`2026-12-01`)**: User approved merge; PR #15 squash-merged to `master` as `0f850ba` (`fix: keep agy-app stand-in tree across remote churn (#15)`).
- **Mac sync (run by `main-claude`)**:
  - `~/.oh-my-env` fast-forwarded to `0f850ba`.
  - Installed `~/.config/herdr-app/mods/my-agents/main.js` was byte-identical to pre-PR `master` (no local edits), so `main.js`, `stand.js`, and `mod.json` were copied to `~/.config/herdr-app/mods/my-agents/` (`cmp` OK); `herdr-app check` passed; `herdr-app status` reports `layout=my-layout`.
  - Only the mod-copy step of `sync_herdr_app` (`lib/sync/agent-clis.sh:240-242`) was run because `sync_herdr_app` also merges `~/.gemini/config/hooks.json` (`lib/sync/agent-clis.sh:250-274`), and `~/.gemini` edits require user approval (unchanged by PR #15).
  - `~/.local/bin/agy-app-herdr` is a symlink to the repo binary on both Mac and `lcdd-local`.
- **`lcdd-local` sync (run by `main-claude`)**:
  - `~/.oh-my-env` fast-forwarded `1806789 -> 0f850ba`; `tests/test_agy_app_herdr.py` passed on `lcdd-local`.
- **Relabel & live resolver check (run by `main-claude`)**:
  - Applied `hc label lcdd-local/t135 herdr.stand=name:agy-app`, superseding temporary `herdr.stand=t13w`; `hc get lcdd-local/t135 --json` confirms the label.
  - Running `stand.js` `resolveStandLabel` over live `hc ls --json` returned `{ target: "lcdd-local/t13w", diagnostic: null }`; `lcdd-local/t135` has 7 live children.
- **Local graph refresh on `master` `0f850ba` (L5, run by `main-claude`, scoped strictly to `~/.oh-my-env`)**:
  - `graft build` (46/46 files), `graphify update` (code graph), and `oms graph project build` (`files=167`, `nodes=833`, `edges=3154`; `resolveStandLabel` indexed at `stand.js:35`); `git status` clean.
  - All four index paths (`.code-review-graph/`, `graphify-out/`, `/graft/`, `.codegraph`) are git-ignored local caches (`.gitignore:6,7,46`, `.git/info/exclude:7`) refreshed post-merge per `main-e4-decision`.
- **Docs PR merge (`2026-12-02`, run by `main-claude`)**:
  - User approved merge; PR #16 squash-merged to `master` as `116fab5` (`docs: record stand-in rollout and herdr.stand rule (#16)`), and Mac `~/.oh-my-env` fast-forwarded to `116fab5`.
- **User verification (`2026-12-02`, `L1-2'` CLOSED)**:
  - User visually confirmed the Boltz-MRR sidebar (screenshot): `agy-app` appears as a top-level row with the 7 `mrr-*` children nested under it and no top-level duplicates; clicking `agy-app` opened its screen.
  - `herdr-app ls` (checked by `main-claude`) shows `lcdd-local/t13w` currently has a pane (tab `agy-app` in space `Boltz-MRR`, kept during the earlier temporary fix), so the live click took the `pane.focus` path rather than `terminal.peek`.
  - The pane-less `terminal.peek` path was **not** exercised live; it is covered only by unit tests (`tests/test-my-agents-stand.mjs`).
