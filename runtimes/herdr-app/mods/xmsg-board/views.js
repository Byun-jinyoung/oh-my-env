// Stateless GPUI section renderers for xmsg-board (acyclic: views.js -> ui.js -> state.js).

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { run } from "herdr";
import {
  COMPOSE_KINDS,
  FILTERS,
  MAX_BODY_BYTES,
  TABS,
  TRIAGE_BUCKETS,
  describeSlot,
  filterMessages,
  formatTimestamp,
  isBoardReadOnly,
  isMessageNeedsYou,
  isMessageUnread,
  utf8ByteLength,
} from "./state.js";
import {
  actionBtn,
  badge,
  bucketColor,
  handoffInputBox,
  kindColor,
  pill,
  projectStatusColor,
  renderMessageBody,
  statCard,
  statusColor,
} from "./ui.js";

export function renderHeader(v, t, summary, triage) {
  const cfg = v.config();
  const pending = v.board?.pending ?? 0;
  const status = v.board?.status ?? v.activeEntry()?.status ?? "active";
  const readOnly = isBoardReadOnly(v.board, v.activeEntry());
  const policy = v.board?.policy;
  const syncLabel = policy?.auto_sync ? `auto-sync ${policy.sync_interval_s}s` : "sync manual";
  const wakeLabel = policy?.wake_enabled ? `watch wake ON (${policy.wake_cooldown_s}s)` : "wake OFF";
  const hasUnread = triage.counts.needs_you > 0 || triage.counts.unread > 0 || pending > 0;

  return v_flex()
    .flex_none()
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .px(12)
    .py(8)
    .gap(6)
    .child(
      h_flex()
        .items_center()
        .gap(6)
        .flex_wrap()
        .child(div().font_semibold().text_size(13).text_color(t.foreground).child("xmsg Board"))
        .when(Boolean(v.activeProject), (el) => el.child(badge(t, v.activeProject, t.accent)))
        .when(cfg.mode === "repo", (el) => el.child(badge(t, "repo-pin", t.ansi4)))
        .when(Boolean(v.board) && status !== "active", (el) => el.child(badge(t, status, projectStatusColor(t, status))))
        .when(pending > 0, (el) => el.child(badge(t, `${pending} pending`, t.blocked)))
        .when(summary.errorMembers > 0, (el) => el.child(badge(t, `${summary.errorMembers} err`, t.ansi1)))
        .when(Boolean(v.opsStatus), (el) => el.child(badge(t, v.opsStatus.label, v.opsStatus.state === "UP" ? t.ansi2 : v.opsStatus.state === "DOWN" ? t.ansi1 : t.blocked)))
        .child(div().flex_1())
        .child(
          actionBtn(
            t,
            "xmsg-refresh",
            v.loading ? "…" : "↻",
            (_e, cx) => v.refresh(cx, true),
            { px: 8, py: 3, rounded: 6, textSize: 11.5, color: t.muted, tooltip: "Reload projects & board (r)" },
          ),
        )
        .child(
          div()
            .id("xmsg-sync")
            .px(9)
            .py(3)
            .rounded(6)
            .bg(v.syncing || !v.activeProject || readOnly ? t.raised : t.solid)
            .text_size(11.5)
            .font_medium()
            .text_color(v.syncing || !v.activeProject || readOnly ? t.dim : t.solid_foreground)
            .cursor_pointer()
            .tooltip(readOnly ? "Locked: project is archived or missing" : "One-shot sync (wake OFF) (s)")
            .on_click((_e, cx) => v.syncNow(cx))
            .child(v.syncing ? "Syncing…" : readOnly ? "Locked" : "Sync Now"),
        ),
    )
    .when(cfg.mode !== "repo", (el) =>
      el.child(
        h_flex()
          .items_center()
          .gap(5)
          .flex_wrap()
          .child(div().text_size(11).text_color(t.dim).child("Projects:"))
          .when(v.projects.length === 0, (el2) => el2.child(div().text_size(11).text_color(t.dim).child("(none)")))
          .children(
            v.projects
              .filter((e) => v.includeArchived || e.status !== "archived")
              .map((e) => {
                const suffix =
                  e.missing ? " [missing]" : e.status === "archived" ? " [arch]" : e.status === "paused" ? " [paused]" : "";
                return pill(
                  t,
                  `proj-${e.project}`,
                  `${e.project}${suffix}`,
                  e.project === v.activeProject,
                  (_e, cx) => v.selectProject(e.project, cx),
                  e.missing ? t.ansi1 : e.status === "archived" ? t.muted : t.accent,
                );
              }),
          )
          .child(div().flex_1())
          .child(
            pill(
              t,
              "toggle-archived",
              v.includeArchived ? "Archived: ON" : "Archived",
              v.includeArchived,
              (_e, cx) => {
                v.includeArchived = !v.includeArchived;
                v.refresh(cx, true);
              },
              t.muted,
            ),
          ),
      ),
    )
    .child(
      h_flex()
        .items_center()
        .gap(6)
        .flex_wrap()
        .children(
          TABS.map((tb) =>
            pill(
              t,
              `tab-${tb.id}`,
              `${tb.label}${tb.id === "members" && v.board ? ` (${v.board.members.length})` : ""}`,
              v.tab === tb.id,
              (_e, cx) => {
                v.tab = tb.id;
                cx.notify();
              },
            ),
          ),
        )
        .child(div().flex_1())
        .when(Boolean(v.board), (el) =>
          el.child(
            h_flex()
              .gap(5)
              .items_center()
              .child(badge(t, syncLabel, policy?.auto_sync ? t.ansi2 : t.dim))
              .child(badge(t, wakeLabel, policy?.wake_enabled ? t.blocked : t.dim)),
          ),
        ),
    )
    .when(Boolean(v.board), (el) =>
      el.child(
        h_flex()
          .items_center()
          .gap(5)
          .flex_wrap()
          .children(
            TRIAGE_BUCKETS.map((b) => {
              const count = triage.counts[b.id] ?? 0;
              return pill(
                t,
                `triage-hdr-${b.id}`,
                `${b.label}: ${count}`,
                count > 0 && (b.id === "needs_you" || b.id === "unread"),
                (_e, cx) => {
                  v.tab = "members";
                  cx.notify();
                },
                bucketColor(t, b.id),
              );
            }),
          )
          .child(div().flex_1())
          .when(hasUnread, (el2) =>
            el2.child(pill(t, "jump-oldest-unread", "Oldest Unread (u)", true, (_e, cx) => v.jumpOldestUnread(cx), t.accent)),
          ),
      ),
    );
}

function renderHostSlots(v, t) {
  const { slots = [], limits, members = [] } = v.board ?? {};
  return v_flex()
    .flex_none()
    .p(12)
    .gap(6)
    .rounded(8)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .text_size(12)
    .child(
      div()
        .font_semibold()
        .text_color(t.foreground)
        .child(`Host Slots · ${members.length}/${limits?.max_total_members ?? "?"} members${limits?.strict_hosts ? " · strict hosts" : ""}`),
    )
    .child(
      h_flex()
        .gap(8)
        .flex_wrap()
        .children(
          slots.map((slot) => {
            const { text, flags } = describeSlot(slot);
            return h_flex()
              .gap(4)
              .items_center()
              .px(6)
              .py(2)
              .rounded(4)
              .bg(t.raised)
              .child(div().text_size(11).text_color(flags.length ? t.dim : t.foreground).child(text))
              .children(flags.map((flag) => badge(t, flag, flag === "OFF" ? t.dim : t.ansi1)));
          }),
        ),
    );
}

export function renderTriageCard(v, t, item) {
  const { member, live, bucket, reason, snippet, latestSeq, unreadCount } = item;
  const stColor = statusColor(t, live.liveStatus);
  const bColor = bucketColor(t, bucket);
  const selected = v.selectedMember === member.name;
  const waiting = v.board?.waiting?.includes(member.name);

  return h_flex()
    .id(`mem-${member.name}`)
    .w_full()
    .px(10)
    .py(8)
    .gap(8)
    .items_center()
    .rounded(8)
    .bg(selected ? t.selected : t.surface)
    .border_1()
    .border_color(selected ? t.accent : member.last_error ? t.ansi1 : bucket === "needs_you" ? t.blocked : t.border)
    .cursor_pointer()
    .on_click((_e, cx) => {
      v.selectedMember = member.name;
      if (latestSeq > 0) v.markMemberSeen(member.name, latestSeq, cx);
      cx.notify();
    })
    .child(div().size(8).flex_none().rounded_full().bg(stColor))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .gap(2)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .flex_wrap()
            .child(div().font_semibold().text_size(12.5).text_color(t.foreground).child(member.name))
            .child(badge(t, reason, bColor))
            .child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(10.5).text_color(t.muted).child(member.host))
            .when(Boolean(member.account), (el) => el.child(badge(t, member.account, t.accent)))
            .when(member.role === "readonly", (el) => el.child(badge(t, "ro", t.dim)))
            .when(Boolean(live.address), (el) => el.child(div().text_size(10.5).text_color(t.dim).child(live.address)))
            .when(waiting, (el) => el.child(badge(t, "waiting", t.blocked))),
        )
        .when(Boolean(snippet), (el) => el.child(div().text_size(11).text_color(t.muted).child(snippet)))
        .when(Boolean(member.last_error), (el) => el.child(div().text_size(11).text_color(t.ansi1).child(`error: ${member.last_error}`))),
    )
    .when(member.pending_out > 0, (el) => el.child(badge(t, `out:${member.pending_out}`, t.accent)))
    .when(unreadCount > 0 && latestSeq > 0, (el) =>
      el.child(
        actionBtn(
          t,
          `seen-${member.name}`,
          "Seen",
          (_e, cx) => {
            cx.stop_propagation();
            v.markMemberSeen(member.name, latestSeq, cx);
          },
          { px: 6, textSize: 10.5, color: t.muted },
        ),
      ),
    )
    .child(div().text_size(11).text_color(stColor).child(live.liveStatus))
    .when(Boolean(live.action), (el) =>
      el.child(
        actionBtn(t, `act-${member.name}`, `↗ ${live.action.label}`, (_e, cx) => {
          cx.stop_propagation();
          if (latestSeq > 0) v.markMemberSeen(member.name, latestSeq, cx);
          run(live.action.command, live.action.args);
        }),
      ),
    );
}

export function renderComposeBar(v, t) {
  if (isBoardReadOnly(v.board, v.activeEntry())) {
    return h_flex()
      .flex_none()
      .bg(t.chrome)
      .border_t(1)
      .border_color(t.border)
      .px(12)
      .py(9)
      .child(
        div()
          .text_size(11.5)
          .text_color(t.dim)
          .child(`Compose & Sync locked: project is ${v.board?.status ?? "unavailable"} (read-only).`),
      );
  }

  const members = v.board?.members ?? [];
  const recipients = ["all", ...members.map((m) => m.name)];
  const payload = v.composePayloadText();
  const byteCount = utf8ByteLength(payload);
  const overLimit = byteCount > MAX_BODY_BYTES;
  const isRetry = Boolean(
    v.pendingDraft &&
      v.pendingDraft.project === v.activeProject &&
      v.pendingDraft.kind === v.composeKind &&
      v.pendingDraft.to === v.composeTo &&
      v.pendingDraft.text === payload,
  );
  const canSend = !v.sending && Boolean(v.activeProject) && payload.length > 0 && !overLimit;

  return v_flex()
    .flex_none()
    .bg(t.chrome)
    .border_t(1)
    .border_color(t.border)
    .px(12)
    .py(8)
    .gap(6)
    .child(
      h_flex()
        .gap(5)
        .items_center()
        .flex_wrap()
        .children(
          COMPOSE_KINDS.map((k) =>
            pill(
              t,
              `ckind-${k}`,
              k,
              v.composeKind === k,
              (_e, cx) => {
                v.composeKind = k;
                cx.notify();
              },
              k === "handoff" ? t.accent : t.foreground,
            ),
          ),
        )
        .child(div().text_size(11).text_color(t.dim).child("→"))
        .children(
          recipients.map((r) =>
            pill(t, `cto-${r}`, r, v.composeTo === r, (_e, cx) => {
              v.composeTo = r;
              cx.notify();
            }),
          ),
        )
        .child(div().flex_1())
        .child(div().text_size(10.5).text_color(overLimit ? t.ansi1 : t.dim).child(`${byteCount}/${MAX_BODY_BYTES} B · wake OFF`)),
    )
    .when(v.composeKind === "handoff", (el) =>
      el.child(
        v_flex()
          .gap(4)
          .children(
            [
              ["task", "ref"],
              ["next", "needs"],
            ].map((pair) =>
              h_flex()
                .gap(6)
                .children(pair.map((k) => handoffInputBox(t, v.handoffInputs[k])).filter(Boolean)),
            ),
          ),
      ),
    )
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .when(Boolean(v.composeInput), (el) =>
          el.child(
            Input.new(v.composeInput)
              .flex_1()
              .h(30)
              .px(8)
              .rounded(6)
              .border_1()
              .border_color(overLimit ? t.ansi1 : t.border)
              .bg(t.background)
              .text_color(t.foreground)
              .text_size(12),
          ),
        )
        .child(
          div()
            .id("xmsg-compose-send")
            .h(30)
            .px(12)
            .rounded(6)
            .flex()
            .items_center()
            .bg(canSend ? t.solid : t.raised)
            .text_size(12)
            .font_medium()
            .text_color(canSend ? t.solid_foreground : t.dim)
            .cursor_pointer()
            .tooltip("Send via herdr-xmsg (wake strictly OFF)")
            .on_click((_e, cx) => v.sendCompose(cx))
            .child(v.sending ? "Sending…" : isRetry ? "Retry" : "Send"),
        ),
    );
}

export function renderBoardTab(v, t) {
  const seen = v.seenForActive();
  const visible = filterMessages(v.board?.messages ?? [], v.filter, v.newestFirst, seen);
  return v_flex()
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(
      h_flex()
        .flex_none()
        .px(12)
        .pt(8)
        .gap(5)
        .items_center()
        .flex_wrap()
        .children(
          FILTERS.map((f) =>
            pill(
              t,
              `flt-${f.id}`,
              f.label,
              v.filter === f.id,
              (_e, cx) => {
                v.filter = f.id;
                cx.notify();
              },
              f.id === "needs_you" ? t.blocked : f.id === "unread" ? t.accent : null,
            ),
          ),
        )
        .child(div().flex_1())
        .child(pill(t, "mark-all-seen", "Mark Seen", false, (_e, cx) => v.markAllSeen(cx)))
        .child(
          pill(t, "order-toggle", v.newestFirst ? "Newest ↓" : "Oldest ↑", false, (_e, cx) => {
            v.newestFirst = !v.newestFirst;
            cx.notify();
          }),
        ),
    )
    .child(
      v_flex()
        .id("xmsg-feed")
        .flex_1()
        .min_h(0)
        .overflow_y_scrollbar()
        .px(12)
        .pb(12)
        .gap(8)
        .when(visible.length === 0, (el) =>
          el.child(
            div()
              .p(14)
              .rounded(8)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(12)
              .text_color(t.dim)
              .child("No messages matching this filter in the active project."),
          ),
        )
        .children(
          visible.map((m) => {
            const selected = m.id === v.selectedId;
            const kc = kindColor(t, m.kind);
            const needs = isMessageNeedsYou(m, seen);
            const unread = !needs && isMessageUnread(m, seen);
            return v_flex()
              .id(`msg-${m.id}`)
              .w_full()
              .p(10)
              .gap(5)
              .rounded(8)
              .bg(selected ? t.selected : t.surface)
              .border_1()
              .border_color(selected ? t.accent : needs ? t.blocked : unread ? t.accent + "88" : t.border)
              .cursor_pointer()
              .hover((s) => s.bg(selected ? t.selected : t.hover))
              .on_click((_e, cx) => {
                v.selectedId = selected ? null : m.id;
                if (m.sender && m.sender !== "hub") v.markMemberSeen(m.sender, m.seq, cx);
                cx.notify();
              })
              .child(
                h_flex()
                  .gap(6)
                  .items_center()
                  .child(div().text_size(11).font_semibold().text_color(t.dim).child(`#${m.seq}`))
                  .child(badge(t, m.kind, kc))
                  .when(needs, (el) => el.child(badge(t, "Needs You", t.blocked)))
                  .when(unread, (el) => el.child(badge(t, "Unread", t.accent)))
                  .child(div().text_size(12).font_semibold().text_color(t.foreground).child(m.sender))
                  .child(div().text_size(11).text_color(t.dim).child(`→ ${m.recipient}`))
                  .child(div().flex_1())
                  .child(div().text_size(10.5).text_color(t.dim).child(formatTimestamp(m.ts))),
              )
              .child(renderMessageBody(t, m, selected))
              .when(m.pending_for.length > 0, (el) =>
                el.child(
                  h_flex()
                    .gap(4)
                    .items_center()
                    .flex_wrap()
                    .child(div().text_size(10.5).text_color(t.blocked).child("Pending for:"))
                    .children(m.pending_for.map((p) => badge(t, p, t.blocked))),
                ),
              );
          }),
        ),
    )
    .child(renderComposeBar(v, t));
}

export function renderMembersTab(v, t, triage) {
  const hasMembers = (v.board?.members?.length ?? 0) > 0;
  return v_flex()
    .id("xmsg-members")
    .flex_1()
    .min_h(0)
    .overflow_y_scrollbar()
    .p(12)
    .gap(10)
    .when(Boolean(v.board?.slots?.length), (el) => el.child(renderHostSlots(v, t)))
    .when(!hasMembers, (el) => el.child(div().p(12).text_size(12).text_color(t.dim).child("No registered members in this project.")))
    .children(
      TRIAGE_BUCKETS.filter((b) => triage.buckets[b.id].length > 0).map((b) =>
        v_flex()
          .gap(6)
          .child(
            h_flex()
              .gap(6)
              .items_center()
              .child(badge(t, b.label, bucketColor(t, b.id)))
              .child(div().text_size(11).text_color(t.dim).child(`${triage.buckets[b.id].length}`)),
          )
          .children(triage.buckets[b.id].map((item) => renderTriageCard(v, t, item))),
      ),
    );
}

export function renderOverviewTab(v, t, summary, triage) {
  const cfg = v.config();
  const pol = v.board?.policy;
  return v_flex()
    .id("xmsg-overview")
    .flex_1()
    .min_h(0)
    .overflow_y_scrollbar()
    .p(12)
    .gap(10)
    .child(
      h_flex()
        .gap(8)
        .child(statCard(t, "Needs You", triage.counts.needs_you, triage.counts.needs_you > 0 ? t.blocked : t.dim))
        .child(statCard(t, "Unread", triage.counts.unread, triage.counts.unread > 0 ? t.accent : t.dim))
        .child(statCard(t, "Working", triage.counts.working, triage.counts.working > 0 ? t.working : t.dim))
        .child(statCard(t, "Seen", triage.counts.seen, t.dim)),
    )
    .child(
      h_flex()
        .gap(8)
        .child(statCard(t, "Messages", summary.totalMessages))
        .child(statCard(t, "Pending", v.board?.pending ?? 0, (v.board?.pending ?? 0) > 0 ? t.blocked : t.ansi2))
        .child(statCard(t, "Handoffs", summary.handoffs, t.accent))
        .child(statCard(t, "Members", summary.memberCount)),
    )
    .when(Boolean(v.board?.slots?.length), (el) => el.child(renderHostSlots(v, t)))
    .child(
      v_flex()
        .p(12)
        .gap(6)
        .rounded(8)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .text_size(12)
        .child(div().font_semibold().text_color(t.foreground).child("Project Isolation & Policy (Read-Only)"))
        .child(div().text_color(t.muted).child(`Mode: ${cfg.mode}${cfg.pinned ? " (pinned)" : ""}`))
        .child(div().text_color(t.muted).child(`Project: ${v.board?.project ?? "(none)"} · status: ${v.board?.status ?? "unknown"}`))
        .child(div().text_color(t.muted).child(`Repo: ${v.board?.repo ?? cfg.repo ?? "(legacy --root)"}`))
        .when(Boolean(cfg.root), (el) => el.child(div().text_color(t.muted).child(`State Root: ${cfg.root}`)))
        .child(div().text_color(t.muted).child(`Hub OMS Room: ${v.board?.room || "(uninitialized)"}`))
        .child(
          div()
            .text_color(t.muted)
            .child(
              `Policy: auto_sync=${pol?.auto_sync ? `ON (${pol.sync_interval_s}s)` : "OFF"} · watch_wake=${pol?.wake_enabled ? `ON (cooldown ${pol.wake_cooldown_s}s)` : "OFF"} (CLI/watch-only)`,
            ),
        )
        .child(div().text_color(t.muted).child(`Waiting Roster: ${v.board?.waiting?.length ? v.board.waiting.join(", ") : "none"}`))
        .child(div().text_color(t.muted).child(`Pending Outbox Total: ${summary.pendingOutTotal}`))
        .child(div().text_color(t.dim).child("Keys: 1/2/3 tabs · j/k nav · u oldest unread · Enter focus · r refresh · s sync (wake OFF)")),
    );
}

export function renderErrorBanner(v, t) {
  return h_flex()
    .flex_none()
    .mx(12)
    .mt(8)
    .px(10)
    .py(7)
    .gap(8)
    .items_center()
    .rounded(7)
    .bg(t.ansi1 + "20")
    .border_1()
    .border_color(t.ansi1)
    .child(div().flex_1().text_size(11.5).text_color(t.ansi1).child(v.error))
    .child(
      div()
        .id("xmsg-err-dismiss")
        .px(6)
        .py(1)
        .rounded(4)
        .cursor_pointer()
        .text_color(t.foreground)
        .on_click((_e, cx) => {
          v.error = null;
          cx.notify();
        })
        .child("✕"),
    );
}

export function renderEmptyState(v, t) {
  return v_flex()
    .flex_1()
    .p(16)
    .gap(6)
    .child(div().text_size(13).font_medium().text_color(t.muted).child(v.loading ? "Loading project board…" : "No active xmsg projects found."))
    .child(div().text_size(11.5).text_color(t.dim).child("Launch with `xmsg-board --repo <dir>`, `xmsg-board --project <id>`, or `xmsg-board --demo`."));
}
