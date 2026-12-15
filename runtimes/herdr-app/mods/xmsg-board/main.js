// Per-Project xmsg Board mod for Herdr (bb + herdr-swarm patterns).
// Talks to the frozen `herdr-xmsg` CLI contract (`list-projects`, `board`, `sync`, `send`, `handoff`).
// Auto-wake is strictly OFF: neither "Sync Now" nor direct compose ever passes `--wake`.

import { View, div } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import {
  appHome,
  checking,
  exec,
  home,
  nextCommand,
  panes,
  props,
  readTextFile,
  run,
  setShared,
  shared,
  terminals,
  theme,
  window,
} from "herdr";
import {
  COMPOSE_KINDS,
  FILTERS,
  MAX_BODY_BYTES,
  TABS,
  buildBoardArgs,
  buildListProjectsArgs,
  buildSendArgs,
  buildSyncArgs,
  createRequestTracker,
  filterMessages,
  formatTimestamp,
  parseBoardSnapshot,
  parseProjectList,
  parseSendResult,
  resolveConfig,
  resolveMemberLiveState,
  resolveRetryMessageId,
  selectActiveProject,
  summarizeBoard,
  utf8ByteLength,
  validateCompose,
} from "./state.js";

const POLL_MS = 10000;
const EXEC_TIMEOUT_MS = 30000;

export default class XmsgBoard extends View {
  init(_props, cx) {
    this.overrideCfg = null;
    this.isDemo = Boolean(props()?.demo);
    const cfg = this.config();
    this.projects = [];
    this.activeProject = cfg.project;
    this.board = null;
    this.tab = "board";
    this.filter = "all";
    this.newestFirst = true;
    this.selectedId = null;
    this.loading = false;
    this.syncing = false;
    this.sending = false;
    this.composeKind = "note";
    this.composeTo = "all";
    this.composeFocused = false;
    this.pendingDraft = null;
    this.lastSentId = null;
    this.error = null;
    this.lastUpdatedAt = null;
    this.lastSyncAt = null;
    this.tracker = createRequestTracker();
    this.handle = cx.focus_handle();
    this.composeInput = null;

    // `herdr-app check` executes init(); never spawn timers, host inputs, or exec() during check.
    if (checking()) return;

    const p = props();
    if (p && typeof p === "object") {
      if (typeof p.bin === "string" && p.bin.trim()) setShared("xmsg.bin", p.bin.trim());
      // Never persist ephemeral --demo temp roots to shared state so Command Palette always opens the real state root.
      if (!this.isDemo && typeof p.root === "string" && p.root.trim()) setShared("xmsg.root", p.root.trim());
      if (!this.isDemo && typeof p.project === "string" && p.project.trim()) setShared("xmsg.project", p.project.trim());
    }

    this.composeInput = InputState.new({
      placeholder: "Direct note or handoff (<=3400B, wake OFF)…",
    });
    this.composeInput.on("change", (_e, cx) => cx.notify());
    this.composeInput.on("focus", () => {
      this.composeFocused = true;
    });
    this.composeInput.on("blur", () => {
      this.composeFocused = false;
    });
    this.composeInput.on("submit", (_e, cx) => this.sendCompose(cx));

    this.listenCommands(cx);
    this.refresh(cx, true);
    cx.timer.every(POLL_MS, (cx) => {
      if (window()?.visible === false) return;
      if (!this.loading && !this.syncing && !this.sending) this.refresh(cx, false);
    });
  }

  close() {
    this.composeInput?.release();
  }

  config() {
    const p = this.overrideCfg ? { ...(props() || {}), ...this.overrideCfg } : props();
    return resolveConfig(
      p,
      {
        bin: shared("xmsg.bin"),
        root: shared("xmsg.root"),
        project: shared("xmsg.project"),
      },
      home(),
    );
  }

  listenCommands(cx) {
    cx.spawn(async (cx) => {
      for (;;) {
        const cmd = await nextCommand();
        if (cmd === "focus") {
          this.handle.focus();
        } else if (cmd === "reload") {
          await this.reloadFromLauncher(cx);
        } else if (cmd === "refresh") {
          this.refresh(cx, true);
        } else if (cmd === "sync") {
          this.syncNow(cx);
        }
        cx.notify();
      }
    });
  }

  async reloadFromLauncher(cx) {
    try {
      const raw = await readTextFile(`${appHome()}/xmsg-board/target.json`);
      if (raw) {
        const data = JSON.parse(raw);
        if (data && typeof data === "object") {
          const isDemo = Boolean(data.demo);
          const nextCfg = {};
          if (typeof data.bin === "string" && data.bin.trim()) {
            nextCfg.bin = data.bin.trim();
            setShared("xmsg.bin", nextCfg.bin);
          }
          if (typeof data.root === "string" && data.root.trim()) {
            nextCfg.root = data.root.trim();
            if (!isDemo) setShared("xmsg.root", nextCfg.root);
          }
          if (typeof data.project === "string" && data.project.trim()) {
            nextCfg.project = data.project.trim();
            if (!isDemo) setShared("xmsg.project", nextCfg.project);
          }
          this.isDemo = isDemo;
          this.overrideCfg = nextCfg;
          // Invalidate view epoch & clear prior project snapshot/draft before refreshing.
          this.tracker.invalidateView();
          this.projects = [];
          this.board = null;
          this.selectedId = null;
          this.pendingDraft = null;
          this.lastSentId = null;
          this.composeTo = "all";
          this.composeInput?.set_value("");
          this.error = null;
          this.activeProject = nextCfg.project ?? null;
          this.refresh(cx, true);
          return;
        }
      }
    } catch {
      // Fall back to regular refresh if target.json is absent/unreadable.
    }
    this.refresh(cx, true);
  }

  selectProject(project, cx) {
    if (!project || project === this.activeProject) return;
    // Invalidate view epoch & clear previous project snapshot/draft immediately to prevent cross-project bleed.
    this.tracker.invalidateView();
    this.activeProject = project;
    this.board = null;
    this.selectedId = null;
    this.composeTo = "all";
    this.pendingDraft = null;
    this.composeInput?.set_value("");
    this.lastSentId = null;
    this.error = null;
    if (!this.isDemo) setShared("xmsg.project", project);
    cx.notify();
    this.refresh(cx, false);
  }

  refresh(cx, reloadProjects = true) {
    const tok = this.tracker.begin("load");
    const cfg = this.config();
    this.loading = this.tracker.isBusy("load");
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        let projects = this.projects;
        if (reloadProjects || projects.length === 0) {
          const listRes = await exec(cfg.bin, buildListProjectsArgs(cfg.root), {
            timeout: EXEC_TIMEOUT_MS,
          });
          if (!this.tracker.isCurrentView(tok)) return;
          if (listRes.code !== 0) {
            throw new Error((listRes.stderr || listRes.stdout || `list-projects exited ${listRes.code}`).trim());
          }
          projects = parseProjectList(listRes.stdout);
          this.projects = projects;
        }

        const nextProject = selectActiveProject(projects, this.activeProject, cfg.project);
        if (nextProject !== this.activeProject) {
          this.pendingDraft = null;
          this.composeTo = "all";
          this.composeInput?.set_value("");
        }
        this.activeProject = nextProject;
        if (!nextProject) {
          this.board = null;
          this.error = null;
          this.lastUpdatedAt = Date.now();
          return;
        }

        const boardRes = await exec(cfg.bin, buildBoardArgs(cfg.root, nextProject), {
          timeout: EXEC_TIMEOUT_MS,
        });
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== nextProject) return;
        if (boardRes.code !== 0) {
          throw new Error((boardRes.stderr || boardRes.stdout || `board exited ${boardRes.code}`).trim());
        }
        this.board = parseBoardSnapshot(boardRes.stdout, nextProject);
        this.error = null;
        this.lastUpdatedAt = Date.now();
      } catch (err) {
        if (!this.tracker.isCurrentView(tok)) return;
        this.error = String(err?.message ?? err);
      } finally {
        if (this.tracker.finish(tok)) {
          this.loading = this.tracker.isBusy("load");
          cx.notify();
        }
      }
    });
  }

  syncNow(cx) {
    if (this.syncing || !this.activeProject) return;
    const project = this.activeProject;
    const tok = this.tracker.begin("sync");
    const cfg = this.config();
    this.syncing = this.tracker.isBusy("sync");
    this.error = null;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        // Explicit one-shot sync with auto-wake strictly OFF (never passes --wake).
        const syncRes = await exec(cfg.bin, buildSyncArgs(cfg.root, project), {
          timeout: EXEC_TIMEOUT_MS,
        });
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        if (syncRes.code !== 0) {
          throw new Error((syncRes.stderr || syncRes.stdout || `sync exited ${syncRes.code}`).trim());
        }
        const boardRes = await exec(cfg.bin, buildBoardArgs(cfg.root, project), {
          timeout: EXEC_TIMEOUT_MS,
        });
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        if (boardRes.code !== 0) {
          throw new Error((boardRes.stderr || boardRes.stdout || `board exited ${boardRes.code}`).trim());
        }
        this.board = parseBoardSnapshot(boardRes.stdout, project);
        this.lastSyncAt = Date.now();
        this.lastUpdatedAt = Date.now();
        this.error = null;
      } catch (err) {
        if (!this.tracker.isCurrentView(tok)) return;
        this.error = String(err?.message ?? err);
      } finally {
        if (this.tracker.finish(tok)) {
          this.syncing = this.tracker.isBusy("sync");
          cx.notify();
        }
      }
    });
  }

  sendCompose(cx) {
    if (this.sending || !this.activeProject) return;
    const project = this.activeProject;
    const text = (this.composeInput?.value() ?? "").trim();
    const members = this.board?.members ?? [];
    const validationErr = validateCompose({
      project,
      to: this.composeTo,
      kind: this.composeKind,
      text,
      members,
    });
    if (validationErr) {
      this.error = validationErr;
      cx.notify();
      return;
    }

    const draft = { project, kind: this.composeKind, to: this.composeTo, text };
    const messageId = resolveRetryMessageId(this.pendingDraft, draft);
    // Pin draft + messageId before exec so retries after timeout/error stay idempotent.
    const pinnedDraft = { ...draft, messageId };
    this.pendingDraft = pinnedDraft;
    const tok = this.tracker.begin("send");
    this.sending = this.tracker.isBusy("send");
    this.error = null;
    const cfg = this.config();
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const args = buildSendArgs(cfg.root, project, pinnedDraft);
        const sendRes = await exec(cfg.bin, args, { timeout: EXEC_TIMEOUT_MS });
        if (sendRes.code !== 0) {
          throw new Error((sendRes.stderr || sendRes.stdout || `send exited ${sendRes.code}`).trim());
        }
        const sent = parseSendResult(sendRes.stdout);
        if (this.activeProject === project && this.pendingDraft?.messageId === messageId) {
          this.lastSentId = sent.id;
          this.pendingDraft = null;
          this.composeInput?.set_value("");
        }
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        const boardRes = await exec(cfg.bin, buildBoardArgs(cfg.root, project), {
          timeout: EXEC_TIMEOUT_MS,
        });
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        if (boardRes.code === 0) {
          this.board = parseBoardSnapshot(boardRes.stdout, project);
          this.lastUpdatedAt = Date.now();
        }
        this.error = null;
      } catch (err) {
        if (!this.tracker.isCurrentView(tok)) return;
        this.error = `Send failed (retry keeps id ${messageId}): ${String(err?.message ?? err)}`;
      } finally {
        if (this.tracker.finish(tok)) {
          this.sending = this.tracker.isBusy("send");
          cx.notify();
        }
      }
    });
  }

  moveSelection(delta, cx) {
    const visible = filterMessages(this.board?.messages ?? [], this.filter, this.newestFirst);
    if (!visible.length) return;
    const idx = visible.findIndex((m) => m.id === this.selectedId);
    const next = idx < 0 ? 0 : Math.max(0, Math.min(visible.length - 1, idx + delta));
    this.selectedId = visible[next].id;
    cx.notify();
  }

  onKeyDown(e, cx) {
    if (this.composeFocused) return;
    if (e.key === "1") this.tab = "board";
    else if (e.key === "2") this.tab = "members";
    else if (e.key === "3") this.tab = "overview";
    else if (e.key === "r") { this.refresh(cx, true); return; }
    else if (e.key === "s") { this.syncNow(cx); return; }
    else if (e.key === "j" || e.key === "down") { this.moveSelection(1, cx); return; }
    else if (e.key === "k" || e.key === "up") { this.moveSelection(-1, cx); return; }
    else if (e.key === "escape") { this.selectedId = null; }
    else return;
    cx.stop_propagation();
    cx.notify();
  }

  pill(t, id, label, active, onClick, accentColor = null) {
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

  statusColor(t, status) {
    if (status === "working") return t.working;
    if (status === "blocked") return t.blocked;
    if (status === "done") return t.done;
    if (status === "idle" || status === "live") return t.idle ?? t.ansi2;
    if (status === "offline" || status === "finished") return t.ansi1;
    return t.dim;
  }

  kindColor(t, kind) {
    if (kind === "handoff") return t.accent;
    if (kind === "question") return t.blocked;
    if (kind === "decision") return t.ansi2;
    if (kind === "answer") return t.ansi4;
    return t.muted;
  }

  header(t, summary) {
    const pending = this.board?.pending ?? 0;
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
          .gap(8)
          .child(div().font_semibold().text_size(13).text_color(t.foreground).child("xmsg Board"))
          .when(Boolean(this.activeProject), (el) =>
            el.child(
              div()
                .px(6)
                .py(1)
                .rounded(5)
                .bg(t.accent + "22")
                .text_size(11)
                .font_medium()
                .text_color(t.accent)
                .child(this.activeProject),
            ),
          )
          .when(pending > 0, (el) =>
            el.child(
              div()
                .px(6)
                .py(1)
                .rounded(5)
                .bg(t.blocked + "26")
                .text_size(11)
                .font_semibold()
                .text_color(t.blocked)
                .child(`${pending} pending`),
            ),
          )
          .when(summary.errorMembers > 0, (el) =>
            el.child(
              div()
                .px(6)
                .py(1)
                .rounded(5)
                .bg(t.ansi1 + "26")
                .text_size(11)
                .font_semibold()
                .text_color(t.ansi1)
                .child(`${summary.errorMembers} err`),
            ),
          )
          .child(div().flex_1())
          .child(
            div()
              .id("xmsg-refresh")
              .px(8)
              .py(3)
              .rounded(6)
              .border_1()
              .border_color(t.border)
              .bg(t.raised)
              .text_size(11.5)
              .text_color(t.muted)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).text_color(t.foreground))
              .tooltip("Reload projects & board (r)")
              .on_click((_e, cx) => this.refresh(cx, true))
              .child(this.loading ? "…" : "↻"),
          )
          .child(
            div()
              .id("xmsg-sync")
              .px(9)
              .py(3)
              .rounded(6)
              .bg(this.syncing || !this.activeProject ? t.raised : t.solid)
              .text_size(11.5)
              .font_medium()
              .text_color(this.syncing || !this.activeProject ? t.dim : t.solid_foreground)
              .cursor_pointer()
              .tooltip("One-shot sync (auto-wake OFF) (s)")
              .on_click((_e, cx) => this.syncNow(cx))
              .child(this.syncing ? "Syncing…" : "Sync Now"),
          ),
      )
      .child(
        h_flex()
          .items_center()
          .gap(5)
          .flex_wrap()
          .child(div().text_size(11).text_color(t.dim).child("Projects:"))
          .when(this.projects.length === 0, (el) =>
            el.child(div().text_size(11).text_color(t.dim).child("(none)")),
          )
          .children(
            this.projects.map((p) =>
              this.pill(t, `proj-${p}`, p, p === this.activeProject, (_e, cx) => this.selectProject(p, cx), t.accent),
            ),
          ),
      )
      .child(
        h_flex()
          .items_center()
          .gap(6)
          .children(
            TABS.map((tb) =>
              this.pill(
                t,
                `tab-${tb.id}`,
                `${tb.label}${tb.id === "members" && this.board ? ` (${this.board.members.length})` : ""}`,
                this.tab === tb.id,
                (_e, cx) => {
                  this.tab = tb.id;
                  cx.notify();
                },
              ),
            ),
          )
          .child(div().flex_1())
          .child(
            div()
              .text_size(10.5)
              .text_color(t.dim)
              .child("Direct send · wake OFF"),
          ),
      );
  }

  memberCard(t, member, liveTerms, livePanes) {
    const live = resolveMemberLiveState(member, liveTerms, livePanes);
    const stColor = this.statusColor(t, live.liveStatus);
    const waiting = this.board?.waiting?.includes(member.name);
    return h_flex()
      .id(`mem-${member.name}`)
      .w_full()
      .px(10)
      .py(8)
      .gap(8)
      .items_center()
      .rounded(8)
      .bg(t.surface)
      .border_1()
      .border_color(member.last_error ? t.ansi1 : t.border)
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
              .child(div().font_semibold().text_size(12.5).text_color(t.foreground).child(member.name))
              .child(
                div()
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(t.raised)
                  .text_size(10.5)
                  .text_color(t.muted)
                  .child(member.host),
              )
              .when(Boolean(live.address), (el) =>
                el.child(div().text_size(10.5).text_color(t.dim).child(live.address)),
              )
              .when(waiting, (el) =>
                el.child(
                  div()
                    .px(5)
                    .py(1)
                    .rounded(4)
                    .bg(t.blocked + "24")
                    .text_size(10)
                    .font_medium()
                    .text_color(t.blocked)
                    .child("waiting"),
                ),
              ),
          )
          .when(Boolean(member.last_error), (el) =>
            el.child(div().text_size(11).text_color(t.ansi1).child(`error: ${member.last_error}`)),
          ),
      )
      .when(member.pending_out > 0, (el) =>
        el.child(
          div()
            .px(6)
            .py(2)
            .rounded(5)
            .bg(t.accent + "24")
            .text_size(10.5)
            .font_medium()
            .text_color(t.accent)
            .child(`out:${member.pending_out}`),
        ),
      )
      .child(div().text_size(11).text_color(stColor).child(live.liveStatus))
      .when(Boolean(live.action), (el) =>
        el.child(
          div()
            .id(`act-${member.name}`)
            .px(7)
            .py(2)
            .rounded(5)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(11)
            .text_color(t.foreground)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .on_click(() => run(live.action.command, live.action.args))
            .child(`↗ ${live.action.label}`),
        ),
      );
  }

  composeBar(t) {
    const members = this.board?.members ?? [];
    const recipients = ["all", ...members.map((m) => m.name)];
    const val = (this.composeInput?.value() ?? "").trim();
    const byteCount = utf8ByteLength(val);
    const overLimit = byteCount > MAX_BODY_BYTES;
    const isRetry = Boolean(
      this.pendingDraft &&
        this.pendingDraft.project === this.activeProject &&
        this.pendingDraft.kind === this.composeKind &&
        this.pendingDraft.to === this.composeTo &&
        this.pendingDraft.text === val,
    );
    const canSend = !this.sending && Boolean(this.activeProject) && val.length > 0 && !overLimit;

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
              this.pill(
                t,
                `ckind-${k}`,
                k,
                this.composeKind === k,
                (_e, cx) => {
                  this.composeKind = k;
                  cx.notify();
                },
                k === "handoff" ? t.accent : t.foreground,
              ),
            ),
          )
          .child(div().text_size(11).text_color(t.dim).child("→"))
          .children(
            recipients.map((r) =>
              this.pill(t, `cto-${r}`, r, this.composeTo === r, (_e, cx) => {
                this.composeTo = r;
                cx.notify();
              }),
            ),
          )
          .child(div().flex_1())
          .child(
            div()
              .text_size(10.5)
              .text_color(overLimit ? t.ansi1 : t.dim)
              .child(`${byteCount}/${MAX_BODY_BYTES} B`),
          ),
      )
      .child(
        h_flex()
          .gap(8)
          .items_center()
          .when(Boolean(this.composeInput), (el) =>
            el.child(
              Input.new(this.composeInput)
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
              .tooltip("Send via herdr-xmsg (auto-wake OFF)")
              .on_click((_e, cx) => this.sendCompose(cx))
              .child(this.sending ? "Sending…" : isRetry ? "Retry" : "Send"),
          ),
      );
  }

  boardTab(t) {
    const visible = filterMessages(this.board?.messages ?? [], this.filter, this.newestFirst);
    return v_flex()
      .flex_1()
      .min_h(0)
      .gap(8)
      .child(
        h_flex()
          .flex_none()
          .px(12)
          .pt(8)
          .gap(6)
          .items_center()
          .children(
            FILTERS.map((f) =>
              this.pill(t, `flt-${f.id}`, f.label, this.filter === f.id, (_e, cx) => {
                this.filter = f.id;
                cx.notify();
              }),
            ),
          )
          .child(div().flex_1())
          .child(
            this.pill(
              t,
              "order-toggle",
              this.newestFirst ? "Newest ↓" : "Oldest ↑",
              false,
              (_e, cx) => {
                this.newestFirst = !this.newestFirst;
                cx.notify();
              },
            ),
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
              const selected = m.id === this.selectedId;
              const kc = this.kindColor(t, m.kind);
              const preview = selected ? m.text : m.text.length > 260 ? m.text.slice(0, 260) + "…" : m.text;
              return v_flex()
                .id(`msg-${m.id}`)
                .w_full()
                .p(10)
                .gap(5)
                .rounded(8)
                .bg(selected ? t.selected : t.surface)
                .border_1()
                .border_color(selected ? t.accent : t.border)
                .cursor_pointer()
                .hover((s) => s.bg(selected ? t.selected : t.hover))
                .on_click((_e, cx) => {
                  this.selectedId = selected ? null : m.id;
                  cx.notify();
                })
                .child(
                  h_flex()
                    .gap(6)
                    .items_center()
                    .child(div().text_size(11).font_semibold().text_color(t.dim).child(`#${m.seq}`))
                    .child(
                      div()
                        .px(5)
                        .py(1)
                        .rounded(4)
                        .bg(kc + "24")
                        .text_size(10.5)
                        .font_semibold()
                        .text_color(kc)
                        .child(m.kind),
                    )
                    .child(div().text_size(12).font_semibold().text_color(t.foreground).child(m.sender))
                    .child(div().text_size(11).text_color(t.dim).child(`→ ${m.recipient}`))
                    .child(div().flex_1())
                    .child(div().text_size(10.5).text_color(t.dim).child(formatTimestamp(m.ts))),
                )
                .child(div().text_size(12).line_height("18px").text_color(t.foreground).child(preview))
                .when(m.pending_for.length > 0, (el) =>
                  el.child(
                    h_flex()
                      .gap(4)
                      .items_center()
                      .flex_wrap()
                      .child(div().text_size(10.5).text_color(t.blocked).child("Pending for:"))
                      .children(
                        m.pending_for.map((p) =>
                          div()
                            .px(5)
                            .py(1)
                            .rounded(4)
                            .bg(t.blocked + "20")
                            .text_size(10)
                            .text_color(t.blocked)
                            .child(p),
                        ),
                      ),
                  ),
                );
            }),
          ),
      )
      .child(this.composeBar(t));
  }

  membersTab(t) {
    const liveTerms = terminals();
    const livePanes = panes();
    const members = this.board?.members ?? [];
    return v_flex()
      .id("xmsg-members")
      .flex_1()
      .min_h(0)
      .overflow_y_scrollbar()
      .p(12)
      .gap(8)
      .when(members.length === 0, (el) =>
        el.child(div().p(12).text_size(12).text_color(t.dim).child("No registered members in this project.")),
      )
      .children(members.map((m) => this.memberCard(t, m, liveTerms, livePanes)));
  }

  overviewTab(t, summary) {
    const cfg = this.config();
    const stat = (label, value, color = t.foreground) =>
      v_flex()
        .flex_1()
        .p(10)
        .gap(3)
        .rounded(8)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(11).text_color(t.dim).child(label))
        .child(div().text_size(18).font_semibold().text_color(color).child(String(value)));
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
          .child(stat("Messages", summary.totalMessages))
          .child(stat("Pending", this.board?.pending ?? 0, (this.board?.pending ?? 0) > 0 ? t.blocked : t.ansi2))
          .child(stat("Handoffs", summary.handoffs, t.accent))
          .child(stat("Members", summary.memberCount)),
      )
      .child(
        v_flex()
          .p(12)
          .gap(6)
          .rounded(8)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(12)
          .child(div().font_semibold().text_color(t.foreground).child("Project Isolation Context"))
          .child(div().text_color(t.muted).child(`Project: ${this.board?.project ?? "(none)"}`))
          .child(div().text_color(t.muted).child(`Hub OMS Room: ${this.board?.room || "(uninitialized)"}`))
          .child(div().text_color(t.muted).child(`State Root: ${cfg.root}`))
          .child(div().text_color(t.muted).child(`Waiting Roster: ${this.board?.waiting?.length ? this.board.waiting.join(", ") : "none"}`))
          .child(div().text_color(t.muted).child(`Pending Outbox Total: ${summary.pendingOutTotal}`))
          .child(div().text_color(t.dim).child("Keys: 1/2/3 tabs · j/k select · r refresh · s sync (wake OFF)")),
      );
  }

  render(cx) {
    const t = theme();
    const summary = summarizeBoard(this.board);
    return v_flex()
      .id("xmsg-board-root")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKeyDown(e, cx))
      .size_full()
      .min_h(0)
      .bg(t.background)
      .text_color(t.foreground)
      .text_size(12.5)
      .child(this.header(t, summary))
      .when(Boolean(this.error), (el) =>
        el.child(
          h_flex()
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
            .child(div().flex_1().text_size(11.5).text_color(t.ansi1).child(this.error))
            .child(
              div()
                .id("xmsg-err-dismiss")
                .px(6)
                .py(1)
                .rounded(4)
                .cursor_pointer()
                .text_color(t.foreground)
                .on_click((_e, cx) => {
                  this.error = null;
                  cx.notify();
                })
                .child("✕"),
            ),
        ),
      )
      .when(!this.board && !this.error, (el) =>
        el.child(
          v_flex()
            .flex_1()
            .p(16)
            .gap(6)
            .child(
              div()
                .text_size(13)
                .font_medium()
                .text_color(t.muted)
                .child(this.loading ? "Loading project board…" : "No xmsg projects found at configured state root."),
            )
            .child(
              div()
                .text_size(11.5)
                .text_color(t.dim)
                .child("Pass --props '{\"root\":\"<state_dir>\",\"bin\":\"<herdr-xmsg>\"}' or set shared xmsg.root / xmsg.bin."),
            ),
        ),
      )
      .when(Boolean(this.board) && this.tab === "board", (el) => el.child(this.boardTab(t)))
      .when(Boolean(this.board) && this.tab === "members", (el) => el.child(this.membersTab(t)))
      .when(Boolean(this.board) && this.tab === "overview", (el) => el.child(this.overviewTab(t, summary)));
  }
}
