#!/usr/bin/env python3
"""Build a v4 offline HTML deck from a manifest in two stages.

  a2   render only the prototype slide and write deck.html + receipt.json
  full render every slide; needs --approval: the a2 receipt plus "approved": true,
       still matching the current manifest, sources and re-rendered prototype bytes

Exit 0 on success, 2 when the manifest, a gate, or the approval is rejected (nothing is written).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v4.manifest import Deck, ManifestError, load_manifest, sha256_bytes  # noqa: E402
from v4.render import render_deck  # noqa: E402
from v4.verify import check_all, layout_notes, r7_problems, r8_problems  # noqa: E402

APPROVAL_PINS = ("schema", "deck_id", "prototype_slide", "manifest_sha256", "sources")


class Rejected(Exception):
    """A gate or approval check failed; the message is shown to the user."""


def _render_checked(deck: Deck, slides: tuple) -> tuple[bytes, dict]:
    document = render_deck(deck, slides)
    checks, problems = check_all(document, deck, slides)
    if problems:
        raise Rejected("gates failed:\n  " + "\n  ".join(problems))
    return document.encode("utf-8"), checks


def _prototype(deck: Deck) -> tuple:
    return tuple(s for s in deck.slides if s.id == deck.prototype)


def _check_approval(path: Path, deck: Deck) -> str:
    try:
        raw = path.read_bytes()
        approval = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise Rejected(f"cannot read approval ({e.__class__.__name__})") from None
    if not isinstance(approval, dict) or approval.get("approved") is not True:
        raise Rejected('approval must contain "approved": true')
    if approval.get("stage") != "a2":
        raise Rejected("approval must be an a2 receipt")
    current = {"schema": deck.schema, "deck_id": deck.deck_id, "prototype_slide": deck.prototype,
               "manifest_sha256": deck.manifest_sha256, "sources": deck.sources}
    stale = [k for k in APPROVAL_PINS if approval.get(k) != current[k]]
    if stale:
        raise Rejected(f"approval is stale: {', '.join(stale)} changed since a2")
    prototype_bytes, _ = _render_checked(deck, _prototype(deck))
    if approval.get("output_sha256") != sha256_bytes(prototype_bytes):
        raise Rejected("approval is stale: the prototype slide no longer renders to the approved bytes")
    return sha256_bytes(raw)


EPS = 0.5  # sub-pixel slack: a flex gap can land a hair under its declared size
CANVAS_TO_PROSE = 36  # the figure-to-prose gap, the widest in the ladder
INK_SYMMETRY = 12  # how far the drawn content may sit off-centre between the two slide edges
HORIZONTAL = ("split", "split_60_40", "algo_grid")
# Measure every slide at once, in print-all, where v4/2 lays slides out exactly as on screen.
MEASURE_JS = """() => [...document.querySelectorAll('section.slide')].map(s => {
  const p = s.getBoundingClientRect();
  const r = e => { const b = e.getBoundingClientRect ? e.getBoundingClientRect() : e;
    return {t: b.top - p.top, b: b.bottom - p.top, l: b.left - p.left, r: b.right - p.left}; };
  const cz = s.querySelector('.canvas-zone');
  const title = s.querySelector('.slide-title'), ul = s.querySelector('.prose-zone ul');
  // What the eye sees: an SVG's drawn geometry, which its viewBox may inset from the element box.
  const ink = el => {
    if (el.tagName.toLowerCase() !== 'svg') return r(el.getBoundingClientRect());
    try {
      const bb = el.getBBox(), m = el.getScreenCTM();
      const at = (x, y) => { const q = el.createSVGPoint(); q.x = x; q.y = y; return q.matrixTransform(m); };
      const a = at(bb.x, bb.y), c = at(bb.x + bb.width, bb.y + bb.height);
      return {t: a.y - p.top, b: c.y - p.top, l: a.x - p.left, r: c.x - p.left};
    } catch (e) { return r(el.getBoundingClientRect()); }
  };
  // R7: what a figure actually shows - its natural aspect, its smallest rendered label, how much of
  // its viewBox carries ink, and how much vertical air each hollow container leaves inside itself.
  const MARKS = 'text, rect, circle, ellipse, path, line, polyline, polygon, image';
  const figure = el => {
    const vb = el.viewBox.baseVal, out = {vbW: vb ? vb.width : 0, vbH: vb ? vb.height : 0};
    try { const bb = el.getBBox(); out.inkW = bb.width; out.inkH = bb.height; } catch (e) { out.inkW = null; }
    let min = null;
    for (const t of el.querySelectorAll('text')) {
      const m = t.getScreenCTM();
      if (!t.textContent.trim() || !m) continue;
      const k = Math.sqrt(Math.abs(m.a * m.d - m.b * m.c));
      const size = parseFloat(getComputedStyle(t).fontSize) * k;
      if (size && (min === null || size < min)) min = size;
    }
    out.minLabelPx = min;
    const marks = [...el.querySelectorAll(MARKS)];
    out.containers = [];
    out.relative = [];  // the same boxes judged against this figure's own scale, for telemetry only
    for (const rect of el.querySelectorAll('rect')) {
      const w = rect.width.baseVal.value, h = rect.height.baseVal.value;
      const gated = w >= 90 && h >= 90;  // smaller than this holds nothing; chart bars stay out
      const scaled = w >= 40 && h >= 0.08 * out.vbH;  // a box this figure draws as a container
      if (!gated && !scaled) continue;
      const o = rect.getBoundingClientRect(), rows = [];
      for (const k of marks) {
        const b = k.getBoundingClientRect();
        if (k === rect || !b.height) continue;
        if (b.height >= o.height - 0.5 && b.width >= o.width - 0.5) continue;  // the container's own twin
        if (b.left < o.left - 0.5 || b.right > o.right + 0.5) continue;
        if (b.top < o.top - 0.5 || b.bottom > o.bottom + 0.5) continue;
        rows.push([b.top, b.bottom]);
      }
      if (!rows.length) continue;  // a solid block is ink, not a hollow container
      rows.sort((a, b) => a[0] - b[0]);
      let drawn = 0, lo = rows[0][0], hi = rows[0][1];
      for (const [t, b] of rows.slice(1)) {
        if (t > hi) { drawn += hi - lo; lo = t; hi = b; } else if (b > hi) { hi = b; }
      }
      drawn += hi - lo;
      const box = {w: w, h: h, dead: 1 - drawn / o.height};
      if (gated) out.containers.push(box);
      if (scaled) out.relative.push(box);
    }
    return out;
  };
  return {
    id: s.dataset.slideId, layout: cz.dataset.layout, width: p.width,
    svgs: [...cz.querySelectorAll('svg')].map(figure),
    sep: r(s.querySelector('.section-separator')), band: r(s.querySelector('.title-band')),
    num: r(s.querySelector('.section-number')), name: r(s.querySelector('.section-name')),
    canvas: r(cz), prose: r(s.querySelector('.prose-zone')), ul: ul ? r(ul) : null,
    page: r(s.querySelector('.page-number')),
    titleScroll: title.scrollWidth, titleClient: title.clientWidth,
    panels: [...s.querySelectorAll('.visual-panel')].map(el => {
      const kids = [...el.children].map(r), inks = [...el.children].map(ink);
      return {box: r(el), svgs: [...el.querySelectorAll('svg')].map(r),
              ink: inks.length ? {l: Math.min(...inks.map(k => k.l)), r: Math.max(...inks.map(k => k.r)),
                                  t: Math.min(...inks.map(k => k.t)), b: Math.max(...inks.map(k => k.b))} : null,
              inner: kids.length ? {t: Math.min(...kids.map(k => k.t)), b: Math.max(...kids.map(k => k.b))} : null};
    })};
})"""


def _geometry_problems(slides: list) -> list[str]:
    """R1-R5 spatial harmony, asserted on real rendered boxes (v4/2 only)."""
    found = []
    for m in slides:
        def bad(detail: str, _id=m["id"]) -> None:
            found.append(f"{_id}: {detail}")
        top_margin = m["canvas"]["t"] - m["band"]["b"]
        if m["sep"]["b"] < m["band"]["t"] + 1:
            bad(f"header seam: separator ends {m['sep']['b']:.1f}, band starts {m['band']['t']:.1f}")
        if top_margin < 24 - EPS:
            bad(f"band to canvas {top_margin:.1f}px (min 24)")
        if m["prose"]["t"] - m["canvas"]["b"] < CANVAS_TO_PROSE - EPS:
            bad(f"canvas to prose {m['prose']['t'] - m['canvas']['b']:.1f}px (min {CANVAS_TO_PROSE})")
        rows = abs((m["num"]["t"] + m["num"]["b"]) / 2 - (m["name"]["t"] + m["name"]["b"]) / 2)
        if rows > 1.5:
            bad(f"header number and name centres {rows:.1f}px apart (max 1.5)")
        slot = abs((m["num"]["l"] + m["num"]["r"]) / 2 - (m["band"]["l"] + m["sep"]["l"]) / 2)
        if slot > 2:
            bad(f"header number {slot:.1f}px off the centre of its slot (max 2)")
        side = abs(m["canvas"]["l"] - (m["width"] - m["canvas"]["r"]))
        if side > 2:
            bad(f"outer margins differ by {side:.1f}px (max 2)")
        if m["titleScroll"] > m["titleClient"] + 1:
            bad(f"title clipped: {m['titleScroll']}px of text in {m['titleClient']}px")
        panels = m["panels"]
        if len(panels) == 2 and m["layout"] in HORIZONTAL:
            gap = panels[1]["box"]["l"] - panels[0]["box"]["r"]
            if gap < 28 - EPS:
                bad(f"panel gap {gap:.1f}px (min 28)")
            mids = [(p["inner"]["t"] + p["inner"]["b"]) / 2 for p in panels if p["inner"]]
            if len(mids) == 2 and abs(mids[0] - mids[1]) > 12:
                bad(f"panels unbalanced: content centres {abs(mids[0] - mids[1]):.1f}px apart (max 12)")
        if len(panels) == 2 and m["layout"] == "stack":
            gap = panels[1]["box"]["t"] - panels[0]["box"]["b"]
            if gap < 20 - EPS:
                bad(f"stacked panel gap {gap:.1f}px (min 20)")
        for i, panel in enumerate(panels):
            for svg in panel["svgs"]:
                if svg["b"] > panel["box"]["b"] + EPS:
                    bad(f"panel {i} clips its figure by {svg['b'] - panel['box']['b']:.1f}px")
        inks = [p["ink"] for p in panels if p["ink"]]
        if inks:
            left, right = min(i["l"] for i in inks), m["width"] - max(i["r"] for i in inks)
            if abs(left - right) > INK_SYMMETRY:
                bad(f"drawn content sits {left:.1f}px from the left edge and {right:.1f}px from the right "
                    f"(max {INK_SYMMETRY} apart)")
        if m["ul"] is None:
            bad("no bullet list")
            continue
        bottom_margin = m["page"]["t"] - m["ul"]["b"]
        if bottom_margin < 16 - EPS:
            bad(f"prose to page number {bottom_margin:.1f}px (min 16)")
        if top_margin + bottom_margin >= 60 and abs(top_margin - bottom_margin) > 24:
            bad(f"sparse slide lopsided: {top_margin:.1f}px above, {bottom_margin:.1f}px below (max 24 apart)")
    return found


def _browser_check(deck_path: Path, slide_count: int, geometry: bool = False) -> None:
    """Click every control in a real Chromium; any failure raises Rejected.

    `geometry` adds the v4/2 spatial-harmony assertions on the real boxes.
    """
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        raise Rejected("--browser-check needs the playwright Python package") from None
    problems: list[str] = []
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except PlaywrightError:  # no downloaded browser: use an installed Chrome instead
                browser = p.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("console", lambda m: m.type == "error" and problems.append(f"console: {m.text}"))
            page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
            page.on("request", lambda r: not r.url.startswith(("file:", "data:")) and
                    problems.append(f"network: {r.url}"))
            page.goto(deck_path.resolve().as_uri())
            counter = page.locator("#slide-counter-label")
            expect_last = f"{slide_count} / {slide_count}"
            for _ in range(slide_count):
                page.click("#next-slide-btn")
            if counter.inner_text() != expect_last:
                problems.append(f"next: counter {counter.inner_text()!r}, want {expect_last!r}")
            page.click("#prev-slide-btn")
            if slide_count > 1 and counter.inner_text() != f"{slide_count - 1} / {slide_count}":
                problems.append(f"prev: counter {counter.inner_text()!r}")
            page.select_option("#slide-select", "0")
            if counter.inner_text() != f"1 / {slide_count}":
                problems.append("select: did not jump to slide 1")
            page.click("#notes-toggle-btn")
            if not page.is_visible("#notes-drawer") or not page.inner_text("#notes-drawer").strip():
                problems.append("notes: drawer hidden or empty after toggle")
            page.click("#print-all-btn")
            shown = page.locator("#stage-scaler > .slide:visible").count()
            if shown != slide_count:
                problems.append(f"print-all: {shown} of {slide_count} slides visible")
            if geometry:
                measured = page.evaluate(MEASURE_JS)
                problems += (_geometry_problems(measured) + r7_problems(measured)
                             + r8_problems(measured))
                for note in layout_notes(measured):
                    print(f"build_v4: layout {note}", file=sys.stderr)
            browser.close()
    except PlaywrightError as e:
        problems.append(f"playwright: {str(e).splitlines()[0]}")
    if problems:
        raise Rejected("browser check failed:\n  " + "\n  ".join(problems))


OUTPUTS = ("deck.html", "receipt.json")


def _publish(stage: Path, out_dir: Path) -> None:
    """Swap the staged pair in as a unit: on any failure the previous pair is put back."""
    previous = stage / "previous"
    previous.mkdir()
    moved, placed = [], []
    try:
        for name in OUTPUTS:
            if (out_dir / name).exists():
                os.replace(out_dir / name, previous / name)
                moved.append(name)
        for name in OUTPUTS:
            os.replace(stage / name, out_dir / name)
            placed.append(name)
    except OSError:
        # undo only this attempt: put backed-up files back, remove files it newly installed
        for name in OUTPUTS:
            try:
                if name in moved:
                    os.replace(previous / name, out_dir / name)
                elif name in placed:
                    (out_dir / name).unlink()
            except OSError:
                pass  # the old file stays in previous/, and the caller keeps the scratch dir
        raise


def _write(out_dir: Path, document: bytes, receipt: dict, browser: bool, slide_count: int,
           geometry: bool = False) -> None:
    """Build both files in a private scratch dir inside out_dir, then publish them together."""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=out_dir))
    except OSError as e:
        raise Rejected(f"cannot prepare {out_dir} ({e.__class__.__name__})") from None
    published = False
    try:
        (stage / "deck.html").write_bytes(document)  # real suffix: browsers render file:// pages by it
        if browser:
            _browser_check(stage / "deck.html", slide_count, geometry)
            receipt["checks"]["browser"] = "PASS"
        text = json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        (stage / "receipt.json").write_text(text, encoding="utf-8")
        _publish(stage, out_dir)
        published = True
    except OSError as e:
        kept = any((stage / "previous").glob("*"))
        where = f"; previous outputs left in {stage}" if kept else "; previous outputs unchanged"
        raise Rejected(f"cannot write outputs ({e.__class__.__name__}){where}") from None
    finally:
        # never delete a previous pair that could not be restored
        if published or not any((stage / "previous").glob("*")):
            shutil.rmtree(stage, ignore_errors=True)


def build(args: argparse.Namespace) -> None:
    deck = load_manifest(args.manifest)
    receipt = {"schema": deck.schema, "stage": args.stage, "deck_id": deck.deck_id,
               "prototype_slide": deck.prototype, "manifest_sha256": deck.manifest_sha256,
               "sources": deck.sources}
    if args.stage == "a2":
        if args.approval:
            raise Rejected("--approval applies only to --stage full")
        slides = _prototype(deck)
    else:
        if not args.approval:
            raise Rejected("--stage full needs --approval (the approved a2 receipt)")
        receipt["approval_sha256"] = _check_approval(args.approval, deck)
        slides = deck.slides
    document, checks = _render_checked(deck, slides)
    receipt.update(slides=[s.id for s in slides], output_sha256=sha256_bytes(document), checks=checks)
    if deck.key_bold:
        # The TeX string is the single source for Stage 2 PPTX; the digest lets it prove a 1:1 match.
        receipt["equations"] = [{"id": eid, "slide": s.id, "tex_sha256": sha256_bytes(tex.encode("utf-8"))}
                                for s in slides for eid, tex in s.equations]
    _write(args.out_dir, document, receipt, args.browser_check, len(slides), deck.key_bold)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stage", choices=("a2", "full"), required=True)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--browser-check", action="store_true", help="click every control in headless Chromium")
    args = parser.parse_args(argv)
    try:
        build(args)
    except (ManifestError, Rejected) as e:
        print(f"build_v4: {e}", file=sys.stderr)
        return 2
    print(f"build_v4: {args.stage} OK -> {args.out_dir / 'deck.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
