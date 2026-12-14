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
- Canvas items: `{"kind": "svg", "path": ...}`, `{"kind": "html", "html": ...}`, or `{"kind": "table", "columns": [...], "rows": [...]}` where a cell `{"value": key}` shows a computed value. `research-ppt-v4/2` adds `{"kind": "math", "tex": ..., "caption": ...}` for a display equation.
- A number on a slide is written as `<span data-value="key"></span>` (or a table value cell) and is filled from the source; never type the number into the snippet.
- Snippets are parsed (entities decoded) and rejected for blocked tags (`script`, `style`, `iframe`, `object`, `embed`, `link`, `meta`, `base`, `form`, `foreignObject`), any `on*` handler or `style` attribute, `javascript:`/`vbscript:`/`data:` values, URL attributes (`href`, `xlink:href`, `src`, ...) that are not a local `#fragment`, `url()` that is not `url(#...)`, plain-text network URLs and `@import`. The same parser check runs on the rendered slides (`inert` gate).
- `bullets`: 1-4 complete English sentences, shown below the figure in Light weight. `notes_ko`: Korean speaker notes, shown only in the Notes drawer.
- Key-phrase bold (`research-ppt-v4/2` only): mark a key phrase in a bullet as `**phrase**`. Per bullet at most 2 spans of 1-6 words each, and bold words fewer than half the bullet's words; at most 4 spans per slide. Markers must pair, must not nest, pad or be empty, must not touch a letter, digit or `_` outside the span, and two spans need words between them. Nothing may nest inside a rendered key span, and the token gate also reads each bullet and title without the tag breaks. The span renders as `<strong class="key">` (Helvetica Neue Bold over the Light body); titles, notes and canvas snippets stay bold-free. A `/1` manifest renders `**` literally and its output bytes are unchanged.

## TeX math (`research-ppt-v4/2` only, R-math)

Every equation, symbol, Greek letter, operator, subscript and superscript is authored in TeX. Unicode approximations (`λ`, `≤`, `₀`, `²`, the angstrom sign U+212B) and plain-text math (`lambda_I`, `10^-6`, `x0-hat`, `->`, `B=32`, `O*`) fail the `R-math` gate wherever a slide shows them, SVG `<text>` included. Unit symbols are typography, not mathematics: `Å` (U+00C5), `%` and `°` stay plain text.

- Inline `$...$` is allowed in bullets and in table headers and cells; `\$` is a literal dollar. Titles and `section.name` must stay plain prose, because the Stage 2 PPTX bridge fills those placeholders as plain text. Display math is the `{"kind": "math"}` canvas item, not `$$...$$`.
- `scripts/v4/mathml.py` converts TeX offline with the standard library alone: Greek macros, `_`/`^` (braced or single, combined through `msubsup`), `\frac`, `\sqrt`, `\hat`, `\bar`, `\tilde`, `\vec`, `\text{...}`, `\mathrm{...}`, `\,`/`\;`, `\le \ge \ne \approx \times \div \pm \to \leftarrow \cdot \propto \sim \infty \sum \prod \int \partial \nabla \ast \langle \rangle`, `\left`/`\right`, `\|`, `\AA`, `\%`, digits, letters and ASCII operators. Anything else — `\mathbf`, `\boldsymbol`, an unknown macro, an unclosed brace, a dangling `_` — raises and the build stops. The subset sits inside what `latex2mathml` accepts, because the Stage 2 PPTX route converts the same TeX string with latex2mathml and Word's `mathml2omml.xsl`; a test asserts both take the whole corpus.
- The output carries only `math, mrow, mi, mn, mo, msub, msup, msubsup, mover, munder, mfrac, msqrt, mtext, mspace` with only `display`, `accent`, `mathvariant="normal"` and `width`. Hand-written `<math` in an HTML snippet or an SVG file is refused, so the allowlist is a property of this converter's output and `R-math` re-checks every rendered subtree.
- Bold and math stay disjoint: a `**` pair that straddles a math span leaves an unpaired marker and is refused, and `**` inside `$...$` is refused too. Each math span counts as one word for the key-span caps and for the complete-sentence rule, so an equation mid-sentence reads as prose.
- `R-face` skips text inside `<math>`: once `\lambda_I` and `x_0` are MathML they are not snake_case code tokens. Written as prose they still fail both `R-face` and `R-math`. `\text{...}` is the exception: `<mtext>` is literal prose, so `R-face` and `R-math` read it like any other visible text and `$\text{CR-1584}$` fails. A `<math>` inside a key span is itself an `R-bold` violation, because the caps cannot see the words it hides.
- The exemption belongs to `/2` alone. A `/1` deck has no math path, so `verify` judges any `<math>` there as ordinary markup and its text as ordinary prose — the subtree is a hole in no gate.
- For a `/2` deck the receipt adds `equations`: one `{id, slide, tex_sha256}` per TeX string, canvas before prose, so Stage 2 can prove it rendered the same source.

## Adaptive spatial harmony (`research-ppt-v4/2` only, R1-R8)

`/1` places the zones at fixed offsets, which leaves a white seam under the section bar, a 16 px canvas-to-prose gap smaller than the 24 px gap between panels, and a short table pinned to the top of its panel. `GEOMETRY_V2` in `scripts/v4/render.py` is appended after `shell.css` for `/2` decks only and fixes all three.

| Rule | What it sets |
|---|---|
| R1 header seam | `.section-separator` is 2.4 px wide and 45 px tall, so it ends 4 px inside the title band and no white line survives DPR rounding |
| R2 outer margin | the slide pads `128px 32px 48px`: 24 px under the band, 32 px left and right, and the bullets end at least 18 px above the page number |
| R3 adaptive body | the slide is a flex column with a 38 px gap; the canvas takes the slack (`flex: 1 1 auto`, `max-height: 420px`) and the prose is sized by its own 1-4 bullets, so a slide is never cramped by bullets it does not carry |
| R4 balanced panels | the grid keeps `align-items: stretch` and each `.visual-panel` centres its own content. Centring the grid instead makes the track height indefinite, which drops `svg{height:100%}` back to the viewBox ratio and clips the figure (measured: 13.3 px off the top and bottom of a four-bullet slide) |
| R5 gate | `--browser-check` measures the rendered boxes (see below) |
| R6 header line | `.section-number` and `.section-name` share the 9..50 px band above the title band, vertically centred on it, and the number is centred in the 8..54 px slot the separator closes |
| R7 whitespace and aspect fit | `--browser-check` measures each figure against the whitespace contract in `evidence-treatments.md`: **R7-a** rejects a natural `W/H >= 2.2` in `split`, `split_60_40` or `algo_grid`, where a half panel halves the scale; **R7-b** rejects a rendered `<text>` below 12.5 px (computed `font-size` times the screen CTM scale, smallest run in the figure); **R7-c** rejects a padded `viewBox` (`getBBox()` ink below 0.78 of its width or 0.72 of its height) and a hollow container (a rect at least 90 units in both directions whose inner marks leave more than 45 percent of its height empty, counted as the union of their vertical spans). Measured on the W2 decks: a 602x420 chart in a split panel renders 14.4 px labels and fills its viewBox, while `boltz-ff` s04's 1228x420 pipeline in a 60 percent panel drops to 8.5 px and fails both R7-a and R7-b. **R7-d** measures the same ink against the panel the reader sees, in screen pixels, and rejects below 0.78 of its width or 0.70 of its height. R7-c alone passed a figure that fills its own `viewBox` inside a letterboxed panel (`boltz-mrr` s01 measured 0.33 of its panel height at 1280 px while passing R7-c), because a `viewBox` is the author's frame and only the panel can say how much of the slide the drawing reaches. `scripts/v4/verify.py` holds the thresholds, `r7_problems()` and `_panel_fill()`; `MEASURE_JS` in `scripts/build_v4.py` holds the measurement |
| R8 ink endpoints | The canvas zone no longer stretches: **every** layout takes `flex: 0 1 auto` (with `max-height: 420px` and `min-height: 0` still shrinking a dense slide), `stack` adds `grid-template-rows: auto auto`, and `svg{height:auto;max-height:100%}` lets a figure keep its authored height, so a short figure shrinks its row instead of letterboxing it. `split` is included on purpose: with the zone stretched, a ~320 px drawing centred in a 420 px panel left 66-89 px above the prose on four `msa-perturb` slides. **R8-a** then bounds what is left, ink to ink rather than box to box: at most 48 px between a stacked pair's drawings and 64 px from the last drawing down to the prose (a table or an equation counts as ink, so a tall empty element cannot hide in the gap). The drop from the title band to the first ink is **report-only** (`layout_notes()`, printed to stderr): shrinking a zone only re-centres the column, so a figure whose own aspect cannot fill a 16:9 slide keeps its drop whatever the CSS does, and closing it means redrawing the figure. Measured in-browser on `boltz-mrr`: s11's internal panel air fell 123 px to 12 px and its last-ink-to-prose 321 px to 228 px, while the 20 `split` slides did not move and s01's band-to-ink 164 px did not move at all |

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
| `R-face` | paths, commit hashes, ticket ids and code tokens in visible slide text (notes, provenance and rendered `<math>` excluded) |
| `R-math` | `/2` only: Unicode or plain-text math in visible slide text, and any MathML tag or attribute outside the allowlist |
| `offline` | any network URL in the output |
| `inert` | handlers, executable or external URLs, or blocked tags inside the slide stage |
| `parity` | `#deck-computed-values` or a DOM value that differs from the value recomputed from the SHA-checked source; rendered slide ids or order that differ from the stage's slides; a key or hook count that differs from what those slides expect, including a value missing from both |

Slide CSS comes only from `scripts/v4/shell.css` (plus the key-span rule and the `GEOMETRY_V2` block below, appended for `/2` decks so `/1` output stays byte-identical — a stored golden SHA in `tests/test_v4.py` holds `/1` to that); there is no per-slide CSS. The CSP allows only the shipped runtime by hash (`script-src 'sha256-...'`, no `unsafe-inline`), so an injected handler or `javascript:` URL is blocked by the browser even if a gate missed it. The `#deck-provenance` island records the manifest SHA, every source path and SHA, and which sources each slide uses.

## Approval binding

`full` accepts the approval only if `approved` is `true`, `stage` is `a2`, and `schema`, `deck_id`, `prototype_slide`, `manifest_sha256` and `sources` equal the current manifest, and the prototype re-rendered now hashes to the approved `output_sha256`. Output is byte-deterministic (no timestamps, sorted JSON), so any edit to the manifest, a source or the shared shell makes the approval stale; re-run `a2` and approve again. The full receipt records `approval_sha256`.

## Stage 2: the native PPTX (`research-ppt-v4/2` only)

`scripts/v4_to_pptx.py` turns the verified manifest into one editable PPTX. It is a bridge, not a second authoring path: nothing is re-decided here, and nothing is re-approved.

```
uv run --with lxml --with latex2mathml --with pydantic --with typer --with playwright python3 -B \
  scripts/v4_to_pptx.py --manifest <deck>/manifest.json --receipt <deck>/full/receipt.json \
  --out <out>/deck.pptx [--baseline <header-template.pptx>] [--contact-sheet <out>/sheet.png]
```

- **The gate.** It refuses to write unless `--receipt` is a Stage-1 `full` receipt whose `manifest_sha256` still matches and whose `equations` match the manifest's `(id, sha256(tex))` set exactly. A tampered TeX string, a dropped equation or an a2 receipt all stop the build, so a PPTX cannot carry a claim Stage 1 did not gate.
- **Geometry.** The header boxes are the `/2` CSS pixels times 0.75 (960x540 pt), so the separator still overlaps the title band and no seam survives. The title is 24 pt regular (22 pt past 64 characters), the Stage-1 size, so it stays on the one line the 42.75 pt band can show. The body band is 24..936 pt wide and 93..502 pt tall; the canvas takes the slack, the prose is sized by its own bullets, and each panel centres its own content, mirroring R1-R4. A stacked row has no floor of its own, exactly as `flex: 1 1 auto` has none, and a stacked figure row takes only the height its own `viewBox` aspect needs at body width (`_svg_aspect()`), with any slack centred in the band, mirroring R8's `grid-template-rows: auto`. A `wide` slot is left at full height on purpose: the picture is fitted `xMidYMid` inside it, so shrinking that slot would move nothing the reader sees.
- **Canvas mapping.** `svg` becomes one picture with the PNG as the image relationship and the SVG as the Office SVG extension, aligned by the figure's own `preserveAspectRatio`; `table` becomes a native table whose `{"value": key}` cells resolve to the pinned display string, with content-weighted columns, rows measured from the wrapped text and the font stepped down until the whole table fits its panel (PowerPoint grows a row its text overflows, so the estimate is the gate, not the frame); `math` becomes a native equation. Any other kind stops the build by name rather than being dropped.
- **Equations.** A display equation keeps `m:oMathPara` so it centres on its own line; an inline `$...$` span becomes one run (`mc:AlternateContent > mc:Choice > a14:m > m:oMath`) at the run's own size, because a maths paragraph mid-sentence would break the line. Both wrap a `mc:Fallback` run holding the MathML's Unicode text. Every math run states its own size and colour, so an equation in a navy table header is white like the words beside it. Every equation's exact LaTeX is appended to the speaker notes, once, idempotently.
- **R9 raster check.** Every figure PNG is captured on its own page (`new_page` per figure, closed after), because reusing one page's viewport raced the layout: one published figure rasterised as its own top-left quadrant tiled 2x2. `check_raster()` rejects a capture whose two halves match (mean 8-bit grey difference under 1.0 on both axes) both as each figure is taken and again over `ppt/slides/_rels/*.xml.rels` in the finished package, so a stale PNG cannot be swapped in later. Measured over the 29 published W2 figures: the tiled one scored 0.00/0.00 and the rest at least 5.43. Pillow is required, not optional: without it the build stops rather than publishing unchecked.
- **Publishing.** The deck, the contact sheet and `receipt.json` are written together at the end, from scratch, so a renderer that fails cannot leave a deck on disk with no receipt vouching for it.
- **What it does not prove.** `--contact-sheet` renders through LibreOffice (page images stitched with Pillow, because `magick montage` fails on a stock macOS install), and LibreOffice draws the fallback rather than Office Math, so it certifies layout only. The receipt beside the PPTX records `[native equation unverified]`; promoting that needs the PowerPoint round-trip in `references/tool-routing.md` (Route A/B). The vault baseline template is read, never written.

## Verification

- `python3 -B tests/test_v4_to_pptx.py` covers Stage 2: the header geometry and seam on every slide, the title's size step, the safe area and canvas-to-prose gap across all six layouts, one shape per declared slot, inline maths as a run in document order (and without `m:oMathPara`), display maths as a centred maths paragraph sized for its slot with its text fallback, an explicit size on every math run, bold key spans, pinned values and white bold headers in table cells, no column narrower than its longest word, one picture per figure with both relationships and both content types, Korean notes with one LaTeX line per equation (idempotent on rebuild), the three parity refusals, an unmappable canvas kind, a broken manifest exiting 2, a failed contact sheet publishing nothing, the receipt's hashes, the untouched baseline template, the stacked canvas allocator (intrinsic figure row, centred slack, equal rows when it cannot fit) and R9 (a tiled capture rejected, a drawn figure and a 1x1 stand-in passed). It replaces the SVG rasteriser with a fixed PNG, so it needs no browser, and skips when the vault header template is absent.
- `python3 -B -m unittest discover -s tests -p 'test_v4.py' -v` covers the six layouts, manifest boundaries, every R-* rule (pass and fail), parity tampering (including a value dropped from both island and DOM), active-content payloads on input and output, the CSP hash, every wrong JSON type at every manifest node, omitted slides, stage approval, preserved outputs on a rejected rebuild or a failed publish, determinism, the `/1` golden bytes, the R1-R6 geometry gate (unit cases plus one real headless run over `split`, `stack`, `dense_table` and `wide` with 1-4 bullets), the R7 whitespace and aspect gate (unit cases for each of a/b/c/d plus one real headless run rejecting a 1228x420 figure in `split_60_40`), the R8-a ink endpoints and the report-only band note, and R-math (the TeX subset and its refusals, inline and display math through every gate, bold-math disjointness, the Unicode and plain-text bans against a false-positive corpus, tampered MathML, the equation digests, and one real headless run of a deck carrying inline and display math).
- Open the deck in a real browser before delivery (`--browser-check`, or a manual look at desktop and 375 px widths); a static pass is not an observation.

## Gate design rules (S1-S6)

Six rules the published W2 decks taught, each with the failure that bought it. They bind any new gate in this pipeline.

- **S1 — a gate's denominator must be the container the reader sees.** R7-c measured ink against the author's `viewBox`, so a fix that cropped the `viewBox` doubled the on-screen air and still passed: `boltz-mrr` s01 went from 0.77 to 0.33 of its panel height while its R7-c number improved. Any new whitespace rule states which box it divides by, and that box is the rendered one. (This is also why R7-d exists beside R7-c rather than replacing it: the two together say whether the air is inside the drawing or around it.)
- **S2 — a generated raster is unverified until it is compared with its source.** A tiled PNG shipped in a published deck and every gate passed it, because nothing looked at the pixels. R9 is the mechanical form of that comparison; it needs no browser, so there is no excuse to skip it.
- **S3 — an absolute threshold in author units can be escaped by scaling.** R7-c's hollow-container test ignores any rect under 90 units, so shrinking a box below that floor hides it; re-measured at a floor of 40, the same figures showed 49-61 percent dead air. The relative form (a box at least 40 units wide and 0.08 of the figure's own `viewBox` height) is collected beside the gated one and reported by `layout_notes()`; enforcing it is Scope B's.
- **S4 — every stage records its own point scale, coordinate system and role sizes in its receipt.** Stage 1 renders at 1280 px and Stage 2 at 960 pt (x0.75), and the two were allowed to drift apart unnoticed.
  - **UD2 (decided).** The drift is not a defect to average away: the HTML deck is the **review medium** (body text lands near 13.0 pt effective) and the PPTX is the **deliverable** (body 20 pt, the skill's floor). A gate that forced them equal would shrink the deliverable below the floor or blow up the review page. Unifying the table and typography treatment across the two is Scope B.
- **S5 — merged into S1.**
- **S6 — a gate is not trusted until it has been run against a known-bad fixture.** R7 shipped with unit fixtures but no slide-level negative case, which is the direct reason s01 passed. Every rule added here carries both a passing and a failing case in `tests/`, and the failing one is drawn from a real measured defect where one exists.
