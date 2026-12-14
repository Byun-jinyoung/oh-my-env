# Background computer use (oh-my-env)

Applies to desktop/GUI automation. Never take the user's mouse, keyboard or foreground focus.

- When the `cua-driver` MCP is available, use it with `delivery_mode="background"` (its default). Prefer `element_token` targets from `get_window_state`; they move no cursor or focus.
- On macOS, when background input is unsupported or an isolated canvas is needed, use `agent_display` (a virtual display), move the window onto it with `set_window_frame`, and remove the display when done.
- Without explicit user approval in the current turn, never use `delivery_mode="foreground"`, `bring_to_front`, `osascript ... activate`, a headed browser that takes focus, or built-in foreground `computer_*` takeover tools.
- If a target widget or modal rejects background delivery, stop and ask the user before requesting foreground control.
- Procedure: skill `cua-computer-use`; reference: `~/.oh-my-env/docs/cua-computer-use-manual.md`.
