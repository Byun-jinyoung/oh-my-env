"""Render a validated v4 deck to one offline HTML file (fixed 1280x720 stage)."""

from __future__ import annotations

import base64
import hashlib
import json
from html import escape
from pathlib import Path

from .manifest import KEY_CSS, Deck, Slide, bullet_parts
from .mathml import to_mathml

ASSETS = Path(__file__).resolve().parent
CSP = ("default-src 'none'; script-src 'sha256-{js_hash}'; style-src 'unsafe-inline'; "
       "img-src data:; font-src 'none'; connect-src 'none'")

# research-ppt-v4/2 only (appended after shell.css, never seen by /1): R1-R5 adaptive spatial harmony.
# R1 the section bar overlaps the title band, so no white seam survives DPR rounding.
# R2/R3 the slide becomes a flex column with balanced four-side padding, so the zones adapt to how
# much prose a slide carries instead of sitting at fixed offsets. The display rules are repeated at
# the specificity shell.css uses for print, or `#deck-root.print-all .slide` would keep winning and
# the PDF would not match the screen.
# R4 the panel (not the grid) centres its own content: centring the grid makes the track height
# indefinite, which drops `svg{height:100%}` back to the viewBox ratio and clips the figure.
# R8 the canvas zone takes `flex: 0 1 auto` in every layout, so it is sized by the figures it holds
# instead of stretching to 420px and letterboxing them. split is included on purpose: with the zone
# stretched, a 320px drawing in a 420px panel left 66-89px of air above the prose on four slides.
# R6 the section number and name share one 9..50px band, the number centred in the slot the
# separator closes, so the header reads as one line instead of three loose offsets.
# R-math keeps MathML on the deck's own font stack and at prose size inline, so an equation in a
# bullet sits on the text baseline instead of jumping to the browser's math-font metrics.
GEOMETRY_V2 = """
.section-separator{width:2.4px;height:45px}
.section-number{left:8px;top:9px;width:46px;height:41px;display:flex;align-items:center;
justify-content:center;line-height:1}
.section-name{left:70px;top:9px;height:41px;display:flex;align-items:center;line-height:1}
.slide{flex-direction:column;justify-content:center;gap:38px;padding:128px 32px 48px}
.slide.active,#deck-root.print-all .slide{display:flex}
.canvas-zone{position:static;left:auto;top:auto;width:100%;height:auto;flex:0 1 auto;max-height:420px;
min-height:0;gap:32px;align-items:stretch}
.canvas-zone[data-layout="stack"]{gap:24px;grid-template-rows:auto auto}
.visual-panel svg{height:auto;max-height:100%}
.visual-panel{display:flex;flex-direction:column;justify-content:center}
.prose-zone{position:static;left:auto;top:auto;width:100%;height:auto;flex:0 0 auto}
math{font-family:var(--font-sans);font-size:1em}
math[display="block"]{display:block;font-size:26px;margin:8px auto;text-align:center}
.math-block{display:flex;flex-direction:column;justify-content:center;gap:8px}
.math-caption{margin:0;text-align:center;font-size:var(--font-size-chart-label)}
@media print{.slide{display:flex}}
"""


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


def _section(slide: Slide, deck: Deck, page: int, active: bool) -> str:
    panels = "".join(f'<div class="visual-panel">{_fill_values(f, deck)}</div>' for f in slide.canvas)
    bullets = "".join(f"<li>{_bullet(b, deck.key_bold)}</li>" for b in slide.bullets)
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
    sections = "".join(_section(s, deck, i + 1, i == 0) for i, s in enumerate(slides))
    css = (ASSETS / "shell.css").read_text(encoding="utf-8")
    if deck.key_bold:
        css += KEY_CSS + "\n" + GEOMETRY_V2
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
