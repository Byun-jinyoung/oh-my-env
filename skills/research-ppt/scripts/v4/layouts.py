"""The v4 layouts: how many canvas slots each has, and where Stage 2 puts them (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass

from .tokens import (BODY_W, BODY_X, FOCUS_CANVAS_RATIO, FOCUS_PROSE_RATIO, MATH_ROW_H,
                     PANEL_GAP, STACK_GAP)

Box = tuple[float, float, float, float]  # x, y, w, h in points


@dataclass(frozen=True)
class LayoutSpec:
    name: str
    slots: int
    horizontal: bool = False  # two panels side by side
    stack: bool = False  # two rows, one above the other
    table_only: bool = False
    aside_prose: bool = False
    standalone: bool = False


LAYOUTS = {spec.name: spec for spec in (
    LayoutSpec("wide", 1),
    LayoutSpec("split", 2, horizontal=True),
    LayoutSpec("split_60_40", 2, horizontal=True),
    LayoutSpec("stack", 2, stack=True),
    LayoutSpec("dense_table", 1, table_only=True),
    LayoutSpec("algo_grid", 2, horizontal=True),
    LayoutSpec("focus", 1, aside_prose=True),
    LayoutSpec("cover", 0, standalone=True),
    LayoutSpec("section", 0, standalone=True),
    LayoutSpec("conclusion", 0, standalone=True),
)}
# The original /1 layout allowlist. Opt-in layouts use LAYOUTS directly.
LAYOUT_SLOTS = {name: spec.slots for name, spec in LAYOUTS.items() if not (spec.aside_prose or spec.standalone)}
HORIZONTAL_LAYOUTS = tuple(name for name, spec in LAYOUTS.items() if spec.horizontal)


def focus_boxes(top: float, height: float) -> tuple[Box, Box]:
    """Split the body after reserving the gap. Only the left box is a canvas slot."""
    width = BODY_W - PANEL_GAP
    left = width * FOCUS_CANVAS_RATIO
    return ((BODY_X, top, left, height),
            (BODY_X + left + PANEL_GAP, top, width * FOCUS_PROSE_RATIO, height))


def _stack_boxes(kinds: list[str], top: float, height: float, aspects: list[float | None]) -> list[Box]:
    # An equation row takes only what it needs; the figure row keeps the rest.
    rows: list[float | None] = [MATH_ROW_H if kind == "math" else None for kind in kinds]
    # A figure row is sized by its own aspect at body width, as Stage 1's
    # `grid-template-rows: auto` now does, so the row cannot letterbox the drawing.
    for index, aspect in enumerate(aspects):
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


def compute_boxes(layout: str, kinds: list[str], top: float, height: float,
                  aspects: list[float | None] | None = None) -> list[Box]:
    """One box per canvas slot. `kinds` and `aspects` (width / height) only shape a stack."""
    spec = LAYOUTS.get(layout)
    if spec is None:
        raise ValueError(f"unknown v4 layout: {layout!r}")
    if spec.slots == 0:
        return []
    if spec.aside_prose:
        return [focus_boxes(top, height)[0]]
    if spec.stack:
        return _stack_boxes(kinds, top, height, aspects or [])
    if not spec.horizontal:
        return [(BODY_X, top, BODY_W, height)]
    if layout == "split_60_40":
        left = (BODY_W - PANEL_GAP) * 0.6
        return [(BODY_X, top, left, height),
                (BODY_X + left + PANEL_GAP, top, BODY_W - PANEL_GAP - left, height)]
    half = (BODY_W - PANEL_GAP) / 2
    return [(BODY_X, top, half, height), (BODY_X + half + PANEL_GAP, top, half, height)]
