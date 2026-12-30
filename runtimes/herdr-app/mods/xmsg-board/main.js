// Per-Project xmsg Board v2 controller for Herdr (acyclic: main.js -> views.js -> ui.js -> state.js).
// Talks to `herdr-xmsg` across `--repo`, registry (no `--root`), and `--root`/`--demo` modes.
// Wake is strictly CLI/watch-only: neither "Sync Now" nor compose ever passes `--wake`.

import { View } from "gpui-kit";
import { v_flex, InputState } from "gpui-base";
import { appHome, checking, exec, home, nextCommand, panes, props, readTextFile, run, setShared, shared, terminals, theme, window } from "herdr";
import {
  HANDOFF_FIELDS, advanceSeenCursor, buildBoardArgs, buildListProjectsArgs, buildSendArgs, buildSyncArgs,
  buildTriageQueue, createRequestTracker, describeStrictPinError, filterMessages, findOldestUnread,
  formatStructuredHandoff, isBoardReadOnly, parseBoardSnapshot, parseProjectEntries, parseSeenMap,
  parseSendResult, parseTargetReload, updateOpsStatus, resolveEffectiveConfig, resolveRetryMessageId, selectActiveProject,
  serializeSeenMap, summarizeBoard, validateCompose,
} from "./state.js";
import { renderBoardTab, renderEmptyState, renderErrorBanner, renderHeader, renderMembersTab, renderOverviewTab } from "./views.js";

const POLL_MS = 10000;
const EXEC_TIMEOUT_MS = 30000;

export default class XmsgBoard extends View {
  init(_props, cx) {
    this.overrideCfg = null;
    this.isDemo = Boolean(props()?.demo);
    const cfg = this.config();
    Object.assign(this, {
      projects: [], includeArchived: false, activeProject: cfg.project, board: null,
      tab: "board", filter: "all", newestFirst: true, selectedId: null, selectedMember: null,
      loading: false, syncing: false, sending: false, composeKind: "note", composeTo: "all",
      focusedInputs: new Set(), pendingDraft: null, lastSentId: null, error: null,
      lastUpdatedAt: null, lastSyncAt: null, opsStatus: null, opsSeq: 0, seenMap: parseSeenMap(shared("xmsg.seen")),
      handle: cx.focus_handle(), composeInput: null, handoffInputs: {},
    });
    this.tracker = createRequestTracker();

    // `herdr-app check` executes init(); never spawn timers, host inputs, or exec() during check.
    if (checking()) return;

    const p = props();
    if (p && typeof p === "object") {
      if (typeof p.bin === "string" && p.bin.trim()) setShared("xmsg.bin", p.bin.trim());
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
    input.on("focus", () => this.focusedInputs.add(key));
    input.on("blur", () => this.focusedInputs.delete(key));
    if (submitOnEnter) input.on("submit", (_e, cx) => this.sendCompose(cx));
    return input;
  }

  isComposeFocused() { return this.focusedInputs.size > 0; }
  clearHandoffInputs() { for (const k of HANDOFF_FIELDS) this.handoffInputs[k]?.set_value(""); }
  close() {
    this.composeInput?.release();
    for (const k of HANDOFF_FIELDS) this.handoffInputs[k]?.release();
  }

  config() {
    return resolveEffectiveConfig(
      props(),
      this.overrideCfg,
      { bin: shared("xmsg.bin"), root: shared("xmsg.root"), project: shared("xmsg.project") },
      home(),
    );
  }

  resetProjectView(nextProject = null, { clearProjects = false } = {}) {
    this.tracker.invalidateView();
    if (clearProjects) this.projects = [];
    Object.assign(this, { activeProject: nextProject, board: null, selectedId: null, selectedMember: null, composeTo: "all", pendingDraft: null, lastSentId: null, error: null, opsStatus: null, opsSeq: this.opsSeq + 1 });
    this.composeInput?.set_value("");
    this.clearHandoffInputs();
  }

  seenForActive() { return (this.activeProject && this.seenMap[this.activeProject]) || {}; }

  persistSeen(next, cx) {
    if (next === this.seenMap) return;
    this.seenMap = next;
    if (!this.isDemo) setShared("xmsg.seen", serializeSeenMap(next));
    cx?.notify();
  }

  markMemberSeen(member, seq, cx) {
    if (this.activeProject && member && seq) this.persistSeen(advanceSeenCursor(this.seenMap, this.activeProject, member, seq), cx);
  }

  markAllSeen(cx) {
    if (!this.activeProject || !this.board) return;
    let next = this.seenMap;
    for (const m of this.board.messages ?? []) {
      if (m.sender && m.sender !== "hub") next = advanceSeenCursor(next, this.activeProject, m.sender, m.seq);
    }
    this.persistSeen(next, cx);
  }

  async runCli(cfg, args, label) {
    const res = await exec(cfg.bin, args, { timeout: EXEC_TIMEOUT_MS });
    if (res.code !== 0) throw new Error((res.stderr || res.stdout || `${label} exited ${res.code}`).trim());
    return res.stdout;
  }

  listenCommands(cx) {
    cx.spawn(async (cx) => {
      for (;;) {
        const cmd = await nextCommand();
        if (cmd === "focus") this.handle.focus();
        else if (cmd === "reload") await this.reloadFromLauncher(cx);
        else if (cmd === "refresh") this.refresh(cx, true);
        else if (cmd === "sync") this.syncNow(cx);
        cx.notify();
      }
    });
  }

  async reloadFromLauncher(cx) {
    try {
      const parsed = parseTargetReload(await readTextFile(`${appHome()}/xmsg-board/target.json`));
      if (parsed) {
        for (const [k, v] of Object.entries(parsed.sharedUpdates)) setShared(k, v);
        this.isDemo = parsed.isDemo;
        this.overrideCfg = parsed.nextCfg;
        this.resetProjectView(parsed.nextCfg.project ?? null, { clearProjects: true });
        this.refresh(cx, true);
        return;
      }
    } catch { /* Fall back to regular refresh if target.json is absent/unreadable. */ }
    this.refresh(cx, true);
  }

  selectProject(project, cx) {
    if (this.config().mode === "repo" || !project || project === this.activeProject) return;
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
    this.refreshOps(cx, cfg);

    cx.spawn(async (cx) => {
      try {
        if (cfg.mode === "repo") {
          const snap = parseBoardSnapshot(await this.runCli(cfg, buildBoardArgs(cfg), "board"), cfg.project);
          if (!this.tracker.isCurrentView(tok)) return;
          this.board = snap;
          this.activeProject = snap.project;
          this.projects = [{ project: snap.project, repo: snap.repo ?? cfg.repo, status: snap.status, missing: snap.status === "missing" }];
          this.error = null;
          this.lastUpdatedAt = Date.now();
          return;
        }

        let projects = this.projects;
        if (reloadProjects || projects.length === 0) {
          const out = await this.runCli(cfg, buildListProjectsArgs(cfg, { includeArchived: this.includeArchived }), "list-projects");
          if (!this.tracker.isCurrentView(tok)) return;
          projects = parseProjectEntries(out);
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
          this.error = strictPin ? describeStrictPinError(projects, cfg.project) : null;
          this.lastUpdatedAt = Date.now();
          return;
        }

        const out = await this.runCli(cfg, buildBoardArgs(cfg, nextProject), "board");
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== nextProject) return;
        this.board = parseBoardSnapshot(out, nextProject);
        this.error = null;
        this.lastUpdatedAt = Date.now();
      } catch (err) {
        if (!this.tracker.isCurrentView(tok)) return;
        if (cfg.mode === "repo") { this.board = null; this.activeProject = cfg.project ?? null; }
        this.error = String(err?.message ?? err);
      } finally {
        if (this.tracker.finish(tok)) {
          this.loading = this.tracker.isBusy("load");
          cx.notify();
        }
      }
    });
  }

  refreshOps(cx, cfg) {
    if (!checking()) cx.spawn(async (cx) => { if (await updateOpsStatus(this, exec, cfg)) cx.notify(); });
  }
  activeEntry() { return this.projects.find((e) => e.project === this.activeProject) ?? null; }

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
        await this.runCli(cfg, buildSyncArgs(cfg, project), "sync");
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        const out = await this.runCli(cfg, buildBoardArgs(cfg, project), "board");
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        this.board = parseBoardSnapshot(out, project);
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
    const errMsg = validateCompose({
      project, to: this.composeTo, kind: this.composeKind, text,
      members: this.board?.members ?? [], status: this.board?.status ?? "active",
    });
    if (errMsg) { this.error = errMsg; cx.notify(); return; }

    const draft = { project, kind: this.composeKind, to: this.composeTo, text };
    const messageId = resolveRetryMessageId(this.pendingDraft, draft);
    const pinnedDraft = { ...draft, messageId };
    this.pendingDraft = pinnedDraft;
    const tok = this.tracker.begin("send");
    this.sending = this.tracker.isBusy("send");
    this.error = null;
    const cfg = this.config();
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const sent = parseSendResult(await this.runCli(cfg, buildSendArgs(cfg, project, pinnedDraft), "send"));
        if (this.activeProject === project && this.pendingDraft?.messageId === messageId) {
          this.lastSentId = sent.id;
          this.pendingDraft = null;
          this.composeInput?.set_value("");
          this.clearHandoffInputs();
        }
        if (!this.tracker.isCurrentView(tok) || this.activeProject !== project) return;
        const boardRes = await exec(cfg.bin, buildBoardArgs(cfg, project), { timeout: EXEC_TIMEOUT_MS });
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
    if (oldest.sender && oldest.sender !== "hub") this.markMemberSeen(oldest.sender, oldest.seq, cx);
    cx.notify();
  }

  moveSelection(delta, cx) {
    if (this.tab === "members") {
      const { items } = buildTriageQueue(this.board, terminals(), panes(), this.seenForActive());
      if (!items.length) return;
      const idx = items.findIndex((it) => it.member.name === this.selectedMember);
      this.selectedMember = items[idx < 0 ? 0 : Math.max(0, Math.min(items.length - 1, idx + delta))].member.name;
      cx.notify();
      return;
    }
    const visible = filterMessages(this.board?.messages ?? [], this.filter, this.newestFirst, this.seenForActive());
    if (!visible.length) return;
    const idx = visible.findIndex((m) => m.id === this.selectedId);
    const chosen = visible[idx < 0 ? 0 : Math.max(0, Math.min(visible.length - 1, idx + delta))];
    this.selectedId = chosen.id;
    if (chosen.sender && chosen.sender !== "hub") this.markMemberSeen(chosen.sender, chosen.seq, cx);
    cx.notify();
  }

  activateSelectedMember(cx) {
    if (this.tab !== "members" || !this.selectedMember) return;
    const item = buildTriageQueue(this.board, terminals(), panes(), this.seenForActive()).items.find(
      (it) => it.member.name === this.selectedMember,
    );
    if (!item) return;
    if (item.latestSeq > 0) this.markMemberSeen(item.member.name, item.latestSeq, cx);
    if (item.live.action) run(item.live.action.command, item.live.action.args);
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

  render(_cx) {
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
      .child(renderHeader(this, t, summary, triage))
      .when(Boolean(this.error), (el) => el.child(renderErrorBanner(this, t)))
      .when(!this.board && !this.error, (el) => el.child(renderEmptyState(this, t)))
      .when(Boolean(this.board) && this.tab === "board", (el) => el.child(renderBoardTab(this, t)))
      .when(Boolean(this.board) && this.tab === "members", (el) => el.child(renderMembersTab(this, t, triage)))
      .when(Boolean(this.board) && this.tab === "overview", (el) => el.child(renderOverviewTab(this, t, summary, triage)));
  }
}
