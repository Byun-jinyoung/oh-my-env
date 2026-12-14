# cua-driver computer-use manual (oh-my-env)

Pinned to `cua-driver` 0.73.7, verified 2026-12-14 against the live MCP `tools/list`
(macOS 63 tools, Linux X11 66 tools; names and arguments in
`tests/fixtures/cua-driver-0.73.7-tools.txt`) and `cua-driver --help`.
Policy: `runtimes/claude/rules/cua-computer-use.md`. Procedure: skill `cua-computer-use`.
For driver-bundled detail call `get_guide` with `topic` `overview`, `drag`, `browser`,
`permissions`, `batching` or `menus`; this manual adds only our hosts and policy.

## Host matrix

| Host | cua-driver MCP | GUI |
|---|---|---|
| Mac | wired by sync | Accessibility and Screen Recording granted; `agent_display` available |
| lcdd-local | wired by sync | Linux X11 session on `DISPLAY=:1`; no `agent_display` |
| lcdd-server | wired by sync | no X11 or Wayland login session: GUI tools have no target |
| lcdd-master, lcdd-ai-master | not wired (sync excludes them by hostname) | none |

Telemetry is disabled (persisted) on Mac, lcdd-local and lcdd-server: `cua-driver telemetry status`.
The entry runs `cua-driver mcp`, which talks to one per-user daemon; on Linux the
daemon was not running before the first MCP call, and `cua-driver status` reports it.

## Preflight

1. Permissions (macOS): `check_permissions` with `prompt` passed explicitly as false (its tool text
   says it prompts by default, its schema says false), or `cua-driver permissions status`. Neither asks the user for anything. Never pass `prompt` true:
   a missing grant is the user's to give (`cua-driver permissions grant`).
2. Diagnostics: `health_report` (one call, end to end).
3. Find the target: `list_windows` (no `pid`: normal windows and modal panels; with `pid`: every layer;
   `on_screen_only` narrows). The text output differs by OS:
   - macOS: `- <App> (pid 671) "<title>" [window_id: 487]`
   - Linux: `window_id=88080388 pid=3420653 "<title>" 2560x1408+0+32 app=<App>`
4. Need an app that is not running? macOS `launch_app` starts it without bringing it to the front.

## Background loop

1. `get_window_state` with `pid` and `window_id`. Each tree row `[N]` is addressed by the
   `element_token` `<snapshot_id>:N`. Narrow big trees with `query` or `max_elements`.
   A new snapshot of the same window stales the old tokens.
2. Act on an `element_token`: `set_value` for fields, `type_text` for text insertion, `click`,
   `press_key`, `invoke_menu` for menu paths. `delivery_mode` defaults to `"background"`; leave it.
3. Check: `verify_state` (`pid`, `window_id`, `expect` with one to eight predicates), or re-read with
   `get_window_state` `since` `"latest"` to get only the changed rows.
4. Several actions: `run_steps` (stops at the first failure; `observe` returns the change).
   Keep its `foreground_fallback` false (the default).

Screenshots are for looking and checking (`get_window_state` `include_accessibility_tree` false,
or `zoom`); act on tokens, and use pixel `x`/`y` only for elements missing from the tree.

## Virtual display (macOS)

Use it when background input is not enough or the window must leave the user's screen.
`agent_display` exists only on macOS and needs no TCC permission.

1. `agent_display` `action` `"create"` with `width` and `height`; it returns a `display_id` and the
   target area `x`, `y`, `width`, `height`.
2. `set_window_frame` with `pid`, `window_id` and that area (the driver reads the frame back).
3. Work with the background loop; screenshots there are 1:1, not Retina.
4. `agent_display` `action` `"remove"` with the `display_id`, then `action` `"list"` to confirm none
   remain. A display is also removed when its owning session ends or idles out, or the daemon exits.

## Refusal, browser and recovery

- Refusal: when a step is refused because the target ignores background input (Electron,
  LibreOffice and similar toolkits), or `get_window_state` reports a degraded_reason, stop and
  ask the user. The driver's own escalation goes token, background pixel, foreground; our policy
  stops before foreground.
- Never without the user's explicit approval in the current turn: `delivery_mode` `"foreground"`,
  `foreground_fallback` true, `bring_to_front`, `osascript ... activate`, or a launched browser
  that takes focus.
- Browser: `browser_prepare` attaches the browser tools (`allow_launch` defaults to false;
  `strategy` `{"kind":"existing_profile"}` attaches to the user's running browser). Read
  `get_guide` `topic` `"browser"` first.
- Recovery: `end_session` ends one session and runs its cleanup; `cua-driver revoke --all` stops
  and revokes every live session (deny-only). Neither changes macOS TCC grants, which stay in
  System Settings.
