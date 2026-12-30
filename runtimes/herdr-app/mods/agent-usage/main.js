// Lean 5-seat Agent Usage mod for Herdr (sidebar 3-row glance + Cmd+Shift+U 640px dialog).
// Leak-free: checking() guard, close() lifecycle flag, single-flight, and visible-only 120s poll.

import { View, div, image } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, closeOverlay, exec, home, layout, props, run, setShared, shared, theme, window } from "herdr";
import {
  CLAIM_TTL_MS,
  EXEC_TIMEOUT_MS,
  POLL_MS,
  buildDialogRows,
  buildSidebarRows,
  parseUsageSnapshot,
  resolveUsageBin,
  shouldRefresh,
  shouldTick,
} from "./state.js";

function findNode(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = findNode(child, id);
    if (found) return found;
  }
  return null;
}

const isNarrowSidebar = () => (findNode(layout(), "sidebar")?.size?.px ?? Infinity) < 160;

// 4-tier scale on the share left: green (>=50%) -> yellow (26-49%) -> orange (11-25%) -> red (<=10%).
function riskColor(t, level) {
  if (level === "critical") return "#f87171";
  if (level === "warn") return "#fb923c";
  if (level === "mid") return "#facc15";
  if (level === "ok") return "#4ade80";
  return t.dim;
}

// Digits and nicknames line up only in a monospace face.
const monoFont = (cx) => cx?.theme?.()?.typography?.mono || "Menlo";

function agentIcon(src, size = 14) {
  return src ? image(src).w(size).h(size).flex_none() : null;
}

export default class AgentUsage extends View {
  init(_props, cx) {
    const p = props() ?? {};
    this.role = p.role === "side" ? "side" : "dialog";
    this.overlay = p.overlay ?? null;
    this.closed = false;
    this.inFlight = false;
    this.error = null;
    this.lastPollAt = 0;
    this.lastRenderAt = Date.now();

    if (checking()) return;

    const existing = shared("usage.snapshot");
    if (!existing || this.role === "dialog") {
      this.refresh(cx, false);
    }
    cx.timer.every(POLL_MS, (cx) => {
      if (this.closed || !shouldTick({ now: Date.now(), windowVisible: window()?.visible, lastRenderAt: this.lastRenderAt })) return;
      this.refresh(cx, false);
    });
  }

  close() {
    this.closed = true;
  }

  async refresh(cx, force = false) {
    if (this.closed || this.inFlight) return;
    // layout.toggle hides only the node; the window stays visible, so the node flag is what stops a side block.
    if (this.role === "side" && findNode(layout(), "usage-side")?.hidden) return;
    const now = Date.now();
    if (!shouldRefresh({ now, force, claim: shared("usage.claim"), snapshotAt: shared("usage.snapshot")?.at })) return;
    // One collection at a time across views: claim before the first await, release only our own claim.
    const token = `${now}-${Math.random().toString(36).slice(2, 8)}`;
    setShared("usage.claim", { id: token, t: now });
    this.inFlight = true;
    this.lastPollAt = now;
    let execDone = false;
    let timerFailed = false;
    try {
      cx?.notify();
      const bin = resolveUsageBin(home(), shared("usage.bin"));
      const args = force ? ["--refresh"] : [];
      // race abandons a stuck exec, it does not cancel it (exec has no cancel API); its late answer is ignored. The exec's own
      // 16 s timeout normally ends it before the 18 s claim expires; if that fails, a twin run overlaps harmlessly (atomic writes).
      const deadline = cx.sleep(CLAIM_TTL_MS).then(() => null, (e) => { timerFailed = true; throw e; });
      const run = exec(bin, args, { timeout: EXEC_TIMEOUT_MS }).finally(() => { execDone = true; });
      const res = await Promise.race([run, deadline]);
      if (this.closed) return;
      if (!res) throw new Error("herdr-usage timed out");
      if (res.code !== 0) {
        throw new Error((res.stderr || res.stdout || `herdr-usage exited ${res.code}`).trim());
      }
      const snap = parseUsageSnapshot(res.stdout);
      this.error = null;
      if (shared("usage.claim")?.id === token && !((shared("usage.snapshot")?.at ?? 0) > snap.at)) setShared("usage.snapshot", snap);
    } catch (e) {
      if (!this.closed) this.error = String(e?.message ?? e).slice(0, 140);
    } finally {
      this.inFlight = false;
      // A deadline timer that failed early leaves the exec running: keep the claim, it expires by TTL.
      if (shared("usage.claim")?.id === token && (execDone || !timerFailed)) setShared("usage.claim", null);
      if (!this.closed) cx?.notify();
    }
  }

  renderSidebar(cx, t, snap, now) {
    const rows = buildSidebarRows(snap, now);
    const narrow = isNarrowSidebar();
    if (narrow) {
      return v_flex()
        .id("usage-side-rail")
        .size_full()
        .px(4)
        .py(4)
        .gap(2)
        .justify_center()
        .bg(t.chrome)
        .border_b(1)
        .border_color(t.border)
        .cursor_pointer()
        .hover((s) => s.bg(t.hover))
        .on_click(() => run("mod.open", { name: "agent-usage" }))
        .children(
          rows.map((r) =>
            h_flex()
              .items_center()
              .justify_center()
              .gap(3)
              .when(Boolean(r.icon), (el) => el.child(agentIcon(r.icon, 12)))
              .child(
                div()
                  .text_size(10)
                  .truncate()
                  .text_color(r.left != null ? riskColor(t, r.level) : t.dim)
                  .child(r.railValue),
              ),
          ),
        );
    }

    const mono = monoFont(cx);
    // Fixed slots keep the three rows in columns, also when a value is empty. A name sits against its own value and a
    // rule parts the two seats, so one seat's share never reads as the next seat's. 38 px holds "100%!*".
    const slot = (width, text, color) => div().w(width).flex_none().font_family(mono).text_size(10.5).text_color(color).child(text);

    return v_flex()
      .id("usage-side-box")
      .size_full()
      .px(10)
      .py(5)
      .gap(3)
      .justify_center()
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover))
      .on_click(() => run("mod.open", { name: "agent-usage" }))
      .children(
        rows.map((r) =>
          h_flex()
            .id(`usage-row-${r.id}`)
            .h(19)
            .gap(7)
            .items_center()
            .when(Boolean(r.icon), (el) => el.child(agentIcon(r.icon, 15)))
            .child(
              h_flex()
                .flex_1()
                .min_w(0)
                .gap(6)
                .items_center()
                .children(
                  r.items.flatMap((it, i) => [
                    ...(i ? [div().w(1).h(10).flex_none().bg(t.border)] : []),
                    h_flex()
                      .flex_none()
                      .gap(3)
                      .items_center()
                      .child(slot(40, it.name, t.dim).text_right().truncate())
                      .child(slot(38, it.value, it.level === "none" ? t.dim : riskColor(t, it.level)).text_left()),
                  ]),
                ),
            )
            .child(slot(38, r.reset, t.dim).text_right()),
        ),
      );
  }

  renderDialog(cx, t, snap, now) {
    const rows = buildDialogRows(snap, now);
    const ageSec = snap?.at ? Math.max(0, Math.floor((now - snap.at) / 1000)) : null;
    const ageLabel = ageSec == null ? "never" : ageSec < 60 ? `${ageSec}s ago` : `${Math.floor(ageSec / 60)}m ago`;

    const mono = monoFont(cx);
    const cell = (w) =>
      h_flex()
        .w(110)
        .flex_none()
        .justify_end()
        .gap(6)
        .font_family(mono)
        .text_size(12)
        .child(div().w(44).flex_none().text_right().text_color(w.level === "none" ? t.dim : riskColor(t, w.level)).child(w.value))
        .child(div().w(56).flex_none().text_right().text_color(t.dim).child(w.reset));

    return v_flex()
      .id("usage-dialog")
      .w_full()
      .p(16)
      .gap(12)
      .bg(t.popover)
      .text_color(t.foreground)
      .child(
        h_flex()
          .items_center()
          .gap(10)
          .child(div().text_size(15).font_semibold().child("Agent Quota & Multi-Account Status"))
          .child(div().flex_1())
          .child(div().text_size(11.5).text_color(t.dim).child(this.inFlight ? "Refreshing…" : `Updated ${ageLabel}`))
          .child(
            div()
              .id("usage-refresh-btn")
              .px(9)
              .py(4)
              .rounded(6)
              .bg(t.raised)
              .text_size(12)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover))
              .on_click((_e, cx) => this.refresh(cx, true))
              .child("↻ Refresh"),
          )
          .when(Boolean(this.overlay), (el) =>
            el.child(
              div()
                .id("usage-close-btn")
                .px(8)
                .py(4)
                .rounded(6)
                .text_size(12)
                .text_color(t.muted)
                .cursor_pointer()
                .hover((s) => s.bg(t.hover).text_color(t.foreground))
                .on_click(() => closeOverlay(this.overlay))
                .child("✕"),
            ),
          ),
      )
      .when(Boolean(this.error), (el) =>
        el.child(div().px(10).py(6).rounded(6).bg(t.surface).text_size(11.5).text_color(t.blocked).child(this.error)),
      )
      .child(
        h_flex()
          .px(11)
          .gap(8)
          .text_size(11)
          .text_color(t.dim)
          .child(div().flex_1().child("Account / Bucket"))
          .child(div().w(110).text_right().child("5-Hour left"))
          .child(div().w(110).text_right().child("Weekly left"))
          .child(div().w(120).text_right().child("State")),
      )
      .children(
        rows.map((r) => {
          const badgeColor =
            r.status === "login-pending"
              ? t.working
              : r.status === "unavailable" || r.health === "missing"
                ? t.dim
                : r.health === "refresh-failed" || r.health === "expired"
                  ? t.working
                  : riskColor(t, r.level);
          return v_flex()
            .id(`dialog-row-${r.key}`)
            .px(10)
            .py(8)
            .gap(5)
            .rounded(8)
            .bg(t.surface)
            .border(1)
            .border_color(t.border)
            .child(
              h_flex()
                .items_center()
                .gap(8)
                .child(
                  h_flex()
                    .flex_1()
                    .min_w(0)
                    .items_center()
                    .gap(7)
                    .when(Boolean(r.icon), (el) => el.child(agentIcon(r.icon, 15)))
                    .child(div().flex_1().min_w(0).text_size(12.5).font_semibold().child(r.title)),
                )
                .child(cell(r.fiveHour))
                .child(cell(r.week))
                .child(div().w(120).text_size(11.5).text_right().text_color(badgeColor).child(r.badge)),
            )
            .when(r.status === "ready" && r.level !== "none", (el) =>
              el.child(
                div()
                  .w_full()
                  .h(4)
                  .rounded(2)
                  .bg(t.border)
                  .child(
                    div()
                      .h(4)
                      .rounded(2)
                      .w(`${r.barPct > 0 ? Math.max(2, r.barPct) : 0}%`)
                      .bg(riskColor(t, r.level)),
                  ),
              ),
            )
            .when(Boolean(r.detail), (el) => el.child(div().text_size(11).text_color(t.dim).child(r.detail)))
            .when(Boolean(r.hint), (el) =>
              el.child(div().text_size(11).text_color(t.dim).child(`One-time login: ${r.hint}`)),
            );
        }),
      );
  }

  render(cx) {
    const t = theme();
    const now = Date.now();
    this.lastRenderAt = now;
    const snap = shared("usage.snapshot") ?? null;
    if (
      !checking() &&
      !this.closed &&
      !this.inFlight &&
      window()?.visible !== false &&
      now - Math.max(this.lastPollAt, snap?.at ?? 0) >= POLL_MS
    ) {
      // Never notify inside render; stamping lastPollAt keeps later renders from queueing more.
      this.lastPollAt = now;
      cx.spawn((cx) => this.refresh(cx, false));
    }
    return this.role === "side" ? this.renderSidebar(cx, t, snap, now) : this.renderDialog(cx, t, snap, now);
  }
}
