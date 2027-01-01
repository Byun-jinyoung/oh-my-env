"""Small, single-axis category charts. Geometry comes from the displayed values."""

from __future__ import annotations

import math
import re
import unicodedata
from html import escape

from .theme import colors, contrast_ratio, load_tokens
from .tokens import CHAR_FACTOR

CHART_TYPES = ("dot", "bar", "line")
_TOKENS = load_tokens()
_THEME = colors(_TOKENS)
_TYPE = _TOKENS["type"]
# Standalone SVGs and their PPTX raster fallbacks do not inherit the HTML shell's CSS.
_FONT_FAMILY = ", ".join((_TYPE["font_main"], *_TYPE["font_fallback"]))
_COLORS = tuple(_THEME[k] for k in ("blue", "teal_text", "warm_text", "navy", "sub"))
# White cutouts keep each dot inside its original ten-pixel collision box.
_CUTOUTS = ("", "M0 -3 L3 0 0 3 -3 0Z", "M-2.3 -2.3 h4.6 v4.6 h-4.6Z",
            "M-3 0 a3 3 0 1 0 6 0 a3 3 0 1 0 -6 0", "M0 -3 L3 2 H-3Z")
_DASHES = ("", "9 4", "2 3", "9 3 2 3", "4 3")
_NUMBER = re.compile(r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|[+-]?\.\d+)([eE][+-]?\d+)?")
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_NARROW, _WIDE = frozenset(" .,:;'|!()[]-ijltfrI"), frozenset("mwMW%@")
_LABEL = 15  # value and "not reported" labels, at the stage's text floor


class ChartError(ValueError):
    """Invalid chart specification or unplottable display value."""


def _text(value, *, required=False):
    if not isinstance(value, str) or _INVALID.search(value) or (required and not value.strip()):
        raise ChartError("expected valid chart text")
    return value.strip()


def _color(value, *, token_colors_only: bool = False):
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ChartError("use a #RRGGBB series color")
    if token_colors_only and value.upper() not in {color.upper() for color in _COLORS}:
        raise ChartError(f"series color {value} is outside the theme chart palette")
    if contrast_ratio(value, _THEME["canvas"]) < 4.5:
        raise ChartError("series color needs contrast >= 4.5:1 against white")
    return value


def _width(text, size):
    """Upper estimate of the drawn width: an overlap is worse than a spare gap."""
    def em(c):
        if c in _WIDE or unicodedata.east_asian_width(c) in "WF" or not (c.isascii() or c.isalpha()):
            return 1.
        return .35 if c in _NARROW else .75 if c.isupper() else CHAR_FACTOR if c.isascii() else .65
    return size * sum(map(em, text))


def _wrap(text, room, size=16, lines=2):
    """The text on one line, or broken between words into two; never smaller and never cut."""
    if _width(text, size) <= room:
        return (text,)
    words = text.split()
    splits = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))] if lines == 2 else []
    best = min(splits, key=lambda pair: max(_width(part, size) for part in pair), default=None)
    if best is None or max(_width(part, size) for part in best) > room:
        raise ChartError(f"shorten label {text!r}")
    return best


def _tick(value):
    value = value or 0.  # -0.0 reads as a sign that is not there
    return f"{value:,.0f}" if 1e4 <= abs(value) < 1e9 else f"{value:.5g}"


def _place_labels(marks, area, baseline):
    """Arguments that draw each mark's value beside it, or None unless every one of them fits.

    A mark is (box, shown text, sides to try, color). Naming only some would make the rest look missing.
    """
    left, top, right, bottom = area
    taken, placed = [box for box, *_ in marks], []
    for (x0, y0, x1, y1), shown, sides, color in marks:
        half = _width(shown, _LABEL) / 2
        spots = {"above": ((x0 + x1) / 2, y0 - 5), "below": ((x0 + x1) / 2, y1 + 15),
                 "right": (x1 + 4 + half, (y0 + y1) / 2 + 5), "left": (x0 - 4 - half, (y0 + y1) / 2 + 5)}
        for x, y in map(spots.get, sides):
            new = (x - half - 1, y - 12, x + half + 1, y + 3)
            crossed = "right" in sides and new[1] < baseline < new[3]
            if (left <= new[0] and new[2] <= right and top <= new[1] and new[3] <= bottom and not crossed
                    and all(new[2] <= b[0] or b[2] <= new[0] or new[3] <= b[1] or b[3] <= new[1] for b in taken)):
                taken.append(new)
                placed.append((x, y, shown, "middle", color, _LABEL))
                break
        else:
            return None
    return placed


def _number(value, unit):
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip().replace("−", "-")
        if text.lower() in ("", "not reported"):
            return None
        match = _NUMBER.match(text)
        if not match or text[match.end():].strip() not in ("", unit):
            raise ChartError(f"expected number with unit {unit!r}, got {text!r}")
        value = match.group().replace(",", "")
    elif type(value) not in (float, int):
        raise ChartError("expected a numeric value")
    try:
        number = float(value)
    except (ValueError, OverflowError) as exc:
        raise ChartError("number out of range") from exc
    if not math.isfinite(number):
        raise ChartError("non-finite chart value")
    if isinstance(value, str) and not number and re.search("[1-9]", value.lower().split("e")[0]):
        raise ChartError("value too small to plot")
    return number


def _fields(data, allowed):
    if not isinstance(data, dict) or data.keys() - allowed:
        raise ChartError("unsupported fields or secondary axis")


def _read_series(series, values, unit, allow_literals, *, token_colors_only: bool = False):
    if not isinstance(series, (list, tuple)) or not series:
        raise ChartError("expected nonempty series")
    groups, labels, keys = [], {}, {}
    for i, group in enumerate(series):
        _fields(group, {"name", "color", "points"})
        name = _text(group.get("name"), required=True)
        color = _color(group.get("color", _COLORS[i % len(_COLORS)]), token_colors_only=token_colors_only)
        points = group.get("points")
        if not isinstance(points, (list, tuple)) or not points:
            raise ChartError("expected nonempty points")
        data, shown = {}, {}
        for point in points:
            _fields(point, {"label", "key", "value"})
            label = _text(point.get("label"), required=True)
            if label in data or ("key" in point) == ("value" in point):
                raise ChartError("expected distinct labels and one of key or value")
            labels[label] = None
            value = point.get("value")
            if "key" in point:
                key = _text(point["key"], required=True)
                keys[key] = None
                if key not in values:
                    raise ChartError(f"unknown value key: {key!r}")
                value = values[key]
            data[label], shown[label] = _number(value, unit), str(value).strip()
            if "key" not in point and data[label] is not None and not allow_literals:
                raise ChartError("a chart measurement needs a value key")
        if any(color.lower() == other.lower() for _, other, _, _ in groups):
            raise ChartError("use distinct series colors")
        groups.append((name, color, data, shown))
    return groups, tuple(labels), tuple(keys)


def render_chart(spec: dict, values: dict[str, str], *, width: int = 640, height: int = 360,
                 allow_literals: bool = False, show_values: bool = True,
                 token_colors_only: bool = False) -> tuple[bytes, tuple[str, ...]]:
    """Return UTF-8 SVG and distinct referenced keys in first-use order.

    Labels share one categorical axis in first-seen order. Each line series
    must follow that order to avoid changing its trend. Missing observations
    leave a gap in a line, including categories absent from one series. A key that
    values lacks is an error; only None, "" and "not reported" mean missing. Dots and
    bars carry their displayed value when all of them fit without touching anything.
    """
    _fields(spec, {"kind", "chart_type", "title", "series", "x_label", "y_label", "unit", "note"})
    kind = spec.get("chart_type")
    if spec.get("kind", "chart") != "chart" or kind not in CHART_TYPES or not isinstance(values, dict):
        raise ChartError("expected dot, bar or line chart and a values mapping")
    if type(width) is not int or type(height) is not int or not (200 <= width <= 16384 and 180 <= height <= 16384):
        raise ChartError("invalid chart dimensions")
    title = _text(spec.get("title"), required=True)
    xlabel, ylabel, unit, note = (_text(spec.get(k, "")) for k in ("x_label", "y_label", "unit", "note"))
    groups, labels, keys = _read_series(spec.get("series"), values, unit, allow_literals,
                                        token_colors_only=token_colors_only)
    if kind == "line":
        pos = {label: i for i, label in enumerate(labels)}
        for _, _, data, _ in groups:
            order = [pos[label] for label in data]
            if order != sorted(order):
                raise ChartError("line series labels disagree with x-axis order; list missing categories explicitly")
    numbers = [v for _, _, data, _ in groups for v in data.values() if v is not None]
    if not numbers:
        raise ChartError("all values missing")
    low, high = min(numbers), max(numbers)
    if kind == "bar" or low == high:
        low, high = min(0., low), max(0., high)
    high = high if low < high else 1.
    span = high - low
    if not math.isfinite(span):
        raise ChartError("chart range too large")

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
           f'font-family="{escape(_FONT_FAMILY)}" role="img" aria-label="{escape(title)}">']

    def text(x, y, content, anchor="middle", color=_THEME["ink"], size=16):
        out.append(f'<text x="{x:.3f}" y="{y:.3f}" font-size="{size}" fill="{color}" '
                   f'text-anchor="{anchor}">{escape(content)}</text>')

    def line(x1, y1, x2, y2, color=_THEME["baseline"], weight=1, dash=""):
        pattern = f' stroke-dasharray="{dash}"' if dash else ""
        out.append(f'<line x1="{x1:.3f}" y1="{y1:.3f}" x2="{x2:.3f}" y2="{y2:.3f}" '
                   f'stroke="{color}" stroke-width="{weight}"{pattern}/>')

    def cutout(index, x, y):
        if shape := _CUTOUTS[index % len(_CUTOUTS)]:
            out.append(f'<path transform="translate({x:.3f} {y:.3f})" d="{shape}" fill="{_THEME["canvas"]}"/>')

    room, top, x = width - 20, 23, 10
    for part in _wrap(title, room, 20):
        text(10, top, part, "start", size=20)
        top += 24
    for i, (name, color, _, _) in enumerate(groups):
        entry, = _wrap("■ " + name, room, lines=1)
        if x > 10 and x + _width(entry, 16) > width - 10:
            x, top = 10, top + 21
        if kind == "bar":
            text(x, top, entry, "start", color)
        else:
            cx, cy = round(x + 5, 1), top - 5.5
            out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="5" fill="{color}"/>')
            cutout(i, cx, cy)
            text(x + _width("■ ", 16), top, name, "start", color)
        x += _width(entry, 16) + 18
    top += 22
    if axis := f"{ylabel} ({unit})" if unit and ylabel else ylabel or unit:
        text(10, top, *_wrap(axis, room, lines=1), "start")
        top += 18
    if note:
        text(10, height - 6, *_wrap(note, room, _LABEL, 1), "start", size=_LABEL)
    if xlabel:
        text(width / 2, height - 6 - 21 * bool(note), *_wrap(xlabel, room, lines=1))

    middle = low + span / 2
    left = 17 + max(_width(_tick(tick), 16) for tick in (low, middle, high))
    right = width - 14
    step = (right - left) / len(labels)
    slot = step * .9 / len(groups)
    if kind == "dot" and len(groups) > 1 and slot < 12:
        raise ChartError("increase chart width to keep the dots of each category apart")
    names = [_wrap(label, step - 6) for label in labels]
    gap = _wrap("not reported", step - 6, _LABEL)
    missing = [i for i, (_, _, data, _) in enumerate(groups) if None in data.values()]
    top += 19 * len(gap) * len(missing)
    bottom = height - 34 - 21 * (bool(note) + bool(xlabel)) - 19 * (max(map(len, names)) - 1)
    if bottom - top < 48:
        raise ChartError("increase chart height to fit labels")

    def centre(i, j):
        return left + (j + .5) * step + (i - (len(groups) - 1) / 2) * slot * (kind != "line")

    for labelled in (True, False) if show_values and kind != "line" else (False,):
        # Room for a value above the highest mark and below the lowest bar.
        head, foot = 23 * labelled, 20 * (labelled and kind == "bar" and low < 0)

        def y(value):
            return bottom - foot - (value - low) / span * (bottom - top - head - foot)

        baseline = y(0) if low <= 0 <= high else bottom
        marks = []
        for i, (_, color, data, shown) in enumerate(groups):
            for label, value in data.items():
                if value is not None:
                    x, cy = centre(i, labels.index(label)), y(value)
                    box, sides = (x - 5, cy - 5, x + 5, cy + 5), ("above", "below", "right", "left")
                    if kind == "bar":
                        box = x - slot * .44, min(baseline, cy), x + slot * .44, max(baseline, cy)
                        sides = ("below",) if value < 0 else ("above",)
                    marks.append((box, shown[label], sides, color))
        placed = _place_labels(marks, (left, top, right, bottom), baseline) if labelled else None
        if placed and bottom - top - head - foot >= 48:
            for args in placed:
                text(*args)
            break

    line(left, top, left, bottom)
    line(left, baseline, right, baseline)
    ticks = [low, high]
    if low < 0 < high and min(y(low) - baseline, baseline - y(high)) >= 20:
        ticks.append(0.)
    elif not low < 0 < high and low < middle < high:
        ticks.insert(1, middle)
    if len(set(map(_tick, ticks))) < len(ticks):
        raise ChartError("axis labels would be indistinguishable")
    for tick in ticks:
        text(left - 7, y(tick) + 5, _tick(tick), "end")
    for j, name in enumerate(names):
        for k, part in enumerate(name):
            text(left + (j + .5) * step, bottom + 23 + 19 * k, part)
    for i, (_, color, data, _) in enumerate(groups):
        previous = None
        dots = []
        for j, label in enumerate(labels):
            x, value = centre(i, j), data.get(label)
            if value is None:
                if label in data:
                    row = top - 19 * len(gap) * (len(missing) - missing.index(i))
                    for k, part in enumerate(gap):
                        text(left + (j + .5) * step, row + 19 * k, part, color=color, size=_LABEL)
                previous = None
                continue
            cy = y(value)
            if kind == "bar":
                out.append(f'<rect x="{x-slot*.44:.3f}" y="{min(baseline, cy):.3f}" '
                           f'width="{slot*.88:.3f}" height="{abs(cy-baseline):.3f}" fill="{color}"/>')
            else:
                if kind == "line" and previous is not None:
                    line(*previous, x, cy, color, 3, _DASHES[i % len(_DASHES)])
                dots.append((x, cy))
                previous = x, cy
        for x, cy in dots:
            out.append(f'<circle cx="{x:.3f}" cy="{cy:.3f}" r="5" fill="{color}"/>')
            cutout(i, x, cy)
    out.append("</svg>")
    return "".join(out).encode("utf-8"), keys
