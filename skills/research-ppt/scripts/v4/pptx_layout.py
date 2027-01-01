"""Native PPTX layout and preflight over the same validated v4 items and panel geometry."""

from __future__ import annotations

import math
import re
import textwrap
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import AbstractSet

from lxml import etree

import native_equations
import powerpoint_math
from deck_ooxml import (A_NS, FONT_LIGHT, FONT_MAIN, INK, P_NS, WHITE, _add_rect, _add_table,
                        _add_textbox, _clear_body_shapes, _set_shape_text)

from .audit import audit_deck
from .chart import ChartError, _width, _wrap
from .image import effective_ppi, placed_text_pt
from .layouts import LAYOUTS, Box, compute_boxes, focus_boxes
from .manifest import bullet_parts, sha256_bytes, table_cell_parts
from .mathml import to_mathml
from .model import ChartItem, Deck, HtmlItem, ImageItem, MathItem, PreflightIssue, Slide, SvgItem, TableItem
from .pptx_raster import V4PptxError
from .theme import colors, load_tokens
from .tokens import (
    ASIDE_SHAPE_NAME, BODY_BOTTOM, BODY_TOP, BODY_W, BODY_X, CANVAS_PROSE_GAP, CAPTION_SZ, CELL_PAD_X,
    CELL_PAD_Y, CHAR_FACTOR, DENSE_SZ, DISPLAY_MATH_SZ, EMU_PT, HEADER_BOXES, HEADER_CHAR_FACTOR,
    LABEL_FLOOR_PT, LINE_FACTOR, MATH_ROW_H, MIN_CANVAS_H, PPI_FAIL, PPI_WARN, PROSE_AFTER_PT, PROSE_CHARS,
    PROSE_LINE_PT, PROSE_SZ,
    SECTION_SZ, TABLE_FLOOR_SZ, TABLE_SZ, TABLE_SZ_STEPS, TIGHT_AT, TIGHT_PAD_TB, TIGHT_PAD_Y,
    TIGHTEST_PAD_TB, TIGHTEST_PAD_Y, TITLE_LONG_CHARS, TITLE_SZ, TITLE_SZ_LONG, _UNIT_GLUE, editorial_columns,
)
from .verify import is_gated_prose

_THEME = load_tokens()
_CANVAS, _TYPE, _HEADER = (_THEME[key] for key in ("canvas", "type", "header"))
_COLOR = {key: value.removeprefix("#") for key, value in colors(_THEME).items()}
# The measured 28 pt Helvetica Neue Bold title ran 3% wider than the chart estimate.
# Keep another 3% for font metrics across renderers.
_BOLD_WIDTH_FACTOR = 1.07


def emu(points: float) -> int:
    return int(round(points * EMU_PT))


@dataclass
class BuildContext:
    """What the slide renderer discovers and the package post-pass then applies."""

    deck: Deck
    xslt: Path | None = None  # preflight does not convert equations
    figures: list[dict[str, object]] = field(default_factory=list)
    equations: list[tuple[int, str, str, str]] = field(default_factory=list)  # slide, id, slot, tex

    @property
    def display_math_style(self) -> tuple[int, str]:
        if self.deck.is_v3:
            return round(_TYPE["display_math_pt"] * 100), _COLOR["ink"]
        return DISPLAY_MATH_SZ, INK


@lru_cache(maxsize=None)
def _plain(tex: str) -> str:
    """The readable Unicode of a TeX span, for the mc:Fallback and for width estimates."""
    return "".join(etree.fromstring(to_mathml(tex)).itertext())


def omml(tex: str, xslt: Path | None, sz: int, colour: str = INK) -> etree._Element:
    """Office Math for one span, at the size and colour of the run it sits in."""
    if xslt is None:
        raise V4PptxError("Office Math conversion needs an XSLT stylesheet")
    try:
        equation = native_equations._latex_to_omml(tex, xslt)
    except (etree.XMLSyntaxError, etree.XSLTParseError) as exc:
        raise V4PptxError(f"cannot convert equation with XSLT {xslt}: {exc}") from exc
    return powerpoint_math.adapt_omml_for_powerpoint(equation, sz=sz, colour=colour)


def _runs(parts: list[tuple[str, str]], ctx: BuildContext, sz: int, *, color: str = INK,
          bold: bool = False) -> list[tuple[str, dict]]:
    """A bullet or cell as PPTX runs: prose, bold key spans, and inline editable Office Math.

    Every run carries its colour and weight explicitly, because `_add_table` lets a run's own
    options win over the row's: a header cell that did not say white would come out ink on navy.
    """
    runs: list[tuple[str, dict]] = []
    for kind, payload in parts:
        emphasis = "1" if bold or kind == "key" else "0"
        if kind == "math":
            runs.append((_plain(payload), {"sz": str(sz), "b": emphasis, "color": color,
                                           "font": FONT_MAIN,
                                           "omml": omml(payload, ctx.xslt, sz, color)}))
        else:
            runs.append((payload, {"sz": str(sz), "b": emphasis, "color": color,
                                   "font": FONT_MAIN if emphasis == "1" else FONT_LIGHT}))
    return runs


def _plain_text(parts: list[tuple[str, str]]) -> str:
    return "".join(
        _plain(payload) if kind == "math" else payload
        for kind, payload in parts
    )


def _bullets(slide: Slide, deck: Deck):
    for bullet in slide.bullets:
        yield bullet_parts(bullet, deck.key_bold)


def _prose_height(slide: Slide, deck: Deck, width_pt: float = BODY_W) -> float:
    lines = 0
    for parts in _bullets(slide, deck):
        text = _plain_text(parts)
        if width_pt == BODY_W:
            lines += max(1, math.ceil(len(text) / PROSE_CHARS))
        else:
            # Subtract the textbox's two 7.2 pt insets and the 18 pt hanging bullet.
            chars = max(1, int((width_pt - 32.4) / (PROSE_SZ / 100 * CHAR_FACTOR)))
            lines += sum(max(1, len(textwrap.wrap(line, chars))) for line in text.split("\n"))
    return lines * PROSE_LINE_PT + len(slide.bullets) * PROSE_AFTER_PT


_FONT_SIZE = re.compile(r"font-size\s*:\s*([^;]+)")
_RESIZING = re.compile(r"scale|matrix|skew")


@dataclass
class _Figure:
    width: float = 0
    height: float = 0
    font_px: float | None = None
    reason: str | None = None
    hook: bool = False
    missing: bool = False

    def measured_pt(self, w: float, h: float) -> float | None:
        if self.reason or self.font_px is None:
            return None
        return round(self.font_px * min(w / self.width, h / self.height), 2)

    def label(self, w: float, h: float) -> tuple[float | None, str | None]:
        if self.missing:
            return None, "missing_font_size"
        return self.measured_pt(w, h), self.reason


def _measure_svg(data: bytes, require_font_size: bool) -> _Figure:
    try:
        root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as exc:
        return _Figure(reason=f"invalid SVG XML: {exc}")
    info = _Figure(hook=any(name.lower() == "data-value" for node in root.iter() for name in node.keys()))
    try:
        _, _, width, height = map(float, (root.get("viewBox") or "").split())
    except ValueError:
        info.reason = "no four-value viewBox"
    else:
        if not all(math.isfinite(v) and v > 0 for v in (width, height)):
            info.reason = "non-positive viewBox"
        else:
            info.width, info.height = width, height
    if any("font" in (style.text or "") for style in root.iter("{*}style")):
        info.reason = info.reason or "stylesheet font rule"
    if next(root.iterdescendants("{*}svg"), None) is not None:
        info.reason = info.reason or "nested svg"
    sizes = []
    for label in root.iter("{*}text", "{*}tspan", "{*}textPath", "{*}a"):
        if etree.QName(label).localname == "a" and next(label.iterancestors("{*}text"), None) is None:
            continue
        # A child tail inherits the enclosing label's size, not the child's.
        if not ((label.text or "").strip() or any((c.tail or "").strip() for c in label)):
            continue
        size = None
        for node in (label, *label.iterancestors()):
            if _RESIZING.search(node.get("transform") or ""):
                info.reason = info.reason or "scaling transform"
            if not size:
                inline = _FONT_SIZE.search(node.get("style") or "")
                size = (inline.group(1) if inline else node.get("font-size", "")).strip()
        if not size:
            if require_font_size:
                info.missing = True
            else:
                info.reason = info.reason or "label without font-size"
            continue
        try:
            px = float(size.removesuffix("px"))
            if not math.isfinite(px):
                raise ValueError
            sizes.append(px)
        except ValueError:
            info.reason = info.reason or f"font-size {size!r}"
    if sizes:
        info.font_px = min(sizes)
    else:
        info.reason = info.reason or "no text"
    return info


def min_label_pt(svg_bytes: bytes, box_w: float, box_h: float, *,
                 require_font_size: bool = True) -> tuple[float | None, str | None]:
    """Smallest visible label after fitting the SVG, or a reason it cannot be measured."""
    return _measure_svg(svg_bytes, require_font_size).label(box_w, box_h)


def min_required_font_px(vb_w: float, vb_h: float, box_w: float, box_h: float) -> float:
    """Minimum SVG user-unit font size at the same aspect-preserving fit as the PPTX picture."""
    return LABEL_FLOOR_PT / min(box_w / vb_w, box_h / vb_h)


def _title_lines(title: str, width: float, size: float) -> list[str]:
    measure = size * _BOLD_WIDTH_FACTOR
    limit = _HEADER["title"]["max_lines"]
    error = V4PptxError(f"title exceeds {limit} lines at {size:g} pt")
    if len(title.splitlines()) > limit or _width(" ".join(title.split()), measure) > limit * (width + measure):
        raise error
    try:
        lines = [line for part in title.splitlines() for line in _wrap(part, width, measure)]
    except ChartError:
        raise error from None
    if not lines or len(lines) > limit:
        raise error
    return lines


def _label(root, name, box, lines, size, color, *, bold=False):
    if root is None:
        return
    opts = {"sz": str(round(100 * size)), "b": "1" if bold else "0",
            "color": _COLOR[color], "font": _TYPE["font_main" if bold else "font_light"]}
    _add_textbox(root, name, *map(emu, box), [([(line, opts)], {"space_after": 0}) for line in lines],
                 anchor="ctr", pad_lr=0, pad_tb=0)


def _block_height(text: str, width: float, size: float) -> float:
    """Reserve whole wrapped lines, including author-supplied paragraph breaks."""
    lines = 0
    for part in text.splitlines():
        lines += 1
        used = 0
        for word in part.split():
            advance = _width(word, size)
            if advance > width:
                raise V4PptxError("a word exceeds its text column")
            if used + advance > width:
                lines += 1
                used = 0
            used += advance + _width(" ", size)
    return lines * size * _TYPE["body_line_height"]


def _accent_rule(root, x: float, y: float, width: float) -> float:
    rule = _HEADER["accent_rule"]
    left = x
    for part in ("lead", "mid", "rest"):
        segment = rule[part]
        length = segment.get("length_pt", x + width - left)
        if root is not None:
            _add_rect(root, f"editorial-rule-{part}", *map(emu, (left, y, length, segment["thickness_pt"])),
                      fill=_COLOR[segment["color"]])
        left += length
    return rule["lead"]["thickness_pt"]


def _opening(slide, root, bottom):
    cover = slide.layout == "cover"
    x, width = _CANVAS["body_x_pt"], _CANVAS["body_w_pt"]
    size = _TYPE[f"{slide.layout}_title_pt"]
    title = _title_lines(slide.title, width, size)
    blocks = []
    if not cover and slide.section_number:
        number = _TYPE["section_number_pt"]
        if _width(slide.section_number, number) > width:
            raise V4PptxError("section number exceeds the slide width")
        blocks.append(("section-index", [slide.section_number], number, "blue", True, 1.2 * number))
    if slide.section_name:
        pt = _TYPE["section_kicker_pt"]
        blocks.append(("editorial-kicker", [slide.section_name], pt, "blue", True,
                       _block_height(slide.section_name, width, pt)))
    title_name = f"{slide.layout}-title"
    blocks.append((title_name, title, size, "navy", True, size * len(title) * 1.2))
    for name, value, role in (("cover-subtitle", slide.subtitle, "ink"), ("cover-meta", slide.meta, "sub"),
                              ("section-lead", slide.lead, "ink")):
        if value:
            pt = _TYPE["caption_pt" if name == "cover-meta" else "body_pt"]
            blocks.append((name, [value], pt, role, False, _block_height(value, width, pt)))
    gap = _HEADER["body_gap_pt"]
    rule = _HEADER["accent_rule"]
    rule_h = rule["gap_above_pt"] + rule["lead"]["thickness_pt"]
    height = sum(b[-1] for b in blocks) + gap * (len(blocks) - 1) + rule_h
    y = (bottom - height) / 2
    if y < _HEADER["top_pt"]:
        raise V4PptxError("opening text exceeds the slide height")
    for name, lines, pt, role, bold, h in blocks:
        _label(root, name, (x, y, width, h), lines, pt, role, bold=bold)
        y += h
        if name == title_name:
            _accent_rule(root, x, y + rule["gap_above_pt"], width)
            y += rule_h
        y += gap


def _conclusion(slide, root, top, bottom):
    size = _TYPE["body_pt"]
    gap = _HEADER["body_gap_pt"]
    if slide.next_decision:
        x, w = _CANVAS["body_x_pt"], _CANVAS["body_w_pt"]
        text_h = _block_height(slide.next_decision, w - gap * 2, size)
        h = text_h + gap * 3
        bottom -= h
        if root is not None:
            _add_rect(root, "decision-strip", *map(emu, (x, bottom, w, h)), fill=_COLOR["blue_tint"])
            _add_rect(root, "decision-accent", *map(emu, (x, bottom, 3, h)), fill=_COLOR["blue"])
        _label(root, "editorial-heading", (x + gap, bottom + gap / 2, w - gap * 2, gap),
               ["Next decision"], _TYPE["section_kicker_pt"], "blue", bold=True)
        _label(root, "next-decision", (x + gap, bottom + 2 * gap, w - gap * 2, text_h),
               [slide.next_decision], size, "ink")
        bottom -= gap
    if bottom < top:
        raise V4PptxError("next decision exceeds the slide height")
    if root is not None and slide.supported and slide.limits:
        center = _CANVAS["body_x_pt"] + _CANVAS["body_w_pt"] / 2
        thickness = _HEADER["accent_rule"]["rest"]["thickness_pt"]
        _add_rect(root, "conclusion-divider", *map(emu, (center - thickness / 2, top, thickness, bottom - top)),
                  fill=_COLOR["rule"])
    for (x, w), name, color in zip(editorial_columns(_THEME, "split"), ("supported", "limits"),
                                    ("teal_text", "warm_text")):
        values = getattr(slide, name)
        if not values:
            continue
        _label(root, "editorial-heading", (x, top, w, size * 1.4), [name.title()], size, color, bold=True)
        y = top + size * 1.4 + gap
        for value in values:
            h = _block_height(value, w, size)
            if y + h > bottom:
                raise V4PptxError(f"{name} exceeds its conclusion column")
            _label(root, name, (x, y, w, h), [value], size, "ink")
            y += h + gap / 2


def _editorial(slide, root, bottom):
    """Lay out /3 frames or the header. A missing root runs only the fit checks."""
    if root is not None:
        _clear_body_shapes(root, keep_header=False)
        for color in root.xpath('.//p:sp[p:nvSpPr/p:cNvPr[@name="page-number"]]//a:solidFill/a:srgbClr',
                                namespaces={"p": P_NS, "a": A_NS}):
            color.set("val", _COLOR[_THEME["footer"]["page_number_color"]])
        if slide.layout == "section":
            content = root.find(f"{{{P_NS}}}cSld")
            bg = content.find(f"{{{P_NS}}}bg")
            if bg is None:
                bg = etree.Element(f"{{{P_NS}}}bg")
                content.insert(0, bg)
            bg.clear()
            props = etree.SubElement(bg, f"{{{P_NS}}}bgPr")
            fill = etree.SubElement(props, f"{{{A_NS}}}solidFill")
            etree.SubElement(fill, f"{{{A_NS}}}srgbClr", val=_COLOR[_THEME["layouts"]["section"]["background"]])
    if slide.layout in ("cover", "section"):
        _opening(slide, root, bottom)
        return _HEADER["top_pt"]
    x, width = _CANVAS["body_x_pt"], _CANVAS["body_w_pt"]
    kicker, title, rule = (_HEADER[k] for k in ("kicker", "title", "accent_rule"))
    y, h, size = _HEADER["top_pt"], kicker["height_pt"], _TYPE["section_kicker_pt"]
    left = x
    if slide.section_number:
        w = _width(slide.section_number, size) + 2
        _label(root, "editorial-number", (x, y, w, h), [slide.section_number], size, kicker["number_color"], bold=True)
        left += w + kicker["gap_pt"]
        if slide.section_name:
            sw, sh = kicker["separator_w_pt"], kicker["separator_h_pt"]
            if root is not None:
                _add_rect(root, "editorial-separator", *map(emu, (left, y + (h - sh) / 2, sw, sh)),
                          fill=_COLOR[kicker["separator_color"]])
            left += sw + kicker["gap_pt"]
    if left + _width(slide.section_name, size) > x + width:
        raise V4PptxError("section kicker exceeds one line")
    if slide.section_name:
        _label(root, "editorial-kicker", (left, y, x + width - left, h), [slide.section_name], size,
               kicker["name_color"], bold=True)
    y += h + title["gap_above_pt"]
    size = _TYPE["title_pt"]
    lines = _title_lines(slide.title, width, size)
    h = len(lines) * size * title["line_height"]
    _label(root, "editorial-title", (x, y, width, h), lines, size, title["color"], bold=True)
    y += h + rule["gap_above_pt"]
    top = y + _accent_rule(root, x, y, width) + _HEADER["body_gap_pt"]
    if slide.layout == "conclusion":
        _conclusion(slide, root, top, bottom)
    return top


def _math_heights(item: MathItem, width: float) -> tuple[float, float]:
    """Estimate the strip and caption in points from the validated equation tree."""
    def height(node):
        # Estimate in em. Fractions stack both children, adjacent terms share a line.
        kind = etree.QName(node).localname
        children = [height(child) for child in node]
        if kind == "mfrac":
            return sum(children) + 0.35
        if kind in ("msub", "msup", "msubsup"):
            large = node[0].text in ("∑", "∏", "∫")
            return children[0] + sum(children[1:]) * (0.75 if large else 0.4)
        if kind in ("msqrt", "mover", "munder"):
            return children[0] + 0.35
        return max(children, default=1.2)

    math = etree.fromstring(to_mathml(item.tex, display=True))
    equation_h = height(math) * _TYPE["display_math_pt"] + CELL_PAD_Y
    caption_h = 0.0
    if item.caption.strip():
        text = _plain_text(table_cell_parts(item.caption.strip(), True))
        caption_h = _block_height(text, width - 14.4, _TYPE["caption_pt"]) + CELL_PAD_Y
    return max(MATH_ROW_H, equation_h + caption_h), caption_h


def _geometry(slide: Slide, deck: Deck, root: etree._Element | None = None):
    """Compute the same header, prose and panel bounds in preflight and during rendering."""
    spec = LAYOUTS[slide.layout]
    if deck.is_v3:
        bottom = _CANVAS["body_bottom_pt"]
        gap = _CANVAS["canvas_prose_gap_pt"]
        columns = editorial_columns(_THEME, slide.layout)
        x, width = columns[-1] if spec.aside_prose else (_CANVAS["body_x_pt"], _CANVAS["body_w_pt"])
        reserved = _prose_height(slide, deck, width) + gap if spec.standalone and slide.bullets else 0
        top = _editorial(slide, root, bottom - reserved)
    else:
        top, bottom, gap = BODY_TOP, BODY_BOTTOM, CANVAS_PROSE_GAP
        x, width = BODY_X, BODY_W
        if spec.aside_prose:
            x, _, width, _ = focus_boxes(top, bottom - top)[1]
    prose_h = _prose_height(slide, deck, width)
    if spec.aside_prose:
        canvas_h = bottom - top
        prose = (x, top, width, canvas_h)
        if prose_h + 10.8 > canvas_h:
            raise V4PptxError("prose exceeds the focus column")
    else:
        canvas_h = bottom - prose_h - gap - top
        if deck.is_v3 and canvas_h < (0 if spec.standalone else MIN_CANVAS_H):
            raise V4PptxError("prose exceeds the space below the header")
        canvas_h = max(MIN_CANVAS_H, canvas_h)
        prose = (x, bottom - prose_h, width, prose_h)
    figures = {i: _measure_svg(item.svg_bytes, deck.key_bold)
               for i, item in enumerate(slide.items) if isinstance(item, (SvgItem, ChartItem))}
    kinds = {TableItem: "table", MathItem: "math", SvgItem: "svg", HtmlItem: "html",
             ChartItem: "chart", ImageItem: "image"}
    aspects = [item.width / item.height if isinstance(item, ImageItem) else None for item in slide.items]
    for i, info in figures.items():
        if info.height:
            aspects[i] = info.width / info.height
    if deck.is_v3 and spec.stack:
        # Reserve the complete strips first. Only non-math rows may shrink to fit.
        rows = [_math_heights(item, width)[0] if isinstance(item, MathItem) else None for item in slide.items]
        if any(rows):
            gap = _CANVAS["stack_gap_pt"]
            free = canvas_h - gap - sum(h for h in rows if h is not None)
            if free < 0 or (None in rows and free == 0):
                raise V4PptxError("equations and captions exceed the available stack height")
            for i, height in enumerate(rows):
                if height is None:
                    rows[i] = min(free, width / aspects[i]) if aspects[i] else free
            first, second = rows
            y = top + (canvas_h - gap - first - second) / 2
            return prose, [(x, y, width, first), (x, y + first + gap, width, second)], figures
        # The shared stack allocator computes row height as legacy width / aspect.
        aspects = [a * BODY_W / width if a else None for a in aspects]
    boxes = compute_boxes(slide.layout, [kinds[type(item)] for item in slide.items], top, canvas_h, aspects)
    if deck.is_v3:
        tracks = columns if spec.horizontal else columns[:1] * len(boxes)
        boxes = [(left, y, w, h) for (_, y, _, h), (left, w) in zip(boxes, tracks, strict=True)]
        for item, (_, _, w, h) in zip(slide.items, boxes):
            if isinstance(item, MathItem) and _math_heights(item, w)[0] > h:
                raise V4PptxError("equation and caption exceed the available panel height")
    return prose, boxes, figures


def _glue(text: str) -> str:
    return _UNIT_GLUE.sub("\u00a0", text)


def cell_text(cell: object, ctx: BuildContext) -> str:
    """The cell as the reader sees it, for width and wrap measurement."""
    if isinstance(cell, dict) and set(cell) == {"value"}:
        key = str(cell["value"])
        if key not in ctx.deck.values:
            raise V4PptxError(f"table cell refers to an undeclared value key: {key!r}")
        return _glue(ctx.deck.values[key].display)
    return _glue(_plain_text(table_cell_parts(str(cell), ctx.deck.key_bold)))


def cell_runs(cell: object, ctx: BuildContext, sz: int, *, header: bool = False) -> object:
    """A table cell: a pinned value, plain text, or a run list when it carries bold or maths."""
    if isinstance(cell, dict) and set(cell) == {"value"}:
        return cell_text(cell, ctx)
    parts = table_cell_parts(str(cell), ctx.deck.key_bold)
    color = _COLOR["navy" if header else "ink"] if ctx.deck.is_v3 else (WHITE if header else INK)
    runs = [(text if opts.get("omml") is not None else _glue(text), opts)
            for text, opts in _runs(parts, ctx, sz, color=color, bold=header)]
    rich = any(opts.get("omml") is not None for _, opts in runs) or len(runs) > 1
    if rich or header:
        return runs
    return runs[0][0] if runs else ""


def table_metrics(columns: list | tuple, rows: list | tuple, ctx: BuildContext, sz: int, total_w: float,
                   pad_y: float = CELL_PAD_Y) -> tuple[list[float], list[float]] | None:
    """Column widths weighted by content, and each row's height once its text wraps.

    Returns None when this font size cannot hold the columns' longest words, so the caller can
    step down: a column narrower than its own header word breaks it mid-word ("Ce / lls").
    """
    grid = [[cell_text(cell, ctx) for cell in row] for row in (columns, *rows)]
    cells = [[row[i] for row in grid if i < len(row)] for i in range(len(columns))]
    font_pt = sz / 100
    longest = [max(len(text) for text in column) for column in cells]

    def word(texts: list[str]) -> int:
        return max(len(part) for text in texts for part in (text.split(" ") or [""]))

    # The header row is bold, so its words need the wider measure or a short label breaks letters.
    minimum = [max(word(column[:1]) * HEADER_CHAR_FACTOR, word(column[1:] or column) * CHAR_FACTOR)
               * font_pt + CELL_PAD_X for column in cells]
    if sum(minimum) > total_w:
        return None

    if not any(longest):
        longest = [1] * len(columns)
    span = sum(longest)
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
            lines = max(lines, -(-len(cell) // per_line))
        heights.append(lines * font_pt * LINE_FACTOR + pad_y)
    return widths, heights


def _fit_table(item: TableItem, box: Box, ctx: BuildContext, dense: bool, slide_id: str, canvas_idx: int):
    _, _, w, h = box
    columns, rows = item.columns, item.rows
    if not columns:
        raise V4PptxError(f"{slide_id} canvas[{canvas_idx}] needs at least one column")
    # PowerPoint grows a row its text overflows, so the estimate is the gate: step the font down
    # until the wrapped table fits its panel, and never let the frame reach the prose below.
    # A table with a sentence in a cell is prose to the PPTX gate, which floors it at CAPTION_SZ:
    # the font never steps below that, and a table that still does not fit is refused, not shrunk.
    prose = sum(is_gated_prose(cell_text(c, ctx)) for row in (columns, *rows) for c in row)
    floor = CAPTION_SZ if prose else TABLE_FLOOR_SZ
    ceiling = round(_TYPE["table_pt"] * 100) if ctx.deck.is_v3 else (DENSE_SZ if dense else TABLE_SZ)
    steps = [s for s in TABLE_SZ_STEPS if floor <= s <= ceiling] or [floor]
    fitted = None
    for sz in steps:
        measured = table_metrics(columns, rows, ctx, sz, w)
        if measured is None:
            continue
        pad_tb = None
        if sum(measured[1]) > h * TIGHT_AT:  # crowded: trade cell padding before readability
            measured = table_metrics(columns, rows, ctx, sz, w, TIGHT_PAD_Y) or measured
            pad_tb = TIGHT_PAD_TB
        if sum(measured[1]) > h and sz == steps[-1]:  # no smaller font allowed: trade padding
            measured = table_metrics(columns, rows, ctx, sz, w, TIGHTEST_PAD_Y) or measured
            pad_tb = TIGHTEST_PAD_TB
        fitted = (sz, pad_tb, *measured)
        if sum(measured[1]) <= h:
            break
    if fitted is None:
        detail = f"a {len(columns)}-column table cannot fit a {w:.0f} pt panel at the {floor / 100:g} pt floor"
    elif sum(fitted[3]) > h:
        detail = (f"a {len(columns)}-column, {len(rows) + 1}-row table needs {sum(fitted[3]):.0f} pt at "
                  f"the {floor / 100:g} pt floor but its panel is {h:.0f} pt")
    else:
        return fitted
    return PreflightIssue(slide_id, f"canvas[{canvas_idx}]", "table_fit",
                          f"{detail}. {prose} prose cells (6+ words or long CJK text, excluding citations)",
                          "shorten long cells and column headings, or split the table across slides")


def table_panel(root: etree._Element, item: TableItem | dict, box: Box, ctx: BuildContext, dense: bool,
                *, slide_id: str = "slide", canvas_idx: int = 0) -> None:
    if isinstance(item, dict):  # existing bridge callers can supply a raw table
        item = TableItem(tuple(item.get("columns") or ()), tuple(map(tuple, item.get("rows") or ())), "")
    x, y, w, h = box
    columns, rows = item.columns, item.rows
    fitted = _fit_table(item, box, ctx, dense, slide_id, canvas_idx)
    if isinstance(fitted, PreflightIssue):
        raise V4PptxError(f"{fitted.slide} {fitted.item}: {fitted.detail}. {fitted.fix}")
    sz, pad_tb, widths, heights = fitted
    height = min(sum(heights), h)
    _add_table(
        root, "v4-table",
        emu(x), emu(y + max(0.0, (h - height) / 2)),  # the panel centres its own content
        emu(w), emu(height),
        [cell_runs(c, ctx, sz, header=True) for c in columns],
        [[cell_runs(c, ctx, sz) for c in row] for row in rows],
        [emu(width) for width in widths],
        sz=str(sz),
        editorial_colors=_COLOR if ctx.deck.is_v3 else None,
        row_heights=[emu(row_h * height / sum(heights)) for row_h in heights],
        **({"pad_tb": pad_tb} if pad_tb is not None else {}),
    )


def math_panel(root: etree._Element, item: MathItem, box: Box,
                ctx: BuildContext, slide_num: int, eq_id: str) -> None:
    x, y, w, h = box
    tex = item.tex
    caption = item.caption.strip()
    size, ink = ctx.display_math_style
    if ctx.deck.is_v3:
        strip_h, caption_h = _math_heights(item, w)
        if strip_h > h:
            raise V4PptxError("equation and caption exceed the available panel height")
        y, h = y + (h - strip_h) / 2, strip_h
        _add_rect(root, "math-strip", *map(emu, (x, y, w, h)), fill=_COLOR["surface"])
        _add_rect(root, "math-accent", *map(emu, (x, y, 3, h)), fill=_COLOR["teal_fill"])
        caption_name, caption_size, caption_color = "v3-math-caption", round(_TYPE["caption_pt"] * 100), _COLOR["sub"]
    else:
        caption_h = 2 * (CAPTION_SZ / 100) * LINE_FACTOR if caption else 0.0
        caption_name, caption_size, caption_color = "v4-math-caption", CAPTION_SZ, INK
    slot = f"Equation Slot::{eq_id}"
    # The slot's Unicode text becomes the mc:Fallback when the native equation replaces it.
    _add_textbox(
        root, slot, emu(x), emu(y), emu(w), emu(h - caption_h),
        [([(_plain(tex), {"sz": str(size), "color": ink, "font": FONT_MAIN})],
          {"align": "ctr", "space_after": 0})],
        anchor="ctr",
    )
    ctx.equations.append((slide_num, eq_id, slot, tex))
    if caption:
        runs = _runs(table_cell_parts(caption, ctx.deck.key_bold), ctx, caption_size, color=caption_color)
        _add_textbox(
            root, caption_name, emu(x), emu(y + h - caption_h), emu(w), emu(caption_h),
            [(runs, {"align": "ctr", "space_after": 0})],
            anchor="ctr",
        )


def _figure_id(slide: Slide, index: int) -> str:
    return f"{slide.id}-fig{index + 1}"


def _image_metrics(item: ImageItem, box: Box) -> dict:
    w, h = box[2:]
    scale = min(w / item.width, h / item.height)
    placed = [side * scale for side in (item.width, item.height)]
    crop = item.recipe.get("crop_size_pt")
    est = item.recipe.get("est_min_text_pt")
    size = placed_text_pt(est, *crop, *placed) if item.recipe.get("source_kind") == "pdf" else None
    # 962 px in 577.2 pt is exactly 120 PPI but evaluates one float below the cutoff.
    ppi = round(effective_ppi(item.width, item.height, w, h), 12)
    return {"path": item.path, "sha256": item.sha256, "placed_pt": [round(side, 6) for side in placed],
            "effective_ppi": ppi,
            "est_min_text_pt": est, "placed_text_pt": size, "license": item.license, "scope": item.scope}


def figure_panel(root: etree._Element, item: SvgItem | ChartItem | ImageItem, box: Box,
                  ctx: BuildContext, slide_num: int, fig_id: str, base: Path, info: _Figure | None) -> None:
    x, y, w, h = box
    slot = f"Figure Slot::{fig_id}"
    _add_textbox(root, slot, emu(x), emu(y), emu(w), emu(h),
                 [([("", {"sz": str(CAPTION_SZ), "color": INK})], {"space_after": 0})])
    picture = {"id": fig_id, "slide": slide_num, "slot": slot, "name": f"Figure::{fig_id}",
               "media_stem": f"research-ppt-figure-{fig_id}"}
    if isinstance(item, ImageItem):
        picture.update(svg_bytes=None, png_bytes=item.png_bytes, descr=item.alt,
                       image={"id": fig_id, **_image_metrics(item, box)})
    else:
        label_pt, label_reason = info.label(w, h)
        picture.update(svg_bytes=item.svg_bytes, min_label_pt=label_pt, label_reason=label_reason)
        if isinstance(item, ChartItem):
            picture.update(descr=item.title, chart_sha256=sha256_bytes(item.svg_bytes))
        else:
            picture.update(descr=f"Stage-1 figure {(base / item.path).name} for slide {slide_num}")
    ctx.figures.append(picture)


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
        off.set("x", str(emu(x)))
        off.set("y", str(emu(y)))
        ext.set("cx", str(emu(w)))
        ext.set("cy", str(emu(h)))


def render_v4(root: etree._Element, *, headline: str | None = None,
               spec: dict | None = None, **_: object) -> str:
    spec = spec or {}
    ctx: BuildContext = spec["ctx"]
    slide: Slide = spec["slide"]
    slide_num = int(spec["slide_num"])
    base: Path = spec.get("base", Path("."))

    if not ctx.deck.is_v3:
        _place_header(root)
        _set_shape_text(root, "section-number", slide.section_number, sz=SECTION_SZ, bold=False,
                        color=INK, font=FONT_MAIN)
        _set_shape_text(root, "section-name", slide.section_name, sz=SECTION_SZ, bold=True,
                        color=INK, font=FONT_MAIN, width=emu(HEADER_BOXES["section-name"][2]))
        title = headline or slide.title
        _set_shape_text(root, "title-band", title, bold=False, color=WHITE, font=FONT_MAIN,
                        sz=TITLE_SZ_LONG if len(title) > TITLE_LONG_CHARS else TITLE_SZ)

    prose, boxes, figures = _geometry(slide, ctx.deck, root)
    if len(slide.items) != len(boxes):
        raise V4PptxError(f"slide {slide.id}: expected {len(boxes)} items for {slide.layout}")
    unclaimed = list(slide.equations)
    for index, (item, box) in enumerate(zip(slide.items, boxes)):
        if isinstance(item, TableItem):
            table_panel(root, item, box, ctx, LAYOUTS[slide.layout].table_only, slide_id=slide.id, canvas_idx=index)
        elif isinstance(item, MathItem):
            match = next((eid for eid, candidate in unclaimed if candidate == item.tex), None)
            if match is None:
                raise V4PptxError(f"slide {slide.id}: display equation {item.tex!r} is not in the manifest")
            unclaimed = [pair for pair in unclaimed if pair[0] != match]
            math_panel(root, item, box, ctx, slide_num, match)
        elif isinstance(item, (SvgItem, ChartItem, ImageItem)):
            figure_panel(root, item, box, ctx, slide_num, _figure_id(slide, index), base, figures.get(index))
        else:
            raise V4PptxError(f"slide {slide.id}: canvas kind 'html' has no native PPTX mapping")

    if slide.bullets:
        aside = LAYOUTS[slide.layout].aside_prose
        color = _COLOR["ink"] if ctx.deck.is_v3 else INK
        size = round(_TYPE["body_pt"] * 100) if ctx.deck.is_v3 else PROSE_SZ
        _add_textbox(root, ASIDE_SHAPE_NAME if aside else "v4-prose", *map(emu, prose),
                     [(_runs(parts, ctx, size, color=color), {"bullet": True, "space_after": int(PROSE_AFTER_PT)})
                      for parts in _bullets(slide, ctx.deck)], anchor="ctr" if aside else "t")
    return slide.notes_ko


def preflight_pptx(deck: Deck, *, carried_below_floor: AbstractSet[str] = frozenset(),
                   warnings: list[str] | None = None) -> list[PreflightIssue]:
    """Report incompatible panels in slide order before converting equations or capturing figures."""
    issues = []
    if warnings is None:
        warnings = []
    ctx = BuildContext(deck)
    if any(any(s.bullet_refs) for s in deck.slides):
        issues.extend(PreflightIssue(f.slide, "bullets", f.rule, str(f.value), f.fix)
                      for f in audit_deck(deck).findings if f.rule == "broken_ref")
    for slide in deck.slides:
        try:
            _, boxes, figures = _geometry(slide, deck)
        except V4PptxError as exc:
            item = "title" if str(exc).startswith("title ") else "aside" if slide.layout == "focus" else slide.layout
            issues.append(PreflightIssue(slide.id, item, "R-fit", str(exc), "shorten the text or split the slide"))
            continue
        if len(slide.items) != len(boxes):
            issues.append(PreflightIssue(slide.id, "canvas", "layout", "missing typed canvas items",
                                         "reload the manifest and check the canvas slots"))
            continue
        for index, (item, box) in enumerate(zip(slide.items, boxes)):
            slot = f"canvas[{index}]"
            if isinstance(item, HtmlItem):
                issues.append(PreflightIssue(slide.id, slot, "F7", "kind: html has no native PPTX mapping",
                                             "use an SVG, table or math item"))
            elif isinstance(item, TableItem):
                try:
                    result = _fit_table(item, box, ctx, LAYOUTS[slide.layout].table_only, slide.id, index)
                except V4PptxError as exc:
                    issues.append(PreflightIssue(slide.id, slot, "table", str(exc), "check columns and value keys"))
                else:
                    if isinstance(result, PreflightIssue):
                        issues.append(result)
            elif isinstance(item, ImageItem):
                metrics = _image_metrics(item, box)
                ppi, size = metrics["effective_ppi"], metrics["placed_text_pt"]
                where = f"{slide.id} {slot} {item.path}"
                if ppi < PPI_FAIL:
                    issues.append(PreflightIssue(slide.id, slot, "PPI", f"{item.path}: {ppi:g} PPI < {PPI_FAIL}",
                                                 "use a higher-resolution source or a smaller placement"))
                elif ppi < PPI_WARN:
                    warnings.append(f"{where}: {ppi:g} PPI below {PPI_WARN}")
                if size is None:
                    warnings.append(f"{where}: text size not measured")
                elif size < LABEL_FLOOR_PT:
                    detail = f"{where}: placed text {size:g} pt below {LABEL_FLOOR_PT:g} pt"
                    reason = next((e.reason.strip() for e in slide.exempt if e.rule == "placed_text_pt"), "")
                    if deck.is_v3 and not reason:
                        issues.append(PreflightIssue(slide.id, slot, "placed_text_pt", detail,
                                                     "enlarge the figure or use a tighter crop"))
                    else:
                        warnings.append(f"{detail} (exempt: {reason})" if reason else detail)
            elif isinstance(item, (SvgItem, ChartItem)):
                info = figures[index]
                source = item.path if isinstance(item, SvgItem) else item.title
                if info.hook:
                    issues.append(PreflightIssue(slide.id, slot, "F5", f"{source}: SVG data-value hook",
                                                 'move the value to a table cell {"value": key}'))
                _, _, w, h = box
                if info.missing:
                    issues.append(PreflightIssue(slide.id, slot, "F8", f"{source}: missing_font_size",
                                                 "set font-size on the label or an ancestor"))
                if not info.height:
                    issues.append(PreflightIssue(slide.id, slot, "SVG", f"{source}: {info.reason}",
                                                 "use a viewBox with four space-separated numbers "
                                                 "(x y width height), with positive width and height"))
                    continue
                fig_id = _figure_id(slide, index)
                if info.reason not in (None, "no text"):
                    warnings.append(f"figure {fig_id}: label size not measured ({info.reason})")
                pt = info.measured_pt(w, h)
                if pt is not None and pt < LABEL_FLOOR_PT:
                    if fig_id in carried_below_floor:
                        warnings.append(f"figure {fig_id}: smallest label {pt:g} pt is below the "
                                        f"{LABEL_FLOOR_PT:g} pt floor (R7-b), carried from the previous receipt")
                        continue
                    required = math.ceil(min_required_font_px(info.width, info.height, w, h) * 100) / 100
                    issues.append(PreflightIssue(
                        slide.id, slot, "below_floor",
                        f"{source}: box_w={w:g} box_h={h:g} pt, min_label_pt={pt:g} < {LABEL_FLOOR_PT:g}",
                        f"set font-size to at least {required}px (min_font_size), "
                        "shorten the label text or split the slide if needed"))
    return issues
