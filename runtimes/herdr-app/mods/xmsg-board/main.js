// Per-Project xmsg Board v2 mod for Herdr (Hide 4-state Attention Triage + structured handoffs).
// Talks to `herdr-xmsg` across `--repo`, registry (no `--root`), and `--root`/`--demo` modes.
// Wake is strictly CLI/watch-only: neither "Sync Now" nor compose ever passes `--wake`.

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
  HANDOFF_FIELDS,
  MAX_BODY_BYTES,
  TABS,
  TRIAGE_BUCKETS,
  advanceSeenCursor,
  buildBoardArgs,
  buildListProjectsArgs,
  buildSendArgs,
  buildSyncArgs,
  buildTriageQueue,
  createRequestTracker,
  filterMessages,
  findOldestUnread,
  formatStructuredHandoff,
  formatTimestamp,
  isBoardReadOnly,
  isMessageNeedsYou,
  isMessageUnread,
  parseBoardSnapshot,
  parseProjectEntries,
  parseSeenMap,
  parseSendResult,
  parseStructuredHandoff,
  resolveEffectiveConfig,
  resolveRetryMessageId,
  selectActiveProject,
  serializeSeenMap,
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
    this.includeArchived = false;
    this.activeProject = cfg.project;
    this.board = null;
    this.tab = "board";
    this.filter = "all";
    this.newestFirst = true;
    this.selectedId = null;
    this.selectedMember = null;
    this.loading = false;
    this.syncing = false;
    this.sending = false;
    this.composeKind = "note";
    this.composeTo = "all";
    this.focusedInputs = new Set();
    this.pendingDraft = null;
    this.lastSentId = null;
    this.error = null;
    this.lastUpdatedAt = null;
    this.lastSyncAt = null;
    this.seenMap = parseSeenMap(shared("xmsg.seen"));
    this.tracker = createRequestTracker();
    this.handle = cx.focus_handle();
    this.composeInput = null;
    this.handoffInputs = {};

    // `herdr-app check` executes init(); never spawn timers, host inputs, or exec() during check.
    if (checking()) return;

    const p = props();
    if (p && typeof p === "object") {
      if (typeof p.bin === "string" && p.bin.trim()) setShared("xmsg.bin", p.bin.trim());
      // Never persist ephemeral --demo temp roots or single-pane --repo pins to shared state.
      if (!this.isDemo && !p.repo) {
        if (typeof p.root === "string" && p.root.trim()) setShared("xmsg.root", p.root.trim());
        if (typeof p.project === "string" && p.project.trim()) setShared("xmsg.project", p.project.trim());
      }
    }

    this.composeInput = this.makeInput("body", "Note or handoff detail (<=3400B, wake OFF)…", true);
    this.handoffInputs = {
      task: this.makeInput("task", "task: short summary"),
      ref: this.makeInput("ref", "ref: branch / commit / path"),
      next: this.makeInput("next", "next: owner or next step"),
      needs: this.makeInput("needs", "needs: blocker or review ask"),
    };

    this.listenCommands(cx);
    this.refresh(cx, true);
    cx.timer.every(POLL_MS, (cx) => {
      if (window()?.visible === false) return;
      if (!this.loading && !this.syncing && !this.sending) this.refresh(cx, false);
    });
  }

  makeInput(key, placeholder, submitOnEnter = false) {
    const input = InputState.new({ placeholder });
    input.on("change", (_e, cx) => cx.notify());
    input.on("focus", () => {
      this.focusedInputs.add(key);
    });
    input.on("blur", () => {
      this.focusedInputs.delete(key);
    });
    if (submitOnEnter) {
      input.on("submit", (_e, cx) => this.sendCompose(cx));
    }
    return input;
  }

  isComposeFocused() {
    return this.focusedInputs.size > 0;
  }

  clearHandoffInputs() {
    for (const k of HANDOFF_FIELDS) {
      this.handoffInputs[k]?.set_value("");
    }
  }

  close() {
    this.composeInput?.release();
    for (const k of HANDOFF_FIELDS) {
      this.handoffInputs[k]?.release();
    }
  }

  config() {
    return resolveEffectiveConfig(
      props(),
      this.overrideCfg,
      {
        bin: shared("xmsg.bin"),
        root: shared("xmsg.root"),
        project: shared("xmsg.project"),
      },
      home(),
    );
  }

  resetProjectView(nextProject = null, { clearProjects = false } = {}) {
    // Invalidate view epoch & clear previous project snapshot/draft immediately to prevent cross-project bleed.
    this.tracker.invalidateView();
    if (clearProjects) this.projects = [];
    this.activeProject = nextProject;
    this.board = null;
    this.selectedId = null;
    this.selectedMember = null;
    this.composeTo = "all";
    this.pendingDraft = null;
    this.composeInput?.set_value("");
    this.clearHandoffInputs();
    this.lastSentId = null;
    this.error = null;
  }

  seenForActive() {
    return (this.activeProject && this.seenMap[this.activeProject]) || {};
  }

  markMemberSeen(member, seq, cx) {
    if (!this.activeProject || !member || !seq) return;
    const next = advanceSeenCursor(this.seenMap, this.activeProject, member, seq);
    if (next !== this.seenMap) {
      this.seenMap = next;
      if (!this.isDemo) setShared("xmsg.seen", serializeSeenMap(next));
      cx?.notify();
    }
  }

  markAllSeen(cx) {
    if (!this.activeProject || !this.board) return;
    let next = this.seenMap;
    for (const m of this.board.messages ?? []) {
      if (m.sender && m.sender !== "hub") {
        next = advanceSeenCursor(next, this.activeProject, m.sender, m.seq);
      }
    }
    if (next !== this.seenMap) {
      this.seenMap = next;
      if (!this.isDemo) setShared("xmsg.seen", serializeSeenMap(next));
      cx?.notify();
    }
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
          if (typeof data.repo === "string" && data.repo.trim()) {
            nextCfg.repo = data.repo.trim();
            nextCfg.pinned = true;
          } else if (typeof data.root === "string" && data.root.trim()) {
            nextCfg.root = data.root.trim();
            if (!isDemo) setShared("xmsg.root", nextCfg.root);
          }
          if (typeof data.project === "string" && data.project.trim()) {
            nextCfg.project = data.project.trim();
            nextCfg.pinned = true;
            if (!isDemo && !nextCfg.repo) setShared("xmsg.project", nextCfg.project);
          }
          this.isDemo = isDemo;
          this.overrideCfg = nextCfg;
          this.resetProjectView(nextCfg.project ?? null, { clearProjects: true });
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
    const cfg = this.config();
    if (cfg.mode === "repo") return;
    if (!project || project === this.activeProject) return;
    this.resetProjectView(project);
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
        if (cfg.mode === "repo") {
          const boardRes = await exec(cfg.bin, buildBoardArgs(cfg), { timeout: EXEC_TIMEOUT_MS });
          if (!this.tracker.isCurrentView(tok)) return;
          if (boardRes.code !== 0) {
            this.board = null;
            this.activeProject = cfg.project ?? null;
            throw new Error((boardRes.stderr || boardRes.stdout || `board exited ${boardRes.code}`).trim());
          }
          const snap = parseBoardSnapshot(boardRes.stdout, cfg.project);
          this.board = snap;
          this.activeProject = snap.project;
          this.projects = [
            { project: snap.project, repo: snap.repo ?? cfg.repo, status: snap.status, missing: snap.status === "missing" },
          ];
          this.error = null;
          this.lastUpdatedAt = Date.now();
          return;
        }

        let projects = this.projects;
        if (reloadProjects || projects.length === 0) {
          const listRes = await exec(
            cfg.bin,
            buildListProjectsArgs(cfg, { includeArchived: this.includeArchived }),
            { timeout: EXEC_TIMEOUT_MS },
          );
          if (!this.tracker.isCurrentView(tok)) return;
          if (listRes.code !== 0) {
            throw new Error((listRes.stderr || listRes.stdout || `list-projects exited ${listRes.code}`).trim());
          }
          projects = parseProjectEntries(listRes.stdout);
          this.projects = projects;
        }

        const strictPin = Boolean(cfg.pinned && cfg.project && (!this.activeProject || this.activeProject === cfg.project));
        const nextProject = selectActiveProject(projects, this.activeProject, cfg.project, {
          strict: strictPin,
          includeArchived: this.includeArchived,
        });
        if (nextProject !== this.activeProject) {
          this.pendingDraft = null;
          this.composeTo = "all";
          this.composeInput?.set_value("");
          this.clearHandoffInputs();
        }
        this.activeProject = nextProject;
        if (!nextProject) {
          this.board = null;
          if (strictPin) {
            const match = projects.find((e) => e.project === cfg.project);
            this.error = match?.missing
              ? `Pinned project '${cfg.project}' repo is missing (reattach or prune).`
              : match?.status === "archived"
                ? `Pinned project '${cfg.project}' is archived (enable Archived toggle to inspect read-only).`
                : `Pinned project '${cfg.project}' not found (no fallback).`;
          } else {
            this.error = null;
          }
          this.lastUpdatedAt = Date.now();
          return;
        }

        const boardRes = await exec(cfg.bin, buildBoardArgs(cfg, nextProject), {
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

  activeEntry() {
    return this.projects.find((e) => e.project === this.activeProject) ?? null;
  }

  composePayloadText() {
    const body = (this.composeInput?.value() ?? "").trim();
    if (this.composeKind !== "handoff") return body;
    return formatStructuredHandoff({
      task: this.handoffInputs.task?.value() ?? "",
      ref: this.handoffInputs.ref?.value() ?? "",
      next: this.handoffInputs.next?.value() ?? "",
      needs: this.handoffInputs.needs?.value() ?? "",
      body,
    });
  }

  syncNow(cx) {
    if (this.syncing || !this.activeProject || isBoardReadOnly(this.board, this.activeEntry())) return;
    const project = this.activeProject;
    const tok = this.tracker.begin("sync");
    const cfg = this.config();
    this.syncing = this.tracker.isBusy("sync");
    this.error = null;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        // Explicit one-shot sync with wake strictly OFF (never passes --wake).
        const syncRes = await exec(cfg.bin, buildSyncArgs(cfg, project), {
          timeout: EXEC_TIMEOUT_MS,
        });
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        if (syncRes.code !== 0) {
          throw new Error((syncRes.stderr || syncRes.stdout || `sync exited ${syncRes.code}`).trim());
        }
        const boardRes = await exec(cfg.bin, buildBoardArgs(cfg, project), {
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
    if (this.sending || !this.activeProject || isBoardReadOnly(this.board, this.activeEntry())) return;
    const project = this.activeProject;
    const text = this.composePayloadText();
    const members = this.board?.members ?? [];
    const validationErr = validateCompose({
      project,
      to: this.composeTo,
      kind: this.composeKind,
      text,
      members,
      status: this.board?.status ?? "active",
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
        const args = buildSendArgs(cfg, project, pinnedDraft);
        const sendRes = await exec(cfg.bin, args, { timeout: EXEC_TIMEOUT_MS });
        if (sendRes.code !== 0) {
          throw new Error((sendRes.stderr || sendRes.stdout || `send exited ${sendRes.code}`).trim());
        }
        const sent = parseSendResult(sendRes.stdout);
        if (this.activeProject === project && this.pendingDraft?.messageId === messageId) {
          this.lastSentId = sent.id;
          this.pendingDraft = null;
          this.composeInput?.set_value("");
          this.clearHandoffInputs();
        }
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        const boardRes = await exec(cfg.bin, buildBoardArgs(cfg, project), {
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

  jumpOldestUnread(cx) {
    const oldest = findOldestUnread(this.board, this.seenForActive());
    if (!oldest) return;
    this.tab = "board";
    this.filter = "all";
    this.selectedId = oldest.id;
    if (oldest.sender && oldest.sender !== "hub") {
      this.markMemberSeen(oldest.sender, oldest.seq, cx);
    }
    cx.notify();
  }

  moveSelection(delta, cx) {
    if (this.tab === "members") {
      const queue = buildTriageQueue(this.board, terminals(), panes(), this.seenForActive());
      if (!queue.items.length) return;
      const idx = queue.items.findIndex((it) => it.member.name === this.selectedMember);
      const next = idx < 0 ? 0 : Math.max(0, Math.min(queue.items.length - 1, idx + delta));
      this.selectedMember = queue.items[next].member.name;
      cx.notify();
      return;
    }
    const visible = filterMessages(this.board?.messages ?? [], this.filter, this.newestFirst, this.seenForActive());
    if (!visible.length) return;
    const idx = visible.findIndex((m) => m.id === this.selectedId);
    const next = idx < 0 ? 0 : Math.max(0, Math.min(visible.length - 1, idx + delta));
    const chosen = visible[next];
    this.selectedId = chosen.id;
    if (chosen.sender && chosen.sender !== "hub") {
      this.markMemberSeen(chosen.sender, chosen.seq, cx);
    }
    cx.notify();
  }

  activateSelectedMember(cx) {
    if (this.tab !== "members" || !this.selectedMember) return;
    const queue = buildTriageQueue(this.board, terminals(), panes(), this.seenForActive());
    const item = queue.items.find((it) => it.member.name === this.selectedMember);
    if (!item) return;
    if (item.latestSeq > 0) this.markMemberSeen(item.member.name, item.latestSeq, cx);
    if (item.live.action) {
      run(item.live.action.command, item.live.action.args);
    }
  }

  onKeyDown(e, cx) {
    if (this.isComposeFocused()) return;
    if (e.key === "1") this.tab = "board";
    else if (e.key === "2") this.tab = "members";
    else if (e.key === "3") this.tab = "overview";
    else if (e.key === "u") { this.jumpOldestUnread(cx); return; }
    else if (e.key === "r") { this.refresh(cx, true); return; }
    else if (e.key === "s") { this.syncNow(cx); return; }
    else if (e.key === "j" || e.key === "down") { this.moveSelection(1, cx); return; }
    else if (e.key === "k" || e.key === "up") { this.moveSelection(-1, cx); return; }
    else if (e.key === "enter" && this.tab === "members") { this.activateSelectedMember(cx); return; }
    else if (e.key === "escape") { this.selectedId = null; this.selectedMember = null; }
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

  badge(t, label, color) {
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

  statusColor(t, status) {
    if (status === "working") return t.working;
    if (status === "blocked") return t.blocked;
    if (status === "done") return t.done;
    if (status === "idle" || status === "live") return t.idle ?? t.ansi2;
    if (status === "offline" || status === "finished") return t.ansi1;
    return t.dim;
  }

  bucketColor(t, bucket) {
    if (bucket === "needs_you") return t.blocked;
    if (bucket === "unread") return t.accent;
    if (bucket === "working") return t.working;
    return t.dim;
  }

  projectStatusColor(t, status) {
    if (status === "paused") return t.blocked;
    if (status === "archived") return t.muted;
    if (status === "missing") return t.ansi1;
    return t.ansi2;
  }

  kindColor(t, kind) {
    if (kind === "handoff") return t.accent;
    if (kind === "question") return t.blocked;
    if (kind === "decision") return t.ansi2;
    if (kind === "answer") return t.ansi4;
    return t.muted;
  }

  header(t, summary, triage) {
    const cfg = this.config();
    const pending = this.board?.pending ?? 0;
    const status = this.board?.status ?? this.activeEntry()?.status ?? "active";
    const readOnly = isBoardReadOnly(this.board, this.activeEntry());
    const policy = this.board?.policy;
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
          .when(Boolean(this.activeProject), (el) => el.child(this.badge(t, this.activeProject, t.accent)))
          .when(cfg.mode === "repo", (el) => el.child(this.badge(t, "repo-pin", t.ansi4)))
          .when(Boolean(this.board) && status !== "active", (el) =>
            el.child(this.badge(t, status, this.projectStatusColor(t, status))),
          )
          .when(pending > 0, (el) => el.child(this.badge(t, `${pending} pending`, t.blocked)))
          .when(summary.errorMembers > 0, (el) => el.child(this.badge(t, `${summary.errorMembers} err`, t.ansi1)))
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
              .bg(this.syncing || !this.activeProject || readOnly ? t.raised : t.solid)
              .text_size(11.5)
              .font_medium()
              .text_color(this.syncing || !this.activeProject || readOnly ? t.dim : t.solid_foreground)
              .cursor_pointer()
              .tooltip(readOnly ? "Locked: project is archived or missing" : "One-shot sync (wake OFF) (s)")
              .on_click((_e, cx) => this.syncNow(cx))
              .child(this.syncing ? "Syncing…" : readOnly ? "Locked" : "Sync Now"),
          ),
      )
      .when(cfg.mode !== "repo", (el) =>
        el.child(
          h_flex()
            .items_center()
            .gap(5)
            .flex_wrap()
            .child(div().text_size(11).text_color(t.dim).child("Projects:"))
            .when(this.projects.length === 0, (el2) =>
              el2.child(div().text_size(11).text_color(t.dim).child("(none)")),
            )
            .children(
              this.projects
                .filter((e) => this.includeArchived || e.status !== "archived")
                .map((e) => {
                  const suffix =
                    e.missing ? " [missing]" : e.status === "archived" ? " [arch]" : e.status === "paused" ? " [paused]" : "";
                  return this.pill(
                    t,
                    `proj-${e.project}`,
                    `${e.project}${suffix}`,
                    e.project === this.activeProject,
                    (_e, cx) => this.selectProject(e.project, cx),
                    e.missing ? t.ansi1 : e.status === "archived" ? t.muted : t.accent,
                  );
                }),
            )
            .child(div().flex_1())
            .child(
              this.pill(
                t,
                "toggle-archived",
                this.includeArchived ? "Archived: ON" : "Archived",
                this.includeArchived,
                (_e, cx) => {
                  this.includeArchived = !this.includeArchived;
                  this.refresh(cx, true);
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
          .when(Boolean(this.board), (el) =>
            el.child(
              h_flex()
                .gap(5)
                .items_center()
                .child(this.badge(t, syncLabel, policy?.auto_sync ? t.ansi2 : t.dim))
                .child(this.badge(t, wakeLabel, policy?.wake_enabled ? t.blocked : t.dim)),
            ),
          ),
      )
      .when(Boolean(this.board), (el) =>
        el.child(
          h_flex()
            .items_center()
            .gap(5)
            .flex_wrap()
            .children(
              TRIAGE_BUCKETS.map((b) => {
                const count = triage.counts[b.id] ?? 0;
                const color = this.bucketColor(t, b.id);
                return this.pill(
                  t,
                  `triage-hdr-${b.id}`,
                  `${b.label}: ${count}`,
                  count > 0 && (b.id === "needs_you" || b.id === "unread"),
                  (_e, cx) => {
                    this.tab = "members";
                    cx.notify();
                  },
                  color,
                );
              }),
            )
            .child(div().flex_1())
            .when(hasUnread, (el2) =>
              el2.child(
                this.pill(
                  t,
                  "jump-oldest-unread",
                  "Oldest Unread (u)",
                  true,
                  (_e, cx) => this.jumpOldestUnread(cx),
                  t.accent,
                ),
              ),
            ),
        ),
      );
  }

  triageCard(t, item) {
    const { member, live, bucket, reason, snippet, latestSeq, unreadCount } = item;
    const stColor = this.statusColor(t, live.liveStatus);
    const bColor = this.bucketColor(t, bucket);
    const selected = this.selectedMember === member.name;
    const waiting = this.board?.waiting?.includes(member.name);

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
        this.selectedMember = member.name;
        if (latestSeq > 0) this.markMemberSeen(member.name, latestSeq, cx);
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
              .child(this.badge(t, reason, bColor))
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
              .when(waiting, (el) => el.child(this.badge(t, "waiting", t.blocked))),
          )
          .when(Boolean(snippet), (el) =>
            el.child(div().text_size(11).text_color(t.muted).child(snippet)),
          )
          .when(Boolean(member.last_error), (el) =>
            el.child(div().text_size(11).text_color(t.ansi1).child(`error: ${member.last_error}`)),
          ),
      )
      .when(member.pending_out > 0, (el) => el.child(this.badge(t, `out:${member.pending_out}`, t.accent)))
      .when(unreadCount > 0 && latestSeq > 0, (el) =>
        el.child(
          div()
            .id(`seen-${member.name}`)
            .px(6)
            .py(2)
            .rounded(5)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(10.5)
            .text_color(t.muted)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).text_color(t.foreground))
            .on_click((_e, cx) => {
              cx.stop_propagation();
              this.markMemberSeen(member.name, latestSeq, cx);
            })
            .child("Seen"),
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
            .on_click((_e, cx) => {
              cx.stop_propagation();
              if (latestSeq > 0) this.markMemberSeen(member.name, latestSeq, cx);
              run(live.action.command, live.action.args);
            })
            .child(`↗ ${live.action.label}`),
        ),
      );
  }

  handoffInputBox(t, key) {
    const input = this.handoffInputs[key];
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

  composeBar(t) {
    const readOnly = isBoardReadOnly(this.board, this.activeEntry());
    if (readOnly) {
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
            .child(`Compose & Sync locked: project is ${this.board?.status ?? "unavailable"} (read-only).`),
        );
    }

    const members = this.board?.members ?? [];
    const recipients = ["all", ...members.map((m) => m.name)];
    const payload = this.composePayloadText();
    const byteCount = utf8ByteLength(payload);
    const overLimit = byteCount > MAX_BODY_BYTES;
    const isRetry = Boolean(
      this.pendingDraft &&
        this.pendingDraft.project === this.activeProject &&
        this.pendingDraft.kind === this.composeKind &&
        this.pendingDraft.to === this.composeTo &&
        this.pendingDraft.text === payload,
    );
    const canSend = !this.sending && Boolean(this.activeProject) && payload.length > 0 && !overLimit;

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
              .child(`${byteCount}/${MAX_BODY_BYTES} B · wake OFF`),
          ),
      )
      .when(this.composeKind === "handoff", (el) =>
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
                  .children(pair.map((k) => this.handoffInputBox(t, k)).filter(Boolean)),
              ),
            ),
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
              .tooltip("Send via herdr-xmsg (wake strictly OFF)")
              .on_click((_e, cx) => this.sendCompose(cx))
              .child(this.sending ? "Sending…" : isRetry ? "Retry" : "Send"),
          ),
      );
  }

  renderMessageBody(t, m, selected) {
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

  boardTab(t) {
    const seen = this.seenForActive();
    const visible = filterMessages(this.board?.messages ?? [], this.filter, this.newestFirst, seen);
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
              this.pill(
                t,
                `flt-${f.id}`,
                f.label,
                this.filter === f.id,
                (_e, cx) => {
                  this.filter = f.id;
                  cx.notify();
                },
                f.id === "needs_you" ? t.blocked : f.id === "unread" ? t.accent : null,
              ),
            ),
          )
          .child(div().flex_1())
          .child(
            this.pill(t, "mark-all-seen", "Mark Seen", false, (_e, cx) => this.markAllSeen(cx)),
          )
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
                  this.selectedId = selected ? null : m.id;
                  if (m.sender && m.sender !== "hub") this.markMemberSeen(m.sender, m.seq, cx);
                  cx.notify();
                })
                .child(
                  h_flex()
                    .gap(6)
                    .items_center()
                    .child(div().text_size(11).font_semibold().text_color(t.dim).child(`#${m.seq}`))
                    .child(this.badge(t, m.kind, kc))
                    .when(needs, (el) => el.child(this.badge(t, "Needs You", t.blocked)))
                    .when(unread, (el) => el.child(this.badge(t, "Unread", t.accent)))
                    .child(div().text_size(12).font_semibold().text_color(t.foreground).child(m.sender))
                    .child(div().text_size(11).text_color(t.dim).child(`→ ${m.recipient}`))
                    .child(div().flex_1())
                    .child(div().text_size(10.5).text_color(t.dim).child(formatTimestamp(m.ts))),
                )
                .child(this.renderMessageBody(t, m, selected))
                .when(m.pending_for.length > 0, (el) =>
                  el.child(
                    h_flex()
                      .gap(4)
                      .items_center()
                      .flex_wrap()
                      .child(div().text_size(10.5).text_color(t.blocked).child("Pending for:"))
                      .children(
                        m.pending_for.map((p) => this.badge(t, p, t.blocked)),
                      ),
                  ),
                );
            }),
          ),
      )
      .child(this.composeBar(t));
  }

  membersTab(t, triage) {
    const hasMembers = (this.board?.members?.length ?? 0) > 0;
    return v_flex()
      .id("xmsg-members")
      .flex_1()
      .min_h(0)
      .overflow_y_scrollbar()
      .p(12)
      .gap(10)
      .when(!hasMembers, (el) =>
        el.child(div().p(12).text_size(12).text_color(t.dim).child("No registered members in this project.")),
      )
      .children(
        TRIAGE_BUCKETS.filter((b) => triage.buckets[b.id].length > 0).map((b) =>
          v_flex()
            .gap(6)
            .child(
              h_flex()
                .gap(6)
                .items_center()
                .child(this.badge(t, b.label, this.bucketColor(t, b.id)))
                .child(div().text_size(11).text_color(t.dim).child(`${triage.buckets[b.id].length}`)),
            )
            .children(triage.buckets[b.id].map((item) => this.triageCard(t, item))),
        ),
      );
  }

  overviewTab(t, summary, triage) {
    const cfg = this.config();
    const pol = this.board?.policy;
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
          .child(stat("Needs You", triage.counts.needs_you, triage.counts.needs_you > 0 ? t.blocked : t.dim))
          .child(stat("Unread", triage.counts.unread, triage.counts.unread > 0 ? t.accent : t.dim))
          .child(stat("Working", triage.counts.working, triage.counts.working > 0 ? t.working : t.dim))
          .child(stat("Seen", triage.counts.seen, t.dim)),
      )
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
          .child(div().font_semibold().text_color(t.foreground).child("Project Isolation & Policy (Read-Only)"))
          .child(div().text_color(t.muted).child(`Mode: ${cfg.mode}${cfg.pinned ? " (pinned)" : ""}`))
          .child(div().text_color(t.muted).child(`Project: ${this.board?.project ?? "(none)"} · status: ${this.board?.status ?? "unknown"}`))
          .child(div().text_color(t.muted).child(`Repo: ${this.board?.repo ?? cfg.repo ?? "(legacy --root)"}`))
          .when(Boolean(cfg.root), (el) => el.child(div().text_color(t.muted).child(`State Root: ${cfg.root}`)))
          .child(div().text_color(t.muted).child(`Hub OMS Room: ${this.board?.room || "(uninitialized)"}`))
          .child(
            div()
              .text_color(t.muted)
              .child(
                `Policy: auto_sync=${pol?.auto_sync ? `ON (${pol.sync_interval_s}s)` : "OFF"} · watch_wake=${pol?.wake_enabled ? `ON (cooldown ${pol.wake_cooldown_s}s)` : "OFF"} (CLI/watch-only)`,
              ),
          )
          .child(div().text_color(t.muted).child(`Waiting Roster: ${this.board?.waiting?.length ? this.board.waiting.join(", ") : "none"}`))
          .child(div().text_color(t.muted).child(`Pending Outbox Total: ${summary.pendingOutTotal}`))
          .child(div().text_color(t.dim).child("Keys: 1/2/3 tabs · j/k nav · u oldest unread · Enter focus · r refresh · s sync (wake OFF)")),
      );
  }

  render(cx) {
    const t = theme();
    const summary = summarizeBoard(this.board);
    const triage = buildTriageQueue(this.board, terminals(), panes(), this.seenForActive());
    return v_flex()
      .id("xmsg-board-root")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKeyDown(e, cx))
      .size_full()
      .min_h(0)
      .bg(t.background)
      .text_color(t.foreground)
      .text_size(12.5)
      .child(this.header(t, summary, triage))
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
                .child(this.loading ? "Loading project board…" : "No active xmsg projects found."),
            )
            .child(
              div()
                .text_size(11.5)
                .text_color(t.dim)
                .child("Launch with `xmsg-board --repo <dir>`, `xmsg-board --project <id>`, or `xmsg-board --demo`."),
            ),
        ),
      )
      .when(Boolean(this.board) && this.tab === "board", (el) => el.child(this.boardTab(t)))
      .when(Boolean(this.board) && this.tab === "members", (el) => el.child(this.membersTab(t, triage)))
      .when(Boolean(this.board) && this.tab === "overview", (el) => el.child(this.overviewTab(t, summary, triage)));
  }
}
