"""Render a validated v4 deck to one offline HTML file (fixed 1280x720 stage)."""

from __future__ import annotations

import base64
import hashlib
import json
from html import escape
from pathlib import Path

from .layouts import LAYOUTS
from .manifest import Deck, Slide, bullet_parts
from .mathml import to_mathml
from .model import ChartItem, ImageItem

ASSETS = Path(__file__).resolve().parent
CSP = ("default-src 'none'; script-src 'sha256-{js_hash}'; style-src 'unsafe-inline'; "
       "img-src data:; font-src 'none'; connect-src 'none'")


def csp_for(js: str) -> str:
    """Allow only the shipped runtime: inline handlers and javascript: URLs stay blocked."""
    return CSP.format(js_hash=base64.b64encode(hashlib.sha256(js.encode("utf-8")).digest()).decode("ascii"))


def _json_island(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).replace("</", "<\\/")


def _fill_values(fragment: str, deck: Deck) -> str:
    for key in deck.values:
        fragment = fragment.replace(f'<span data-value="{key}"></span>',
                                    f'<span data-value="{key}">{escape(deck.values[key].display)}</span>')
    return fragment


def _bullet(text: str, key_bold: bool) -> str:
    """Escape every segment; only /2 decks wrap key spans and convert `$...$` TeX to MathML.

    Both wrappers are fixed tags whose attributes never come from the manifest.
    """
    if not key_bold:
        return escape(text)
    parts = {"key": lambda p: f'<strong class="key">{escape(p)}</strong>',
             "math": to_mathml, "text": escape}
    return "".join(parts[kind](payload) for kind, payload in bullet_parts(text, True))


def _items(slide: Slide, deck: Deck) -> str:
    """The bullets. A reference names a panel for the gates, so it stays in an attribute, out of the text."""
    refs = slide.bullet_refs or (None,) * len(slide.bullets)
    opening = (f'<li data-ref="{escape(ref)}">' if ref else "<li>" for ref in refs)
    return "".join(f"{li}{_bullet(b, deck.key_bold)}</li>" for li, b in zip(opening, slide.bullets, strict=True))


def uses_extension(slides: tuple[Slide, ...]) -> bool:
    """Whether any /2 slide needs shell_v2_ext.css; every other deck must keep its published bytes."""
    return any(s.layout == "focus" or any(s.bullet_refs) or any(isinstance(i, (ChartItem, ImageItem)) for i in s.items)
               for s in slides)


def _section(slide: Slide, deck: Deck, page: int, active: bool) -> str:
    panels = "".join(f'<div class="visual-panel">{_fill_values(f, deck)}</div>' for f in slide.canvas)
    bullets = _items(slide, deck)
    return (
        f'<section class="slide{" active" if active else ""}" data-slide-id="{slide.id}">'
        f'<div class="section-number">{escape(slide.section_number)}</div>'
        '<div class="section-separator"></div>'
        f'<div class="section-name">{escape(slide.section_name)}</div>'
        f'<header class="title-band"><h1 class="slide-title">{escape(slide.title)}</h1></header>'
        f'<div class="canvas-zone" data-layout="{slide.layout}">{panels}</div>'
        f'<section class="prose-zone"><ul>{bullets}</ul></section>'
        f'<div class="page-number">{page}</div>'
        f'<aside class="speaker-notes">{escape(slide.notes_ko)}</aside>'
        "</section>"
    )


def _line(tag: str, cls: str, text: str | None) -> str:
    return f'<{tag} class="{cls}">{escape(text)}</{tag}>' if text and text.strip() else ""


def _header_v3(slide: Slide) -> str:
    """Kicker, statement title and accent rule. An absent number or name leaves no stray separator."""
    number = _line("div", "section-number", slide.section_number)
    name = _line("div", "section-name", slide.section_name)
    separator = '<div class="section-separator"></div>' if number and name else ""
    return (f'<header class="slide-header"><div class="slide-kicker">{number}{separator}{name}</div>'
            f'<h1 class="slide-title">{escape(slide.title)}</h1><div class="accent-rule"></div></header>')


def _verdict(kind: str, heading: str, lines: tuple[str, ...]) -> str:
    items = "".join(f"<li>{escape(line)}</li>" for line in lines)
    return f'<div class="verdict verdict-{kind}"><h2>{heading}</h2><ul>{items}</ul></div>' if lines else ""


def _frame_v3(slide: Slide) -> str:
    """The body of a cover, section divider or conclusion."""
    if slide.layout == "conclusion":
        columns = _verdict("supported", "Supported", slide.supported) + _verdict("limits", "Limits", slide.limits)
        strip = (f'<div class="next-decision"><h2>Next decision</h2><p>{escape(slide.next_decision)}</p></div>'
                 if slide.next_decision else "")
        return _header_v3(slide) + (f'<div class="verdict-zone">{columns}</div>' if columns else "") + strip
    number = _line("p", "frame-number", slide.section_number) if slide.layout == "section" else ""
    return (f'<div class="frame-zone">{number}{_line("p", "frame-kicker", slide.section_name)}'
            f'<h1 class="slide-title">{escape(slide.title)}</h1><div class="accent-rule"></div>'
            f'{_line("p", "frame-lead", slide.lead or slide.subtitle)}{_line("p", "frame-meta", slide.meta)}</div>')


def _section_v3(slide: Slide, deck: Deck, page: int, active: bool) -> str:
    """One /3 slide, in the markup theme.py documents beside the stylesheet."""
    prose = f'<section class="prose-zone"><ul>{_items(slide, deck)}</ul></section>'
    if LAYOUTS[slide.layout].standalone:
        archetype, body = f' data-archetype="{slide.layout}"', _frame_v3(slide) + (prose if slide.bullets else "")
    else:
        panels = "".join(f'<div class="visual-panel">{_fill_values(f, deck)}</div>' for f in slide.canvas)
        archetype = ""
        body = f'{_header_v3(slide)}<div class="canvas-zone" data-layout="{slide.layout}">{panels}</div>{prose}'
    return (f'<section class="slide{" active" if active else ""}" data-slide-id="{slide.id}"{archetype}>{body}'
            f'<div class="page-number">{page}</div>'
            f'<aside class="speaker-notes">{escape(slide.notes_ko)}</aside></section>')


def provenance(deck: Deck, slides: tuple[Slide, ...]) -> dict:
    return {
        "deck_id": deck.deck_id,
        "manifest_sha256": deck.manifest_sha256,
        "sources": deck.sources,
        "slides": {s.id: sorted({deck.values[k].source for k in s.value_keys}) for s in slides},
    }


def computed_values(deck: Deck, slides: tuple[Slide, ...]) -> dict:
    keys = sorted({k for s in slides for k in s.value_keys})
    return {k: {"display": deck.values[k].display, "value": deck.values[k].raw, "source": deck.values[k].source,
                "pointer": deck.values[k].pointer, "sha256": deck.sources[deck.values[k].source]["sha256"]}
            for k in keys}


def render_deck(deck: Deck, slides: tuple[Slide, ...]) -> str:
    """Deterministic: the same deck and slides always give the same bytes."""
    options = "".join(f'<option value="{i}">{i + 1} / {len(slides)}: {escape(s.title)}</option>'
                      for i, s in enumerate(slides))
    section = _section_v3 if deck.is_v3 else _section
    sections = "".join(section(s, deck, i + 1, i == 0) for i, s in enumerate(slides))
    # /1 decks must render to the same bytes forever, so shell.css is frozen and /2 has its own file.
    shell = "shell_v3.css" if deck.is_v3 else "shell_v2.css" if deck.key_bold else "shell.css"
    css = (ASSETS / shell).read_text(encoding="utf-8")
    if not deck.is_v3 and uses_extension(slides):
        css += (ASSETS / "shell_v2_ext.css").read_text(encoding="utf-8")
    js = (ASSETS / "runtime.js").read_text(encoding="utf-8")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{csp_for(js)}">'
        f"<title>{escape(deck.title)}</title><style>{css}</style></head>"
        '<body><div id="deck-root"><nav class="controls-bar" aria-label="Slide controls">'
        '<span class="controls-group">'
        '<button id="prev-slide-btn" type="button" class="nav-arrow-btn" aria-label="Previous slide">&larr; Prev</button>'
        f'<select id="slide-select" aria-label="Jump to slide">{options}</select>'
        f'<span id="slide-counter-label">1 / {len(slides)}</span>'
        '<button id="next-slide-btn" type="button" class="nav-arrow-btn" aria-label="Next slide">Next &rarr;</button>'
        '</span><span class="controls-group">'
        '<button id="notes-toggle-btn" type="button" aria-pressed="false">Notes</button>'
        '<button id="print-all-btn" type="button" aria-pressed="false">Print All</button>'
        "</span></nav>"
        f'<main id="stage-viewport"><div id="stage-scaler">{sections}</div></main>'
        '<aside id="notes-drawer" class="notes-drawer" aria-live="polite" hidden></aside>'
        f'<script type="application/json" id="deck-computed-values">{_json_island(computed_values(deck, slides))}</script>'
        f'<script type="application/json" id="deck-provenance">{_json_island(provenance(deck, slides))}</script>'
        f"<script>{js}</script></div></body></html>\n"
    )
