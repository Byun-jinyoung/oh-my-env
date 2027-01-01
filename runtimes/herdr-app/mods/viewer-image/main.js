// Lightweight Native GPUI Image Viewer mod for Herdr (0 Chrome RAM).
// Renders local and remote PNG/JPG/SVG/WebP/BMP/TIFF/HEIC + PyMOL PNGs via `viewer-fetch` -> `image()`.

import { View, div, image } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle } from "gpui-base";
import {
  appHome,
  checking,
  exec,
  home,
  nextCommand,
  panes,
  pickFiles,
  props,
  readTextFile,
  run,
  setShared,
  settings,
  shared,
  theme,
} from "herdr";
import { findOwnAndSiblingPane, oppositeResizeDir, planViewerLayout } from "./layout.js";
import {
  ZOOM_STEP,
  buildFetchArgs,
  buildPdfArgs,
  clampScale,
  computeDisplaySize,
  deliverImage,
  formatHeaderMeta,
  normalizeTarget,
  parseFetchResult,
  parsePdfResult,
  resolveFetcherBin,
  resolvePdfBin,
  targetKey,
  turnPage,
} from "./state.js";

const FETCH_TIMEOUT_MS = 120000; // > viewer-fetch 110 s total helper deadline
const LAUNCH_FRESH_MS = 30000; // target.json older than this is history, not a request

export default class ViewerImage extends View {
  init(_props, cx) {
    this.asset = null;
    this.target = null;
    this.targetKey = null;
    this.mode = "fit"; // "fit" | "actual" | "custom"
    this.scale = 1.0;
    this.panX = 0;
    this.panY = 0;
    this.dragging = null;
    this.viewSize = { width: 640, height: 480 };
    this.loading = false;
    this.error = null;
    this.requestSeq = 0;
    this.handle = cx.focus_handle();
    this.scroll = ScrollHandle.new();
    const initProps = props() || {};
    this.splitDir = initProps.splitDir === "down" ? "down" : "right";
    this.sourcePane = initProps.sourcePane ?? null;
    this.sourceTab = initProps.sourceTab ?? null;
    this.sharedKey = targetKey(this.sourceTab);
    this.ownerKey = `viewer.image.owner.${this.sourceTab || "default"}`;
    this.owner = `${Date.now()}-${Math.random()}`;
    this.moving = false;
    this.autoLayout = initProps.autoLayout ?? false;
    this.estTabSize = null;
    this.autoDone = false;
    this.pendingResize = null;
    this.rootSize = null;

    // `herdr-app check` runs init() for real: guard all exec/spawn side effects.
    if (checking()) return;

    // Seed shared state from fresh split props before desiredTarget() so recreated panes never show a stale shared target (P1 #5).
    if (initProps && typeof initProps === "object") {
      if (typeof initProps.fetcher === "string" && initProps.fetcher.trim()) {
        setShared("viewer.fetchBin", initProps.fetcher.trim());
      }
      const seeded = normalizeTarget(initProps, Date.now());
      if (seeded) setShared(this.sharedKey, seeded);
      // The key tells writers that a viewer follows this tab, also before there is an image.
      else if (shared(this.sharedKey) == null) setShared(this.sharedKey, {});
      setShared(this.ownerKey, this.owner);
    }

    this.listenCommands(cx);
    const initial = this.desiredTarget();
    if (initial) this.loadTarget(initial, cx);
  }

  // A closed viewer gives its tab's key up, or a later palette viewer there would be taken for one that follows it.
  // Only the newest viewer of the tab owns the key: closing an older one leaves it alone.
  close() {
    if (this.moving || checking() || shared(this.ownerKey) !== this.owner) return;
    setShared(this.sharedKey, null);
    setShared(this.ownerKey, null);
  }

  listenCommands(cx) {
    cx.spawn(async (cx) => {
      for (;;) {
        const cmd = await nextCommand();
        if (cmd === "focus") {
          this.handle.focus();
        } else if (cmd === "reload") {
          await this.reloadFromLauncher(cx);
        }
        cx.notify();
      }
    });
  }

  async reloadFromLauncher(cx) {
    try {
      const raw = await readTextFile(`${appHome()}/viewer-cache/image/target.json`);
      if (raw) {
        const data = JSON.parse(raw);
        const next = normalizeTarget(data);
        // The launcher names the tab it ran in, if it could tell; whichever viewer hears the command passes it on.
        // Without a tab the request is for the viewers that have none, never for a tab's own.
        const tab = typeof data.sourceTab === "string" && data.sourceTab ? data.sourceTab : null;
        const elsewhere = tab !== (this.sourceTab ?? null);
        // target.json stays on disk: only a request made just now is one.
        const age = Date.now() - data.nonce;
        if (next && Number.isFinite(data.nonce) && age >= 0 && age <= LAUNCH_FRESH_MS) {
          if (typeof data.fetcher === "string" && data.fetcher.trim()) {
            setShared("viewer.fetchBin", data.fetcher.trim());
          }
          if (elsewhere) {
            deliverImage({ panes, shared, setShared, run }, next, { tab, pane: data.sourcePane ?? null });
            return;
          }
          setShared(this.sharedKey, next);
          this.loadTarget(next, cx, true);
          return;
        }
      }
    } catch {
      // Fall back to reloading the current target if target.json is absent/unreadable.
    }
    if (this.target) this.loadTarget(this.target, cx, true);
  }

  desiredTarget() {
    return normalizeTarget(shared(this.sharedKey)) ?? normalizeTarget(props());
  }

  keyOf(target) {
    return target ? JSON.stringify([target.machine ?? null, target.cwd ?? null, target.path, target.cacheSubdir ?? "image", Boolean(target.pdf), target.nonce ?? 0]) : null;
  }

  loadTarget(target, cx, force = false) {
    const key = this.keyOf(target);
    if (!force && key === this.targetKey) return;
    this.target = target;
    this.targetKey = key;
    this.loading = true;
    this.error = null;
    this.mode = "fit";
    this.scale = 1.0;
    this.panX = 0;
    this.panY = 0;
    const reqId = ++this.requestSeq;
    const fetcher = resolveFetcherBin(props(), shared("viewer.fetchBin"), home());
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        if (target.pdf) {
          this.asset = await this.fetchPdf({ path: target.path, machine: target.machine, cwd: target.cwd, page: 1 }, fetcher, reqId);
          this.error = null;
          return;
        }
        const args = buildFetchArgs({
          path: target.path,
          machine: target.machine,
          cwd: target.cwd,
          cacheSubdir: target.cacheSubdir ?? "image",
        });
        const res = await exec(fetcher, args, { timeout: FETCH_TIMEOUT_MS });
        if (reqId !== this.requestSeq) return;
        if (res.code !== 0) {
          const detail = (res.stdout || res.stderr || `viewer-fetch exited ${res.code}`).trim();
          try {
            parseFetchResult(detail);
          } catch (parsedErr) {
            throw parsedErr;
          }
          throw new Error(detail);
        }
        this.asset = parseFetchResult(res.stdout);
        this.error = null;
      } catch (err) {
        if (reqId !== this.requestSeq) return;
        this.asset = null;
        this.error = String(err?.message ?? err);
      } finally {
        if (reqId === this.requestSeq) {
          this.loading = false;
          if (this.asset) this.maybeAutoLayout();
          cx.notify();
        }
      }
    });
  }

  // One PDF page as a PNG. A remote PDF is copied by the first call; later pages ask for the local copy (`source`).
  async fetchPdf(spec, fetcher, reqId) {
    const res = await exec(resolvePdfBin(fetcher), buildPdfArgs(spec), { timeout: FETCH_TIMEOUT_MS });
    if (reqId !== this.requestSeq) throw new Error("superseded");
    if (res.code !== 0) {
      const out = (res.stdout || "").trim();
      if (out.startsWith("{")) parsePdfResult(out); // its own {ok:false,error}
      throw new Error((res.stderr || "").trim() || out || `viewer-pdf exited ${res.code}`);
    }
    return parsePdfResult(res.stdout);
  }

  turn(dir, cx) {
    const a = this.asset;
    if (!a?.pages || this.loading) return;
    const page = turnPage(a.page, a.pages, dir);
    if (page === a.page) return;
    const reqId = ++this.requestSeq;
    const fetcher = resolveFetcherBin(props(), shared("viewer.fetchBin"), home());
    this.loading = true;
    this.mode = "fit";
    this.panX = 0;
    this.panY = 0;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        this.asset = await this.fetchPdf({ path: a.source, page }, fetcher, reqId);
        this.error = null;
      } catch (err) {
        if (reqId !== this.requestSeq) return;
        this.error = String(err?.message ?? err);
      } finally {
        if (reqId === this.requestSeq) {
          this.loading = false;
          if (this.asset) this.maybeAutoLayout();
          cx.notify();
        }
      }
    });
  }

  setFit(cx) {
    this.mode = "fit";
    this.panX = 0;
    this.panY = 0;
    cx.notify();
  }

  setActual(cx) {
    this.mode = "actual";
    this.scale = 1.0;
    this.panX = 0;
    this.panY = 0;
    cx.notify();
  }

  zoomBy(factor, cx) {
    const cur = this.display().effectiveScale;
    this.mode = "custom";
    this.scale = clampScale(cur * factor);
    cx.notify();
  }

  openPicker(cx) {
    cx.spawn(async (cx) => {
      try {
        const chosen = await pickFiles({ prompt: "Open image", multiple: false });
        if (chosen && chosen[0]) {
          const next = { path: chosen[0], machine: null, cwd: null, cacheSubdir: "image", nonce: Date.now() };
          setShared(this.sharedKey, next);
          this.loadTarget(next, cx, true);
        }
      } catch (err) {
        this.error = String(err?.message ?? err);
        cx.notify();
      }
    });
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
      const now = findOwnAndSiblingPane(panes(), "viewer-image", { sourceTab: this.sourceTab, sourcePane: this.sourcePane });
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
    this.maybeAutoLayout();
  }

  maybeAutoLayout() {
    if (!this.autoLayout || this.autoDone || !this.rootSize || this.rootSize.width <= 50 || this.rootSize.height <= 50) return;
    if (!this.asset?.width || !this.asset?.height) return;
    this.autoDone = true;
    this.applyLayout({ allowFlip: this.autoLayout === true });
  }

  applyLayout({ allowFlip = false } = {}) {
    if (!this.rootSize) return;
    const { ownPane, siblingPane, tab } = findOwnAndSiblingPane(panes(), "viewer-image", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (!ownPane) return;
    const aspect = this.asset?.width && this.asset?.height ? this.asset.width / this.asset.height : 4 / 3;
    const plan = planViewerLayout({
      paneW: this.rootSize.width,
      paneH: this.rootSize.height,
      splitDir: this.splitDir,
      contentAspect: aspect,
      toolbarH: 42,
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
    const { ownPane, siblingPane, tab } = findOwnAndSiblingPane(panes(), "viewer-image", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (!ownPane || !siblingPane) return;
    const reopen = {
      ...(this.target ?? {}),
      nonce: Date.now(),
      splitDir: nextDir,
      sourcePane: siblingPane,
      sourceTab: tab,
      autoLayout: "resize-only",
    };
    this.moving = true; // the new pane takes over this tab's key
    run("pane.split", { direction: nextDir, pane: siblingPane, mod: "viewer-image", props: reopen });
    run("pane.close", { pane: ownPane });
  }

  zoomPane() {
    const { ownPane } = findOwnAndSiblingPane(panes(), "viewer-image", {
      sourceTab: this.sourceTab,
      sourcePane: this.sourcePane,
    });
    if (ownPane) run("pane.zoom", { pane: ownPane });
  }

  display() {
    const zoom = settings()?.zoom || 1;
    const vw = (this.viewSize.width || 640) / zoom;
    const vh = (this.viewSize.height || 480) / zoom;
    return computeDisplaySize(this.asset?.width, this.asset?.height, vw, vh, this.mode, this.scale);
  }

  onKeyDown(e, cx) {
    if (e.key === "0") this.setFit(cx);
    else if (e.key === "1") this.setActual(cx);
    else if (e.key === "+" || e.key === "=") this.zoomBy(ZOOM_STEP, cx);
    else if (e.key === "-") this.zoomBy(1 / ZOOM_STEP, cx);
    else if (e.key === "]" || e.key === "pagedown" || e.key === "n") this.turn(1, cx);
    else if (e.key === "[" || e.key === "pageup" || e.key === "p") this.turn(-1, cx);
    else if (e.key === "r" && this.target) this.loadTarget(this.target, cx, true);
    else if (e.key === "left") { this.panX += 40; cx.notify(); }
    else if (e.key === "right") { this.panX -= 40; cx.notify(); }
    else if (e.key === "up") { this.panY += 40; cx.notify(); }
    else if (e.key === "down") { this.panY -= 40; cx.notify(); }
    else return;
    cx.stop_propagation();
  }

  btn(t, id, label, active, onClick) {
    return div()
      .id(id)
      .h(24)
      .px(8)
      .rounded(6)
      .flex()
      .items_center()
      .justify_center()
      .border_1()
      .border_color(active ? t.accent : t.border)
      .bg(active ? t.selected : t.raised)
      .text_size(11.5)
      .font_medium()
      .text_color(active ? t.foreground : t.muted)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover).text_color(t.foreground))
      .on_click(onClick)
      .child(label);
  }

  render(cx) {
    if (!checking()) {
      const want = this.desiredTarget();
      if (want && this.keyOf(want) !== this.targetKey && !this.loading) {
        // Schedule load on next tick via cx.spawn (never mutate/notify synchronously inside render).
        const next = want;
        cx.spawn((cx) => this.loadTarget(next, cx));
      }
    }

    const t = theme();
    const disp = this.display();
    const pct = `${Math.round(disp.effectiveScale * 100)}%`;
    const meta = formatHeaderMeta(this.asset, disp.effectiveScale);

    return v_flex()
      .id("viewer-image-root")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKeyDown(e, cx))
      .on_size_change((size) => this.onRootSize(size))
      .on_drop((e, cx) => {
        if (e.paths && e.paths[0]) {
          const next = { path: e.paths[0], machine: null, cwd: null, cacheSubdir: "image", nonce: Date.now() };
          setShared(this.sharedKey, next);
          this.loadTarget(next, cx, true);
        }
      })
      .size_full()
      .min_h(0)
      .bg(t.canvas ?? t.background)
      .text_color(t.foreground)
      .text_size(12.5)
      .child(
        h_flex()
          .h(42)
          .flex_none()
          .px(12)
          .gap(6)
          .items_center()
          .bg(t.chrome)
          .border_b(1)
          .border_color(t.border)
          .child(div().font_semibold().text_size(13).text_color(t.foreground).child("Image"))
          .child(
            div()
              .flex_1()
              .min_w(0)
              .truncate()
              .text_size(11.5)
              .text_color(t.muted)
              .child(meta || (this.target ? this.target.path : "Drop or open an image")),
          )
          .when(Boolean(this.target?.machine), (el) =>
            el.child(
              div()
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.accent + "22")
                .text_size(10.5)
                .text_color(t.accent)
                .child(this.target.machine),
            ),
          )
          .when(Boolean(this.asset?.pages), (el) =>
            el
              .child(this.btn(t, "pdf-prev", "◀", false, (_e, cx) => this.turn(-1, cx)))
              .child(this.btn(t, "pdf-next", "▶", false, (_e, cx) => this.turn(1, cx))),
          )
          .child(this.btn(t, "img-fit", "Fit", this.mode === "fit", (_e, cx) => this.setFit(cx)))
          .child(this.btn(t, "img-100", "100%", this.mode === "actual", (_e, cx) => this.setActual(cx)))
          .child(this.btn(t, "img-out", "−", false, (_e, cx) => this.zoomBy(1 / ZOOM_STEP, cx)))
          .child(div().w(42).text_center().text_size(11.5).text_color(t.muted).child(pct))
          .child(this.btn(t, "img-in", "+", false, (_e, cx) => this.zoomBy(ZOOM_STEP, cx)))
          .child(this.btn(t, "img-flip", this.splitDir === "down" ? "⇄" : "⇅", false, () => this.flipSplit()))
          .child(this.btn(t, "img-ratio", "Ratio", false, () => this.applyLayout({ allowFlip: false })))
          .child(this.btn(t, "img-zoom", "⤢", false, () => this.zoomPane()))
          .child(
            this.btn(t, "img-reload", "↻", false, (_e, cx) => {
              if (this.target) this.loadTarget(this.target, cx, true);
            }),
          )
          .child(this.btn(t, "img-open", "Open…", false, (_e, cx) => this.openPicker(cx))),
      )
      .when(Boolean(this.error), (el) =>
        el.child(
          div()
            .m(12)
            .p(12)
            .rounded(8)
            .bg(t.ansi1 + "20")
            .border_1()
            .border_color(t.ansi1)
            .text_size(12)
            .text_color(t.ansi1)
            .child(`Cannot display image: ${this.error}`),
        ),
      )
      .child(
        v_flex()
          .id("viewer-image-stage")
          .flex_1()
          .min_h(0)
          .overflow_scrollbar()
          .track_scroll(this.scroll)
          .items_center()
          .justify_center()
          .p(12)
          .cursor_grab()
          .on_size_change((size, cx) => {
            if (Math.abs(size.width - this.viewSize.width) > 1 || Math.abs(size.height - this.viewSize.height) > 1) {
              this.viewSize = size;
              cx.notify();
            }
          })
          .on_pinch((e, cx) => {
            if (e.touch_phase === "moved" && Number.isFinite(e.delta)) {
              this.zoomBy(Math.max(0.5, 1 + e.delta), cx);
            }
          })
          .on_scroll_wheel((e, cx) => {
            if (e.modifiers?.platform || e.modifiers?.control) {
              const dy = e.delta?.y ?? 0;
              if (dy !== 0) {
                this.zoomBy(dy > 0 ? 1.1 : 1 / 1.1, cx);
                cx.stop_propagation();
              }
            }
          })
          .on_mouse_down("left", (e, cx) => {
            this.handle.focus();
            this.dragging = { x: e.position.x, y: e.position.y, ox: this.panX, oy: this.panY };
            cx.notify();
          })
          .on_window_mouse_move((e, cx) => {
            if (!this.dragging) return;
            if (e.pressed_button !== "left") {
              this.dragging = null;
              return;
            }
            this.panX = this.dragging.ox + (e.position.x - this.dragging.x);
            this.panY = this.dragging.oy + (e.position.y - this.dragging.y);
            cx.notify();
          })
          .on_window_mouse_up("left", (_e, cx) => {
            if (this.dragging) {
              this.dragging = null;
              cx.notify();
            }
          })
          .when(this.loading, (el) =>
            el.child(div().text_size(12.5).text_color(t.dim).child("Loading image…")),
          )
          .when(!this.loading && !this.asset && !this.error, (el) =>
            el.child(
              v_flex()
                .items_center()
                .gap(6)
                .child(div().text_size(13).font_medium().text_color(t.muted).child("Native GPUI Image Viewer (0 Chrome RAM)"))
                .child(div().text_size(11.5).text_color(t.dim).child("Cmd-click a local or remote image path, drop a file here, or click Open…")),
            ),
          )
          .when(!this.loading && Boolean(this.asset), (el) =>
            el.child(
              div()
                .id("viewer-image-frame")
                .relative()
                .left(Math.round(this.panX))
                .top(Math.round(this.panY))
                .rounded(4)
                .overflow_hidden()
                .border_1()
                .border_color(t.border)
                .child(image(this.asset.rel).w(disp.width).h(disp.height)),
            ),
          ),
      );
  }
}
