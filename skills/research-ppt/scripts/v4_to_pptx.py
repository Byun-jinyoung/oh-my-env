#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "latex2mathml>=3.78",
#   "lxml>=5",
#   "pillow>=10",
#   "pydantic>=2",
#   "typer>=0.12",
# ]
# ///
# ─── How to run ───
# uv run --with lxml --with latex2mathml --with pydantic --with typer --with playwright \
#   --with pillow python3 -B \
#   skills/research-ppt/scripts/v4_to_pptx.py \
#   --manifest <deck>/manifest.json --receipt <deck>/full/receipt.json --out <out.pptx> \
#   [--baseline <header-template.pptx>] [--contact-sheet <out.png>]
"""Stage 2: turn a verified research-ppt-v4/2 deck into one native, editable PPTX.

The Stage-1 HTML deck is the proof; this bridge is the delivery. It refuses to write unless the
manifest and every equation still hash to what `full/receipt.json` recorded, so a PPTX can never
carry a claim Stage 1 did not gate. Every piece of OOXML comes from the helpers that already
build native decks (`init_deck`, `deck_ooxml`, `native_equations`, `replace_svg_equations`); this
module owns only the v4 -> slide mapping.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import deck_layouts
import native_equations
import powerpoint_math
import replace_svg_equations
from deck_ooxml import (
    A_NS,
    FONT_LIGHT,
    FONT_MAIN,
    INK,
    P_NS,
    WHITE,
    _add_table,
    _add_textbox,
    _set_shape_text,
)
from init_deck import DEFAULT_BASELINE_PPTX, _build_package
from lxml import etree
from powerpoint_math import resolve_slide_part_path
from v4.manifest import Deck, ManifestError, Slide, bullet_parts, load_manifest, sha256_bytes
from v4.mathml import to_mathml

EMU_PT = 12700


def _emu(points: float) -> int:
    return int(round(points * EMU_PT))


# R1 header, as 0.75 * the v4/2 CSS pixels so Stage 2 lands on the Stage-1 geometry.
HEADER_BOXES = {
    "section-number": (6.0, 6.75, 34.5, 30.75),
    "section-separator": (43.5, 6.0, 1.8, 33.75),  # overlaps the title band: no seam
    "section-name": (52.5, 6.75, 480.0, 30.75),
    "title-band": (0.0, 34.5, 960.0, 42.75),
}
# R2-R4 body band.
BODY_X, BODY_W = 24.0, 912.0
BODY_TOP, BODY_BOTTOM = 93.0, 502.0
PANEL_GAP, STACK_GAP, CANVAS_PROSE_GAP = 24.0, 18.0, 24.0
MATH_ROW_H = 92.0  # a display equation needs far less height than a figure
MIN_CANVAS_H = 120.0

PROSE_SZ, TABLE_SZ, DENSE_SZ, CAPTION_SZ, SECTION_SZ = 2000, 1500, 1400, 1400, 2100
DISPLAY_MATH_SZ = 2400
# The Stage-1 title is 32 px regular; 0.75 of that is 24 pt, and a long title drops one step so
# every real title stays on the single line the 42.75 pt band can show.
TITLE_SZ, TITLE_SZ_LONG, TITLE_LONG_CHARS = 2400, 2200, 64
PROSE_LINE_PT, PROSE_AFTER_PT, PROSE_CHARS = 27.0, 6.0, 84
# Cell padding and wrap metrics for the native table, from _add_table's tcPr margins. The line
# factor and the bold header factor are what LibreOffice and PowerPoint actually lay out, not the
# nominal em: measured on the three real decks, a thinner estimate overflowed the panel.
CELL_PAD_X, CELL_PAD_Y, LINE_FACTOR = 17.3, 10.8, 1.42
CHAR_FACTOR, HEADER_CHAR_FACTOR = 0.55, 0.68
# A crowded table drops to 3 pt of vertical cell padding rather than spilling onto the prose.
TIGHT_PAD_TB, TIGHT_PAD_Y, TIGHT_AT = 38100, 6.0, 0.85
TABLE_SZ_STEPS = (1500, 1400, 1200, 1100)

ROUTE = "[artifact-tool unavailable - direct OOXML edit route]"
NATIVE_EQUATION_STATUS = "[native equation unverified]"


class V4PptxError(ValueError):
    """The deck, the Stage-1 receipt, or the environment refuses a faithful PPTX."""


@dataclass
class BuildContext:
    """What the slide renderer discovers and the package post-pass then applies."""

    deck: Deck
    xslt: Path
    figures: list[dict[str, object]] = field(default_factory=list)
    equations: list[tuple[int, str, str, str]] = field(default_factory=list)  # slide, id, slot, tex


# ─── maths ───────────────────────────────────────────────────────────────────────────────────


@lru_cache(maxsize=None)
def _plain(tex: str) -> str:
    """The readable Unicode of a TeX span, for the mc:Fallback and for width estimates."""
    return "".join(etree.fromstring(to_mathml(tex)).itertext())


def _omml(tex: str, xslt: Path, sz: int, colour: str = INK) -> etree._Element:
    """Office Math for one span, at the size and colour of the run it sits in."""
    return powerpoint_math.adapt_omml_for_powerpoint(
        native_equations._latex_to_omml(tex, xslt), sz=sz, colour=colour
    )


def _runs(text: str, ctx: BuildContext, sz: int, *, color: str = INK,
          bold: bool = False) -> list[tuple[str, dict]]:
    """A bullet or cell as PPTX runs: prose, bold key spans, and inline editable Office Math.

    Every run carries its colour and weight explicitly, because `_add_table` lets a run's own
    options win over the row's: a header cell that did not say white would come out ink on navy.
    """
    runs: list[tuple[str, dict]] = []
    for kind, payload in bullet_parts(text, ctx.deck.key_bold):
        emphasis = "1" if bold or kind == "key" else "0"
        if kind == "math":
            runs.append((_plain(payload), {"sz": str(sz), "b": emphasis, "color": color,
                                           "font": FONT_MAIN,
                                           "omml": _omml(payload, ctx.xslt, sz, color)}))
        else:
            runs.append((payload, {"sz": str(sz), "b": emphasis, "color": color,
                                   "font": FONT_MAIN if emphasis == "1" else FONT_LIGHT}))
    return runs


def _plain_text(text: str, deck: Deck) -> str:
    return "".join(
        _plain(payload) if kind == "math" else payload
        for kind, payload in bullet_parts(text, deck.key_bold)
    )


# ─── geometry ────────────────────────────────────────────────────────────────────────────────


def _prose_height(slide: Slide, deck: Deck) -> float:
    lines = sum(
        max(1, -(-len(_plain_text(bullet, deck)) // PROSE_CHARS)) for bullet in slide.bullets
    )
    return lines * PROSE_LINE_PT + len(slide.bullets) * PROSE_AFTER_PT


def _svg_aspect(item: dict, base: Path) -> float | None:
    """viewBox width/height of a canvas figure, or None when the slot holds something else."""
    if str(item.get("kind")) != "svg":
        return None
    path = (base / str(item.get("path", ""))).resolve()
    if not path.is_file():
        return None
    box = (etree.fromstring(path.read_bytes()).get("viewBox") or "").split()
    if len(box) != 4:
        return None
    try:
        width, height = float(box[2]), float(box[3])
    except ValueError:
        return None
    return width / height if height > 0 else None


def _panels(layout: str, kinds: list[str], top: float, height: float,
            aspects: list[float | None] | None = None,
            ) -> list[tuple[float, float, float, float]]:
    """One (x, y, w, h) box per canvas slot, in points, for each of the six v4 layouts."""
    if layout in ("wide", "dense_table"):
        return [(BODY_X, top, BODY_W, height)]
    if layout == "stack":
        # An equation row takes only what it needs; the figure row keeps the rest.
        rows: list[float | None] = [MATH_ROW_H if kind == "math" else None for kind in kinds]
        # A figure row is sized by its own aspect at body width, as Stage 1's
        # `grid-template-rows: auto` now does, so the row cannot letterbox the drawing.
        for index, aspect in enumerate(aspects or []):
            if rows[index] is None and aspect:
                rows[index] = min(height, BODY_W / aspect)
        flexible = [i for i, h in enumerate(rows) if h is None]
        slack = height - STACK_GAP * (len(kinds) - 1)
        free = slack - sum(h for h in rows if h is not None)
        if free < 0 or (flexible and free == 0):
            rows = [max(1.0, slack / len(kinds))] * len(kinds)
        elif flexible:
            # The flexible row absorbs the slack, as `flex: 1 1 auto` does in Stage 1. It must
            # not have a floor of its own: that is what pushed a stacked table over the prose.
            for index in flexible:
                rows[index] = free / len(flexible)
        used = sum(float(h or 0.0) for h in rows) + STACK_GAP * (len(kinds) - 1)
        # Rows that no longer fill the band are centred in it, as Stage 1 centres a short column.
        boxes, y = [], top + max(0.0, (height - used) / 2)
        for row_h in rows:
            boxes.append((BODY_X, y, BODY_W, float(row_h or 0.0)))
            y += (row_h or 0.0) + STACK_GAP
        return boxes
    if layout == "split_60_40":
        left = (BODY_W - PANEL_GAP) * 0.6
        return [(BODY_X, top, left, height),
                (BODY_X + left + PANEL_GAP, top, BODY_W - PANEL_GAP - left, height)]
    if layout in ("split", "algo_grid"):
        half = (BODY_W - PANEL_GAP) / 2
        return [(BODY_X, top, half, height), (BODY_X + half + PANEL_GAP, top, half, height)]
    raise V4PptxError(f"unknown v4 layout: {layout!r}")


# ─── canvas items ────────────────────────────────────────────────────────────────────────────


def _cell_text(cell: object, ctx: BuildContext) -> str:
    """The cell as the reader sees it, for width and wrap measurement."""
    if isinstance(cell, dict) and set(cell) == {"value"}:
        key = str(cell["value"])
        if key not in ctx.deck.values:
            raise V4PptxError(f"table cell refers to an undeclared value key: {key!r}")
        return ctx.deck.values[key].display
    return _plain_text(str(cell), ctx.deck)


def _cell(cell: object, ctx: BuildContext, sz: int, *, header: bool = False) -> object:
    """A table cell: a pinned value, plain text, or a run list when it carries bold or maths."""
    if isinstance(cell, dict) and set(cell) == {"value"}:
        return _cell_text(cell, ctx)
    runs = _runs(str(cell), ctx, sz, color=WHITE if header else INK, bold=header)
    rich = any(opts.get("omml") is not None for _, opts in runs) or len(runs) > 1
    return runs if rich or header else str(cell)


def _table_metrics(columns: list, rows: list[list], ctx: BuildContext, sz: int, total_w: float,
                   pad_y: float = CELL_PAD_Y) -> tuple[list[float], list[float]] | None:
    """Column widths weighted by content, and each row's height once its text wraps.

    Returns None when this font size cannot hold the columns' longest words, so the caller can
    step down: a column narrower than its own header word breaks it mid-word ("Ce / lls").
    """
    grid = [columns, *rows]
    cells = [[_cell_text(row[i], ctx) for row in grid if i < len(row)] for i in range(len(columns))]
    font_pt = sz / 100
    longest = [max(len(text) for text in column) for column in cells]

    def word(texts: list[str]) -> int:
        return max(len(part) for text in texts for part in (text.split() or [""]))

    # The header row is bold, so its words need the wider measure or a short label breaks letters.
    minimum = [max(word(column[:1]) * HEADER_CHAR_FACTOR, word(column[1:] or column) * CHAR_FACTOR)
               * font_pt + CELL_PAD_X for column in cells]
    if sum(minimum) > total_w:
        return None

    span = sum(longest) or len(columns)
    widths = [total_w * count / span for count in longest]
    # Give every column the width its longest word needs, taking it from the columns with slack.
    for _ in range(len(columns)):
        deficit = sum(max(0.0, floor - width) for floor, width in zip(minimum, widths))
        donors = [i for i, width in enumerate(widths) if width > minimum[i]]
        pool = sum(widths[i] - minimum[i] for i in donors)
        if deficit <= 0.01 or not donors or pool <= 0:
            break
        taken = min(deficit, pool)
        for index in donors:
            widths[index] -= taken * (widths[index] - minimum[index]) / pool
        widths = [max(width, floor) for width, floor in zip(widths, minimum)]

    heights = []
    for row in grid:
        lines = 1
        for index, cell in enumerate(row[:len(widths)]):
            per_line = max(1, int(max(1.0, widths[index] - CELL_PAD_X) / (CHAR_FACTOR * font_pt)))
            lines = max(lines, -(-len(_cell_text(cell, ctx)) // per_line))
        heights.append(lines * font_pt * LINE_FACTOR + pad_y)
    return widths, heights


def _table_panel(root: etree._Element, item: dict, box: tuple[float, float, float, float],
                 ctx: BuildContext, dense: bool) -> None:
    x, y, w, h = box
    columns = list(item.get("columns") or [])
    rows = list(item.get("rows") or [])
    if not columns:
        raise V4PptxError("a table canvas item needs at least one column")
    # PowerPoint grows a row its text overflows, so the estimate is the gate: step the font down
    # until the wrapped table fits its panel, and never let the frame reach the prose below.
    steps = [s for s in TABLE_SZ_STEPS if s <= (DENSE_SZ if dense else TABLE_SZ)] or [TABLE_SZ_STEPS[-1]]
    fitted = None
    for sz in steps:
        measured = _table_metrics(columns, rows, ctx, sz, w)
        if measured is None:
            continue
        pad_tb = None
        if sum(measured[1]) > h * TIGHT_AT:  # crowded: trade cell padding before readability
            measured = _table_metrics(columns, rows, ctx, sz, w, TIGHT_PAD_Y) or measured
            pad_tb = TIGHT_PAD_TB
        fitted = (sz, pad_tb, *measured)
        if sum(measured[1]) <= h:
            break
    if fitted is None:
        raise V4PptxError(f"a {len(columns)}-column table cannot fit a {w:.0f} pt panel")
    sz, pad_tb, widths, heights = fitted
    height = min(sum(heights), h)
    _add_table(
        root, "v4-table",
        _emu(x), _emu(y + max(0.0, (h - height) / 2)),  # the panel centres its own content
        _emu(w), _emu(height),
        [_cell(c, ctx, sz, header=True) for c in columns],
        [[_cell(c, ctx, sz) for c in row] for row in rows],
        [_emu(width) for width in widths],
        sz=str(sz),
        row_heights=[_emu(row_h * height / sum(heights)) for row_h in heights],
        **({"pad_tb": pad_tb} if pad_tb is not None else {}),
    )


def _math_panel(root: etree._Element, item: dict, box: tuple[float, float, float, float],
                ctx: BuildContext, slide_num: int, eq_id: str) -> None:
    x, y, w, h = box
    tex = str(item["tex"])
    caption = str(item.get("caption", "")).strip()
    caption_h = 2 * (CAPTION_SZ / 100) * LINE_FACTOR if caption else 0.0
    slot = f"Equation Slot::{eq_id}"
    # The slot's Unicode text becomes the mc:Fallback when the native equation replaces it.
    _add_textbox(
        root, slot, _emu(x), _emu(y), _emu(w), _emu(h - caption_h),
        [([(_plain(tex), {"sz": str(DISPLAY_MATH_SZ), "color": INK, "font": FONT_MAIN})],
          {"align": "ctr", "space_after": 0})],
        anchor="ctr",
    )
    ctx.equations.append((slide_num, eq_id, slot, tex))
    if caption:
        _add_textbox(
            root, "v4-math-caption", _emu(x), _emu(y + h - caption_h), _emu(w), _emu(caption_h),
            [(_runs(caption, ctx, CAPTION_SZ), {"align": "ctr", "space_after": 0})],
            anchor="ctr",
        )


def _figure_panel(root: etree._Element, item: dict, box: tuple[float, float, float, float],
                  ctx: BuildContext, slide_num: int, fig_id: str, base: Path) -> None:
    x, y, w, h = box
    svg_path = (base / str(item.get("path", ""))).resolve()
    if not svg_path.is_file():
        raise V4PptxError(f"figure not found: {item.get('path')!r}")
    slot = f"Figure Slot::{fig_id}"
    _add_textbox(root, slot, _emu(x), _emu(y), _emu(w), _emu(h),
                 [([("", {"sz": str(CAPTION_SZ), "color": INK})], {"space_after": 0})])
    ctx.figures.append({
        "id": fig_id,
        "slide": slide_num,
        "slot": slot,
        "svg_path": svg_path,
        "media_stem": f"research-ppt-figure-{fig_id}",
        "name": f"Figure::{fig_id}",
        "descr": f"Stage-1 figure {svg_path.name} for slide {slide_num}",
    })


# ─── the v4 slide renderer, registered with the existing native-deck builder ──────────────────


def _place_header(root: etree._Element) -> None:
    for name, (x, y, w, h) in HEADER_BOXES.items():
        shapes = root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name=$n]]", namespaces={"p": P_NS}, n=name)
        if not shapes:
            continue
        xfrm = shapes[0].find(f"{{{P_NS}}}spPr/{{{A_NS}}}xfrm")
        if xfrm is None:
            continue
        off, ext = xfrm.find(f"{{{A_NS}}}off"), xfrm.find(f"{{{A_NS}}}ext")
        if off is None or ext is None:
            continue
        off.set("x", str(_emu(x)))
        off.set("y", str(_emu(y)))
        ext.set("cx", str(_emu(w)))
        ext.set("cy", str(_emu(h)))


def _render_v4(root: etree._Element, *, headline: str | None = None,
               spec: dict | None = None, **_: object) -> str:
    spec = spec or {}
    ctx: BuildContext = spec["ctx"]
    slide: Slide = spec["slide"]
    raw: dict = spec["raw"]
    slide_num = int(spec["slide_num"])
    base: Path = spec["base"]

    _place_header(root)
    _set_shape_text(root, "section-number", slide.section_number, sz=SECTION_SZ, bold=False,
                    color=INK, font=FONT_MAIN)
    _set_shape_text(root, "section-name", slide.section_name, sz=SECTION_SZ, bold=True,
                    color=INK, font=FONT_MAIN, width=_emu(HEADER_BOXES["section-name"][2]))
    title = headline or slide.title
    _set_shape_text(root, "title-band", title, bold=False, color=WHITE, font=FONT_MAIN,
                    sz=TITLE_SZ_LONG if len(title) > TITLE_LONG_CHARS else TITLE_SZ)

    prose_h = _prose_height(slide, ctx.deck)
    canvas_h = max(MIN_CANVAS_H, BODY_BOTTOM - prose_h - CANVAS_PROSE_GAP - BODY_TOP)
    items = list(raw.get("canvas") or [])
    boxes = _panels(slide.layout, [str(it.get("kind")) for it in items], BODY_TOP, canvas_h,
                    [_svg_aspect(it, base) for it in items])
    if len(items) != len(boxes):
        raise V4PptxError(
            f"slide {slide.id}: {len(items)} canvas items for {len(boxes)} {slide.layout} slots"
        )

    unclaimed = list(slide.equations)
    for index, (item, box) in enumerate(zip(items, boxes), start=1):
        kind = str(item.get("kind"))
        if kind == "table":
            _table_panel(root, item, box, ctx, slide.layout == "dense_table")
        elif kind == "math":
            tex = str(item["tex"])
            match = next((eid for eid, candidate in unclaimed if candidate == tex), None)
            if match is None:
                raise V4PptxError(
                    f"slide {slide.id}: display equation {tex!r} is not in the manifest"
                )
            unclaimed = [pair for pair in unclaimed if pair[0] != match]
            _math_panel(root, item, box, ctx, slide_num, match)
        elif kind == "svg":
            _figure_panel(root, item, box, ctx, slide_num, f"{slide.id}-fig{index}", base)
        else:
            raise V4PptxError(
                f"slide {slide.id}: canvas kind {kind!r} has no native PPTX mapping; "
                "promote it to an svg, table or math item"
            )

    _add_textbox(
        root, "v4-prose",
        _emu(BODY_X), _emu(BODY_BOTTOM - prose_h), _emu(BODY_W), _emu(prose_h),
        [(_runs(bullet, ctx, PROSE_SZ), {"bullet": True, "space_after": int(PROSE_AFTER_PT)})
         for bullet in slide.bullets],
    )
    return slide.notes_ko


deck_layouts.LAYOUT_RENDERERS.setdefault("v4", _render_v4)


# ─── Stage-1 parity, the guard that lets this bridge write at all ────────────────────────────


def _parity(deck: Deck, receipt_path: Path) -> tuple[str, int]:
    raw = receipt_path.read_bytes()
    receipt = json.loads(raw.decode("utf-8"))
    if receipt.get("stage") != "full":
        raise V4PptxError("--receipt must be the Stage-1 full receipt")
    if receipt.get("manifest_sha256") != deck.manifest_sha256:
        raise V4PptxError("receipt is for a different manifest: re-run Stage 1")
    recorded = {(e["slide"], e["id"]): e["tex_sha256"] for e in receipt.get("equations", [])}
    current = {
        (s.id, eid): sha256_bytes(tex.encode("utf-8"))
        for s in deck.slides for eid, tex in s.equations
    }
    if recorded != current:
        unmatched = sorted(set(recorded) ^ set(current))
        changed = sorted(k for k in set(recorded) & set(current) if recorded[k] != current[k])
        raise V4PptxError(f"equation parity failed: unmatched={unmatched} changed={changed}")
    return sha256_bytes(raw), len(current)


# ─── rasterising Stage-1 figures with the browser Stage 1 itself renders in ──────────────────


# R9: a raster that repeats itself is a capture defect, not a drawing. Measured over the three W2
# decks: the one known-bad fallback scores 0.00 on both axes and the 28 good ones score 5.43 or more,
# so this floor separates them by more than fivefold and needs no reference render.
R9_PERIODIC_FLOOR = 1.0


def _raster_periodicity(png: bytes) -> tuple[float | None, float | None]:
    """Mean |difference| between the two halves of a PNG across and down.

    An axis of one pixel cannot be halved, so it is reported as None rather than as a match: the
    stand-in PNGs the offline tests rasterise with are 1x1, and a real capture never is.
    """
    import io
    import statistics

    try:
        from PIL import Image, ImageChops
    except ImportError:  # fail closed: an unchecked fallback must never reach a published deck
        raise V4PptxError("the R9 figure-fallback check needs the pillow package") from None

    image = Image.open(io.BytesIO(png)).convert("L")
    width, height = image.size

    def halves(box_a: tuple, box_b: tuple) -> float:
        diff = ImageChops.difference(image.crop(box_a), image.crop(box_b))
        return statistics.fmean(diff.getdata())

    across = halves((0, 0, width // 2, height), (width // 2, 0, width // 2 * 2, height)) if width > 1 else None
    down = halves((0, 0, width, height // 2), (0, height // 2, width, height // 2 * 2)) if height > 1 else None
    return across, down


def check_raster(name: str, png: bytes) -> None:
    """R9: reject a figure fallback whose halves match, the signature of a tiled capture."""
    measured = _raster_periodicity(png)
    if not any(v is not None for v in measured) or any(
            v is not None and v >= R9_PERIODIC_FLOOR for v in measured):
        return
    shown = " and ".join(f"{v:.2f} {axis}" for v, axis in zip(measured, ("across", "down"))
                         if v is not None)
    raise V4PptxError(f"R9 {name}: the raster repeats itself (half differences {shown}, min "
                      f"{R9_PERIODIC_FLOOR}) - the capture tiled instead of drawing")


def _rasterise(paths: list[Path], out_dir: Path, scale: int = 2) -> dict[Path, Path]:
    """Crisp PNG fallbacks for the SVG blips, from the same Chromium that gated Stage 1.

    Each figure gets its own page sized at creation: resizing one shared page between captures let a
    stale layout reach the screenshot, which tiled the viewport instead of drawing the figure.
    """
    if not paths:
        return {}
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        raise V4PptxError("rendering figure fallbacks needs the playwright Python package") from None
    produced: dict[Path, Path] = {}
    with sync_playwright() as runtime:
        try:
            browser = runtime.chromium.launch()
        except PlaywrightError:
            browser = runtime.chromium.launch(channel="chrome")
        for path in paths:
            box = (etree.fromstring(path.read_bytes()).get("viewBox") or "").split()
            if len(box) != 4:
                raise V4PptxError(f"figure {path.name} has no four-value viewBox")
            page = browser.new_page(device_scale_factor=scale,
                                    viewport={"width": int(round(float(box[2]))),
                                              "height": int(round(float(box[3])))})
            png = out_dir / f"{path.stem}.png"
            try:
                page.goto(path.as_uri())
                page.screenshot(path=str(png), omit_background=True)
            finally:
                page.close()
            check_raster(path.name, png.read_bytes())
            produced[path] = png
        browser.close()
    return produced


IMAGE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"


def scan_package_rasters(files: dict[str, bytes]) -> None:
    """R9 again, on the packaged bytes a slide actually points at through its relationships."""
    import posixpath

    for part, payload in sorted(files.items()):
        if not (part.startswith("ppt/slides/_rels/") and part.endswith(".xml.rels")):
            continue
        slide_dir = posixpath.dirname(part.replace("/_rels/", "/"))
        for relationship in etree.fromstring(payload):
            if relationship.get("Type") != IMAGE_REL_TYPE:
                continue
            target = relationship.get("Target") or ""
            if not target.lower().endswith(".png"):
                continue
            media = posixpath.normpath(posixpath.join(slide_dir, target))
            if media in files:
                check_raster(f"{posixpath.basename(part)} -> {posixpath.basename(media)}", files[media])


# ─── package post-pass: figures, display equations, LaTeX provenance ─────────────────────────


def _apply(files: dict[str, bytes], ctx: BuildContext, scratch: Path) -> None:
    pngs = _rasterise(sorted({item["svg_path"] for item in ctx.figures}), scratch)
    replace_svg_equations.insert_pictures(files, [
        {
            "id": item["id"],
            "slide": item["slide"],
            "slot": item["slot"],
            "svg_bytes": Path(item["svg_path"]).read_bytes(),
            "png_bytes": pngs[item["svg_path"]].read_bytes(),
            "media_stem": item["media_stem"],
            "name": item["name"],
            "descr": item["descr"],
        }
        for item in ctx.figures
    ])
    scan_package_rasters(files)

    parser = etree.XMLParser(remove_blank_text=False)
    roots: dict[str, etree._Element] = {}
    for slide_num, eq_id, slot, tex in ctx.equations:
        slide_path = resolve_slide_part_path(files, slide_num)
        root = roots.setdefault(slide_path, etree.fromstring(files[slide_path], parser))
        native_equations._replace_slot(
            root,
            native_equations.EquationSpec(id=eq_id, slide=slide_num, slot=slot, latex=tex),
            _omml(tex, ctx.xslt, DISPLAY_MATH_SZ),
        )
    for slide_path, root in roots.items():
        files[slide_path] = etree.tostring(root, xml_declaration=True, encoding="UTF-8")

    # The exact LaTeX of every equation, inline ones included, stays in the speaker notes.
    for number, slide in enumerate(ctx.deck.slides, start=1):
        slide_path = resolve_slide_part_path(files, number)
        for eq_id, tex in slide.equations:
            native_equations._append_note_source(
                files, slide_path,
                native_equations.EquationSpec(id=eq_id, slide=number, slot=eq_id, latex=tex),
                parser,
            )


# ─── contact sheet ───────────────────────────────────────────────────────────────────────────


def _contact_sheet(pptx: Path, scratch: Path, *, gap: int = 12) -> Path:
    """LibreOffice draws the mc:Fallback, not Office Math: this proves layout, not equations.

    Stitched with Pillow rather than `magick montage`, which fails on a stock macOS install
    ("unable to read font") and would otherwise leave a published deck with no receipt.
    """
    try:
        from PIL import Image
    except ImportError:
        raise V4PptxError("--contact-sheet needs the pillow Python package") from None
    for tool in ("soffice", "pdftoppm"):
        if shutil.which(tool) is None:
            raise V4PptxError(f"--contact-sheet needs {tool} on PATH")
    subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(scratch),
                    str(pptx)], check=True, capture_output=True)
    pdf = scratch / f"{pptx.stem}.pdf"
    if not pdf.is_file():
        raise V4PptxError("LibreOffice produced no PDF")
    subprocess.run(["pdftoppm", "-png", "-r", "110", str(pdf), str(scratch / "slide")],
                   check=True, capture_output=True)
    pages = sorted(scratch.glob("slide-*.png"))
    if not pages:
        raise V4PptxError("pdftoppm produced no pages")

    tiles = [Image.open(page).convert("RGB") for page in pages]
    cell_w = max(tile.width for tile in tiles)
    cell_h = max(tile.height for tile in tiles)
    columns = 2
    rows = -(-len(tiles) // columns)
    sheet = Image.new("RGB", (columns * cell_w + (columns + 1) * gap,
                              rows * cell_h + (rows + 1) * gap), "white")
    for index, tile in enumerate(tiles):
        column, row = index % columns, index // columns
        sheet.paste(tile, (gap + column * (cell_w + gap), gap + row * (cell_h + gap)))
    out_png = scratch / "contact-sheet.png"
    sheet.save(out_png)
    return out_png


# ─── build ───────────────────────────────────────────────────────────────────────────────────


def build(manifest_path: Path, receipt_path: Path, out_path: Path, *,
          baseline: Path | None = None, contact_sheet: Path | None = None,
          xslt: Path | None = None) -> dict:
    deck = load_manifest(manifest_path)
    if not deck.key_bold:
        raise V4PptxError("Stage 2 needs a research-ppt-v4/2 deck")
    receipt_sha, equation_count = _parity(deck, receipt_path)
    template = Path(baseline) if baseline else DEFAULT_BASELINE_PPTX
    if template is None:
        raise V4PptxError("no vault header template found: pass --baseline PATH")
    transform = Path(xslt) if xslt else native_equations.DEFAULT_XSLT
    if not transform.is_file():
        raise V4PptxError(f"MathML-to-OMML stylesheet not found: {transform}")

    base = Path(manifest_path).resolve().parent
    raw = json.loads(Path(manifest_path).read_bytes().decode("utf-8"))
    by_id = {str(s["id"]): s for s in raw["slides"]}
    ctx = BuildContext(deck=deck, xslt=transform)
    specs: list[tuple[str, dict[str, object]]] = [
        ("v4", {"ctx": ctx, "slide": slide, "raw": by_id[slide.id], "slide_num": number,
                "base": base, "headline": slide.title,
                "section_num": slide.section_number, "section_name": slide.section_name})
        for number, slide in enumerate(deck.slides, start=1)
    ]

    # Everything is produced in scratch and published together at the end, so a failed contact
    # sheet cannot leave a deck on disk without the receipt that vouches for it.
    scratch = Path(tempfile.mkdtemp(prefix="v4-pptx-"))
    try:
        staged = scratch / "staged.pptx"
        _build_package(template, staged, specs, deck_title=deck.title)
        with ZipFile(staged) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        _apply(files, ctx, scratch)
        built = scratch / "out.pptx"
        with ZipFile(built, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        sheet = _contact_sheet(built, scratch) if contact_sheet is not None else None

        record = {
            "stage": "pptx",
            "deck_id": deck.deck_id,
            "manifest_sha256": deck.manifest_sha256,
            "stage1_receipt_sha256": receipt_sha,
            "pptx_sha256": sha256_bytes(built.read_bytes()),
            "slides": [s.id for s in deck.slides],
            "equations_parity": {"count": equation_count, "status": "PASS"},
            "figures": len(ctx.figures),
            "route": ROUTE,
            "native_equations": NATIVE_EQUATION_STATUS,
        }
        if sheet is not None:
            record["contact_sheet_sha256"] = sha256_bytes(sheet.read_bytes())

        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(built, out_path)
        if sheet is not None and contact_sheet is not None:
            contact_sheet.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(sheet, contact_sheet)
        (out_path.parent / "receipt.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a verified v4/2 deck as a native PPTX.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True, help="Stage-1 full/receipt.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument("--contact-sheet", type=Path, default=None)
    parser.add_argument("--xslt", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        record = build(args.manifest, args.receipt, args.out, baseline=args.baseline,
                       contact_sheet=args.contact_sheet, xslt=args.xslt)
    except (V4PptxError, ManifestError) as error:
        print(f"v4_to_pptx: {error}", file=sys.stderr)
        return 2
    print(f"v4_to_pptx: {len(record['slides'])} slides, {record['equations_parity']['count']} "
          f"equations, {record['figures']} figures -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
