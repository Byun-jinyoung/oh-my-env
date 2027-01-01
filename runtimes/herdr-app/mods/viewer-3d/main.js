// Prototype B view: draws the engine's newest frame and sends the pointer back. The browser lives in ../engine.mjs.
import { View, div, image } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { Buffer } from "buffer";
import { connect } from "net";
import { checking, appHome, panes, props, readTextFile, run, setShared, shared, theme, window } from "herdr";
import { findOwnAndSiblingPane, oppositeResizeDir, planViewerLayout } from "./layout.js";

const DIR = "viewer-cache/3d";
const BUTTONS = { left: 1, right: 2, middle: 4 };
// image() draws nothing until a file is decoded, so older frames stay underneath until the newest one covers them.
const LAYERS = 4;

export default class CdpPane extends View {
  init(_props, cx) {
    this.frames = [];
    this.note = "Starting the viewer…";
    this.closed = false;
    this.socket = null;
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
    cx.spawn((cx) => this.stay(cx));
  }

  close() {
    this.closed = true;
    try { this.socket?.close(); } catch {}
    this.socket = null;
  }

  async stay(cx) {
    const idleNote = "No viewer is running. Open a file with viewer-3d, or Cmd-click a structure path.";
    let delay = 1000;
    while (!this.closed) {
      let connected = false;
      try { connected = Boolean(await this.session(cx)); } catch (e) { if (!this.closed) console.warn("viewer pane:", String(e)); }
      this.socket = null;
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
    const socket = this.socket = await connect("127.0.0.1", port);
    if (this.closed) { socket.close(); return false; }
    this.send({ t: "hello", role: "view", token, scope: this.sourceTab ?? "default" });
    this.sendSize();
    let rest = "";
    for (let bytes; !this.closed && (bytes = await socket.read()); ) {
      const lines = (rest + Buffer.from(bytes).toString("utf8")).split("\n");
      rest = lines.pop();
      const messages = lines.filter(Boolean).map((line) => JSON.parse(line));
      const frame = messages.findLast((m) => m.t === "frame");
      const state = messages.findLast((m) => m.t === "state");
      if (state) { this.note = state.note; this.frames = []; }
      if (frame) {
        this.note = null;
        this.frames = [...this.frames, frame.file].slice(-LAYERS);
        this.send({ t: "shown", n: frame.n });
      }
      if ((frame || state) && !this.closed && window()?.visible !== false) cx.notify();
    }
    return true;
  }

  send(message) { this.socket?.write(JSON.stringify(message) + "\n").catch(() => {}); }
  sendSize() { if (this.size) this.send({ t: "size", w: this.size.width, h: this.size.height }); }

  pointer(type, e, button) {
    if (!e.local_position || !e.bounds) return;
    this.send({ t: "mouse", type, x: e.local_position.x / e.bounds.width, y: e.local_position.y / e.bounds.height,
      button: button ?? "none", buttons: this.held ? BUTTONS[this.held] : 0, clicks: e.click_count ?? 0, mods: e.modifiers });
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
      const now = findOwnAndSiblingPane(panes(), "viewer-3d", { sourceTab: this.sourceTab, sourcePane: this.sourcePane });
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
    const { ownPane, siblingPane, tab } = findOwnAndSiblingPane(panes(), "viewer-3d", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (!ownPane) return;
    const plan = planViewerLayout({
      paneW: this.rootSize.width,
      paneH: this.rootSize.height,
      splitDir: this.splitDir,
      contentAspect: 4 / 3,
      toolbarH: 28,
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
    const { ownPane, siblingPane } = findOwnAndSiblingPane(panes(), "viewer-3d", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (!ownPane || !siblingPane) return;
    run("pane.split", {
      direction: nextDir,
      pane: siblingPane,
      mod: "viewer-3d",
      // sourceTab is the pane's scope in the engine: it keeps the one it has.
      props: { splitDir: nextDir, sourcePane: siblingPane, autoLayout: "resize-only", ...(this.sourceTab ? { sourceTab: this.sourceTab } : {}) },
    });
    run("pane.close", { pane: ownPane });
  }

  zoomPane() {
    const { ownPane } = findOwnAndSiblingPane(panes(), "viewer-3d", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (ownPane) run("pane.zoom", { pane: ownPane });
  }

  barBtn(t, id, label, onClick) {
    return div()
      .id(id)
      .px(7)
      .py(2)
      .rounded(5)
      .border_1()
      .border_color(t.border)
      .bg(t.raised)
      .text_size(11)
      .text_color(t.muted)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover).text_color(t.foreground))
      .on_click(onClick)
      .child(label);
  }

  render() {
    const t = theme();
    const canvas = div().id("viewer-3d-stage").flex_1().min_h(0).w_full().relative().overflow_hidden().bg(t.background)
      .on_size_change((size) => { this.size = size; this.sendSize(); })
      .on_scroll_wheel((e, cx) => {
        if (!e.local_position || !e.bounds) return;
        cx.stop_propagation();
        this.send({ t: "wheel", x: e.local_position.x / e.bounds.width, y: e.local_position.y / e.bounds.height,
          dx: -e.delta.x, dy: -e.delta.y, mods: e.modifiers });
      })
      .on_mouse_move((e) => { if (!this.held) this.pointer("mouseMoved", e); })
      // Window-wide while a button is held, so a drag that leaves the pane keeps rotating and still releases.
      .on_window_mouse_move((e) => {
        if (!this.held) return;
        if (e.pressed_button === this.held) this.pointer("mouseMoved", e, this.held);
        else this.release(e, this.held);
      });
    for (const button of Object.keys(BUTTONS))
      canvas.on_mouse_down(button, (e, cx) => { cx.stop_propagation(); this.held = button; this.pointer("mousePressed", e, button); })
        .on_window_mouse_up(button, (e) => this.release(e, button));
    canvas
      .children(this.frames.map((file) => image(file).absolute().inset_0().size_full()))
      .children(this.note ? [div().p(16).text_size(13).text_color(t.muted).child(this.note)] : []);
    return v_flex().id("viewer-3d").size_full().min_h(0).overflow_hidden().bg(t.background)
      .on_size_change((size) => this.onRootSize(size))
      .child(
        h_flex().h(28).flex_none().px(10).gap(6).items_center().bg(t.chrome).border_b(1).border_color(t.border)
          .child(div().text_size(12).font_medium().text_color(t.foreground).child("3D"))
          .child(div().flex_1())
          .child(this.barBtn(t, "d3-flip", this.splitDir === "down" ? "⇄" : "⇅", () => this.flipSplit()))
          .child(this.barBtn(t, "d3-ratio", "Ratio", () => this.applyLayout({ allowFlip: false })))
          .child(this.barBtn(t, "d3-zoom", "⤢", () => this.zoomPane())),
      )
      .child(canvas);
  }
}
