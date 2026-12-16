// Prototype B view: draws the engine's newest frame and sends the pointer back. The browser lives in ../engine.mjs.
import { View, div, image } from "gpui-kit";
import { v_flex } from "gpui-base";
import { Buffer } from "buffer";
import { connect } from "net";
import { checking, appHome, readTextFile, theme, window } from "herdr";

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
    this.send({ t: "hello", role: "view", token });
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

  render() {
    const t = theme();
    const root = v_flex().id("viewer-3d").size_full().relative().overflow_hidden().bg(t.background)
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
      root.on_mouse_down(button, (e, cx) => { cx.stop_propagation(); this.held = button; this.pointer("mousePressed", e, button); })
        .on_window_mouse_up(button, (e) => this.release(e, button));
    return root
      .children(this.frames.map((file) => image(file).absolute().inset_0().size_full()))
      .children(this.note ? [div().p(16).text_size(13).text_color(t.muted).child(this.note)] : []);
  }
}
