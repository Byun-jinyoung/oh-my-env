"""The v4/3 theme: load and check the token and policy files, and generate shell_v3.css (stdlib only).

theme/design_tokens.json is the only source of colors, sizes and geometry, and theme/policy.json the
only source of thresholds. shell_v3.css is generated: after a token edit run `python3 -B theme.py`.

Markup the stylesheet expects, on top of the shared stage shell:
  header      .slide-header > .slide-kicker (.section-number, .section-separator, .section-name)
              + h1.slide-title + .accent-rule
  content     .canvas-zone[data-layout] + .prose-zone, as in /2; an equation panel is .math-block
  frames      .slide[data-archetype="cover" | "section"] > .frame-zone
              (.frame-number, .frame-kicker, h1.slide-title, .accent-rule, .frame-lead, .frame-meta);
              .slide[data-archetype="conclusion"] keeps the header, then
              .verdict-zone > .verdict-supported + .verdict-limits (h2, ul) and .next-decision (h2, p)
              Any frame may end with a .prose-zone for its bullets
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from string import Template

THEME_DIR = Path(__file__).resolve().parents[2] / "theme"
TOKENS_PATH, POLICY_PATH = THEME_DIR / "design_tokens.json", THEME_DIR / "policy.json"
CSS_PATH = Path(__file__).resolve().with_name("shell_v3.css")

_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9 -]*")
_COLOR_GROUPS = ("palette", "neutral", "tints")
# The policy may ask for more than these, never for less.
_LEAST = {"min_title_body_ratio": 1.35, "min_text_contrast": 4.5}
_MOST_CHROMATIC = 3
_NUMBERS = {
    "canvas": ("width_pt", "height_pt", "px_per_pt_divisor", "margin_x_pt", "body_x_pt", "body_w_pt",
               "body_bottom_pt", "panel_gap_pt", "stack_gap_pt", "canvas_prose_gap_pt"),
    "header": ("top_pt", "body_gap_pt"),
    "header.kicker": ("height_pt", "gap_pt", "separator_w_pt", "separator_h_pt"),
    "header.title": ("gap_above_pt", "line_height", "max_lines"),
    "header.accent_rule": ("gap_above_pt",),
    "header.accent_rule.lead": ("length_pt", "thickness_pt"),
    "header.accent_rule.mid": ("length_pt", "thickness_pt"),
    "header.accent_rule.rest": ("thickness_pt",),
    "footer": ("page_number_bottom_pt",),
    "type": ("body_pt", "body_line_height", "title_pt", "section_kicker_pt", "cover_title_pt", "section_title_pt",
             "section_number_pt", "caption_pt", "table_pt", "display_math_pt", "label_pt", "label_floor_ratio", "table_floor_ratio"),
}
# (group, key, whether the color sets text)
_COLOR_USES = (
    ("header.kicker", "number_color", True), ("header.kicker", "name_color", True),
    ("header.kicker", "separator_color", False), ("header.title", "color", True),
    ("header.accent_rule.lead", "color", False), ("header.accent_rule.mid", "color", False),
    ("header.accent_rule.rest", "color", False), ("footer", "page_number_color", True),
)


def _load(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return data


def load_tokens(path=None) -> dict:
    return _load(path or TOKENS_PATH)


def load_policy(path=None) -> dict:
    return _load(path or POLICY_PATH)


def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG 2 contrast between two #RRGGBB colors, from 1 to 21."""
    def luminance(color):
        if not isinstance(color, str) or not _HEX.fullmatch(color):
            raise ValueError(f"expected a #RRGGBB color, got {color!r}")
        rgb = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in rgb]
        return sum(c * w for c, w in zip(linear, (.2126, .7152, .0722)))
    low, high = sorted((luminance(fg), luminance(bg)))
    return (high + .05) / (low + .05)


def colors(tokens: dict) -> dict[str, str]:
    """Every named color in one flat map, in file order."""
    return {name: value for group in _COLOR_GROUPS for name, value in tokens[group].items()}


def text_pairs(tokens: dict) -> list[tuple[str, str]]:
    """Every (text color, background color) combination the theme allows, by name."""
    return [(fg, bg) for rule in tokens["text_pairs"] for fg in rule["text"] for bg in rule["on"]]


def _at(data: dict, path: str):
    for key in path.split("."):
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _positive(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < float("inf")


def _names(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v.strip() for v in value)


def _shape_errors(tokens: dict) -> list[str]:
    """Missing or mistyped fields: the value checks below need all of them."""
    errors = [f"{group}.{key}: expected a positive number" for group, keys in _NUMBERS.items() for key in keys
              if not _positive((_at(tokens, group) or {}).get(key) if isinstance(_at(tokens, group), dict) else None)]
    for group in _COLOR_GROUPS:
        if not isinstance(tokens.get(group), dict) or not tokens[group]:
            errors.append(f"{group}: expected named colors")
            continue
        for name, value in tokens[group].items():
            if not re.fullmatch(r"[a-z]+(?:_[a-z]+)*", name):
                errors.append(f"{group}.{name}: color names are lower_snake_case")
            if not isinstance(value, str) or not _HEX.fullmatch(value):
                errors.append(f"{group}.{name}: expected a #RRGGBB color, got {value!r}")
    errors += [f"{key}: expected a list of names" for key in ("chromatic_roles", "structural_roles")
               if not _names(tokens.get(key))]
    pairs = tokens.get("text_pairs")
    if not isinstance(pairs, list) or not pairs or not all(
            isinstance(p, dict) and _names(p.get("text")) and _names(p.get("on")) for p in pairs):
        errors.append("text_pairs: expected a list of {text, on} name lists")
    kind = tokens.get("type") if isinstance(tokens.get("type"), dict) else {}
    fonts = [kind.get("font_main"), kind.get("font_light"), *(kind.get("font_fallback") or [None])]
    if not all(isinstance(f, str) and _NAME.fullmatch(f) for f in fonts):
        errors.append("type: font_main, font_light and font_fallback must be plain font names")
    layouts = tokens.get("layouts")
    if not isinstance(layouts, dict) or not layouts:
        return errors + ["layouts: expected named layouts"]
    for name, spec in layouts.items():
        spec = spec if isinstance(spec, dict) else {}
        slots, columns = spec.get("slots"), spec.get("columns")
        if not re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)*", name) or spec.get("kind") not in ("frame", "content") \
                or type(slots) is not int or slots < 0:
            errors.append(f"layouts.{name}: expected kind frame or content and a slot count")
        elif spec["kind"] == "content" and not (isinstance(columns, list) and columns and all(map(_positive, columns))):
            errors.append(f"layouts.{name}: content layouts need positive columns")
        elif spec["kind"] == "frame" and spec.get("background") not in {
                **(tokens.get("neutral") or {}), **(tokens.get("tints") or {})}:
            errors.append(f"layouts.{name}: unknown background {spec.get('background')!r}")
    return errors


def validate_tokens(tokens: dict, policy: dict | None = None) -> list[str]:
    """Every contract violation as one message; an empty list means the tokens may be rendered."""
    policy = load_policy() if policy is None else policy
    errors = validate_policy(policy)
    if errors:
        return [f"policy: {e}" for e in errors]
    errors = _shape_errors(tokens)
    if errors:
        return errors

    palette, canvas, sizes = colors(tokens), tokens["canvas"], tokens["type"]
    if len(palette) != sum(len(tokens[g]) for g in _COLOR_GROUPS):
        errors.append("a color name is declared in two groups")
    roles = tokens["chromatic_roles"]
    if len(set(roles)) != len(roles) or len(roles) > policy["max_chromatic_roles_per_slide"]:
        errors.append(f"chromatic_roles: {roles} exceeds {policy['max_chromatic_roles_per_slide']} distinct roles")
    for group, allowed in (("palette", {*roles, *tokens["structural_roles"]}), ("tints", set(roles))):
        errors += [f"{group}.{name}: belongs to no declared role" for name in tokens[group]
                   if name.split("_")[0] not in allowed]

    readable = set()
    for fg, bg in text_pairs(tokens):
        missing = [name for name in (fg, bg) if name not in palette]
        if missing:
            errors.append(f"text_pairs: unknown color {missing[0]!r}")
            continue
        readable.add((fg, bg))
        ratio = contrast_ratio(palette[fg], palette[bg])
        if ratio < policy["min_text_contrast"]:
            errors.append(f"contrast {fg} on {bg} is {ratio:.2f}:1, below {policy['min_text_contrast']}:1")
    for group, key, is_text in _COLOR_USES:
        name = _at(tokens, group).get(key)
        if name not in palette:
            errors.append(f"{group}.{key}: unknown color {name!r}")
        elif is_text and (name, "canvas") not in readable:
            errors.append(f"{group}.{key}: {name} is not a declared text color on canvas")

    ratio = sizes["title_pt"] / sizes["body_pt"]
    if ratio < policy["min_title_body_ratio"]:
        errors.append(f"title/body ratio is {ratio:.3f}, below {policy['min_title_body_ratio']}")
    if sizes["font_main"] != policy["font_family"]:
        errors.append(f"type.font_main {sizes['font_main']!r} is not the policy font {policy['font_family']!r}")
    if tokens["header"]["title"].get("shrink") is not False:
        errors.append("header.title.shrink: a long title wraps, it never shrinks")
    if canvas["body_x_pt"] != canvas["margin_x_pt"] \
            or canvas["body_w_pt"] != canvas["width_pt"] - 2 * canvas["margin_x_pt"]:
        errors.append("canvas.body_x_pt and body_w_pt must follow from width_pt and margin_x_pt")
    return errors


def validate_policy(policy: dict) -> list[str]:
    errors = []
    terms = policy.get("banned_terms")
    if not isinstance(terms, list) or not terms:
        errors.append("banned_terms: expected a list of rules")
        terms = []
    for i, rule in enumerate(terms):
        where = f"banned_terms[{i}]"
        if not isinstance(rule, dict):
            errors.append(f"{where}: expected an object")
            continue
        errors += [f"{where}.{key}: expected true or false" for key in ("exempt_math_symbols", "exempt_source_images")
                   if not isinstance(rule.get(key), bool)]
        term, pattern, replacement = (rule.get(k) for k in ("term", "pattern", "replacement"))
        if not _names([term, pattern, replacement]):
            errors.append(f"{where}: term, pattern and replacement must be non-empty text")
            continue
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            errors.append(f"{where}.pattern: {exc}")
            continue
        if not compiled.search(term):
            errors.append(f"{where}.pattern: does not match its own term {term!r}")
        if compiled.search(replacement):
            errors.append(f"{where}.replacement: is itself banned")
    font = policy.get("font_family")
    if not isinstance(font, str) or not _NAME.fullmatch(font):
        errors.append("font_family: expected a font name")
    if not _names(policy.get("internal_placeholders")):
        errors.append("internal_placeholders: expected a list of non-empty strings")
    errors += [f"{key}: expected a number of at least {least}" for key, least in _LEAST.items()
               if not _positive(policy.get(key)) or policy[key] < least]
    most = policy.get("max_chromatic_roles_per_slide")
    if type(most) is not int or not 1 <= most <= _MOST_CHROMATIC:
        errors.append(f"max_chromatic_roles_per_slide: expected 1 to {_MOST_CHROMATIC}")
    return errors


def _layout_css(layouts: dict) -> str:
    def tracks(columns):
        return " ".join(f"minmax(0, {c:g}fr)" for c in columns)

    rules = []
    for name, spec in layouts.items():
        if spec["kind"] == "frame":
            rules.append(f'.slide[data-archetype="{name}"] {{ background: var(--c-{spec["background"]}); }}')
        elif spec.get("aside_prose"):
            # The prose sits beside the canvas, so the slide itself is the grid and the header spans it.
            on = f'.slide.active:has(> .canvas-zone[data-layout="{name}"])'
            printed = f'#deck-root.print-all .slide:has(> .canvas-zone[data-layout="{name}"])'
            slide = f'.slide:has(> .canvas-zone[data-layout="{name}"])'
            rules.append(
                f"{slide} {{ grid-template-columns: {tracks(spec['columns'])}; "
                "grid-template-rows: auto minmax(0, 1fr); column-gap: var(--gap-panel); }\n"
                f"{on},\n{printed} {{ display: grid; }}\n"
                f"@media print {{ {slide} {{ display: grid; }} }}\n"
                f"{slide} > .slide-header {{ grid-column: 1 / -1; }}\n"
                f'.canvas-zone[data-layout="{name}"] {{ margin: 0; }}\n'
                f'.canvas-zone[data-layout="{name}"] + .prose-zone {{ align-self: center; margin: 0; min-width: 0; }}')
        else:
            rows = f"repeat({spec['slots']}, auto)" if spec.get("stacked") else "minmax(0, 1fr)"
            gap = " gap: var(--gap-stack);" if spec.get("stacked") else ""
            rules.append(f'.canvas-zone[data-layout="{name}"] {{ grid-template-columns: {tracks(spec["columns"])}; '
                         f"grid-template-rows: {rows};{gap} }}")
    return "\n".join(rules)


_SHELL = Template("""\
/* Generated by scripts/v4/theme.py from theme/design_tokens.json. Edit the tokens, not this file. */
:root {
$color_vars
  --font-sans: $font_stack;
  --font-size-body: $body;
  --font-size-title: $title;
  --font-size-cover-title: $cover_title;
  --font-size-section-title: $section_title;
  --font-size-section-number: $section_number;
  --font-size-kicker: $kicker;
  --font-size-caption: $caption;
  --font-size-table: $table;
  --font-size-dense: $dense;
  --font-size-chart-label: $label;
  --font-size-display-math: $display_math;
  --margin-x: $margin_x;
  --gap-panel: $panel_gap;
  --gap-stack: $stack_gap;
  --gap-prose: $prose_gap;
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body { color: var(--c-ink); background: var(--c-rule); font: var(--font-size-body)/$body_lh var(--font-sans); }

/* Stage and viewer controls. */
#deck-root { display: flex; flex-direction: column; width: 100%; }
.controls-bar {
  position: sticky; top: 0; z-index: 10; min-height: 44px; display: flex; flex-wrap: wrap; align-items: center;
  justify-content: space-between; gap: 6px 10px; padding: 4px 16px; background: var(--c-navy); color: var(--c-canvas);
  font-size: var(--font-size-chart-label);
}
.controls-group { display: flex; align-items: center; gap: 8px; min-width: 0; }
#slide-counter-label { white-space: nowrap; }
.controls-bar button, .controls-bar select {
  font: inherit; padding: 4px 10px; border: 1px solid var(--c-baseline); border-radius: 4px;
  background: var(--c-canvas); color: var(--c-navy); cursor: pointer; white-space: nowrap;
}
.controls-bar button[aria-pressed="true"] { background: var(--c-blue); color: var(--c-canvas); }
.controls-bar button:focus-visible, .controls-bar select:focus-visible { outline: 3px solid var(--c-canvas); outline-offset: 2px; }
.controls-bar select { flex: 1 1 180px; min-width: 0; max-width: 460px; }
#stage-viewport {
  width: 100%; max-width: $stage_w; margin: 0 auto; aspect-ratio: $aspect; display: flex;
  align-items: center; justify-content: center; overflow: hidden;
}
#stage-scaler { width: $stage_w; height: $stage_h; flex: none; transform-origin: center center; }
.slide {
  display: none; position: relative; flex-direction: column; width: $stage_w; height: $stage_h; overflow: hidden;
  padding: $header_top var(--margin-x) $body_bottom; background: var(--c-canvas);
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
.slide.active, #deck-root.print-all .slide { display: flex; }

/* Editorial header: kicker, statement title, accent rule. A long title wraps and pushes the body down. */
.slide-header { flex: none; margin-bottom: $body_gap; }
.slide-kicker {
  display: flex; align-items: center; gap: $kicker_gap; height: $kicker_h;
  font-size: var(--font-size-kicker); font-weight: 700; line-height: 1;
}
.section-number { color: $number_color; }
.section-separator { width: $sep_w; height: $sep_h; background: $sep_color; }
.section-name { color: $name_color; }
.slide-title {
  margin: $title_gap 0 0; color: $title_color; font-size: var(--font-size-title); font-weight: 700;
  line-height: $title_lh; text-wrap: balance; overflow-wrap: break-word;
}
.accent-rule {
  height: $rule_h; margin-top: $rule_gap;
  background:
    linear-gradient($lead_color, $lead_color) 0 0 / $lead_w $lead_h no-repeat,
    linear-gradient($mid_color, $mid_color) $lead_w 0 / $mid_w $mid_h no-repeat,
    linear-gradient($rest_color, $rest_color) right 0 / calc(100% - $rest_x) $rest_h no-repeat;
}

/* Body: the canvas and prose stay together and are centred in what the header leaves. */
.canvas-zone {
  display: grid; flex: 0 1 auto; width: 100%; min-height: 0; margin-top: auto; gap: var(--gap-panel); overflow: hidden;
}
.prose-zone { flex: none; width: 100%; margin: var(--gap-prose) 0 auto; font-weight: 300; }
.prose-zone ul { margin: 0; padding-left: 28px; }
.prose-zone li { margin: 0 0 8px; }
.prose-zone li:last-child { margin-bottom: 0; }
.prose-zone li::marker { color: var(--c-blue); }
$key_css
$layout_css

/* Panels, tables, figures, charts and equations carry no boxes. */
.visual-panel { display: flex; flex-direction: column; justify-content: center; min-width: 0; min-height: 0; overflow: hidden; }
.visual-panel svg { display: block; width: 100%; height: auto; max-height: 100%; font-family: var(--font-sans); }
.visual-panel h2, .visual-panel h3 { margin: 0 0 8px; color: var(--c-navy); font-size: var(--font-size-body); font-weight: 700; }
.visual-panel p { margin: 0 0 8px; }
.visual-table {
  width: 100%; border-collapse: collapse; font-size: var(--font-size-table); line-height: 1.3;
  border-top: 2px solid var(--c-navy); border-bottom: 1px solid var(--c-baseline);
}
.visual-table th, .visual-table td { padding: 7px 10px; text-align: left; font-weight: 400; font-variant-numeric: tabular-nums; }
.visual-table thead th { color: var(--c-navy); font-weight: 700; border-bottom: 1px solid var(--c-baseline); }
.visual-table tbody tr + tr > * { border-top: 1px solid var(--c-rule); }
.visual-table .num { text-align: right; }
.canvas-zone[data-layout="dense_table"] .visual-table { font-size: var(--font-size-dense); }
.canvas-zone[data-layout="dense_table"] .visual-table th, .canvas-zone[data-layout="dense_table"] .visual-table td { padding: 3px 8px; }
.visual-image, .chart-wrap { display: flex; align-items: center; justify-content: center; min-height: 0; margin: 0; height: 100%; }
.visual-image img { display: block; width: 100%; height: 100%; max-width: 100%; max-height: 100%; object-fit: contain; }
.visual-caption, .math-caption { margin: 8px 0 0; color: var(--c-sub); font-size: var(--font-size-caption); text-align: center; }
.grid { stroke: var(--c-rule); stroke-width: 1; }
math { font-family: var(--font-sans); font-size: 1em; }
/* An equation sits on a soft tint behind one teal edge: a strip, not an outlined card. */
.math-block {
  display: flex; flex-direction: column; justify-content: center; gap: 8px; padding: 12px 24px;
  background: var(--c-surface); border-left: 4px solid var(--c-teal-fill);
}
/* No `display` here: a plain `block` turns off MathML layout and stacks the symbols. */
math[display="block"] { margin: 8px auto; font-size: var(--font-size-display-math); }

/* Frames: cover, section divider, conclusion. */
.frame-zone { display: flex; flex-direction: column; justify-content: center; flex: 1 1 auto; min-height: 0; }
.frame-zone .accent-rule { flex: none; margin-top: 24px; }
.frame-number {
  margin: 0 0 16px; color: var(--c-blue); font-size: var(--font-size-section-number); font-weight: 700; line-height: 1;
}
.frame-kicker { margin: 0; color: var(--c-blue); font-size: var(--font-size-kicker); font-weight: 700; }
.frame-lead { margin: 24px 0 0; color: var(--c-ink); font-size: var(--font-size-body); font-weight: 300; }
.frame-meta { margin: 12px 0 0; color: var(--c-sub); font-size: var(--font-size-caption); }
.slide[data-archetype="cover"] .slide-title { font-size: var(--font-size-cover-title); }
.slide[data-archetype="section"] .slide-title { font-size: var(--font-size-section-title); }
.frame-zone + .prose-zone { margin: 0; }
.slide[data-archetype="conclusion"] .prose-zone { margin: 24px 0 0; }
.verdict-zone { display: grid; flex: none; grid-template-columns: repeat(auto-fit, minmax(0, 1fr)); gap: var(--gap-panel); margin: auto 0; }
.verdict h2 { margin: 0 0 8px; font-size: var(--font-size-body); font-weight: 700; }
.verdict-supported h2 { color: var(--c-teal-text); }
.verdict-limits h2 { color: var(--c-warm-text); }
.verdict ul { margin: 0; padding: 0; list-style: none; font-weight: 300; }
.verdict li { padding: 12px 0; border-top: 1px solid var(--c-rule); }
.next-decision { flex: none; padding: 14px 24px; background: var(--c-blue-tint); border-left: 4px solid var(--c-blue); }
.next-decision h2 { margin: 0 0 4px; color: var(--c-blue); font-size: var(--font-size-kicker); font-weight: 700; }
.next-decision p { margin: 0; font-weight: 300; }

.page-number {
  position: absolute; right: var(--margin-x); bottom: $page_bottom; color: $page_color;
  font-size: var(--font-size-chart-label); line-height: 1; font-variant-numeric: tabular-nums;
}
.speaker-notes { display: none; }
#deck-root .notes-drawer {
  display: block; max-height: 160px; overflow-y: auto; padding: 10px 20px; background: var(--c-surface);
  border-top: 1px solid var(--c-rule); font-size: var(--font-size-kicker); line-height: 1.45;
}
#deck-root .notes-drawer[hidden] { display: none; }
#deck-root.print-all #stage-viewport { display: block; aspect-ratio: auto; max-width: none; overflow: visible; }
#deck-root.print-all #stage-scaler { width: auto; height: auto; transform: none !important; }
#deck-root.print-all .slide { margin: 0 auto 16px; }
#deck-root.print-all .notes-drawer { display: none; }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
@page { size: $stage_w $stage_h; margin: 0; }
@media print {
  body { background: var(--c-canvas); }
  .controls-bar, .notes-drawer { display: none !important; }
  #stage-viewport { display: block; aspect-ratio: auto; max-width: none; overflow: visible; }
  #stage-scaler { width: auto; height: auto; transform: none !important; }
  .slide { display: flex; margin: 0; break-after: page; }
  .slide:last-of-type { break-after: auto; }
}
""")
# Byte-identical to manifest.KEY_CSS, which the bold gate removes before it judges the stylesheet.
_KEY_CSS = ".prose-zone li strong.key{font-weight:700}"


def generate_shell_v3_css(tokens: dict | None = None) -> str:
    """The whole v4/3 stylesheet. The same tokens always give the same bytes; invalid tokens raise."""
    tokens = load_tokens() if tokens is None else tokens
    errors = validate_tokens(tokens)
    if errors:
        raise ValueError("invalid design tokens: " + "; ".join(errors))
    canvas, header, sizes = tokens["canvas"], tokens["header"], tokens["type"]
    kicker, title, rule = header["kicker"], header["title"], header["accent_rule"]

    def px(pt):
        return f"{round(pt / canvas['px_per_pt_divisor'], 2):g}px"

    def var(name):
        return f"var(--c-{name.replace('_', '-')})"

    stack = ", ".join(f'"{f}"' if " " in f else f for f in (sizes["font_main"], *sizes["font_fallback"]))
    return _SHELL.substitute(
        color_vars="\n".join(f"  --c-{n.replace('_', '-')}: {v.upper()};" for n, v in colors(tokens).items()),
        font_stack=stack, body=px(sizes["body_pt"]), title=px(sizes["title_pt"]),
        cover_title=px(sizes["cover_title_pt"]), section_title=px(sizes["section_title_pt"]),
        section_number=px(sizes["section_number_pt"]),
        kicker=px(sizes["section_kicker_pt"]), caption=px(sizes["caption_pt"]), table=px(sizes["table_pt"]),
        dense=px(sizes["body_pt"] * sizes["table_floor_ratio"]), label=px(sizes["label_pt"]),
        display_math=px(sizes["display_math_pt"]), body_lh=f"{sizes['body_line_height']:g}",
        margin_x=px(canvas["margin_x_pt"]), panel_gap=px(canvas["panel_gap_pt"]), stack_gap=px(canvas["stack_gap_pt"]),
        prose_gap=px(canvas["canvas_prose_gap_pt"]), stage_w=px(canvas["width_pt"]), stage_h=px(canvas["height_pt"]),
        aspect=f"{canvas['width_pt']:g} / {canvas['height_pt']:g}", header_top=px(header["top_pt"]),
        body_bottom=px(canvas["height_pt"] - canvas["body_bottom_pt"]), body_gap=px(header["body_gap_pt"]),
        kicker_gap=px(kicker["gap_pt"]), kicker_h=px(kicker["height_pt"]), number_color=var(kicker["number_color"]),
        name_color=var(kicker["name_color"]), sep_color=var(kicker["separator_color"]),
        sep_w=px(kicker["separator_w_pt"]), sep_h=px(kicker["separator_h_pt"]), title_gap=px(title["gap_above_pt"]),
        title_color=var(title["color"]), title_lh=f"{title['line_height']:g}", rule_gap=px(rule["gap_above_pt"]),
        rule_h=px(max(rule[part]["thickness_pt"] for part in ("lead", "mid", "rest"))),
        lead_color=var(rule["lead"]["color"]), lead_w=px(rule["lead"]["length_pt"]), lead_h=px(rule["lead"]["thickness_pt"]),
        mid_color=var(rule["mid"]["color"]), mid_w=px(rule["mid"]["length_pt"]), mid_h=px(rule["mid"]["thickness_pt"]),
        rest_color=var(rule["rest"]["color"]), rest_x=px(rule["lead"]["length_pt"] + rule["mid"]["length_pt"]),
        rest_h=px(rule["rest"]["thickness_pt"]), page_bottom=px(tokens["footer"]["page_number_bottom_pt"]),
        page_color=var(tokens["footer"]["page_number_color"]), key_css=_KEY_CSS,
        layout_css=_layout_css(tokens["layouts"]),
    )


if __name__ == "__main__":
    CSS_PATH.write_bytes(generate_shell_v3_css().encode("utf-8"))
