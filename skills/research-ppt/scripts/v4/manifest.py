"""Load and validate a v4 deck manifest (schema `research-ppt-v4/1`, or `/2` for key-phrase bold).

The manifest is a trust boundary: paths stay inside the manifest folder, source bytes must
match their recorded SHA-256, and canvas snippets may not carry scripts, styles or network URLs.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

SCHEMA = "research-ppt-v4/1"
# /2 adds **key phrase** bold in bullets; /1 decks render byte-identically and stay bold-free.
SCHEMA_KEY_BOLD = "research-ppt-v4/2"
SCHEMAS = (SCHEMA, SCHEMA_KEY_BOLD)
KEY_CSS = ".prose-zone li strong.key{font-weight:700}"
MAX_KEY_SPANS_BULLET, MAX_KEY_WORDS, MAX_KEY_SPANS_SLIDE = 2, 6, 4
LAYOUT_SLOTS = {"wide": 1, "split": 2, "split_60_40": 2, "stack": 2, "dense_table": 1, "algo_grid": 2}
CANVAS_KINDS = ("svg", "html", "table")
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
HANGUL_RE = re.compile(r"[가-힣]")
SENTENCE_RE = re.compile(r"^[A-Z0-9\"'(].*[.!?]$", re.S)
VALUE_HOOK_RE = re.compile(r'<span data-value="([^"]+)">\s*</span>')
# Network URLs written as plain text; tags, handlers and attribute URLs are judged by active_content().
UNSAFE_SNIPPET_RE = re.compile(r"https?://(?!www\.w3\.org/)|@import", re.I)
MAX_BULLETS = 4
BLOCKED_TAGS = {"script", "style", "iframe", "object", "embed", "link", "meta", "base", "form", "foreignobject"}
BLOCKED_SCHEMES = ("javascript:", "vbscript:", "data:")
URL_ATTRS = {"href", "xlink:href", "src", "srcset", "action", "formaction", "poster", "background", "data", "ping"}
CSS_URL_RE = re.compile(r"url\((['\"]?)([^)'\"]*)")


class ManifestError(ValueError):
    """The manifest, a source, or a snippet broke the v4 contract."""


@dataclass(frozen=True)
class Value:
    key: str
    source: str
    pointer: str
    fmt: str
    unit: str
    raw: object
    display: str


@dataclass(frozen=True)
class Slide:
    id: str
    title: str
    layout: str
    section_number: str
    section_name: str
    canvas: tuple[str, ...]  # one sanitized HTML/SVG fragment per slot
    bullets: tuple[str, ...]
    notes_ko: str
    value_keys: tuple[str, ...]


@dataclass(frozen=True)
class Deck:
    deck_id: str
    title: str
    manifest_sha256: str
    sources: dict  # id -> {"path", "sha256"}
    values: dict  # key -> Value
    slides: tuple[Slide, ...]
    prototype: str
    schema: str = SCHEMA

    @property
    def key_bold(self) -> bool:
        return self.schema == SCHEMA_KEY_BOLD


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _inside(base: Path, rel: str, label: str) -> Path:
    pure = PurePosixPath(rel)
    if not rel or pure.is_absolute() or ".." in pure.parts or "\\" in rel:
        raise ManifestError(f"{label}: path must be relative and inside the manifest folder: {rel!r}")
    path = (base / rel).resolve()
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


class _ActiveContent(HTMLParser):
    """Find what a browser could execute, after the parser has decoded entities and odd separators."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in BLOCKED_TAGS:
            self.found.append(f"<{tag}>")
        for name, value in attrs:
            compact = re.sub(r"[\s\x00-\x1f]", "", value or "").lower()
            external_css = any(not target.startswith("#") for _, target in CSS_URL_RE.findall(compact))
            if name.startswith("on") or name == "style":
                self.found.append(f"<{tag} {name}=>")
            elif name.startswith("xmlns"):
                continue
            elif compact.startswith(BLOCKED_SCHEMES) or external_css or \
                    (name in URL_ATTRS and not compact.startswith("#")):
                self.found.append(f"<{tag} {name}={compact[:24]}>")

    handle_startendtag = handle_starttag


def active_content(fragment: str) -> list[str]:
    """Return executable or restyling constructs in an HTML/SVG fragment (empty when inert)."""
    scanner = _ActiveContent()
    scanner.feed(fragment)
    scanner.close()
    return scanner.found


def _check_snippet(text: str, label: str) -> str:
    found = active_content(text)
    if found or UNSAFE_SNIPPET_RE.search(text):
        detail = ", ".join(found) or "network URL or CSS import"
        raise ManifestError(f"{label}: snippet contains active content: {detail}")
    return text


def _mapping(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise ManifestError(f"{label}: must be an object")
    return value


def _table(spec: dict, label: str) -> str:
    columns, rows = spec.get("columns"), spec.get("rows")
    if not isinstance(columns, list) or not columns or not isinstance(rows, list) or not rows:
        raise ManifestError(f"{label}: table needs non-empty columns and rows")
    head = "".join(f"<th>{escape(str(c))}</th>" for c in columns)
    body = []
    for r, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != len(columns):
            raise ManifestError(f"{label}: row {r} must have {len(columns)} cells")
        cells = []
        for cell in row:
            if isinstance(cell, dict) and set(cell) == {"value"}:
                cells.append(f'<td class="num"><span data-value="{escape(str(cell["value"]))}"></span></td>')
            elif isinstance(cell, (str, int, float)) and not isinstance(cell, bool):
                cells.append(f"<td>{escape(str(cell))}</td>")
            else:
                raise ManifestError(f"{label}: table cell must be text, a number or {{'value': key}}")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return f'<table class="visual-table"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def _canvas_item(item: object, base: Path, label: str) -> str:
    if not isinstance(item, dict) or item.get("kind") not in CANVAS_KINDS:
        raise ManifestError(f"{label}: canvas item kind must be one of {CANVAS_KINDS}")
    kind = item["kind"]
    if kind == "table":
        return _table(item, label)
    if kind == "html":
        if not isinstance(item.get("html"), str) or not item["html"].strip():
            raise ManifestError(f"{label}: html item needs a non-empty 'html' string")
        return _check_snippet(item["html"], label)
    path = _inside(base, str(item.get("path", "")), label)
    if path.suffix.lower() != ".svg":
        raise ManifestError(f"{label}: svg item must point to a .svg file")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ManifestError(f"{label}: cannot read SVG ({e.__class__.__name__})") from None
    text = re.sub(r"^\s*<\?xml[^>]*\?>\s*", "", text)
    if not text.lstrip().startswith("<svg"):
        raise ManifestError(f"{label}: SVG must start with <svg>")
    return _check_snippet(text, label)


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
    base = path.resolve().parent
    deck_id = _text(data.get("deck_id"), "deck_id")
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
        values[key] = Value(key, spec["source"], spec["pointer"], fmt, unit, raw_value,
                            f"{shown} {unit}".strip())

    raw_slides = data.get("slides")
    if not isinstance(raw_slides, list) or not raw_slides:
        raise ManifestError("slides must be a non-empty list")
    slides, seen = [], set()
    for i, s in enumerate(raw_slides):
        label = f"slide {i + 1}"
        if not isinstance(s, dict):
            raise ManifestError(f"{label}: must be an object")
        sid = _text(s.get("id"), f"{label}.id")
        if not ID_RE.match(sid) or sid in seen:
            raise ManifestError(f"{label}: id must be unique and match [a-z][a-z0-9_-]{{0,31}}")
        seen.add(sid)
        layout = s.get("layout")
        if not isinstance(layout, str) or layout not in LAYOUT_SLOTS:
            raise ManifestError(f"{label}: layout must be one of {sorted(LAYOUT_SLOTS)}")
        canvas = s.get("canvas")
        if not isinstance(canvas, list) or len(canvas) != LAYOUT_SLOTS[layout]:
            raise ManifestError(f"{label}: layout {layout} needs exactly {LAYOUT_SLOTS[layout]} canvas item(s)")
        fragments = tuple(_canvas_item(item, base, f"{label}.canvas[{j}]") for j, item in enumerate(canvas))
        if layout == "dense_table" and canvas[0]["kind"] != "table":
            raise ManifestError(f"{label}: dense_table needs a table canvas item")
        keys = tuple(sorted({k for f in fragments for k in VALUE_HOOK_RE.findall(f)}))
        unknown = [k for k in keys if k not in values]
        if unknown:
            raise ManifestError(f"{label}: unknown value hook(s) {unknown}")
        bullets = s.get("bullets")
        if not isinstance(bullets, list) or not 1 <= len(bullets) <= MAX_BULLETS:
            raise ManifestError(f"{label}: needs 1-{MAX_BULLETS} bullets")
        slide_spans = 0
        for b in bullets:
            plain = b
            if schema == SCHEMA_KEY_BOLD and isinstance(b, str):
                try:
                    segs = key_spans(b.strip())
                except ValueError as e:
                    raise ManifestError(f"{label}: {e} in bullet {b!r}") from None
                plain = "".join(p for p, _ in segs)
                spans = [len(p.split()) for p, key in segs if key]
                problems = key_bold_problems(len(plain.split()), spans) if spans else []
                if problems:
                    raise ManifestError(f"{label}: {'; '.join(problems)} in bullet {b!r}")
                slide_spans += len(spans)
            if not isinstance(b, str) or not SENTENCE_RE.match(plain.strip()) or HANGUL_RE.search(b):
                raise ManifestError(f"{label}: bullets must be complete English sentences: {b!r}")
        if slide_spans > MAX_KEY_SPANS_SLIDE:
            raise ManifestError(f"{label}: {slide_spans} key spans on one slide (max {MAX_KEY_SPANS_SLIDE})")
        notes = _text(s.get("notes_ko"), f"{label}.notes_ko")
        if not HANGUL_RE.search(notes):
            raise ManifestError(f"{label}: notes_ko must be written in Korean")
        section = _mapping(s.get("section", {}), f"{label}.section")
        slides.append(Slide(
            id=sid, title=_text(s.get("title"), f"{label}.title"), layout=layout,
            section_number=str(section.get("number", "")), section_name=str(section.get("name", "")),
            canvas=fragments, bullets=tuple(b.strip() for b in bullets), notes_ko=notes, value_keys=keys))

    prototype = str(data.get("prototype", slides[0].id))
    if prototype not in seen:
        raise ManifestError(f"prototype {prototype!r} is not a slide id")
    return Deck(deck_id=deck_id, title=_text(data.get("title"), "title"), manifest_sha256=sha256_bytes(raw),
                sources=sources, values=values, slides=tuple(slides), prototype=prototype, schema=schema)
