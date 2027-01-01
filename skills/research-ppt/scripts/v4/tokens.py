"""Shared geometry and typography for the v4 bridge and its stdlib-only gates."""

import re

EMU_PT = 12700
# The 1280 px stage draws one slide point as 1/0.75 px.
BODY_PT = 20.0
LABEL_FLOOR_RATIO = 0.46875  # of the body: 9.375 pt on the slide, the calibrated 12.5 px on the stage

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
FOCUS_CANVAS_RATIO, FOCUS_PROSE_RATIO = 0.65, 0.35
ASIDE_SHAPE_NAME = "v4-aside"
PPI_FAIL, PPI_WARN = 120, 150
IMAGE_MAX_PX, IMAGE_MAX_BYTES = 4096, 12 * 1024 * 1024
MATH_ROW_H = 92.0  # a display equation needs far less height than a figure
MIN_CANVAS_H = 120.0

PROSE_SZ, TABLE_SZ, DENSE_SZ, CAPTION_SZ, SECTION_SZ = round(BODY_PT * 100), 1500, 1400, 1400, 2100
DISPLAY_MATH_SZ = 2400
# The Stage-1 title is 30 px regular (22.5 pt); Stage 2 sets 24 pt, and a long title drops one step so
# every real title stays on the single line the 42.75 pt band can show.
TITLE_SZ, TITLE_SZ_LONG, TITLE_LONG_CHARS = 2400, 2200, 64
PROSE_LINE_PT, PROSE_AFTER_PT, PROSE_CHARS = 27.0, 6.0, 84
# Cell padding and wrap metrics for the native table, from _add_table's tcPr margins. The line
# factor and the bold header factor are what LibreOffice and PowerPoint actually lay out, not the
# nominal em: measured on the three real decks, a thinner estimate overflowed the panel.
CELL_PAD_X, CELL_PAD_Y, LINE_FACTOR = 17.3, 10.8, 1.42
CHAR_FACTOR, HEADER_CHAR_FACTOR = 0.55, 0.68
# A crowded table drops to 3 pt of vertical cell padding rather than spilling onto the prose, and
# at its last allowed font step to 2 pt when 3 pt still does not fit.
TIGHT_PAD_TB, TIGHT_PAD_Y, TIGHT_AT = 38100, 6.0, 0.85
TIGHTEST_PAD_TB, TIGHTEST_PAD_Y = 25400, 4.0
# A size floor is a share of the body size, not an absolute point size. A table of short numeric
# cells may step down to this share and no further, and the PPTX gate rejects any lower; the
# generator and the gate share the constant so the two cannot drift apart.
TABLE_FLOOR_RATIO = 0.6
TABLE_FLOOR_SZ = round(PROSE_SZ * TABLE_FLOOR_RATIO)
TABLE_SZ_STEPS = tuple(s for s in (TABLE_SZ, DENSE_SZ) if s > TABLE_FLOOR_SZ) + (TABLE_FLOOR_SZ,)
# The Stage-1 R7-b label floor in slide points: the same share of the body the stage gate uses.
LABEL_FLOOR_PT = PROSE_SZ / 100 * LABEL_FLOOR_RATIO

# A unit that must stay on its number's line: "10.96 %" wrapped as "10.96 / %" reads as two values.
_UNIT_GLUE = re.compile(r"(?<=\d) (?=(?:%|‰|°|Å|×|x|[nuµμpf]?s|nm|pm|kcal|kJ|eV|K)(?!\w))")


def editorial_columns(theme: dict, layout: str) -> list[tuple[float, float]]:
    """Left edge and width in points, including the prose column of a focus slide."""
    canvas = theme["canvas"]
    shares = theme["layouts"][layout].get("columns", [1])
    gap = canvas["panel_gap_pt"]
    x = canvas["body_x_pt"]
    unit = (canvas["body_w_pt"] - gap * (len(shares) - 1)) / sum(shares)
    columns = []
    for share in shares:
        width = share * unit
        columns.append((x, width))
        x += width + gap
    return columns
