// viewer-html GPUI pane: slim toolbar (◀/▶/↻, 16:9/Fill, Live/Net badges), keyboard + pointer forwarding, 1:1 stage fit.
import { View, div, image } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { Buffer } from "buffer";
import { connect } from "net";
import { appHome, checking, nextCommand, panes, props, readTextFile, run, setShared, shared, theme, window } from "herdr";
import { findOwnAndSiblingPane, oppositeResizeDir, planViewerLayout } from "./layout.js";

const DIR = "viewer-cache/html";
const BUTTONS = { left: 1, right: 2, middle: 4 };
const LAYERS = 4;

function computeStageSize(boxW, boxH, fitMode) {
  const bw = Math.max(100, Math.round(Number(boxW) || 960));
  const bh = Math.max(100, Math.round(Number(boxH) || 540));
  if (fitMode !== "16:9") return { width: bw, height: bh };
  const wByH = Math.round((bh * 16) / 9);
  if (wByH <= bw) return { width: Math.max(100, wByH), height: bh };
  return { width: bw, height: Math.max(100, Math.round((bw * 9) / 16)) };
}

function barBtn(t, id, label, onClick, active = false) {
  return div()
    .id(id)
    .px(7)
    .py(2)
    .rounded(5)
    .border_1()
    .border_color(active ? t.accent : t.border)
    .bg(active ? t.selected : t.raised)
    .text_size(11)
    .text_color(active ? t.foreground : t.muted)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(t.foreground))
    .on_click(onClick)
    .child(label);
}

function pillBadge(label, color) {
  return div()
    .px(5)
    .py(1)
    .rounded(4)
    .bg(color + "22")
    .text_size(10)
    .font_semibold()
    .text_color(color)
    .child(label);
}

export default class HtmlPane extends View {
  init(_props, cx) {
    this.frames = [];
    this.note = "Starting the HTML viewer…";
    this.meta = { name: "HTML Viewer", live: false, watching: false, allowNet: false, refusedCount: 0, reloadSeq: 0 };
    this.fitMode = "fill"; // "fill" | "16:9"
    this.boxSize = null;
    this.sentStage = null;
    this.held = null;
    this.socket = null;
    this.closed = false;
    this.handle = cx.focus_handle();
    const initProps = props() || {};
    this.splitDir = initProps.splitDir === "down" ? "down" : "right";
    this.sourcePane = initProps.sourcePane ?? null;
    this.sourceTab = initProps.sourceTab ?? null;
    this.autoLayout = initProps.autoLayout ?? false;
    this.estTabSize = null;
    this.autoDone = false;
    this.pendingResize = null;
    this.rootSize = null;
    if (checking()) return;
    this.listenCommands(cx);
    cx.spawn((cx) => this.stay(cx));
  }

  close() {
    this.closed = true;
    try { this.socket?.close(); } catch {}
    this.socket = null;
  }

  listenCommands(cx) {
    cx.spawn(async (cx) => {
      while (!this.closed) {
        const cmd = await nextCommand();
        if (this.closed) break;
        if (cmd === "focus") this.handle.focus();
        else if (cmd === "reload") this.send({ t: "reload" });
        if (window()?.visible !== false) cx.notify();
      }
    });
  }

  async stay(cx) {
    const idleNote = "No HTML viewer is running. Open a file with viewer-html, or Cmd-click an .html path.";
    let delay = 1000;
    while (!this.closed) {
      let connected = false;
      try {
        connected = Boolean(await this.session(cx));
      } catch (e) {
        if (!this.closed) console.warn("viewer-html pane:", String(e));
      }
      this.socket = null;
      this.sentStage = null;
      if (this.closed) break;
      delay = connected ? 1000 : Math.min(5000, delay * 2);
      const changed = this.frames.length > 0 || this.note !== idleNote;
      this.frames = [];
      this.note = idleNote;
      if (changed && window()?.visible !== false) cx.notify();
      await cx.sleep(delay);
    }
  }

  async session(cx) {
    const text = await readTextFile(`${appHome()}/${DIR}/engine.json`);
    if (!text || this.closed) return false;
    const { port, token } = JSON.parse(text);
    const socket = (this.socket = await connect("127.0.0.1", port));
    if (this.closed) { socket.close(); return false; }
    this.sentStage = null;
    this.send({ t: "hello", role: "view", token, scope: this.sourceTab ?? "default" });
    this.syncStageSize(true);
    let rest = "";
    for (let bytes; !this.closed && (bytes = await socket.read()); ) {
      const lines = (rest + Buffer.from(bytes).toString("utf8")).split("\n");
      rest = lines.pop();
      const messages = lines.filter(Boolean).map((line) => JSON.parse(line));
      const meta = messages.findLast((m) => m.t === "meta");
      const frame = messages.findLast((m) => m.t === "frame");
      const state = messages.findLast((m) => m.t === "state");
      if (meta) this.meta = { ...this.meta, ...meta };
      if (state) {
        this.note = state.note;
        this.frames = [];
      }
      if (frame) {
        this.note = null;
        this.frames = [...this.frames, frame.file].slice(-LAYERS);
        this.send({ t: "shown", n: frame.n });
      }
      if ((meta || frame || state) && !this.closed && window()?.visible !== false) cx.notify();
    }
    return true;
  }

  stageSize() {
    if (!this.boxSize) return null;
    return computeStageSize(this.boxSize.width, this.boxSize.height, this.fitMode);
  }

  syncStageSize(force = false) {
    const stage = this.stageSize();
    if (!stage) return;
    const vp = this.fitMode === "16:9" ? { w: 1280, h: 720 } : { w: stage.width, h: stage.height };
    const key = `${vp.w}x${vp.h}`;
    if (!force && this.sentStage === key) return;
    this.sentStage = key;
    this.send({ t: "size", w: vp.w, h: vp.h });
  }

  send(message) {
    this.socket?.write(JSON.stringify(message) + "\n").catch(() => {});
  }

  pointer(type, e, button) {
    if (!e.local_position || !e.bounds || !e.bounds.width || !e.bounds.height) return;
    this.send({
      t: "mouse",
      type,
      x: e.local_position.x / e.bounds.width,
      y: e.local_position.y / e.bounds.height,
      button: button ?? "none",
      buttons: this.held ? BUTTONS[this.held] : 0,
      clicks: e.click_count ?? 0,
      mods: e.modifiers,
    });
  }

  release(e, button) {
    if (this.held !== button) return;
    this.held = null;
    this.pointer("mouseReleased", e, button);
  }

  onRootSize(size) {
    this.rootSize = size;
    if (!this.estTabSize && size.width > 50 && size.height > 50) {
      this.estTabSize = {
        w: this.splitDir === "right" ? size.width * 2 : size.width,
        h: this.splitDir === "down" ? size.height * 2 : size.height,
      };
    }
    if (this.pendingResize) {
      // The pane may have moved since the resize: only the same pane in the same tab may be corrected.
      const now = findOwnAndSiblingPane(panes(), "viewer-html", { sourceTab: this.sourceTab, sourcePane: this.sourcePane });
      if (now.ownPane !== this.pendingResize.pane || now.tab !== this.pendingResize.tab) this.pendingResize = null;
    }
    if (this.pendingResize) {
      const p = this.pendingResize;
      const curAxis = p.splitDir === "right" ? size.width : size.height;
      const actualDelta = curAxis - p.prevAxis;
      if (Math.abs(actualDelta) > 8 && actualDelta * p.expectedSign < 0 && !p.calibrated) {
        this.pendingResize = null;
        setShared("viewer.resizeSignInverted", true);
        run("pane.resize", {
          pane: p.pane,
          direction: oppositeResizeDir(p.dir),
          px: Math.min(Math.abs(actualDelta) + p.px, 800),
        });
      } else if (Math.abs(actualDelta) > 8) {
        this.pendingResize = null;
      }
    }
    if (this.autoLayout && !this.autoDone && size.width > 50 && size.height > 50) {
      this.autoDone = true;
      this.applyLayout({ allowFlip: this.autoLayout === true });
    }
  }

  applyLayout({ allowFlip = false } = {}) {
    if (!this.rootSize) return;
    const { ownPane, siblingPane, tab } = findOwnAndSiblingPane(panes(), "viewer-html", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (!ownPane) return;
    const plan = planViewerLayout({
      paneW: this.rootSize.width,
      paneH: this.rootSize.height,
      splitDir: this.splitDir,
      contentAspect: 16 / 9,
      toolbarH: 30,
      tabW: this.estTabSize?.w ?? null,
      tabH: this.estTabSize?.h ?? null,
      allowFlip,
      invertSign: Boolean(shared("viewer.resizeSignInverted")),
    });
    if (plan.shouldFlip && siblingPane) {
      this.flipSplit(plan.flipTo);
    } else if (plan.resizeDir && plan.resizePx > 0) {
      this.pendingResize = {
        pane: ownPane,
        tab,
        dir: plan.resizeDir,
        px: plan.resizePx,
        splitDir: this.splitDir,
        prevAxis: this.splitDir === "right" ? this.rootSize.width : this.rootSize.height,
        expectedSign: plan.deltaPx >= 0 ? 1 : -1,
        calibrated: Boolean(shared("viewer.resizeSignInverted")),
      };
      run("pane.resize", { pane: ownPane, direction: plan.resizeDir, px: plan.resizePx });
    }
  }

  flipSplit(nextDir = this.splitDir === "right" ? "down" : "right") {
    const { ownPane, siblingPane } = findOwnAndSiblingPane(panes(), "viewer-html", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (!ownPane || !siblingPane) return;
    run("pane.split", {
      direction: nextDir,
      pane: siblingPane,
      mod: "viewer-html",
      // sourceTab is the pane's scope in the engine: it keeps the one it has.
      props: { splitDir: nextDir, sourcePane: siblingPane, autoLayout: "resize-only", ...(this.sourceTab ? { sourceTab: this.sourceTab } : {}) },
    });
    run("pane.close", { pane: ownPane });
  }

  zoomPane() {
    const { ownPane } = findOwnAndSiblingPane(panes(), "viewer-html", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (ownPane) run("pane.zoom", { pane: ownPane });
  }

  forwardKey(type, e, cx) {
    if (type === "keyDown" && (e.keystroke === "cmd-r" || e.key === "f5")) {
      cx.stop_propagation();
      this.send({ t: "reload" });
      return;
    }
    // Let global/app Command chords (pane focus, tab switch, quit) propagate to Herdr.
    if (e.modifiers?.platform) return;
    cx.stop_propagation();
    this.send({
      t: "key",
      type,
      key: e.key,
      keystroke: e.keystroke,
      keyChar: e.key_char ?? "",
      mods: e.modifiers,
      isHeld: Boolean(e.is_held),
    });
  }

  render() {
    const t = theme();
    const stage = this.stageSize();
    const isLive = Boolean(this.meta.live || this.meta.watching);

    const canvas = div()
      .id("viewer-html-stage")
      .relative()
      .overflow_hidden()
      .bg(t.surface)
      .when(Boolean(stage), (el) => el.w(stage.width).h(stage.height))
      .when(!stage, (el) => el.size_full())
      .on_scroll_wheel((e, cx) => {
        if (!e.local_position || !e.bounds || !e.bounds.width || !e.bounds.height) return;
        cx.stop_propagation();
        this.send({
          t: "wheel",
          x: e.local_position.x / e.bounds.width,
          y: e.local_position.y / e.bounds.height,
          dx: -e.delta.x,
          dy: -e.delta.y,
          mods: e.modifiers,
        });
      })
      .on_mouse_move((e) => {
        if (!this.held) this.pointer("mouseMoved", e);
      })
      .on_window_mouse_move((e) => {
        if (!this.held) return;
        if (e.pressed_button === this.held) this.pointer("mouseMoved", e, this.held);
        else this.release(e, this.held);
      });

    for (const button of Object.keys(BUTTONS)) {
      canvas
        .on_mouse_down(button, (e, cx) => {
          cx.stop_propagation();
          this.handle.focus();
          this.held = button;
          this.pointer("mousePressed", e, button);
        })
        .on_window_mouse_up(button, (e) => this.release(e, button));
    }

    canvas
      .children(this.frames.map((file) => image(file).absolute().inset_0().size_full()))
      .children(this.note ? [div().p(16).text_size(13).text_color(t.muted).child(this.note)] : []);

    return v_flex()
      .id("viewer-html-root")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.forwardKey("keyDown", e, cx))
      .on_key_up((e, cx) => this.forwardKey("keyUp", e, cx))
      .on_size_change((size) => this.onRootSize(size))
      .size_full()
      .min_h(0)
      .overflow_hidden()
      .bg(t.background)
      .child(
        h_flex()
          .h(30)
          .flex_none()
          .px(10)
          .gap(6)
          .items_center()
          .bg(t.chrome)
          .border_b(1)
          .border_color(t.border)
          .child(div().text_size(12).font_medium().text_color(t.foreground).truncate().child(this.meta.name || "HTML Viewer"))
          .when(isLive, (el) => el.child(pillBadge("Live", t.done ?? t.ansi2)))
          .when(Boolean(this.meta.allowNet), (el) => el.child(pillBadge("Net", t.blocked)))
          .when((this.meta.refusedCount ?? 0) > 0, (el) => el.child(pillBadge(`${this.meta.refusedCount} blocked`, t.ansi1)))
          .child(div().flex_1())
          .child(
            barBtn(t, "html-prev", "◀", (_e, cx) => {
              this.handle.focus();
              this.send({ t: "nav", dir: "prev" });
              cx.notify();
            }),
          )
          .child(
            barBtn(t, "html-next", "▶", (_e, cx) => {
              this.handle.focus();
              this.send({ t: "nav", dir: "next" });
              cx.notify();
            }),
          )
          .child(
            barBtn(
              t,
              "html-fit",
              this.fitMode === "16:9" ? "16:9" : "Fill",
              (_e, cx) => {
                this.fitMode = this.fitMode === "16:9" ? "fill" : "16:9";
                this.syncStageSize(true);
                cx.notify();
              },
              this.fitMode === "16:9",
            ),
          )
          .child(barBtn(t, "html-flip", this.splitDir === "down" ? "⇄" : "⇅", () => this.flipSplit()))
          .child(barBtn(t, "html-ratio", "Ratio", () => this.applyLayout({ allowFlip: false })))
          .child(barBtn(t, "html-zoom", "⤢", () => this.zoomPane()))
          .child(
            barBtn(t, "html-reload", "↻", (_e, cx) => {
              this.handle.focus();
              this.send({ t: "reload" });
              cx.notify();
            }),
          ),
      )
      .child(
        div()
          .id("viewer-html-wrap")
          .flex_1()
          .min_h(0)
          .w_full()
          .flex()
          .items_center()
          .justify_center()
          .overflow_hidden()
          .bg(t.background)
          .on_size_change((size, cx) => {
            const changed = !this.boxSize || this.boxSize.width !== size.width || this.boxSize.height !== size.height;
            this.boxSize = size;
            this.syncStageSize();
            if (changed) cx.notify();
          })
          .child(canvas),
      );
  }
}
