---
name: cua-computer-use
description: Drive desktop apps through the cua-driver MCP in the background, without taking the user's mouse, keyboard or focus.
---

# cua-computer-use

For `cua-driver` 0.73.7. Reference with commands, host matrix and evidence:
`~/.oh-my-env/docs/cua-computer-use-manual.md` (sections linked below).

## Before acting

1. Check the host can do GUI work at all:
   [host matrix](~/.oh-my-env/docs/cua-computer-use-manual.md#host-matrix).
2. Run the [preflight](~/.oh-my-env/docs/cua-computer-use-manual.md#preflight):
   `check_permissions` with `prompt` false (pass it explicitly; never true), `health_report`, then `list_windows`
   to get `pid` and `window_id` (macOS and Linux print them differently).

## Loop

Follow the [background loop](~/.oh-my-env/docs/cua-computer-use-manual.md#background-loop):

1. `get_window_state` (`pid`, `window_id`) and pick an `element_token`.
2. Act with `set_value`, `type_text` or `click` on that token. Leave `delivery_mode` at its
   default `"background"`.
3. Check with `verify_state`, or re-read with `get_window_state` `since` `"latest"`.

On macOS, if the window must leave the user's screen, use the
[virtual display](~/.oh-my-env/docs/cua-computer-use-manual.md#virtual-display-macos):
`agent_display` create, `set_window_frame`, work, then `agent_display` remove and list.

## Stop

- Background input refused, or the tree degraded: stop and ask the user.
- Never, without the user's explicit approval in this turn: `delivery_mode` `"foreground"`,
  `foreground_fallback` true, `bring_to_front`, `osascript ... activate`, a focus-taking browser.
- Browser work and cleanup:
  [refusal, browser and recovery](~/.oh-my-env/docs/cua-computer-use-manual.md#refusal-browser-and-recovery).
