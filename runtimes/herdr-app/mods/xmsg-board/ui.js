// Pure GPUI presentation primitives for xmsg-board (acyclic: ui.js -> state.js).

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { HANDOFF_FIELDS, parseStructuredHandoff } from "./state.js";

export function pill(t, id, label, active, onClick, accentColor = null) {
  const fg = active ? (accentColor ?? t.foreground) : t.muted;
  const bg = active ? (accentColor ? accentColor + "24" : t.selected) : t.raised;
  return div()
    .id(id)
    .px(8)
    .py(3)
    .rounded(6)
    .border_1()
    .border_color(active ? (accentColor ?? t.accent) : t.border)
    .bg(bg)
    .text_size(11.5)
    .font_medium()
    .text_color(fg)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(t.foreground))
    .on_click(onClick)
    .child(label);
}

export function badge(t, label, color) {
  return div()
    .px(6)
    .py(1)
    .rounded(5)
    .bg(color + "22")
    .text_size(10.5)
    .font_semibold()
    .text_color(color)
    .child(label);
}

export function actionBtn(t, id, label, onClick, opts = {}) {
  const {
    px = 7,
    py = 2,
    rounded = 5,
    textSize = 11,
    color = t.foreground,
    hoverColor = t.foreground,
    tooltip = null,
  } = opts;
  const el = div()
    .id(id)
    .px(px)
    .py(py)
    .rounded(rounded)
    .border_1()
    .border_color(t.border)
    .bg(t.raised)
    .text_size(textSize)
    .text_color(color)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(hoverColor))
    .on_click(onClick)
    .child(label);
  return tooltip ? el.tooltip(tooltip) : el;
}

export function statusColor(t, status) {
  if (status === "working") return t.working;
  if (status === "blocked") return t.blocked;
  if (status === "done") return t.done;
  if (status === "idle" || status === "live") return t.idle ?? t.ansi2;
  if (status === "offline" || status === "finished") return t.ansi1;
  return t.dim;
}

export function bucketColor(t, bucket) {
  if (bucket === "needs_you") return t.blocked;
  if (bucket === "unread") return t.accent;
  if (bucket === "working") return t.working;
  return t.dim;
}

export function projectStatusColor(t, status) {
  if (status === "paused") return t.blocked;
  if (status === "archived") return t.muted;
  if (status === "missing") return t.ansi1;
  return t.ansi2;
}

export function kindColor(t, kind) {
  if (kind === "handoff") return t.accent;
  if (kind === "question") return t.blocked;
  if (kind === "decision") return t.ansi2;
  if (kind === "answer") return t.ansi4;
  return t.muted;
}

export function handoffInputBox(t, input) {
  if (!input) return null;
  return Input.new(input)
    .flex_1()
    .h(26)
    .px(7)
    .rounded(5)
    .border_1()
    .border_color(t.border)
    .bg(t.background)
    .text_color(t.foreground)
    .text_size(11.5);
}

export function renderMessageBody(t, m, selected) {
  const parsed = parseStructuredHandoff(m.text);
  if (!parsed.structured) {
    const preview = selected ? m.text : m.text.length > 260 ? m.text.slice(0, 260) + "…" : m.text;
    return div().text_size(12).line_height("18px").text_color(t.foreground).child(preview);
  }

  const fieldRows = HANDOFF_FIELDS.filter((k) => Boolean(parsed.fields[k])).map((k) =>
    h_flex()
      .gap(6)
      .items_start()
      .child(
        div()
          .px(5)
          .py(1)
          .rounded(4)
          .bg((k === "needs" ? t.blocked : t.accent) + "22")
          .text_size(10)
          .font_semibold()
          .text_color(k === "needs" ? t.blocked : t.accent)
          .child(k),
      )
      .child(div().flex_1().text_size(11.5).text_color(t.foreground).child(parsed.fields[k])),
  );

  const bodyPreview =
    parsed.body && (selected ? parsed.body : parsed.body.length > 200 ? parsed.body.slice(0, 200) + "…" : parsed.body);

  return v_flex()
    .gap(4)
    .children(fieldRows)
    .when(Boolean(bodyPreview), (el) =>
      el.child(div().pt(2).text_size(11.5).line_height("17px").text_color(t.muted).child(bodyPreview)),
    );
}

export function statCard(t, label, value, color = t.foreground) {
  return v_flex()
    .flex_1()
    .p(10)
    .gap(3)
    .rounded(8)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(div().text_size(11).text_color(t.dim).child(label))
    .child(div().text_size(18).font_semibold().text_color(color).child(String(value)));
}
