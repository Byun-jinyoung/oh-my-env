"""Load and validate a v4 deck manifest (/1, /2 key-phrase bold, /3 editorial).

The manifest is a trust boundary: paths stay inside the manifest folder, source bytes must
match their recorded SHA-256, and canvas snippets may not carry scripts, styles or network URLs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import replace
from html import escape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

from .audit import WAIVABLE_RULES, _Markup
from .chart import ChartError, render_chart
from .image import PNG_MAGIC, ImageValidationError, check_recipe, read_png
from .layouts import LAYOUT_SLOTS, LAYOUTS
from .mathml import TexError, inline_html, math_segments, tex_spans, to_mathml
from .model import (SCHEMA as SCHEMA, SCHEMA_KEY_BOLD, SCHEMA_V3, SCHEMAS, CanvasItem, ChartItem, Deck,
                    DisplayText, Exemption, HtmlItem, ImageItem, InternalKey, MathItem, Slide,
                    SvgItem, TableItem, Value)
from .tokens import IMAGE_MAX_BYTES

KEY_CSS = ".prose-zone li strong.key{font-weight:700}"
MAX_KEY_SPANS_BULLET, MAX_KEY_WORDS, MAX_KEY_SPANS_SLIDE = 2, 6, 4
CANVAS_KINDS = ("svg", "html", "table")
ROLES = ("overview", "claim_dag", "method", "concept", "result", "limit", "takeaway")
_SLIDE_FIELDS = {"id", "title", "layout", "section", "canvas", "bullets", "notes_ko",
                 "role", "table_reason", "exempt"}
_FRAME_FIELDS = {"cover": {"subtitle", "meta"}, "section": {"lead"},
                 "conclusion": {"supported", "limits", "next_decision"}}
_FRAME_ONLY = set().union(*_FRAME_FIELDS.values())
_ITEM_FIELDS = {
    "svg": {"kind", "path", "value_refs"},
    "image": {"kind", "path", "recipe", "alt", "value_refs"},
    "table": {"kind", "columns", "rows"},
    "math": {"kind", "tex", "caption"},
    "html": {"kind", "html"},
}  # render_chart validates its own fields, including nested series and points.
PNG_PREFIX = "data:image/png;base64,"
MATH_KIND = "math"  # /2 only: a display equation authored as TeX
# The sentence and key-span rules read a bullet with each math span standing in as one word.
MATH_WORD = "X"
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
HANGUL_RE = re.compile(r"[가-힣]")
SENTENCE_RE = re.compile(r"^[A-Z0-9\"'(].*[.!?]$", re.S)
VALUE_HOOK_RE = re.compile(r'<span data-value="([^"]+)">\s*</span>')
# Network URLs written as plain text; tags, handlers and attribute URLs are judged by active_content().
UNSAFE_SNIPPET_RE = re.compile(r"https?://(?!www\.w3\.org/)|@import", re.I)
HAND_MATHML_RE = re.compile(r"<\s*math\b", re.I)
MAX_BULLETS = 4
BLOCKED_TAGS = {"script", "style", "iframe", "object", "embed", "link", "meta", "base", "form", "foreignobject"}
BLOCKED_SCHEMES = ("javascript:", "vbscript:", "data:")
URL_ATTRS = {"href", "xlink:href", "src", "srcset", "action", "formaction", "poster", "background", "data", "ping"}
CSS_URL_RE = re.compile(r"url\((['\"]?)([^)'\"]*)")


class ManifestError(ValueError):
    """The manifest, a source, or a snippet broke the v4 contract."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _inside(base: Path, rel: str, label: str) -> Path:
    pure = PurePosixPath(rel)
    if not rel or pure.is_absolute() or ".." in pure.parts or "\\" in rel or "\x00" in rel:
        raise ManifestError(f"{label}: path must be relative and inside the manifest folder: {rel!r}")
    try:
        path = (base / rel).resolve()
    except (OSError, RuntimeError, ValueError):
        raise ManifestError(f"{label}: cannot resolve path {rel!r}") from None
    if not path.is_relative_to(base.resolve()):
        raise ManifestError(f"{label}: path resolves outside the manifest folder: {rel!r}")
    if not path.is_file():
        raise ManifestError(f"{label}: missing file {rel!r}")
    return path


def _pointer(doc: object, pointer: str, label: str) -> object:
    if not pointer.startswith("/"):
        raise ManifestError(f"{label}: JSON pointer must start with '/': {pointer!r}")
    node = doc
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            raise ManifestError(f"{label}: pointer {pointer!r} does not resolve")
    if isinstance(node, (dict, list)) or node is None:
        raise ManifestError(f"{label}: pointer {pointer!r} must select a scalar")
    return node


def _pinned_png(src: str, allowed: frozenset[str] | None) -> bool:
    if not allowed or not src.startswith(PNG_PREFIX):
        return False
    encoded = src[len(PNG_PREFIX):]
    if len(encoded) > 4 * ((IMAGE_MAX_BYTES + 2) // 3):
        return False
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return False
    # Python 3.10 accepts some non-canonical padding even with validate=True.
    return (raw.startswith(PNG_MAGIC) and sha256_bytes(raw) in allowed
            and base64.b64encode(raw).decode("ascii") == encoded)


class _ActiveContent(HTMLParser):
    """Find what a browser could execute, after the parser has decoded entities and odd separators."""

    def __init__(self, allowed_data_hashes: frozenset[str] | None = None):
        super().__init__(convert_charrefs=True)
        self.allowed_data_hashes = allowed_data_hashes
        self.found: list[str] = []
        self.has_value_hook = False

    def handle_starttag(self, tag, attrs):
        if tag in BLOCKED_TAGS:
            self.found.append(f"<{tag}>")
        for name, value in attrs:
            if name == "data-value":
                self.has_value_hook = True
            if tag == "img" and name == "src" and _pinned_png(value or "", self.allowed_data_hashes):
                continue
            compact = re.sub(r"[\s\x00-\x1f]", "", value or "").lower()
            external_css = any(not target.startswith("#") for _, target in CSS_URL_RE.findall(compact))
            if name.startswith("on") or name in ("style", "srcset"):
                self.found.append(f"<{tag} {name}=>")
            elif name.startswith("xmlns") and not compact.startswith(BLOCKED_SCHEMES):
                continue
            elif compact.startswith(BLOCKED_SCHEMES) or external_css or \
                    (name in URL_ATTRS and not compact.startswith("#")):
                self.found.append(f"<{tag} {name}={compact[:24]}>")

    handle_startendtag = handle_starttag


def _scan(fragment: str, allowed_data_hashes: frozenset[str] | None = None) -> _ActiveContent:
    scanner = _ActiveContent(allowed_data_hashes)
    scanner.feed(fragment)
    scanner.close()
    return scanner


def active_content(fragment: str, allowed_data_hashes: frozenset[str] | None = None) -> list[str]:
    """Only output verification may supply digests of already validated PNG assets."""
    return _scan(fragment, allowed_data_hashes).found


def _check_snippet(text: str, label: str, *, svg: bool = False) -> str:
    scanner = _scan(text)
    if svg and scanner.has_value_hook:
        raise ManifestError(f"{label}: SVG data-value hooks are unsupported. "
                            'Use a table cell {"value": key} to verify the source. '
                            "A number written directly in the SVG has an unverified source.")
    found = scanner.found
    if found or UNSAFE_SNIPPET_RE.search(text):
        detail = ", ".join(found) or "network URL or CSS import"
        raise ManifestError(f"{label}: snippet contains active content: {detail}")
    # All MathML must come from mathml.to_mathml, so the tag allowlist is a property of our output.
    if HAND_MATHML_RE.search(text):
        raise ManifestError(f"{label}: hand-written MathML; author the equation as TeX instead")
    return text


def _mapping(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise ManifestError(f"{label}: must be an object")
    return value


def table_cell_parts(text: str, key_bold: bool) -> list[tuple[str, str]]:
    """Table headers and cells keep significance marks (**) literal, even in /2."""
    if not key_bold:
        return [("text", text)]
    return [("math" if is_math else "text", segment) for segment, is_math in math_segments(text)]


def _table(spec: dict, label: str, key_bold: bool) -> TableItem:
    columns, rows = spec.get("columns"), spec.get("rows")
    if not isinstance(columns, list) or not columns or not isinstance(rows, list) or not rows:
        raise ManifestError(f"{label}: table needs non-empty columns and rows")
    head = "".join(f"<th>{_inline(str(c), key_bold, label)}</th>" for c in columns)
    body = []
    for r, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != len(columns):
            raise ManifestError(f"{label}: row {r} must have {len(columns)} cells")
        cells = []
        for cell in row:
            if isinstance(cell, dict) and set(cell) == {"value"}:
                cells.append(f'<td class="num"><span data-value="{escape(str(cell["value"]))}"></span></td>')
            elif isinstance(cell, (str, int, float)) and not isinstance(cell, bool):
                cells.append(f"<td>{_inline(str(cell), key_bold, label)}</td>")
            else:
                raise ManifestError(f"{label}: table cell must be text, a number or {{'value': key}}")
        body.append(f"<tr>{''.join(cells)}</tr>")
    html = f'<table class="visual-table"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'
    return TableItem(tuple(map(str, columns)), tuple(tuple(row) for row in rows), html)


def _inline(text: str, key_bold: bool, label: str) -> str:
    """Escaped prose with `$...$` rendered as MathML (/2 only); a bad span is a manifest error."""
    try:
        return inline_html(text, key_bold)
    except TexError as e:
        raise ManifestError(f"{label}: {e}") from None


def _math_item(item: dict, label: str, key_bold: bool) -> MathItem:
    if not key_bold:
        raise ManifestError(f"{label}: canvas item kind must be one of {CANVAS_KINDS}")
    tex = item.get("tex")
    if not isinstance(tex, str) or not tex.strip():
        raise ManifestError(f"{label}: math item needs a non-empty 'tex' string")
    try:
        equation = to_mathml(tex, display=True)
    except TexError as e:
        raise ManifestError(f"{label}: {e}") from None
    caption = item.get("caption", "")
    if not isinstance(caption, str):
        raise ManifestError(f"{label}: math caption must be a string")
    shown = f'<p class="math-caption">{_inline(caption, True, label)}</p>' if caption.strip() else ""
    return MathItem(tex, caption, f'<div class="math-block">{equation}{shown}</div>')


def _image_item(item: dict, base: Path, label: str, refs: tuple[str, ...]) -> ImageItem:
    rel = _text(item.get("path"), f"{label}.path")
    recipe_rel = _text(item.get("recipe"), f"{label}.recipe")
    alt = _text(item.get("alt"), f"{label}.alt")
    path = _inside(base, rel, label)
    recipe_path = _inside(base, recipe_rel, f"{label}.recipe")
    if path.suffix.lower() != ".png" or recipe_path.suffix.lower() != ".json":
        raise ManifestError(f"{label}: expected a .png and a .json recipe")
    try:
        with path.open("rb") as stream:
            raw = stream.read(IMAGE_MAX_BYTES + 1)
        info = read_png(raw)
        recipe_bytes = recipe_path.read_bytes()
        recipe = json.loads(recipe_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, ImageValidationError) as exc:
        raise ManifestError(f"{label}: invalid PNG or recipe: {exc}") from None
    problems = check_recipe(recipe, info.sha256)
    if problems:
        raise ManifestError(f"{label}: {'; '.join(problems)}")
    for field, expected in (("width_px", info.width), ("height_px", info.height)):
        if field in recipe and (type(recipe[field]) is not int or recipe[field] != expected):
            raise ManifestError(f"{label}: recipe {field} does not match PNG")
    credit = f"{recipe['source_id']} {recipe['figure_ref']}"
    return ImageItem(rel, raw, info.sha256, info.width, info.height, recipe, credit, recipe["license"],
                     recipe["scope"], tuple(recipe["transforms"]), alt, refs, recipe_rel, sha256_bytes(recipe_bytes))


def _fragment(item: CanvasItem) -> str:
    if isinstance(item, ImageItem):
        data = base64.b64encode(item.png_bytes).decode("ascii")
        return (f'<div class="visual-image"><img src="{PNG_PREFIX}{data}" '
                f'alt="{escape(item.alt)}"></div>')
    return item.html


def _chart_item(item: dict, label: str, values: dict[str, Value], *, token_colors_only: bool) -> ChartItem:
    try:
        svg, keys = render_chart(item, {k: v.display for k, v in values.items()},
                                 token_colors_only=token_colors_only)
    except ChartError as exc:
        raise ManifestError(f"{label}: {exc}") from None
    # The standalone plotter accepts literals. Deck measurements must be source-backed.
    for series in item["series"]:
        for point in series["points"]:
            if "key" in point:
                if point["key"] not in values:
                    raise ManifestError(f"{label}: unknown chart value key {point['key']!r}")
            elif point["value"] not in (None, "", "not reported"):
                raise ManifestError(f"{label}: chart measurements require a value key")
    html = _check_snippet(svg.decode("utf-8"), label, svg=True)
    return ChartItem(item["chart_type"], DisplayText(item["title"]), tuple(item["series"]),
                     tuple(map(InternalKey, keys)), svg,
                     f'<div class="chart-wrap">{html}</div>', item.get("x_label", ""),
                     item.get("y_label", ""), item.get("unit", ""), item.get("note", ""))


def _canvas_item(item: object, base: Path, label: str, key_bold: bool,
                 svgs: dict[Path, SvgItem], values: dict[str, Value], *, strict: bool, is_v3: bool) -> CanvasItem:
    kinds = CANVAS_KINDS + ((MATH_KIND, "image", "chart") if key_bold else ())
    if not isinstance(item, dict) or item.get("kind") not in kinds:
        raise ManifestError(f"{label}: canvas item kind must be one of {kinds}")
    kind = item["kind"]
    if strict and kind != "chart" and (unknown := item.keys() - _ITEM_FIELDS[kind]):
        raise ManifestError(f"{label}: unknown {kind} fields {sorted(unknown)}")
    refs = item.get("value_refs", [])
    if "value_refs" in item and (not key_bold or kind not in ("svg", "image") or not isinstance(refs, list)
                                 or not all(isinstance(k, str) and k in values for k in refs)):
        raise ManifestError(f"{label}: value_refs needs a /2 SVG or image and a list of known value keys")
    if kind == "image":
        return _image_item(item, base, label, tuple(refs))
    if kind == "chart":
        return _chart_item(item, label, values, token_colors_only=is_v3)
    if kind == MATH_KIND:
        return _math_item(item, label, key_bold)
    if kind == "table":
        return _table(item, label, key_bold)
    if kind == "html":
        if not isinstance(item.get("html"), str) or not item["html"].strip():
            raise ManifestError(f"{label}: html item needs a non-empty 'html' string")
        return HtmlItem(_check_snippet(item["html"], label))
    rel = str(item.get("path", ""))
    path = _inside(base, rel, label)
    if path.suffix.lower() != ".svg":
        raise ManifestError(f"{label}: svg item must point to a .svg file")
    if path in svgs:
        cached = svgs[path]
        return replace(cached, path=rel, value_refs=tuple(refs))
    try:
        raw = path.read_bytes()
        # Preserve read_text's newline handling in the HTML, but hash the original file.
        text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, UnicodeDecodeError) as e:
        raise ManifestError(f"{label}: cannot read SVG ({e.__class__.__name__})") from None
    text = re.sub(r"^\s*<\?xml[^>]*\?>\s*", "", text)
    if not text.lstrip().startswith("<svg"):
        raise ManifestError(f"{label}: SVG must start with <svg>")
    svgs[path] = SvgItem(rel, raw, sha256_bytes(raw), _check_snippet(text, label, svg=True))
    return replace(svgs[path], value_refs=tuple(refs)) if refs else svgs[path]


def key_spans(bullet: str) -> list[tuple[str, bool]]:
    """Split a /2 bullet into (text, is_key) segments; raise ValueError on a malformed marker."""
    parts = bullet.split("**")
    if len(parts) % 2 == 0:
        raise ValueError("unpaired ** marker")
    for i in range(1, len(parts), 2):
        key, before, after = parts[i], parts[i - 1], parts[i + 1]
        if not key.strip() or key != key.strip() or "*" in key:
            raise ValueError(f"empty, padded or nested key span {key!r}")
        if before[-1:].isalnum() or after[:1].isalnum() or "_" in (before[-1:], after[:1]):
            raise ValueError(f"** marker inside a word around {key!r}")
        if i + 2 < len(parts) and not after.strip():
            raise ValueError(f"key span {key!r} touches the next one; join them or put words between")
    return [(p, i % 2 == 1) for i, p in enumerate(parts) if p]


def bullet_parts(bullet: str, key_bold: bool) -> list[tuple[str, str]]:
    """Split a /2 bullet into ('text'|'key'|'math', payload) parts in order.

    Math is taken out first, so a `**` pair that straddles a math span leaves an unpaired marker
    in one of the prose segments and `key_spans` refuses it: bold and math stay disjoint.
    """
    if not key_bold:
        return [("text", bullet)]
    parts: list[tuple[str, str]] = []
    for segment, is_math in math_segments(bullet):
        if is_math:
            parts.append(("math", segment))
        else:
            parts += [("key" if key else "text", p) for p, key in key_spans(segment)]
    return parts


def bullet_prose(parts: list[tuple[str, str]]) -> str:
    """The bullet as the sentence and word-count rules read it: each math span is one word."""
    return "".join(MATH_WORD if kind == "math" else text for kind, text in parts)


def key_bold_problems(words: int, spans: list[int]) -> list[str]:
    """Per-bullet caps on key spans, given the bullet's word count and each span's word count."""
    problems = []
    if len(spans) > MAX_KEY_SPANS_BULLET:
        problems.append(f"{len(spans)} key spans in one bullet (max {MAX_KEY_SPANS_BULLET})")
    problems += [f"key span of {n} words (need 1-{MAX_KEY_WORDS})" for n in spans if not 1 <= n <= MAX_KEY_WORDS]
    if 2 * sum(spans) >= words:
        problems.append(f"{sum(spans)} of {words} words bold (must be under half)")
    return problems


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{label}: must be a non-empty string")
    return value.strip()


def _equations(sid: str, items: tuple[CanvasItem, ...], bullets: list[DisplayText],
               key_bold: bool) -> tuple[tuple[str, str], ...]:
    """Every TeX string on the slide, canvas before prose, so Stage 2 can match the same SSOT.

    Called only after the slide validated, so no span here can still be malformed.
    """
    if not key_bold:
        return ()
    found: list[str] = []
    for item in items:
        if isinstance(item, MathItem):
            found.append(item.tex)
            found += tex_spans(item.caption)
        elif isinstance(item, TableItem):
            for row in (item.columns, *item.rows):
                for cell in row:
                    if isinstance(cell, str):
                        found.extend(t for kind, t in table_cell_parts(cell, key_bold) if kind == "math")
    found += [t for b in bullets for t in tex_spans(b.strip())]
    return tuple((f"{sid}-eq{n}", tex) for n, tex in enumerate(found, 1))


def _slide_options(slide: dict, label: str, key_bold: bool) -> tuple[str | None, str | None, tuple[Exemption, ...]]:
    if not key_bold and slide.keys() & {"role", "table_reason", "exempt"}:
        raise ManifestError(f"{label}: role, table_reason and exempt require /2")
    role = slide.get("role")
    if role is not None and role not in ROLES:
        raise ManifestError(f"{label}: role must be one of {ROLES}")
    reason = slide.get("table_reason")
    if reason is not None:
        reason = _text(reason, f"{label}.table_reason")
    entries = slide.get("exempt", [])
    if not isinstance(entries, list):
        raise ManifestError(f"{label}: exempt must be a list")
    exemptions = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != {"rule", "reason"}:
            raise ManifestError(f"{label}: each exemption needs a rule and reason")
        rule = _text(entry["rule"], f"{label}.exempt.rule")
        if rule not in WAIVABLE_RULES:
            raise ManifestError(f"{label}: cannot exempt {rule!r} (only {', '.join(WAIVABLE_RULES)})")
        exemptions.append(Exemption(rule, _text(entry["reason"], f"{label}.exempt.reason")))
    if len({e.rule for e in exemptions}) != len(exemptions):
        raise ManifestError(f"{label}: duplicate exemption rule")
    return role, reason, tuple(exemptions)


def _bullet_refs(raw: list, items: tuple[CanvasItem, ...], label: str,
                 key_bold: bool) -> tuple[list[DisplayText], tuple[InternalKey | None, ...]]:
    bullets, refs = [], []
    for bullet in raw:
        ref = None
        if isinstance(bullet, dict):
            if not key_bold or bullet.keys() != {"text", "ref"}:
                raise ManifestError(f"{label}: linked bullets require /2 and exactly text and ref")
            ref = InternalKey(_text(bullet["ref"], f"{label}.ref"))
            bullet = bullet["text"]
        bullets.append(DisplayText(_text(bullet, f"{label}.bullet")))
        refs.append(ref)
    if any(refs):
        anchors = {f"panel-{i}" for i in range(1, len(items) + 1)}
        for item in items:
            if isinstance(item, SvgItem):
                anchors.update(_Markup(item.html).ids)
        for ref in refs:
            if ref is not None and ref not in anchors:
                raise ManifestError(f"{label}: broken bullet ref {ref!r}")
    return bullets, tuple(refs) if key_bold else ()


def _frame_options(slide: dict, allowed: set[str], label: str) -> dict:
    options: dict = {}
    for field in sorted(allowed & slide.keys()):
        value = slide[field]
        if field in ("supported", "limits"):
            if not isinstance(value, list):
                raise ManifestError(f"{label}.{field}: must be a list")
            options[field] = tuple(DisplayText(_text(text, f"{label}.{field}")) for text in value)
        else:
            options[field] = DisplayText(_text(value, f"{label}.{field}"))
    return options


def load_manifest(path: Path | str) -> Deck:
    path = Path(path)
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ManifestError(f"cannot read manifest ({e.__class__.__name__})") from None
    if not isinstance(data, dict) or data.get("schema") not in SCHEMAS:
        raise ManifestError(f"manifest schema must be one of {SCHEMAS}")
    schema = data["schema"]
    is_v3 = schema == SCHEMA_V3
    key_bold = schema == SCHEMA_KEY_BOLD or is_v3
    contract = data.get("visual_contract", 1 if is_v3 else None)
    if "visual_contract" in data and (not key_bold or type(contract) is not int or contract != 1):
        if is_v3:
            raise ManifestError("/3 requires visual_contract to be integer 1")
        raise ManifestError("visual_contract requires /2 and integer 1")
    base = path.resolve().parent
    deck_id = InternalKey(_text(data.get("deck_id"), "deck_id"))
    if not ID_RE.match(deck_id):
        raise ManifestError("deck_id must match [a-z][a-z0-9_-]{0,31}")

    sources: dict = {}
    docs: dict = {}
    for sid, spec in sorted(_mapping(data.get("sources", {}), "sources").items()):
        label = f"source {sid}"
        spec = _mapping(spec, label)
        rel = _text(spec.get("path"), f"{label}.path")
        try:
            body = _inside(base, rel, label).read_bytes()
        except OSError as e:
            raise ManifestError(f"{label}: cannot read ({e.__class__.__name__})") from None
        actual = sha256_bytes(body)
        if spec.get("sha256") != actual:
            raise ManifestError(f"{label}: SHA-256 mismatch (recorded {spec.get('sha256')!r}, actual {actual})")
        try:
            docs[sid] = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ManifestError(f"{label}: source must be UTF-8 JSON") from None
        sources[sid] = {"path": rel, "sha256": actual}

    values: dict = {}
    for key, spec in sorted(_mapping(data.get("values", {}), "values").items()):
        label = f"value {key}"
        if not isinstance(spec, dict) or not isinstance(spec.get("source"), str) or spec["source"] not in docs:
            raise ManifestError(f"{label}: needs a known 'source'")
        raw_value = _pointer(docs[spec["source"]], str(spec.get("pointer", "")), label)
        fmt, unit = str(spec.get("format", "")), str(spec.get("unit", ""))
        try:
            shown = format(raw_value, fmt)
        except (ValueError, TypeError):
            raise ManifestError(f"{label}: format {fmt!r} does not apply to {raw_value!r}") from None
        values[key] = Value(InternalKey(key), InternalKey(spec["source"]), spec["pointer"], fmt, unit,
                            raw_value, DisplayText(f"{shown} {unit}".strip()))

    raw_slides = data.get("slides")
    if not isinstance(raw_slides, list) or not raw_slides:
        raise ManifestError("slides must be a non-empty list")
    slides, seen = [], set()
    layouts = LAYOUTS if is_v3 else {name: spec for name, spec in LAYOUTS.items() if not spec.standalone}
    svgs: dict[Path, SvgItem] = {}
    for i, s in enumerate(raw_slides):
        label = f"slide {i + 1}"
        if not isinstance(s, dict):
            raise ManifestError(f"{label}: must be an object")
        layout = s.get("layout")
        allowed = _FRAME_FIELDS.get(layout, set()) if is_v3 and isinstance(layout, str) else set()
        extra_fields = s.keys() - _SLIDE_FIELDS - allowed if contract else s.keys() & _FRAME_ONLY
        if extra_fields:
            raise ManifestError(f"{label}: unknown slide fields {sorted(extra_fields)}")
        sid = InternalKey(_text(s.get("id"), f"{label}.id"))
        if not ID_RE.match(sid) or sid in seen:
            raise ManifestError(f"{label}: id must be unique and match [a-z][a-z0-9_-]{{0,31}}")
        seen.add(sid)
        role, reason, exemptions = _slide_options(s, label, key_bold)
        if layout == "focus" and contract != 1:
            raise ManifestError(f"{label}: focus requires /2 with visual_contract=1")
        if not isinstance(layout, str) or layout not in layouts:
            raise ManifestError(f"{label}: layout must be one of {sorted(layouts if contract else LAYOUT_SLOTS)}")
        layout_spec = layouts[layout]
        canvas = s.get("canvas", [] if layout_spec.standalone else None)
        slots = layout_spec.slots
        if not isinstance(canvas, list) or len(canvas) != slots:
            raise ManifestError(f"{label}: layout {layout} needs exactly {slots} canvas item(s)")
        items = tuple(_canvas_item(item, base, f"{label}.canvas[{j}]", key_bold, svgs, values,
                                   strict=contract == 1, is_v3=is_v3)
                      for j, item in enumerate(canvas))
        fragments = tuple(_fragment(item) for item in items)
        if layout_spec.table_only and not all(isinstance(item, TableItem) for item in items):
            raise ManifestError(f"{label}: {layout} needs a table canvas item")
        used = {k for f in fragments for k in VALUE_HOOK_RE.findall(f)}
        for item in items:
            if isinstance(item, ChartItem):
                used.update(item.value_keys)
            elif isinstance(item, (ImageItem, SvgItem)):
                used.update(item.value_refs)
        keys = tuple(map(InternalKey, sorted(used)))
        unknown = [k for k in keys if k not in values]
        if unknown:
            raise ManifestError(f"{label}: unknown value hook(s) {unknown}")
        minimum = 0 if layout_spec.standalone else 1
        bullets = s.get("bullets", [])
        if not isinstance(bullets, list) or not minimum <= len(bullets) <= MAX_BULLETS:
            raise ManifestError(f"{label}: needs {minimum}-{MAX_BULLETS} bullets")
        bullets, refs = _bullet_refs(bullets, items, label, key_bold)
        slide_spans = 0
        for b in bullets:
            plain = b
            if key_bold:
                try:
                    parts = bullet_parts(b.strip(), True)
                    for tex in (t for kind, t in parts if kind == "math"):
                        to_mathml(tex)
                except (ValueError, TexError) as e:
                    raise ManifestError(f"{label}: in bullet {b!r}: {e}") from None
                plain = bullet_prose(parts)
                spans = [len(p.split()) for kind, p in parts if kind == "key"]
                problems = key_bold_problems(len(plain.split()), spans) if spans else []
                if problems:
                    raise ManifestError(f"{label}: {'; '.join(problems)} in bullet {b!r}")
                slide_spans += len(spans)
            if HANGUL_RE.search(b) or (layout != "focus" and not SENTENCE_RE.match(plain.strip())):
                raise ManifestError(f"{label}: bullets must be complete English sentences: {b!r}")
        if slide_spans > MAX_KEY_SPANS_SLIDE:
            raise ManifestError(f"{label}: {slide_spans} key spans on one slide (max {MAX_KEY_SPANS_SLIDE})")
        notes = _text(s.get("notes_ko"), f"{label}.notes_ko")
        if not HANGUL_RE.search(notes):
            raise ManifestError(f"{label}: notes_ko must be written in Korean")
        section = _mapping(s.get("section", {}), f"{label}.section")
        title = DisplayText(_text(s.get("title"), f"{label}.title"))
        if key_bold:
            # The Stage 2 PPTX bridge fills title and section placeholders as plain text.
            for field, text in (("title", title), ("section.name", str(section.get("name", "")))):
                if "$" in text:
                    raise ManifestError(f"{label}.{field}: must stay plain prose, with no TeX math")
        slides.append(Slide(
            id=sid, title=title, layout=layout,
            section_number=DisplayText(str(section.get("number", ""))),
            section_name=DisplayText(str(section.get("name", ""))),
            canvas=fragments, bullets=tuple(bullets), notes_ko=notes, value_keys=keys,
            equations=_equations(sid, items, bullets, key_bold), items=items,
            role=role, table_reason=reason, exempt=exemptions, bullet_refs=refs,
            **_frame_options(s, allowed, label)))

    prototype = InternalKey(str(data.get("prototype", slides[0].id)))
    if prototype not in seen:
        raise ManifestError(f"prototype {prototype!r} is not a slide id")
    assets = {item.path: item.sha256 for slide in slides for item in slide.items
              if isinstance(item, (SvgItem, ImageItem))}
    images = tuple(item for slide in slides for item in slide.items if isinstance(item, ImageItem))
    assets.update((item.recipe_path, item.recipe_sha256) for item in images)
    return Deck(deck_id=deck_id, title=DisplayText(_text(data.get("title"), "title")),
                manifest_sha256=sha256_bytes(raw),
                sources=sources, values=values, slides=tuple(slides), prototype=prototype, schema=schema,
                assets=assets, visual_contract=contract, images=images)
