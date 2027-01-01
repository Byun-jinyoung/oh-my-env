#!/usr/bin/env python3
"""Build a v4 offline HTML deck from a manifest in two stages.

  a2   render only the prototype slide and write deck.html + receipt.json
  full render every slide; needs --approval: the a2 receipt plus "approved": true,
       still matching the current manifest, sources and re-rendered prototype bytes

--contact-sheet also writes one PNG of every built slide, three to a row; it needs playwright and pillow.

A /2 deck is also audited for readability. Without "visual_contract": 1 the audit only advises on
stderr; with it, or with any other opt-in figure feature, receipt.json keeps the result under "audit".

A /3 deck always has the contract. It is also rendered a second time with every internal identifier renamed,
and refused if a reader would see the difference; --browser-check also refuses a title over two lines and
picture text below the label floor, unless the slide exempts "placed_text_pt" with a reason.

Exit 0 on success, 2 when the manifest, a gate, the audit, or the approval is rejected (nothing is written).
"""

from __future__ import annotations

import argparse
import json
import math
import os  # noqa: F401  (test_v4 patches os.replace through this name)
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v4.audit import AuditReport, audit_deck  # noqa: E402
from v4.image import ImageValidationError, effective_ppi, placed_text_pt  # noqa: E402
from v4.layouts import HORIZONTAL_LAYOUTS  # noqa: E402
from v4.manifest import Deck, ManifestError, load_manifest, sha256_bytes  # noqa: E402
from v4.model import ImageItem  # noqa: E402
from v4.pptx_raster import V4PptxError, stitch_contact_sheet  # noqa: E402
from v4.publish import PublishError, assert_distinct_paths, atomic_publish  # noqa: E402
from v4.render import render_deck, uses_extension  # noqa: E402
from v4.theme import load_policy, load_tokens  # noqa: E402
from v4.tokens import FOCUS_CANVAS_RATIO, LABEL_FLOOR_PT, PPI_FAIL, PPI_WARN  # noqa: E402
from v4.verify import (check_all, check_id_invariance, contrast_problems, layout_notes, r7_problems,  # noqa: E402
                       r8_problems)

APPROVAL_PINS = ("schema", "deck_id", "prototype_slide", "manifest_sha256", "sources")


class Rejected(Exception):
    """A gate or approval check failed; the message is shown to the user."""


def _render_checked(deck: Deck, slides: tuple) -> tuple[bytes, dict]:
    document = render_deck(deck, slides)
    checks, problems = check_all(document, deck, slides)
    if deck.is_v3:
        shown = check_id_invariance(deck, slides, render_deck)
        checks["id_invariance"] = "FAIL" if shown else "PASS"
        problems += [f"id_invariance: {problem}" for problem in shown]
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
CANVAS_TO_ASIDE = 32  # the figure-to-prose gap when they stand side by side
PT_PER_PX = 0.75  # the 1280 px stage is a 960 pt slide
INK_SYMMETRY = 12  # how far the drawn content may sit off-centre between the two slide edges
# Measure every slide at once, in print-all, where v4/2 lays slides out exactly as on screen.
MEASURE_JS = """() => [...document.querySelectorAll('section.slide')].map(s => {
  const p = s.getBoundingClientRect();
  const r = e => { if (!e) return null; const b = e.getBoundingClientRect ? e.getBoundingClientRect() : e;
    return {t: b.top - p.top, b: b.bottom - p.top, l: b.left - p.left, r: b.right - p.left}; };
  const cz = s.querySelector('.canvas-zone'), prose = s.querySelector('.prose-zone');  // a /3 frame may lack both
  const title = s.querySelector('.slide-title'), ul = s.querySelector('.prose-zone ul');
  // What the eye sees: an SVG's drawn geometry, which its viewBox may inset from the element box.
  const ink = el => {
    const chart = el.matches('.chart-wrap') && el.querySelector('svg');
    const img = el.matches('.visual-image') && el.querySelector('img');
    if (chart) return ink(chart);
    if (img && img.naturalWidth && img.naturalHeight) {  // object-fit: contain leaves air inside the box
      const b = img.getBoundingClientRect(), x = (b.left + b.right) / 2, y = (b.top + b.bottom) / 2;
      const k = Math.min(b.width / img.naturalWidth, b.height / img.naturalHeight) / 2;
      const w = img.naturalWidth * k, h = img.naturalHeight * k;
      return {t: y - h - p.top, b: y + h - p.top, l: x - w - p.left, r: x + w - p.left};
    }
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
  // R-contrast colours are premultiplied [r, g, b, alpha]; null is a colour nobody can state in one
  // value (a gradient, an image), and it stays null until something opaque is drawn over it.
  const CLEAR = [0, 0, 0, 0], PAPER = [255, 255, 255, 1];
  const over = (top, under) => !top ? null : top[3] === 1 ? top
    : under && top.map((v, k) => v + under[k] * (1 - top[3]));
  const paint = (color, opacity) => {
    if (color === 'none' || parseFloat(opacity) === 0) return CLEAR;
    if (!color.startsWith('rgb')) return null;
    const [red, green, blue, a = 1] = color.match(/[0-9.e-]+/g).map(Number), alpha = a * parseFloat(opacity);
    return [red * alpha, green * alpha, blue * alpha, alpha];
  };
  const fillOf = style => style.visibility === 'visible' ? paint(style.fill, style.fillOpacity) : CLEAR;
  const seen = (el, root) => {
    const style = getComputedStyle(el), fill = fillOf(style), stroke = paint(style.stroke, style.strokeOpacity);
    const stroked = (!stroke || stroke[3] > 0) && parseFloat(style.strokeWidth) > 0;
    if (style.visibility !== 'visible' || (fill && !fill[3] && !stroked)) return false;
    for (let e = el; e && e !== root.parentElement; e = e.parentElement)
      if (parseFloat(getComputedStyle(e).opacity) === 0) return false;
    return true;
  };
  // Each run of text the reader sees: its screen size, and the middle of the glyphs a quarter, half and
  // three quarters along it, because a label can be turned and can run off the shape it starts on.
  const written = root => [...root.querySelectorAll('text, tspan, textPath')].flatMap(t =>
    [...t.childNodes].filter(n => n.nodeType === Node.TEXT_NODE && n.data.trim()).flatMap(node => {
      const m = t.closest('text').getScreenCTM(), glyphs = [];
      if (!m || t.closest(UNDRAWN) || !seen(t, root)) return [];
      for (let i = 0; i < node.data.length; i += String.fromCodePoint(node.data.codePointAt(i)).length)
        if (node.data[i].trim()) glyphs.push(i);
      const spots = [0.25, 0.5, 0.75].map(k => {
        const at = glyphs[Math.floor(glyphs.length * k)], range = document.createRange();
        range.setStart(node, at);
        range.setEnd(node, at + String.fromCodePoint(node.data.codePointAt(at)).length);
        const b = range.getBoundingClientRect();
        return b.width && b.height ? [(b.left + b.right) / 2, (b.top + b.bottom) / 2] : null;
      }).filter(Boolean);
      const scale = Math.sqrt(Math.abs(m.a * m.d - m.b * m.c));
      return spots.length ? [{t, spots, text: node.data.trim().slice(0, 30),
                              size: parseFloat(getComputedStyle(t).fontSize) * scale}] : [];
    }));
  const SHAPES = 'rect, circle, ellipse, path, polygon, polyline, use, image, foreignObject';
  const UNDRAWN = 'defs, symbol, clipPath, mask, marker, pattern';
  const facts = new Map();  // each element is read once, however many labels lie over it
  const factsOf = el => {
    if (!facts.has(el)) {
      const style = getComputedStyle(el), shape = el.matches(SHAPES), m = shape && el.getScreenCTM();
      facts.set(el, {shape, opacity: parseFloat(style.opacity), undrawn: el.matches(UNDRAWN),
        blended: style.filter !== 'none' || style.mixBlendMode !== 'normal' || (style.mask || '').includes('url('),
        box: shape && el.getBoundingClientRect(), inverse: m ? m.inverse() : null,
        fill: el.isPointInFill ? fillOf(style) : null});
    }
    return facts.get(el);
  };
  const covers = (el, f, size, [x, y]) => {
    const b = f.box;
    if (!f.inverse || Math.min(b.width, b.height) < size / 2) return false;  // a rule is no backdrop
    if (x < b.left || x > b.right || y < b.top || y > b.bottom) return false;
    return !el.isPointInFill || el.isPointInFill(new DOMPoint(x, y).matrixTransform(f.inverse));
  };
  // What `el` paints at one spot, up to and including label `t` in colour `ink`. A group is painted
  // whole and then faded once, as the browser does it.
  const layer = (el, t, ink, size, spot) => {
    const f = factsOf(el);
    let color = CLEAR;
    if (f.undrawn || f.opacity === 0) return CLEAR;
    if (el === t) color = ink;
    else if (f.shape) color = covers(el, f, size, spot) ? f.fill : CLEAR;
    else for (const child of el.children) {
      color = over(layer(child, t, ink, size, spot), color);
      if (child.contains(t)) break;  // anything later is drawn after the label
    }
    if (color && color[3] && f.blended) return null;
    return color && color.map(v => v * f.opacity);
  };
  const labels = (root, runs) => runs.flatMap(({t, text, size, spots}) => {
    const fill = fillOf(getComputedStyle(t)), ink = fill && fill[3] ? fill : null;
    return spots.map(spot => {
      const bg = over(layer(root, t, CLEAR, size, spot), PAPER), fg = over(layer(root, t, ink, size, spot), PAPER);
      return {text, fg: fg && bg ? fg.slice(0, 3) : null, bg: bg && bg.slice(0, 3)};
    });
  });
  const figure = el => {
    const vb = el.viewBox.baseVal, out = {vbW: vb ? vb.width : 0, vbH: vb ? vb.height : 0};
    try { const bb = el.getBBox(); out.inkW = bb.width; out.inkH = bb.height; } catch (e) { out.inkW = null; }
    const runs = written(el);
    out.minLabelPx = runs.length ? Math.min(...runs.map(k => k.size)) : null;
    out.labels = labels(el, runs);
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
  // Text, tables and equations past the slide's text column or past any box that hides its overflow. A drawing
  // or picture is judged by its own ink instead. Each element reports its worst side once.
  const cut = () => {
    const pad = getComputedStyle(s), found = new Map();
    const column = {l: p.left + parseFloat(pad.paddingLeft), r: p.right - parseFloat(pad.paddingRight), t: p.top, b: p.bottom};
    const limits = el => {
      const box = {...column};
      for (let e = el; e && e !== s; e = e.parentElement) {
        if (getComputedStyle(e).overflowX === 'visible') continue;
        const b = e.getBoundingClientRect();
        box.l = Math.max(box.l, b.left); box.r = Math.min(box.r, b.right);
        box.t = Math.max(box.t, b.top); box.b = Math.min(box.b, b.bottom);
      }
      return box;
    };
    const judge = (el, rects, text) => {
      const box = limits(el);
      for (const q of rects) {
        if (!q.width || !q.height) continue;
        for (const [side, by] of [['left', box.l - q.left], ['right', q.right - box.r],
                                  ['top', box.t - q.top], ['bottom', q.bottom - box.b]])
          if (by > 2 && by > (found.get(el) || {by: 0}).by) found.set(el, {text: text.trim().slice(0, 30), side, by});
      }
    };
    const texts = document.createTreeWalker(s, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      const node = texts.currentNode, el = node.parentElement;
      if (!node.data.trim() || el.closest('svg, .speaker-notes')) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      judge(el, range.getClientRects(), node.data);
    }
    for (const el of s.querySelectorAll('table, math'))
      judge(el.parentElement, [el.getBoundingClientRect()], el.textContent);
    return [...found.values()].sort((a, b) => b.by - a.by).slice(0, 3);
  };
  return {
    id: s.dataset.slideId, layout: cz ? cz.dataset.layout : s.dataset.archetype, width: p.width,
    svgs: [...(cz ? cz.querySelectorAll('svg') : [])].filter(el => !el.ownerSVGElement).map(figure),
    sep: r(s.querySelector('.section-separator')), band: r(s.querySelector('.title-band, .slide-header')),
    num: r(s.querySelector('.section-number')), name: r(s.querySelector('.section-name')),
    canvas: r(cz), prose: r(prose), ul: r(ul),
    page: r(s.querySelector('.page-number')),
    proseScroll: prose ? prose.scrollWidth : 0, proseClient: prose ? prose.clientWidth : 0,
    titleScroll: title.scrollWidth, titleClient: title.clientWidth,
    titleLines: Math.round(title.getBoundingClientRect().height / parseFloat(getComputedStyle(title).lineHeight)),
    overflow: s.scrollHeight - s.clientHeight, cut: cut(),
    parts: [...s.querySelectorAll('.frame-zone > *, .verdict-zone, .verdict, .next-decision')].map(r),
    panels: [...s.querySelectorAll('.visual-panel')].map(el => {
      const kids = [...el.children].map(r), inks = [...el.children].map(ink);
      return {box: r(el), svgs: [...el.querySelectorAll('svg')].map(r),
              generated: !!el.querySelector('.visual-image, .chart-wrap'),
              images: [...el.querySelectorAll('.visual-image img')].map(img => ({complete: img.complete,
                naturalWidth: img.naturalWidth, naturalHeight: img.naturalHeight, box: r(img)})),
              ink: inks.length ? {l: Math.min(...inks.map(k => k.l)), r: Math.max(...inks.map(k => k.r)),
                                  t: Math.min(...inks.map(k => k.t)), b: Math.max(...inks.map(k => k.b))} : null,
              inner: kids.length ? {t: Math.min(...kids.map(k => k.t)), b: Math.max(...kids.map(k => k.b))} : null};
    })};
})"""


def _focus_problems(m: dict, band_gap: float = 24) -> list[str]:
    """The column rules of a focus slide, whose prose stands beside the canvas and not below it."""
    canvas, prose, ul, found = m["canvas"], m["prose"], m["ul"], []
    gap = prose["l"] - canvas["r"]
    if gap < CANVAS_TO_ASIDE - EPS:
        found.append(f"canvas to prose {gap:.1f}px (min {CANVAS_TO_ASIDE})")
    share = (canvas["r"] - canvas["l"]) / max(1, prose["r"] - canvas["l"] - gap)
    if abs(share - FOCUS_CANVAS_RATIO) > 0.01:
        found.append(f"canvas takes {share:.2f} of the width (want {FOCUS_CANVAS_RATIO})")
    centres = abs((canvas["t"] + canvas["b"]) / 2 - (prose["t"] + prose["b"]) / 2)
    if centres > 12:
        found.append(f"prose centre {centres:.1f}px off the canvas centre (max 12)")
    if m["proseScroll"] > m["proseClient"] + 1:
        found.append(f"prose is {m['proseScroll']}px wide in a {m['proseClient']}px column")
    if ul and ul["t"] - m["band"]["b"] < band_gap - EPS:
        found.append(f"prose starts {ul['t'] - m['band']['b']:.1f}px below the band (min {band_gap:.3g})")
    return found


def _v3_problems(m: dict, max_lines: int) -> list[str]:
    """What any /3 slide can do wrong: too long a title, or text that runs past the slide or is cut off."""
    found = []
    if m["titleLines"] > max_lines:
        found.append(f"title takes {m['titleLines']} lines (max {max_lines}): shorten the claim")
    if m["overflow"] > 1:
        found.append(f"content runs past the slide by {m['overflow']}px")
    found += [f"{c['text']!r} is cut {c['by']:.1f}px on the {c['side']}: shorten it or give it more room" for c in m["cut"]]
    found += [f"text reaches {box['t']:.1f}-{box['b']:.1f}px (slide text ends at {m['page']['t']:.1f})"
              for box in m["parts"] if box["t"] < 0 or box["b"] > m["page"]["t"] + EPS]
    return found


def _geometry_problems(slides: list, v3: bool = False) -> list[str]:
    """R1-R5 spatial harmony, asserted on real rendered boxes (v4/2, and v4/3 with its own header and gaps)."""
    found = []
    band_gap, prose_gap, name = 24, CANVAS_TO_PROSE, "band"
    if v3:
        theme = load_tokens()
        band_gap, prose_gap, name = theme["header"]["body_gap_pt"] / PT_PER_PX, \
            theme["canvas"]["canvas_prose_gap_pt"] / PT_PER_PX, "header"
    for m in slides:
        def bad(detail: str, _id=m["id"]) -> None:
            found.append(f"{_id}: {detail}")
        if v3:
            for detail in _v3_problems(m, theme["header"]["title"]["max_lines"]):
                bad(detail)
            if m["canvas"] is None:
                continue
        top_margin = m["canvas"]["t"] - m["band"]["b"]
        if not v3 and m["sep"]["b"] < m["band"]["t"] + 1:
            bad(f"header seam: separator ends {m['sep']['b']:.1f}, band starts {m['band']['t']:.1f}")
        if top_margin < band_gap - EPS:
            bad(f"{name} to canvas {top_margin:.1f}px (min {band_gap:.3g})")
        focus = m["layout"] == "focus"
        if focus:
            for detail in _focus_problems(m, band_gap):
                bad(detail)
        elif m["prose"]["t"] - m["canvas"]["b"] < prose_gap - EPS:
            bad(f"canvas to prose {m['prose']['t'] - m['canvas']['b']:.1f}px (min {prose_gap:.3g})")
        if m["num"] and m["name"]:
            rows = abs((m["num"]["t"] + m["num"]["b"]) / 2 - (m["name"]["t"] + m["name"]["b"]) / 2)
            if rows > 1.5:
                bad(f"header number and name centres {rows:.1f}px apart (max 1.5)")
        if not v3:
            slot = abs((m["num"]["l"] + m["num"]["r"]) / 2 - (m["band"]["l"] + m["sep"]["l"]) / 2)
            if slot > 2:
                bad(f"header number {slot:.1f}px off the centre of its slot (max 2)")
        side = abs(m["canvas"]["l"] - (m["width"] - (m["prose"] if focus else m["canvas"])["r"]))
        if side > 2:
            bad(f"outer margins differ by {side:.1f}px (max 2)")
        if m["titleScroll"] > m["titleClient"] + 1:
            bad(f"title clipped: {m['titleScroll']}px of text in {m['titleClient']}px")
        panels = m["panels"]
        if len(panels) == 2 and m["layout"] in HORIZONTAL_LAYOUTS:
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
            # A generated figure has its own shape, so its panel can outgrow the canvas and be cut there.
            floor = min(panel["box"]["b"], m["canvas"]["b"]) if panel.get("generated") else panel["box"]["b"]
            for figure in panel["svgs"] + [image["box"] for image in panel.get("images", [])]:
                if figure["b"] > floor + EPS:
                    bad(f"panel {i} clips its figure by {figure['b'] - floor:.1f}px")
        inks = [p["ink"] for p in panels if p["ink"]]
        if inks:
            left, right = min(i["l"] for i in inks), m["width"] - max(i["r"] for i in inks)
            if focus:  # judged inside its own column
                left, right = left - m["canvas"]["l"], right - (m["width"] - m["canvas"]["r"])
            if abs(left - right) > INK_SYMMETRY:
                bad(f"drawn content sits {left:.1f}px from the left edge and {right:.1f}px from the right "
                    f"(max {INK_SYMMETRY} apart)")
        if m["ul"] is None:
            bad("no bullet list")
            continue
        bottom_margin = m["page"]["t"] - m["ul"]["b"]
        if bottom_margin < 16 - EPS:
            bad(f"prose to page number {bottom_margin:.1f}px (min 16)")
        if not focus and top_margin + bottom_margin >= 60 and abs(top_margin - bottom_margin) > 24:
            bad(f"sparse slide lopsided: {top_margin:.1f}px above, {bottom_margin:.1f}px below (max 24 apart)")
    return found


def _image_report(measured: list, slides: tuple, v3: bool = False) -> tuple[list[str], list[dict]]:
    """Check that the browser decoded each approved picture, and rate its resolution as placed.

    `v3` also refuses picture text below the label floor, unless the slide states a reason to keep it.
    """
    problems, records = [], []
    if not isinstance(measured, list) or len(measured) != len(slides):
        raise Rejected("browser measurements do not cover all slides")
    for m, slide in zip(measured, slides, strict=True):
        if not isinstance(m, dict) or m.get("id") != slide.id:
            raise Rejected(f"missing or out-of-order measurements for slide {slide.id}")
        panels = m.get("panels")
        if not isinstance(panels, list) or len(panels) != len(slide.items):
            raise Rejected(f"{slide.id}: expected measurements for {len(slide.items)} panels")
        for index, (panel, item) in enumerate(zip(panels, slide.items, strict=True), 1):
            if not isinstance(item, ImageItem):
                continue
            where = f"{slide.id} panel-{index}"
            if not isinstance(panel, dict) or not isinstance(panel.get("images"), list):
                raise Rejected(f"{where}: missing image measurements")
            images = panel["images"]
            if (len(images) != 1 or not isinstance(images[0], dict) or images[0].get("complete") is not True
                    or (images[0].get("naturalWidth"), images[0].get("naturalHeight")) != (item.width, item.height)):
                problems.append(f"{where}: the browser did not decode the {item.width}x{item.height} px picture")
                continue
            try:
                box = images[0]["box"]
                width, height = (box["r"] - box["l"]) * PT_PER_PX, (box["b"] - box["t"]) * PT_PER_PX
                ppi = round(effective_ppi(item.width, item.height, width, height), 12)
                # Fit the pixels first: an enclosing box may include letterboxing.
                scale = min(width / item.width, height / item.height)
                placed = (item.width * scale, item.height * scale)
                crop = item.recipe.get("crop_size_pt")
                text = None
                if item.recipe["source_kind"] == "pdf":
                    text = placed_text_pt(item.recipe.get("est_min_text_pt"), *crop, *placed)
                elif crop is not None and (not isinstance(crop, list) or len(crop) != 2 or
                        not all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in crop)):
                    raise Rejected(f"{where}: invalid crop_size_pt in PNG recipe")
            except (KeyError, TypeError, OverflowError, ImageValidationError) as exc:
                raise Rejected(f"{where}: invalid image measurement: {exc}") from None
            level = "FAIL" if ppi < PPI_FAIL else "WARN" if ppi < PPI_WARN else "PASS"
            if level == "FAIL":
                shown = ppi if round(ppi) >= PPI_FAIL else round(ppi)
                problems.append(f"{where}: {shown} PPI as placed (min {PPI_FAIL}): prepare it at a higher --dpi")
            waived = any(e.rule == "placed_text_pt" and e.reason.strip() for e in slide.exempt)
            if v3 and text is not None and text < LABEL_FLOOR_PT and not waived:
                level = "FAIL"
                problems.append(f"{where}: smallest text {text:.2f} pt as placed (min {LABEL_FLOOR_PT}): crop closer, "
                                'enlarge the picture, or exempt "placed_text_pt" with a reason')
            records.append({"slide": slide.id, "panel": f"panel-{index}", "path": item.path, "sha256": item.sha256,
                            "placed_pt": [round(side, 2) for side in placed],
                            "effective_ppi": ppi, "level": level,
                            "placed_text_pt": None if text is None else round(text, 2)})
    return problems, records


def _image_notes(records: list[dict]) -> list[str]:
    notes = []
    for record in records:
        where, text = f"{record['slide']} {record['panel']}", record["placed_text_pt"]
        if record["level"] == "WARN":
            ppi = record["effective_ppi"]
            shown = ppi if round(ppi) >= PPI_WARN else round(ppi)
            notes.append(f"{where}: {shown} PPI as placed, below {PPI_WARN}")
        if text is None:
            notes.append(f"{where}: smallest text not measured, check the compare sheet")
        elif text < LABEL_FLOOR_PT:
            notes.append(f"{where}: smallest text about {text:.1f} pt as placed, below {LABEL_FLOOR_PT}")
    return notes


VIEWPORT = {"width": 1280, "height": 900}


def _playwright(flag: str) -> tuple:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise Rejected(f"{flag} needs the playwright Python package") from None
    return Error, sync_playwright


def _launch(runtime, playwright_error: type[Exception]):
    try:
        return runtime.chromium.launch()
    except playwright_error:  # no downloaded browser: use an installed Chrome instead
        return runtime.chromium.launch(channel="chrome")


def _shoot(page, shots: list[Path]) -> None:
    """Save each slide of a page already in print-all, without the sticky bar that can lie over one."""
    slides = page.locator("#stage-scaler > .slide")
    for index, shot in enumerate(shots):
        slides.nth(index).screenshot(path=str(shot), style=".controls-bar { visibility: hidden; }")


def _capture_slides(deck_path: Path, shots: list[Path]) -> None:
    """Draw the contact-sheet pages when no --browser-check run is there to do it."""
    PlaywrightError, sync_playwright = _playwright("--contact-sheet")
    try:
        with sync_playwright() as p:
            browser = _launch(p, PlaywrightError)
            page = browser.new_page(viewport=VIEWPORT)
            page.goto(deck_path.resolve().as_uri())
            page.click("#print-all-btn")
            _shoot(page, shots)
            browser.close()
    except PlaywrightError as e:
        raise Rejected(f"cannot capture the contact sheet: {str(e).splitlines()[0]}") from None


def _browser_check(deck_path: Path, slide_count: int, geometry: bool = False,
                   shots: list[Path] | None = None, slides: tuple = (), v3: bool = False) -> list[dict]:
    """Click every control in a real Chromium; any failure raises Rejected.

    `geometry` adds the v4/2 spatial-harmony assertions on the real boxes. `shots` names one PNG per
    slide to save from the same run. `v3` holds the slides to the editorial theme and the policy's contrast.
    Returns one record per picture item of `slides`, as placed.
    """
    PlaywrightError, sync_playwright = _playwright("--browser-check")
    problems: list[str] = []
    images: list[dict] = []
    try:
        with sync_playwright() as p:
            browser = _launch(p, PlaywrightError)
            page = browser.new_page(viewport=VIEWPORT)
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
                if slides:
                    unfit, images = _image_report(measured, slides, v3)
                    problems += unfit
                contrast = (load_policy()["min_text_contrast"],) if v3 else ()
                problems += (_geometry_problems(measured, v3) + r7_problems(measured)
                             + r8_problems(measured) + contrast_problems(measured, *contrast))
                for note in layout_notes(measured):
                    print(f"build_v4: layout {note}", file=sys.stderr)
                for note in _image_notes(images):
                    print(f"build_v4: image {note}", file=sys.stderr)
            if shots and not problems:
                _shoot(page, shots)
            browser.close()
    except PlaywrightError as e:
        problems.append(f"playwright: {str(e).splitlines()[0]}")
    if problems:
        raise Rejected("browser check failed:\n  " + "\n  ".join(problems))
    return images


OUTPUTS = ("deck.html", "receipt.json")


def _write(out_dir: Path, document: bytes, receipt: dict, browser: bool, slides: tuple,
           geometry: bool = False, sheet: Path | None = None, v3: bool = False) -> None:
    """Build every file in a private scratch dir inside out_dir, then publish them together."""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=out_dir))
    except OSError as e:
        raise Rejected(f"cannot prepare {out_dir} ({e.__class__.__name__})") from None
    try:
        (stage / "deck.html").write_bytes(document)  # real suffix: browsers render file:// pages by it
        staged = {stage / name: out_dir / name for name in OUTPUTS}
        shots = [stage / f"slide-{index}.png" for index in range(len(slides))] if sheet else []
        if browser:
            images = _browser_check(stage / "deck.html", len(slides), geometry, shots, slides, v3)
            if images:
                receipt["audit"]["images"] = images
            receipt["checks"]["browser"] = "PASS"
        elif sheet:
            _capture_slides(stage / "deck.html", shots)
        if sheet:
            built = stitch_contact_sheet(shots, stage / "contact-sheet.png", cols=3)
            receipt["contact_sheet_sha256"] = sha256_bytes(built.read_bytes())
            staged[built] = sheet
        text = json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        (stage / "receipt.json").write_text(text, encoding="utf-8")
        atomic_publish(staged)
    except (PublishError, V4PptxError) as e:
        raise Rejected(str(e)) from None
    except OSError as e:
        raise Rejected(f"cannot write outputs ({e.__class__.__name__}); previous outputs unchanged") from None
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _opts_in(deck: Deck) -> bool:
    """Whether the deck uses anything the audit was made for; an older /2 deck keeps its exact receipt."""
    return deck.visual_contract is not None or uses_extension(deck.slides) or any(
        s.role or s.table_reason or s.exempt or any(getattr(item, "value_refs", ()) for item in s.items)
        for s in deck.slides)


def _audit(deck: Deck) -> AuditReport:
    """Audit every slide, also at a2: a later fix would change the manifest and void the approval."""
    report = audit_deck(deck)
    state = "applied" if deck.visual_contract == 1 else "not applied, so readability findings only advise"
    print(f"build_v4: visual_contract {state}", file=sys.stderr)
    lines: dict[str, list[str]] = {}
    for f in report.findings:
        reason = f" ({f.exempt_reason})" if f.exempt_reason else ""
        value = round(f.value, 2) if isinstance(f.value, float) else f.value
        lines.setdefault(f.slide, []).append(f"{f.level} {f.rule} {value} (limit {f.limit}){reason}")
    for slide, found in lines.items():
        print(f"build_v4: audit {slide}: {'; '.join(found)}", file=sys.stderr)
    failed = [f"{f.slide} {f.rule}: {f.fix}" for f in report.findings if f.level == "FAIL"]
    if failed:
        raise Rejected("audit failed:\n  " + "\n  ".join(failed))
    return report


def build(args: argparse.Namespace) -> None:
    deck = load_manifest(args.manifest)
    base = args.manifest.resolve().parent
    try:
        assert_distinct_paths([args.manifest, *(base / s["path"] for s in deck.sources.values()),
                               *(base / path for path in deck.assets), *([args.approval] if args.approval else [])],
                              [*(args.out_dir / name for name in OUTPUTS),
                               *([args.contact_sheet] if args.contact_sheet else [])])
    except PublishError as e:
        raise Rejected(str(e)) from None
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
        receipt["assets"] = dict(sorted(deck.assets.items()))  # Stage 2 re-reads the figures against these
        slides = deck.slides
    document, checks = _render_checked(deck, slides)
    if deck.key_bold:
        audit = _audit(deck)
        if _opts_in(deck):
            receipt["audit"] = audit.to_dict()  # beside "checks", where Stage 2 accepts only PASS
        if deck.images and not args.browser_check:
            print("build_v4: image resolution not measured: it needs --browser-check", file=sys.stderr)
    receipt.update(slides=[s.id for s in slides], output_sha256=sha256_bytes(document), checks=checks)
    if deck.key_bold:
        # The TeX string is the single source for Stage 2 PPTX; the digest lets it prove a 1:1 match.
        receipt["equations"] = [{"id": eid, "slide": s.id, "tex_sha256": sha256_bytes(tex.encode("utf-8"))}
                                for s in slides for eid, tex in s.equations]
    _write(args.out_dir, document, receipt, args.browser_check, slides, deck.key_bold,
           args.contact_sheet, deck.is_v3)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stage", choices=("a2", "full"), required=True)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--browser-check", action="store_true", help="click every control in headless Chromium")
    parser.add_argument("--contact-sheet", type=Path, metavar="PNG", help="also write one PNG of every built slide")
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
