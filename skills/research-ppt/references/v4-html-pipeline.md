# v4 HTML/SVG deck pipeline

An offline, single-file HTML deck on a fixed 1280×720 stage, built from a JSON manifest with the Python standard library. It sits beside the editable-PPTX route and does not replace it: use it when the deliverable is a browser deck (review, screen share, print to PDF), and keep the PPTX route, its template and its 20 pt prose floor for every editable-PPTX request.

## Command

```
python3 -B scripts/build_v4.py --manifest <deck>/manifest.json --out-dir <out> --stage a2|full \
    [--approval <approval.json>] [--browser-check]
```

- `a2` renders only the prototype slide (`prototype`, default the first slide) and writes `deck.html` + `receipt.json`.
- `full` renders every slide. It needs `--approval`: the a2 `receipt.json` copied with `"approved": true` added after a person has looked at the prototype. `--approval` with `a2` is rejected.
- `--browser-check` opens the written deck in headless Chromium (Playwright; falls back to an installed Chrome) and clicks Prev, Next, the slide select, Notes and Print All. A console error, page error, non-file request or wrong counter fails the build.
- Exit 0 on success. Exit 2 when the manifest (including a wrong JSON shape), any gate, the browser check or the approval is rejected, or on output I/O failure. Both files are built in a private `.stage-*` folder inside `<out>` and published together only after every check passes; on validation/browser rejection, or when a backup/install failure rolls back cleanly, the existing `deck.html` + `receipt.json` pair stays unchanged. If a restore step itself fails (partial rollback) or the process is killed mid-swap, un-restored originals remain preserved in the named `.stage-*/previous` folder and `receipt.json`'s `output_sha256` exposes any `deck.html`/`receipt.json` mismatch.

Write `<out>` under the task workspace (`$TMPDIR`), never inside the vault or under `Research/`.

## Manifest (`schema: research-ppt-v4/1` or `research-ppt-v4/2`)

| Field | Rule |
|---|---|
| `deck_id`, `title` | id matches `[a-z][a-z0-9_-]{0,31}` |
| `sources.<id>` | `{path, sha256}`; JSON file inside the manifest folder; bytes must match `sha256` |
| `values.<key>` | `{source, pointer, format, unit}`; RFC 6901 pointer to a scalar, Python `format()` spec |
| `slides[]` | `id`, `title`, `layout`, `section {number, name}`, `canvas[]`, `bullets[]`, `notes_ko` |
| `prototype` | optional slide id for the a2 stage |

- Layouts and canvas slots: `wide` 1, `split` 2, `split_60_40` 2, `stack` 2, `dense_table` 1 (table only), `algo_grid` 2.
- Canvas items: `{"kind": "svg", "path": ...}`, `{"kind": "html", "html": ...}`, or `{"kind": "table", "columns": [...], "rows": [...]}` where a cell `{"value": key}` shows a computed value.
- A number on a slide is written as `<span data-value="key"></span>` (or a table value cell) and is filled from the source; never type the number into the snippet.
- Snippets are parsed (entities decoded) and rejected for blocked tags (`script`, `style`, `iframe`, `object`, `embed`, `link`, `meta`, `base`, `form`, `foreignObject`), any `on*` handler or `style` attribute, `javascript:`/`vbscript:`/`data:` values, URL attributes (`href`, `xlink:href`, `src`, ...) that are not a local `#fragment`, `url()` that is not `url(#...)`, plain-text network URLs and `@import`. The same parser check runs on the rendered slides (`inert` gate).
- `bullets`: 1-4 complete English sentences, shown below the figure in Light weight. `notes_ko`: Korean speaker notes, shown only in the Notes drawer.
- Key-phrase bold (`research-ppt-v4/2` only): mark a key phrase in a bullet as `**phrase**`. Per bullet at most 2 spans of 1-6 words each, and bold words fewer than half the bullet's words; at most 4 spans per slide. Markers must pair, must not nest, pad or be empty, must not touch a letter, digit or `_` outside the span, and two spans need words between them. Nothing may nest inside a rendered key span, and the token gate also reads each bullet and title without the tag breaks. The span renders as `<strong class="key">` (Helvetica Neue Bold over the Light body); titles, notes and canvas snippets stay bold-free. A `/1` manifest renders `**` literally and its output bytes are unchanged.

## Adaptive spatial harmony (`research-ppt-v4/2` only, R1-R5)

`/1` places the zones at fixed offsets, which leaves a white seam under the section bar, a 16 px canvas-to-prose gap smaller than the 24 px gap between panels, and a short table pinned to the top of its panel. `GEOMETRY_V2` in `scripts/v4/render.py` is appended after `shell.css` for `/2` decks only and fixes all three.

| Rule | What it sets |
|---|---|
| R1 header seam | `.section-separator` is 2.4 px wide and 45 px tall, so it ends 4 px inside the title band and no white line survives DPR rounding |
| R2 outer margin | the slide pads `128px 32px 48px`: 24 px under the band, 32 px left and right, and the bullets end at least 18 px above the page number |
| R3 adaptive body | the slide is a flex column with a 38 px gap; the canvas takes the slack (`flex: 1 1 auto`, `max-height: 420px`) and the prose is sized by its own 1-4 bullets, so a slide is never cramped by bullets it does not carry |
| R4 balanced panels | the grid keeps `align-items: stretch` and each `.visual-panel` centres its own content. Centring the grid instead makes the track height indefinite, which drops `svg{height:100%}` back to the viewBox ratio and clips the figure (measured: 13.3 px off the top and bottom of a four-bullet slide) |
| R5 gate | `--browser-check` measures the rendered boxes (see below) |
| R6 header line | `.section-number` and `.section-name` share the 9..50 px band above the title band, vertically centred on it, and the number is centred in the 8..54 px slot the separator closes |

Gap ladder, smallest to largest: line 6 px < bullet 6 px < panel 24-32 px < zone 38 px. `stack` uses a 24 px panel gap (two full-width rows), and `dense_table` uses `flex: 0 1 auto` so a short table keeps its 32 px gap to the prose and the leftover height is split evenly above and below instead of stretching the table's panel.

Because `#deck-root.print-all .slide` and `@media print .slide` set `display` at a specificity that outranks `.slide.active`, the block repeats `display: flex` for all three; otherwise the exported PDF would silently fall back to the `/1` layout (measured: canvas-to-prose 0 px).

With `--browser-check`, a `/2` deck is also measured in print-all mode, where every slide is laid out exactly as on screen. Each slide must satisfy: separator bottom at or below the band top + 1; band to canvas >= 24 px; canvas to prose >= 36 px; left and right outer margins within 2 px of each other; title not clipped by its band; for `split`, `split_60_40` and `algo_grid` a panel gap >= 28 px and the two panels' content centres within 12 px; for `stack` a panel gap >= 20 px; no figure extending past its panel; the header number and name centred on the same line and the number centred in its slot; bullets ending >= 16 px above the page number; and, when a sparse slide floats (margins above and below summing to 60 px or more), those margins within 24 px of each other. Any failure rejects the build.

The gate also measures **ink**, not just boxes: for an SVG it takes `getBBox()` through the screen CTM, so empty space built into a figure's `viewBox` counts as margin. The leftmost and rightmost drawn content on a slide must sit within 12 px of the same distance from the two slide edges. A figure should therefore draw to its `viewBox` edges; a left gutter inside the figure reads as a wider left margin even though the CSS boxes are exactly symmetric.

## Gates (all must PASS; recorded in `receipt.checks`)

| Gate | Rejects |
|---|---|
| `R-font` | any family other than the `"Helvetica Neue"` stack |
| `R-header` | missing title; 0 or more than 4 bullets; a bullet that is not a sentence |
| `R-size` | tokens below body 17.33 px, chart label 14.67 px, dense table 15 px; any text below 14.67 px |
| `R-bold` | `<b>`, `<strong>`, weight 600+; in a `/2` deck only a `<strong class="key">` directly in a bullet within the caps above, and the one rule `.prose-zone li strong.key{font-weight:700}` |
| `R-box` | card/callout/box classes, inline borders or backgrounds, filled and outlined SVG rects, box-shadow |
| `R-face` | paths, commit hashes, ticket ids and code tokens in visible slide text (notes and provenance excluded) |
| `offline` | any network URL in the output |
| `inert` | handlers, executable or external URLs, or blocked tags inside the slide stage |
| `parity` | `#deck-computed-values` or a DOM value that differs from the value recomputed from the SHA-checked source; rendered slide ids or order that differ from the stage's slides; a key or hook count that differs from what those slides expect, including a value missing from both |

Slide CSS comes only from `scripts/v4/shell.css` (plus the key-span rule and the `GEOMETRY_V2` block below, appended for `/2` decks so `/1` output stays byte-identical — a stored golden SHA in `tests/test_v4.py` holds `/1` to that); there is no per-slide CSS. The CSP allows only the shipped runtime by hash (`script-src 'sha256-...'`, no `unsafe-inline`), so an injected handler or `javascript:` URL is blocked by the browser even if a gate missed it. The `#deck-provenance` island records the manifest SHA, every source path and SHA, and which sources each slide uses.

## Approval binding

`full` accepts the approval only if `approved` is `true`, `stage` is `a2`, and `schema`, `deck_id`, `prototype_slide`, `manifest_sha256` and `sources` equal the current manifest, and the prototype re-rendered now hashes to the approved `output_sha256`. Output is byte-deterministic (no timestamps, sorted JSON), so any edit to the manifest, a source or the shared shell makes the approval stale; re-run `a2` and approve again. The full receipt records `approval_sha256`.

## Verification

- `python3 -B -m unittest discover -s tests -p 'test_v4.py' -v` covers the six layouts, manifest boundaries, every R-* rule (pass and fail), parity tampering (including a value dropped from both island and DOM), active-content payloads on input and output, the CSP hash, every wrong JSON type at every manifest node, omitted slides, stage approval, preserved outputs on a rejected rebuild or a failed publish, determinism, the `/1` golden bytes, and the R1-R5 geometry gate (unit cases plus one real headless run over `split`, `stack`, `dense_table` and `wide` with 1-4 bullets).
- Open the deck in a real browser before delivery (`--browser-check`, or a manual look at desktop and 375 px widths); a static pass is not an observation.
