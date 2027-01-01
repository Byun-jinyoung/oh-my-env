"""Validated v4 manifest types shared by HTML and PPTX renderers."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import NewType

SCHEMA = "research-ppt-v4/1"
# /2 adds **key phrase** bold in bullets and $...$ TeX math; /1 renders byte-identically without both.
SCHEMA_KEY_BOLD = "research-ppt-v4/2"
SCHEMA_V3 = "research-ppt-v4/3"
SCHEMAS = (SCHEMA, SCHEMA_KEY_BOLD, SCHEMA_V3)

# Static distinctions only: published manifests and renderer inputs remain plain strings.
DisplayText = NewType("DisplayText", str)
InternalKey = NewType("InternalKey", str)


@dataclass(frozen=True)
class Value:
    key: InternalKey
    source: InternalKey
    pointer: str
    fmt: str
    unit: str
    raw: object
    display: DisplayText


@dataclass(frozen=True)
class SvgItem:
    path: str  # relative to the manifest, as in Deck.assets
    svg_bytes: bytes
    sha256: str
    html: str
    value_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImageItem:
    path: str
    png_bytes: bytes
    sha256: str
    width: int
    height: int
    recipe: dict
    credit: str
    license: str
    scope: str
    transforms: tuple[str, ...]
    alt: str
    value_refs: tuple[str, ...] = ()
    recipe_path: str = ""
    recipe_sha256: str = ""


@dataclass(frozen=True)
class ChartItem:
    chart_type: str
    title: DisplayText
    series: tuple[dict, ...]
    value_keys: tuple[InternalKey, ...]
    svg_bytes: bytes
    html: str
    x_label: str = ""
    y_label: str = ""
    unit: str = ""
    note: str = ""


@dataclass(frozen=True)
class TableItem:
    columns: tuple[str, ...]
    rows: tuple[tuple[str | int | float | dict[str, str], ...], ...]
    html: str


@dataclass(frozen=True)
class MathItem:
    tex: str
    caption: str
    html: str


@dataclass(frozen=True)
class HtmlItem:
    html: str


CanvasItem = SvgItem | TableItem | MathItem | HtmlItem | ImageItem | ChartItem


@dataclass(frozen=True)
class Exemption:
    rule: str
    reason: str


@dataclass(frozen=True)
class Slide:
    id: InternalKey
    title: DisplayText
    layout: str
    section_number: DisplayText
    section_name: DisplayText
    canvas: tuple[str, ...]  # one sanitized HTML/SVG fragment per slot
    bullets: tuple[DisplayText, ...]
    notes_ko: str
    value_keys: tuple[InternalKey, ...]
    equations: tuple[tuple[str, str], ...] = ()  # (equation id, TeX) in document order
    # Table cells may contain value dictionaries. Keep slides hashable by their original fields.
    items: tuple[CanvasItem, ...] = field(default=(), hash=False)
    role: str | None = None
    table_reason: str | None = None
    exempt: tuple[Exemption, ...] = ()
    bullet_refs: tuple[InternalKey | None, ...] = ()  # empty or aligned with bullets
    subtitle: DisplayText | None = None
    meta: DisplayText | None = None
    lead: DisplayText | None = None
    supported: tuple[DisplayText, ...] = ()
    limits: tuple[DisplayText, ...] = ()
    next_decision: DisplayText | None = None


@dataclass(frozen=True)
class Deck:
    deck_id: InternalKey
    title: DisplayText
    manifest_sha256: str
    sources: dict  # id -> {"path", "sha256"}
    values: dict  # key -> Value
    slides: tuple[Slide, ...]
    prototype: InternalKey
    schema: str = SCHEMA
    assets: dict[str, str] = field(default_factory=dict)
    visual_contract: int | None = None
    images: tuple[ImageItem, ...] = ()

    @property
    def key_bold(self) -> bool:
        return self.schema == SCHEMA_KEY_BOLD or self.is_v3

    @property
    def is_v3(self) -> bool:
        return self.schema == SCHEMA_V3


def deck_internal_keys(deck: Deck) -> frozenset[str]:
    """Collect identifiers for the display audit without inferring them from prose."""
    keys = {deck.deck_id, *deck.sources, *deck.values}
    keys.update(PurePosixPath(path).name for path in deck.assets)
    for slide in deck.slides:
        keys.add(slide.id)
        keys.update(ref for ref in slide.bullet_refs if ref)
        keys.update(key for key, _ in slide.equations)
    return frozenset(keys)


@dataclass(frozen=True)
class PreflightIssue:
    slide: str
    item: str
    rule: str
    detail: str
    fix: str
