# v4 HTML/SVG deck pipeline

An offline, single-file HTML deck on a fixed 1280×720 stage, built from a JSON manifest with the Python standard library, and a bridge that turns the same manifest into a native PPTX. `research-ppt-v4/3` is the default for every new deck. `/1` and `/2` exist to rebuild published decks. Without charts or bullet `ref`s their HTML stays byte-identical. A `/2` deck that uses them picks up the shared default chart colours, markers and font, and its `ref`s move from visible text to `data-ref` attributes. Where a section below names only `/2`, the text says whether `/3` shares it.

## v4/3: the editorial default

A manifest with `"schema": "research-ppt-v4/3"` has one look. Its colours, sizes and gaps come from `theme/design_tokens.json`, and both the HTML stylesheet and the PPTX layout read that file.

### Decisions behind the look

| | Decision | What it means on a slide |
|---|---|---|
| A1 | Editorial header, no band | a 13 pt bold section kicker, a 28 pt bold statement title, then a thin rule in blue, teal and grey |
| A2 | Three chromatic roles and neutrals | blue `#1F5FBF`, teal `#00917F` (text `#00695E`) and warm `#D2600F` (text `#A8480A`); navy `#14294B` is structural; the rest are neutrals. More chart series get markers and dashes, not new colours |
| A3 | Titles are never shrunk | one line by default, two at most; a third line fails the build |
| A4 | Banned words are judged only in authored text | `theme/policy.json` lists them. They are looked for in titles, bullets, tables, captions, frame text and SVG text. A one-word math symbol and the inside of a source PNG are exempt |

### Invariants

| | Invariant | Held by |
|---|---|---|
| I1 | **Renaming an internal key changes nothing a reader sees.** The build renders the deck again with every slide, value, source, reference and asset id renamed, and compares the visible text | `id_invariance` in `receipt.checks`, at both stages |
| I2 | **Figures come first.** `visual_contract: 1` is always on, so the audit's hard limits stop the build. Writing the key is optional; any other value is refused | the audit |
| I3 | **No code and no internal word is shown.** `R-face` finds paths, hashes, ticket ids and code tokens by their shape, and leaves names such as CIFAR-10 and ratios such as 2.48/3.11 alone. `R-id` finds this deck's own keys. `R-policy` finds banned words and the placeholders `[FILL]`, `TODO` and `TBD`; a placeholder is never exempt, not even inside math. In the PPTX, `R-bold` allows bold throughout only in titles and headings and in a short, larger first line that heads its shape | `R-face`, `R-id`, `R-policy`, `R-bold` |
| I4 | **The tokens are the only source of the look.** `scripts/v4/shell_v3.css` must equal what `scripts/v4/theme.py` generates, byte for byte | `R-token` |
| I5 | **Nothing is too small or too long.** Picture text is at least 9.375 pt as placed (`placed_text_pt`) and a title has at most two lines | `--browser-check`, and again `--check-only` |

To keep a picture below the I5 floor on purpose, give the slide `"exempt": [{"rule": "placed_text_pt", "reason": "..."}]`. Text that cannot be measured (`null`: a PNG source, or labels that are outlines or pixels) only warns, so look at the compare sheet. Without `--browser-check` neither half of I5 is measured at Stage 1.

### Display text and internal keys

The loader types every string as one or the other, `DisplayText` or `InternalKey` in `scripts/v4/model.py`. Titles, bullets, captions, section names and frame text are display text. Ids, value keys, source ids and `ref` targets are internal keys: they may appear in attributes such as `data-ref` and in the receipt, and never as text. When `R-id` fires, reword the text or rename the key.

### Slides without a canvas

`cover`, `section` and `conclusion` stand alone: `canvas` and `bullets` may be left out. Their own fields are plain prose; `$` and `**` are refused there.

| Layout | Fields beside `title` and `section` | Shows |
|---|---|---|
| `cover` | `subtitle`, `meta` | the section name as a kicker, a 38 pt title, the subtitle at 20 pt and `meta` at 13 pt |
| `section` | `lead` | the section number at 72 pt, a 34 pt title and one lead sentence, on the surface tint |
| `conclusion` | `supported[]`, `limits[]`, `next_decision` | what the evidence supports beside its limits, then the next decision in a strip |

### Sizes

Body 20 pt, table 14 pt, display equation 28 pt, caption 13 pt. The HTML stage shows the same sizes as the PPTX (1 pt is 1.333 px), except that it sets a `dense_table` at 12 pt. The PPTX starts every table at 14 pt and steps down only as far as the table floor. Two texts are set at 13 pt on purpose and held to that floor in the PPTX whatever their length: `cover-meta` and `v3-math-caption`. All other PPTX prose keeps the 20 pt floor.

A display equation stands on a soft strip: surface tint `#F4F6F9` behind one 3 pt teal edge at the left, and no outline. Tables have rules between rows and no filled header.

### Where a figure fits

Measured in a browser on `/3` with a one-line title and one short bullet:

| Layout | Picture `W/H` that passed | Nearest that failed | Chart (640x360) |
|---|---|---|---|
| `focus` | 1.10 to 1.95 | 1.05, 2.0 | fits |
| `split` | 1.0 to 2.2, the widest tried | 0.9 | fits |
| `wide` | 2.1 to 4.5, the widest tried | 1.9 | fails |
| `split_60_40`, `stack` | not measured | - | fails |

A second title line or more bullets leave less height, so the range moves toward wider pictures.

## Command

```
python3 -B scripts/build_v4.py --manifest <deck>/manifest.json --out-dir <out> --stage a2|full \
    [--approval <approval.json>] [--browser-check] [--contact-sheet <sheet.png>]
```

- `a2` renders only the prototype slide (`prototype`, default the first slide) and writes `deck.html` + `receipt.json`.
- `full` renders every slide. It needs `--approval`: the a2 `receipt.json` copied with `"approved": true` added after someone has looked at the prototype. `SKILL.md` says when that is the user and when it is the agent; extra keys such as `approved_by` are ignored. `--approval` with `a2` is rejected.
- `--browser-check` opens the written deck in headless Chromium (Playwright; falls back to an installed Chrome) and clicks Prev, Next, the slide select, Notes and Print All. A console error, page error, non-file request or wrong counter fails the build. A PPTX can only be built from a `full` receipt made with this flag.
- `--contact-sheet` (a2 or full) also writes one PNG of every built slide, 1280×720 each, three to a row, and records `contact_sheet_sha256` in the receipt. It needs `playwright` and `pillow`; without the flag neither is imported. Together with `--browser-check` it uses the same browser run.
- Exit 0 on success. Exit 2 when the manifest (including a wrong JSON shape), any gate, the browser check or the approval is rejected, or on output I/O failure. No output may be, or be linked to, the manifest, a source, an SVG figure, the approval or another output. All outputs are built in a private `.stage-*` folder inside `<out>` and published together only after every check passes; on validation/browser rejection, or when a backup/install failure rolls back cleanly, the existing outputs stay unchanged. If a restore step itself fails (partial rollback) or the process is killed mid-swap, un-restored originals remain preserved in the named `.stage-*/previous` folder and `receipt.json`'s `output_sha256` exposes any `deck.html`/`receipt.json` mismatch.

Write drafts, a2 rounds and test builds under the task workspace (`$TMPDIR`). Write the approved deck to the folder the user named, or else to the default output folder in `SKILL.md`; either may be inside the vault. Never write under `Research/`, and never create a scratch folder inside the vault.

## Manifest

`schema` is `research-ppt-v4/3` for a new deck; `research-ppt-v4/1` and `research-ppt-v4/2` load for a rebuild. Everything this section and the next two say of `/2` also holds for `/3`, unless they say otherwise.

| Field | Rule |
|---|---|
| `deck_id`, `title` | id matches `[a-z][a-z0-9_-]{0,31}` |
| `sources.<id>` | `{path, sha256}`; JSON file inside the manifest folder; bytes must match `sha256` |
| `values.<key>` | `{source, pointer, format, unit}`; RFC 6901 pointer to a scalar, Python `format()` spec |
| `slides[]` | `id`, `title`, `layout`, `section {number, name}`, `canvas[]`, `bullets[]`, `notes_ko` |
| `prototype` | optional slide id for the a2 stage |

- Layouts and canvas slots: `wide` 1, `split` 2, `split_60_40` 2, `stack` 2, `dense_table` 1 (table only), `algo_grid` 2. `focus` 1 (in `/2` it needs `"visual_contract": 1`). `cover`, `section` and `conclusion` 0, `/3` only.
- Canvas items: `{"kind": "svg", "path": ...}`, `{"kind": "html", "html": ...}`, or `{"kind": "table", "columns": [...], "rows": [...]}` where a cell `{"value": key}` shows a computed value. `/2` and `/3` add `{"kind": "math", "tex": ..., "caption": ...}` for a display equation, and `image` and `chart` (see "Pictures, charts and focus slides").
- A number on a slide is written as `<span data-value="key"></span>` (or a table value cell) and is filled from the source; never type the number into the snippet.
- An SVG figure is the exception: it cannot carry a `data-value` hook, and one that does is refused at load in both schemas. Put a number that needs a pinned source in a `chart` or in a table cell, `{"value": key}`. A number typed directly into the SVG is accepted, but nothing checks it against a source.
- Table headers and cells are read the same way in the HTML and the PPTX. `**` stays literal, so a significance mark such as `0.01**` is safe. In `/2`, `$...$` is math and `\$` is a dollar sign.
- A `kind: html` item renders in the HTML deck but has no native PPTX form, so do not use one in a deck that will become a PPTX.
- Snippets are parsed (entities decoded) and rejected for blocked tags (`script`, `style`, `iframe`, `object`, `embed`, `link`, `meta`, `base`, `form`, `foreignObject`), any `on*` handler or `style` attribute, `javascript:`/`vbscript:`/`data:` values, URL attributes (`href`, `xlink:href`, `src`, ...) that are not a local `#fragment`, `url()` that is not `url(#...)`, plain-text network URLs and `@import`. The same parser check runs on the rendered slides (`inert` gate).
- `bullets`: 1-4 complete English sentences, shown below the figure in Light weight. A `focus` slide shows them beside the figure and also takes English phrases without a full stop. In `/2` a bullet may be `{"text": ..., "ref": ...}`. `notes_ko`: Korean speaker notes, shown only in the Notes drawer.
- Key-phrase bold (`/2` and `/3`): mark a key phrase in a bullet as `**phrase**`. Per bullet at most 2 spans of 1-6 words each, and bold words fewer than half the bullet's words; at most 4 spans per slide. Markers must pair, must not nest, pad or be empty, must not touch a letter, digit or `_` outside the span, and two spans need words between them. Nothing may nest inside a rendered key span, and the token gate also reads each bullet and title without the tag breaks. The span renders as `<strong class="key">` (Helvetica Neue Bold over the Light body); titles, notes and canvas snippets stay bold-free. A `/1` manifest renders `**` literally and its output bytes are unchanged.

## Pictures, charts and focus slides (`/2` and `/3`)

Each feature is used by naming it. `/3` has one stylesheet for all of them. In `/2`, only a slide with a `focus` layout, an `image`, a `chart` or a bullet `ref` brings in `shell_v2_ext.css`, so every other `/1` and `/2` deck keeps its exact HTML bytes and `output_sha256`.

### `kind: "image"`

`{"kind": "image", "path": "assets/fig2.png", "recipe": "assets/fig2.json", "alt": "..."}`, with optional `value_refs` (below). `prepare_image.py` writes both files; its header shows the command.

- **What the recipe holds:** `source_id`, `figure_ref`, `license`, `scope` (`internal` or `external`), the source and PNG hashes and the transforms; for a PDF also the page, `bbox_pt`, `dpi` and the smallest text found. `source_id` must be a public name such as a DOI, not a local path.
- **Load checks:** an undamaged 8-bit PNG, at most 4096 px a side and 12 MB, with no `tEXt`, `zTXt`, `iTXt`, `eXIf`, `iCCP` or unknown chunk, whose hash and size match the recipe. Core transforms are `crop`, `aspect_downscale` and `lossless_png`; `--png` recipes may also declare provenance-tracked presentation-clarity adaptations (`annotate`, `highlight`, `recompose`, `relabel`, `mask_clutter`) with an optional non-empty `adaptation_note` (refused on `--pdf` or without an adaptation transform). Data-altering transforms (`ai_generate`, `upscale`, `sharpen`, `color_adjust`, `inpaint`, etc.) remain rejected. This proves the PNG matches its recipe, not that the recipe tells the truth about the source.
- **Pinned:** the PNG and its recipe (`recipe_sha256`) both join `assets` in the full receipt, so changing either one means building Stage 1 again.
- **Inlined:** the rendered stage may hold `data:image/png;base64,` only for bytes whose SHA-256 belongs to one of the deck's pictures. Every other `data:` URL is refused, and authored HTML and SVG may not use one at all.
- **Resolution** is measured on the picture as placed, not on its panel: below 120 PPI fails, 120 to 150 warns. A picture that fills the figure column of a `/2` focus slide needs 962 px for 120 PPI and 1203 px for 150; the `/3` column is slightly narrower. Stage 1 measures it only with `--browser-check`, which Stage 2 requires; without the flag the build says so on stderr and passes.
- **Text size:** `placed_text_pt` estimates the smallest text in the picture as placed. Below 9.375 pt `/2` warns and `/3` fails, unless the slide exempts it with a reason. It is `null`, with a warning, for a PNG source or for labels that are outlines or pixels: look at the compare sheet.
- **Credit is not shown for you.** The licence and scope reach the Stage 2 receipt only. Write the citation in the notes, and on the slide where readers need it; no gate stops an `internal` picture in a deck that goes outside.

### `kind: "chart"`

`{"kind": "chart", "chart_type": "dot", "title": "...", "unit": "%", "series": [{"name": "A", "points": [{"label": "x", "key": "a_x"}]}]}`, with optional `x_label`, `y_label`, `note` and a series `color`. There is one value axis.

- **Every number comes from `values`** by its key; a typed number is refused (`allow_literals` is off for decks). A point with `"value": "not reported"` shows as missing, and a line breaks there. `parity` draws the chart again from the values and compares the bytes.
- **`bar`** starts at zero, for amounts. **`dot`** is for comparing close values. **`line`** is for an ordered axis; it prints no values, and marks that lie close together can cover each other, so prefer `dot` when the lines nearly meet.
- **Values are printed beside all marks or none.** When one would not fit, the chart leaves all of them out without saying so. Split the chart, or give the exact numbers in the bullets.
- **The drawing is always 640x360.** It fits `focus` and `split`. In `wide`, `stack` and the right panel of `split_60_40` it fails R7.

### `focus` and bullet references

The canvas takes 65 percent of the width and the prose 35 percent, 32 px apart, both centred on the same line. In the PPTX the prose is the shape `v4-aside`, at 20 pt and 24 pt from the figure. In `/3` that column runs from 621.6 to 924 pt.

- **Length:** the PPTX column limits characters, not words. Aim for 50 characters and at most 8 words per bullet. In 300 trials with four bullets that each carry a reference, 99 percent fitted at 50-54 characters but only 51 percent at 60-64; by words it was 98 percent at 8, 83 at 9, 44 at 10 and none at 12. The rest fail as `R-fit`, depending on where the lines break. Those trials were on `/2`, when the reference was still printed in front of the bullet; `/3` was not measured again, so read them as a guide. Fewer bullets leave more room. `--check-only` tells before Stage 1.
- **`ref`** names `panel-1`, `panel-2` or the `id` of a visible element in one of the slide's SVG figures. It is metadata: the list item carries it as `data-ref`, and neither the HTML nor the PPTX prints it. An unknown name is refused when the manifest loads. To point the reader at a figure, say in the bullet what it shows or where it stands, such as "the left panel".
- **Sentences:** the full-stop rule is lifted only for `focus` under `visual_contract: 1`. A bullet still may not be empty or Korean.

### The audit

`scripts/v4/audit.py` measures every slide, at a2 as well as full, because fixing a later slide after approval would change the manifest and void it. Every `/2` and `/3` build prints the findings to stderr. A FAIL exits 2 and writes nothing. FAIL needs `"visual_contract": 1`, which `/3` always has, except for `broken_ref`. In `/2` a misspelt `visual_contract` key is not refused: the only sign is `visual_contract not applied` on stderr, so look for that line. (A deck with a `focus` slide does stop, because `focus` needs the contract.) The report goes to `receipt["audit"]`, outside `checks`, always for `/3`, and for `/2` only when the deck uses a feature of this section.

| Rule | | Warns | Fails under the contract |
|---|---|---|---|
| `prose_words` | a | over 36 words in the bullets | over 55 |
| `max_bullet_words` | a | over 14 words in one bullet | over 22 |
| `total_words` | a | over 110 words, figure and table text included | - |
| `ref_coverage` | b | a `result` slide has a bullet without a reference | - |
| `broken_ref` | b | - | always, contract or not; loading the manifest already refuses it |
| `duplicate_ratio` | c | half or more of a table's value keys are also in the slide's figure | the same |
| `duplicate_unmeasured` | c | a table with `value` cells stands beside an SVG or picture that lists no `value_refs` | - |
| `table_ratio` | c | over 0.35 of the deck's slides hold a table | - |
| `visual_ratio` | c | under 0.60 of content slides hold a figure, chart or picture (when `content_slides >= 3`; excludes `cover`, `section`, `conclusion`) | - |
| `section_topic` | - | a numbered section is split across non-contiguous slides or mixes distinct top-level topic prefixes (before `:`) | - |
| `result_visual` | c | a `result` slide has no figure, chart or picture | the same |
| `diagram` | d | a `method` or `concept` slide has none | - |
| `boxes_only` | d | an `overview`, `method` or `concept` figure is only rects, lines and text | - |

- `role` on a slide is optional: `overview`, `claim_dag`, `method`, `concept`, `result`, `limit` or `takeaway`. Without it the role rules stay silent.
- `value_refs` on an SVG or a picture lists the value keys it shows. Nothing checks the list against the drawing.
- To keep a finding on purpose, give the slide `"exempt": [{"rule": "...", "reason": "..."}]`, or `table_reason` for the two duplicate rules. The receipt then keeps it as `exempt` with the reason. Loading the manifest refuses a rule name that is misspelt or cannot be exempted, and lists the ones that can: the rules of this table and `placed_text_pt`, which only `/3` acts on. `broken_ref`, `table_ratio`, `visual_ratio` and `section_topic` cannot.

## TeX math (`/2` and `/3`, R-math)

Every equation, symbol, Greek letter, operator, subscript and superscript is authored in TeX. Unicode approximations (`λ`, `≤`, `₀`, `²`, the angstrom sign U+212B) and plain-text math (`lambda_I`, `10^-6`, `x0-hat`, `->`, `B=32`, `O*`) fail the `R-math` gate wherever a slide shows them, SVG `<text>` included. Unit symbols are typography, not mathematics: `Å` (U+00C5), `%` and `°` stay plain text.

- Inline `$...$` is allowed in bullets and in table headers and cells; `\$` is a literal dollar. Titles and `section.name` must stay plain prose, because the Stage 2 PPTX bridge fills those placeholders as plain text. Display math is the `{"kind": "math"}` canvas item, not `$$...$$`.
- `scripts/v4/mathml.py` converts TeX offline with the standard library alone: Greek macros, `_`/`^` (braced or single, combined through `msubsup`), `\frac`, `\sqrt`, `\hat`, `\bar`, `\tilde`, `\vec`, `\text{...}`, `\mathrm{...}`, `\,`/`\;`, `\le \ge \ne \approx \times \div \pm \to \leftarrow \cdot \propto \sim \infty \sum \prod \int \partial \nabla \ast \langle \rangle`, `\left`/`\right`, `\|`, `\AA`, `\%`, digits, letters and ASCII operators. Anything else — `\mathbf`, `\boldsymbol`, an unknown macro, an unclosed brace, a dangling `_` — raises and the build stops. The subset sits inside what `latex2mathml` accepts, because the Stage 2 PPTX route converts the same TeX string with latex2mathml and Word's `mathml2omml.xsl`; a test asserts both take the whole corpus.
- The output carries only `math, mrow, mi, mn, mo, msub, msup, msubsup, mover, munder, mfrac, msqrt, mtext, mspace` with only `display`, `accent`, `mathvariant="normal"` and `width`. Hand-written `<math` in an HTML snippet or an SVG file is refused, so the allowlist is a property of this converter's output and `R-math` re-checks every rendered subtree.
- Bold and math stay disjoint: a `**` pair that straddles a math span leaves an unpaired marker and is refused, and `**` inside `$...$` is refused too. Each math span counts as one word for the key-span caps and for the complete-sentence rule, so an equation mid-sentence reads as prose.
- `R-face` skips text inside `<math>`: once `\lambda_I` and `x_0` are MathML they are not snake_case code tokens. Written as prose they still fail both `R-face` and `R-math`. `\text{...}` is the exception: `<mtext>` is literal prose, so `R-face` and `R-math` read it like any other visible text and `$\text{CR-1584}$` fails. A `<math>` inside a key span is itself an `R-bold` violation, because the caps cannot see the words it hides.
- The exemption does not reach `/1`. A `/1` deck has no math path, so `verify` judges any `<math>` there as ordinary markup and its text as ordinary prose — the subtree is a hole in no gate.
- For a `/2` or `/3` deck the receipt adds `equations`: one `{id, slide, tex_sha256}` per TeX string, canvas before prose, so Stage 2 can prove it rendered the same source.

## Adaptive spatial harmony (R1-R8)

The R1-R6 pixel values describe the `/2` look. `/3` takes its own from the tokens: no band and no seam, 48 px side margins, 21.3 px from the accent rule to the body, 32 px from the canvas to the prose, and the panel gaps of `/2`. R7 and R8 apply to both. `--browser-check` measures a `/3` deck with these numbers and also refuses a third title line, content that runs past the slide, and text, a table or an equation that is cut off. Text that leaves its own SVG `viewBox` is not caught.

`/1` places the zones at fixed offsets, which leaves a white seam under the section bar, a 16 px canvas-to-prose gap smaller than the 24 px gap between panels, and a short table pinned to the top of its panel. `/2` decks use their own stylesheet, `scripts/v4/shell_v2.css`, which fixes all three.

| Rule | What it sets |
|---|---|
| R1 header seam | `.section-separator` is 2.4 px wide and 45 px tall, so it ends 4 px inside the title band and no white line survives DPR rounding |
| R2 outer margin | the slide pads `128px 32px 48px`: 24 px under the band, 32 px left and right, and the bullets end at least 18 px above the page number |
| R3 adaptive body | the slide is a flex column with a 38 px gap; the canvas is sized by its figures (`flex: 0 1 auto`, `max-height: 420px`; see R8) and the prose is sized by its own 1-4 bullets, so a slide is never cramped by bullets it does not carry |
| R4 balanced panels | the grid keeps `align-items: stretch` and each `.visual-panel` centres its own content. Centring the grid instead makes the track height indefinite, which drops `svg{height:100%}` back to the viewBox ratio and clips the figure (measured: 13.3 px off the top and bottom of a four-bullet slide) |
| R5 gate | `--browser-check` measures the rendered boxes (see below) |
| R6 header line | `.section-number` and `.section-name` share the 9..50 px band above the title band, vertically centred on it, and the number is centred in the 8..54 px slot the separator closes |
| R7 whitespace and aspect fit | `--browser-check` measures each figure against the whitespace contract in `evidence-treatments.md`: **R7-a** rejects a natural `W/H >= 2.2` in `split`, `split_60_40` or `algo_grid`, where a half panel halves the scale; **R7-b** rejects a rendered `<text>` below 12.5 px, which is 0.46875 of the body size (20 pt on the slide, 26.67 px on the stage) (computed `font-size` times the screen CTM scale, smallest run in the figure); **R7-c** rejects a padded `viewBox` (`getBBox()` ink below 0.78 of its width or 0.72 of its height) and a hollow container (a rect at least 90 units in both directions whose inner marks leave more than 45 percent of its height empty, counted as the union of their vertical spans). Measured on the W2 decks: a 602x420 chart in a split panel renders 14.4 px labels and fills its viewBox, while `boltz-ff` s04's 1228x420 pipeline in a 60 percent panel drops to 8.5 px and fails both R7-a and R7-b. **R7-d** measures the same ink against the panel the reader sees, in screen pixels, and rejects below 0.78 of its width or 0.70 of its height. R7-c alone passed a figure that fills its own `viewBox` inside a letterboxed panel (`boltz-mrr` s01 measured 0.33 of its panel height at 1280 px while passing R7-c), because a `viewBox` is the author's frame and only the panel can say how much of the slide the drawing reaches. `scripts/v4/verify.py` holds the thresholds, `r7_problems()` and `_panel_fill()`; `MEASURE_JS` in `scripts/build_v4.py` holds the measurement |
| R8 ink endpoints | The canvas zone no longer stretches: **every** layout takes `flex: 0 1 auto` (with `max-height: 420px` and `min-height: 0` still shrinking a dense slide), `stack` adds `grid-template-rows: auto auto`, and `svg{height:auto;max-height:100%}` lets a figure keep its authored height, so a short figure shrinks its row instead of letterboxing it. `split` is included on purpose: with the zone stretched, a ~320 px drawing centred in a 420 px panel left 66-89 px above the prose on four `msa-perturb` slides. **R8-a** then bounds what is left, ink to ink rather than box to box: at most 48 px between a stacked pair's drawings and 64 px from the last drawing down to the prose (a table or an equation counts as ink, so a tall empty element cannot hide in the gap). The drop from the title band to the first ink is **report-only** (`layout_notes()`, printed to stderr): shrinking a zone only re-centres the column, so a figure whose own aspect cannot fill a 16:9 slide keeps its drop whatever the CSS does, and closing it means redrawing the figure. Measured in-browser on `boltz-mrr`: s11's internal panel air fell 123 px to 12 px and its last-ink-to-prose 321 px to 228 px, while the 20 `split` slides did not move and s01's band-to-ink 164 px did not move at all |

Gap ladder, smallest to largest: line 6 px < bullet 6 px < panel 24-32 px < zone 38 px. `stack` uses a 24 px panel gap (two full-width rows). A short table keeps the 38 px gap to the prose, and the leftover height is split evenly above and below the column instead of stretching the table's panel.

Because `#deck-root.print-all .slide` and `@media print .slide` set `display` at a specificity that outranks `.slide.active`, the block repeats `display: flex` for all three; otherwise the exported PDF would silently fall back to the `/1` layout (measured: canvas-to-prose 0 px).

With `--browser-check`, a `/2` deck is also measured in print-all mode, where every slide is laid out exactly as on screen. Each slide must satisfy: separator bottom at or below the band top + 1; band to canvas >= 24 px; canvas to prose >= 36 px; left and right outer margins within 2 px of each other; title not clipped by its band; for `split`, `split_60_40` and `algo_grid` a panel gap >= 28 px and the two panels' content centres within 12 px; for `stack` a panel gap >= 20 px; no figure extending past its panel; the header number and name centred on the same line and the number centred in its slot; bullets ending >= 16 px above the page number; and, when a sparse slide floats (margins above and below summing to 60 px or more), those margins within 24 px of each other. Any failure rejects the build.

A `focus` slide is measured across instead of down: canvas to prose >= 32 px, the canvas at 0.65 of the width, the two centres within 12 px, no prose wider than its column, and the drawn content centred within the canvas column. R7-d applies as usual, and R8-a allows 118 px from the drawing to the prose beside it: the 32 px gap plus the air R7-d permits at the side.

The gate also measures **ink**, not just boxes: for an SVG it takes `getBBox()` through the screen CTM, so empty space built into a figure's `viewBox` counts as margin. The leftmost and rightmost drawn content on a slide must sit within 12 px of the same distance from the two slide edges. A figure should therefore draw to its `viewBox` edges; a left gutter inside the figure reads as a wider left margin even though the CSS boxes are exactly symmetric.

**R-contrast** (`/2` and `/3`, part of `--browser-check`) compares each figure label's fill with what is drawn behind it, at three glyphs along the label, using the WCAG 2 ratio. In `/3` a label below 4.5:1 is rejected. In `/2` the build is rejected below 3.0:1; from 3.0 to 4.5 the label is named on stderr and the build passes. A label on or in a gradient, pattern, image or `<use>` shape, or in a group with a filter, mask or blend mode, is reported as `contrast not measured` rather than guessed. Known limits:

- A text outline is ignored, `paint-order: stroke` included. White text that only its dark outline makes readable is rejected, so give the label a dark fill or a filled shape behind it. A label with a stroke and no fill is reported as not measured, whatever the stroke's opacity.
- A thick stroked line is not a backdrop; only filled shapes are. White text on a thick line is rejected, and dark text on a dark line passes. Draw the band as a filled `rect`. A filled shape thinner than half the label's font size is ignored too.
- `clip-path` is not applied: a clipped shape counts at its full, unclipped outline.
- Text drawn through `<use>` (from `<defs>` or `<symbol>`) is not measured for size or contrast, and no warning says so. Only the static `R-size` check on its authored `font-size` still applies.
- Nested translucent groups can differ from the screen by a few of the 255 colour levels (at most 9 in 960 random samples), so a ratio right at 3.0 or 4.5 can fall on either side.

## Gates (all must PASS; recorded in `receipt.checks`)

| Gate | Rejects |
|---|---|
| `R-font` | any family other than the `"Helvetica Neue"` stack |
| `R-header` | missing title; 0 or more than 4 bullets; a bullet that is not a sentence (on a `focus` slide, one that is empty or Korean) |
| `R-size` | tokens below body 17.33 px, chart label 14.67 px, dense table 15 px; any text below 14.67 px |
| `R-bold` | `<b>`, `<strong>`, weight 600+; in a `/2` or `/3` deck only a `<strong class="key">` directly in a bullet within the caps above, and the one rule `.prose-zone li strong.key{font-weight:700}` |
| `R-box` | card/callout/box classes, inline borders or backgrounds, filled and outlined SVG rects, box-shadow |
| `R-face` | paths, commit hashes, ticket ids and code tokens in visible slide text (notes, provenance and rendered `<math>` excluded) |
| `R-math` | `/2` and `/3`: Unicode or plain-text math in visible slide text, and any MathML tag or attribute outside the allowlist |
| `R-token` | `/3` only: a stylesheet that differs from the one the tokens generate |
| `R-id` | `/3` only: an internal key shown as text |
| `R-policy` | `/3` only: a banned word in authored text, or a leftover placeholder anywhere |
| `id_invariance` | `/3` only: visible text that changes when the internal keys are renamed |
| `offline` | any network URL in the output |
| `inert` | handlers, executable or external URLs, or blocked tags inside the slide stage; the one exception is an approved picture, matched by its SHA-256 |
| `parity` | `#deck-computed-values` or a DOM value that differs from the value recomputed from the SHA-checked source; rendered slide ids or order that differ from the stage's slides; a key or hook count that differs from what those slides expect, including a value missing from both; a chart that differs from what its values draw, or a picture that differs from its approved PNG |

Slide CSS comes from one file per schema: `scripts/v4/shell_v3.css` for `/3`, `scripts/v4/shell.css` for `/1` and `scripts/v4/shell_v2.css` for `/2`, plus `scripts/v4/shell_v2_ext.css` for a `/2` deck that uses a picture, a chart, `focus` or a bullet reference; there is no per-slide CSS. The `/1` and `/2` files are frozen: golden SHAs in `tests/test_v4.py` and `tests/test_v4_to_pptx.py` hold `/1` decks, and `/2` decks without charts or bullet `ref`s, to the same bytes. In `/2` and `/3` a figure keeps the label sizes and colours its SVG declares; the stylesheet sets only its font family. The CSP allows only the shipped runtime by hash (`script-src 'sha256-...'`, no `unsafe-inline`), so an injected handler or `javascript:` URL is blocked by the browser even if a gate missed it. The `#deck-provenance` island records the manifest SHA, every source path and SHA, and which sources each slide uses.

## Approval binding

`full` accepts the approval only if `approved` is `true`, `stage` is `a2`, and `schema`, `deck_id`, `prototype_slide`, `manifest_sha256` and `sources` equal the current manifest, and the prototype re-rendered now hashes to the approved `output_sha256`. Output is byte-deterministic (no timestamps, sorted JSON), so any edit to the manifest, a source or the shared shell makes the approval stale; re-run `a2` and approve again. The full receipt records `approval_sha256` and `assets`, the SHA-256 of every SVG figure, PNG picture and picture recipe by manifest path; the a2 receipt has no `assets`, so editing a figure on another slide does not make the approval stale.

## Stage 2: the native PPTX (`/2` and `/3`)

`scripts/v4_to_pptx.py` turns the verified manifest into one editable PPTX. It is a bridge, not a second authoring path: nothing is re-decided here, and nothing is re-approved.

```
uv run --with lxml --with latex2mathml --with pydantic --with typer --with pillow --with playwright python3 -B \
  scripts/v4_to_pptx.py --manifest <deck>/manifest.json --receipt <deck>/full/receipt.json \
  --out <out>/deck.pptx [--baseline <header-template.pptx>] [--contact-sheet <out>/sheet.png] [--xslt <mathml2omml.xsl>]
# check only, before Stage 1 or at any time (playwright not needed)
uv run --with lxml --with latex2mathml --with pydantic --with typer python3 -B \
  scripts/v4_to_pptx.py --manifest <deck>/manifest.json --check-only [--out <out>/deck.pptx] [--receipt <deck>/full/receipt.json]
```

- **Check first.** `--check-only` needs only the manifest, starts no browser and writes nothing. It lists every problem in the deck at once, one line each with the slide, the canvas item, a rule in brackets and a fix, and exits 2; with none it exits 0. The full build runs the same check before anything else. `F7` is a `kind: html` item. `F8` is an SVG label with no `font-size` on itself or an ancestor. `SVG` is broken XML or a `viewBox` without four numbers and a positive size. `table_fit` is a table that does not fit its panel at the size floor; it counts the cells of six or more words, because those hold the table to the higher prose floor. `below_floor` is a label too small once fitted, with the `font-size` that would pass. A label whose size cannot be measured is a warning on stderr, not a pass. `PPI` is a picture below 120 PPI, `placed_text_pt` is picture text below the floor in `/3`, `R-fit` is text too long for its place (focus prose, or in `/3` also a title over two lines, frame text or an equation), and `broken_ref` is a reference that names nothing. A picture from 120 to 150 PPI, or with unmeasured text, is a warning; so is small picture text in `/2`.
- **Existing decks.** Give `--check-only` the published deck's `--out`. That is the only way it can read the earlier PPTX receipt beside it and treat the labels already listed there as carried; without `--out` they are failures. A Stage-1 receipt written before `assets` existed is refused, so rebuild `full --browser-check` first.

- **The gate.** It refuses to write unless `--receipt` is a Stage-1 `full` receipt whose `manifest_sha256` still matches, whose `checks` are all `PASS` with `checks.browser` among them, whose `assets` equal the SHA-256 of the SVG, PNG and recipe files as they are now, and whose `equations` match the manifest's `(slide, id, sha256(tex))` set exactly, with no duplicate. A tampered TeX string, a dropped equation, an edited figure, a skipped browser check or an a2 receipt all stop the build, so a PPTX cannot carry a claim Stage 1 did not gate.
- **Geometry of `/3`.** Lengths come from the tokens. Header and body both run from 36 to 924 pt. The kicker stands at 20 pt; the body starts at 100.45 pt under a one-line title and at 132.65 pt under two lines, and ends at 502 pt. Shape names say what a shape is for, and the saved-deck gate reads them: `editorial-kicker`, `editorial-number`, `editorial-title`, `editorial-heading`, `editorial-rule-lead`, `-mid` and `-rest`, `cover-title`, `section-index`, `section-title`, `math-strip`, `v4-prose`, `v4-aside`. Keep them when you edit the PPTX by hand.
- **Geometry of `/2`.** The header boxes are the `/2` CSS pixels times 0.75 (960x540 pt), so the separator still overlaps the title band and no seam survives. The title is 24 pt regular (22 pt past 64 characters), slightly larger than Stage 1's 30 px (22.5 pt), and it stays on the one line the 42.75 pt band can show. The body band is 24..936 pt wide and 93..502 pt tall; the canvas takes the slack, the prose is sized by its own bullets, and each panel centres its own content, mirroring R1-R4. A stacked row has no floor of its own, and a stacked figure row takes only the height its own `viewBox` aspect needs at body width (`compute_boxes()` in `scripts/v4/layouts.py`), with any slack centred in the band, mirroring R8's `grid-template-rows: auto`. A `wide` slot is left at full height on purpose: the picture is fitted `xMidYMid` inside it, so shrinking that slot would move nothing the reader sees.
- **Canvas mapping.** `svg` becomes one picture with the PNG as the image relationship and the SVG as the Office SVG extension, aligned by the figure's own `preserveAspectRatio`; `chart` becomes the same pair, so it is a picture and not an editable Office chart; `image` becomes one picture holding the approved PNG bytes, with no SVG part, fitted whole and centred; `table` becomes a native table whose `{"value": key}` cells resolve to the pinned display string, with content-weighted columns, rows measured from the wrapped text and the font stepped down until the whole table fits its panel (PowerPoint grows a row its text overflows, so the estimate is the gate, not the frame); `math` becomes a native equation. `html` stops the build by name rather than being dropped.
- **Equations.** A display equation keeps `m:oMathPara` so it centres on its own line; an inline `$...$` span becomes one run (`mc:AlternateContent > mc:Choice > a14:m > m:oMath`) at the run's own size, because a maths paragraph mid-sentence would break the line. Both wrap a `mc:Fallback` run holding the MathML's Unicode text. Every math run states its own size and colour, so an equation in a navy table header is white like the words beside it. Every equation's exact LaTeX is appended to the speaker notes, once, idempotently.
- **R9 raster check.** Every figure PNG is captured on its own page (`new_page` per figure, closed after), because reusing one page's viewport raced the layout: one published figure rasterised as its own top-left quadrant tiled 2x2. `check_raster()` rejects a capture whose two halves match (mean 8-bit grey difference under 1.0 on both axes) both as each figure is taken and again over `ppt/slides/_rels/*.xml.rels` in the finished package, so a stale PNG cannot be swapped in later. Measured over the 29 published W2 figures: the tiled one scored 0.00/0.00 and the rest at least 5.43. Pillow is required, not optional: without it the build stops rather than publishing unchecked. An approved picture is not a capture, so it is held to its own hash instead: slide, picture name, relationship and target bytes must lead to the approved SHA-256, and only that relationship skips R9. The same PNG behind any other relationship is still checked. A chart's SVG is matched by hash too, and its PNG goes through R9. A deck whose only figures are pictures starts no browser here.
- **Reproducible output.** The figure capture launches its browser with `--disable-gpu` (GPU rasterisation gave the same SVG two or three different PNGs between runs, edge pixels only) and every zip entry is written with one fixed time, so on the same machine and Chrome version the same inputs give the same PPTX bytes and `pptx_sha256` can be checked by regenerating. Byte-identical output across machines is unverified.
- **Figure label sizes.** `receipt.json` records `figure_labels`: for each figure, the smallest `<text>` size in points after the SVG is fitted into its slot (font size × fitted width ÷ viewBox width), and `below_floor`, the figures under `floor_pt` (the R7-b floor as a share of the body, `LABEL_FLOOR_RATIO` 0.46875 × the 20 pt body = 9.375 pt, the same 12.5 px the stage gate uses). It is read statically from the SVG's `font-size` attributes and inline styles; a figure it cannot size exactly (a stylesheet rule, a scaling transform, a unit other than px) gets `null` with a `reason`. Every `<text>` in the file counts, including text inside `<defs>` or `<symbol>` and text hidden with `display:none`, so a figure can be reported below the floor because of a label that is never drawn. A figure newly below the floor fails the build with exit 2 and no PPTX: shorten its label text and set it larger, or split the slide. A figure that the previous `receipt.json` beside `--out`, for the same `deck_id`, already lists in `below_floor` is carried: it is recorded and warned on stderr, not gated. That is the whole distinction between a new deck and a deck built before this gate, so no deck id or flag names the old ones; a rebuild into another folder carries nothing unless that receipt is copied there first. The table floor is a share too: short numeric cells stop at `TABLE_FLOOR_RATIO` 0.6 of the body (12 pt), and a table that does not fit at its floor fails with a message to split it across slides.
- **Pictures.** A deck with pictures also gets `images` in `receipt.json`: path, hash, placed size, `effective_ppi`, `placed_text_pt`, licence and scope of each one. Other decks get no new key.
- **Publishing.** The finished package first goes through the same lint as `python3 -m v4.verify`; a violation exits 2 and publishes nothing, and `receipt.json` records the counts under `lint`. The deck, the contact sheet and `receipt.json` are then written together at the end, from scratch, so a renderer that fails cannot leave a deck on disk with no receipt vouching for it.
- **What it does not prove.** This tool's `--contact-sheet` shows the finished PPTX, not the HTML slides, and renders through LibreOffice (page images stitched with Pillow, because `magick montage` fails on a stock macOS install), and LibreOffice draws the fallback rather than Office Math, so it certifies layout only. The receipt beside the PPTX records `[native equation unverified]`; promoting that needs the PowerPoint round-trip in `references/tool-routing.md` (Route A/B). The vault baseline template is read, never written.

## Verification

- `python3 -B tests/test_v4_to_pptx.py` covers Stage 2: the header geometry and seam on every slide, the title's size step, the safe area and canvas-to-prose gap across all six layouts, one shape per declared slot, inline maths as a run in document order (and without `m:oMathPara`), display maths as a centred maths paragraph sized for its slot with its text fallback, an explicit size on every math run, bold key spans, pinned values and white bold headers in table cells, no column narrower than its longest word, one picture per figure with both relationships and both content types, Korean notes with one LaTeX line per equation (idempotent on rebuild), the parity refusals (manifest, equations, checks, assets, duplicate equation), `--check-only`, the lint before publishing, an unmappable canvas kind, a broken manifest exiting 2, a failed contact sheet publishing nothing, the receipt's hashes, the untouched baseline template, the stacked canvas allocator (intrinsic figure row, centred slack, equal rows when it cannot fit) and R9 (a tiled capture rejected, a drawn figure and a 1x1 stand-in passed). It replaces the SVG rasteriser with a fixed PNG, so it needs no browser, and skips when the vault header template is absent.
- `python3 -B -m unittest discover -s tests -p 'test_v4.py' -v` covers the six layouts, manifest boundaries, every R-* rule (pass and fail), the contact sheet (one real headless run), parity tampering (including a value dropped from both island and DOM), active-content payloads on input and output, the CSP hash, every wrong JSON type at every manifest node, omitted slides, stage approval, preserved outputs on a rejected rebuild or a failed publish, determinism, the `/1` golden bytes, the R1-R6 geometry gate (unit cases plus one real headless run over `split`, `stack`, `dense_table` and `wide` with 1-4 bullets), the R7 whitespace and aspect gate (unit cases for each of a/b/c/d plus one real headless run rejecting a 1228x420 figure in `split_60_40`), the R8-a ink endpoints and the report-only band note, R-contrast (unit cases plus one real headless run), and R-math (the TeX subset and its refusals, inline and display math through every gate, bold-math disjointness, the Unicode and plain-text bans against a false-positive corpus, tampered MathML, the equation digests, and one real headless run of a deck carrying inline and display math).
- `test_v4_image.py`, `test_prepare_image.py`, `test_v4_chart.py`, `test_v4_audit.py`, `test_v4_manifest_ext.py`, `test_v4_layouts.py` and `test_v4_raster.py` cover the picture, chart, audit and focus parts on their own. In `test_v4.py` the `Visual*`, `FocusGeometry`, `ImageResolution` and `AuditReceipt` classes cover them through Stage 1; `VisualBrowserTests` does so in a real browser. The Stage 2 tests use a stand-in capture, so a chart's real PNG is not covered there.
- Open the deck in a real browser before delivery (`--browser-check`, or a manual look at desktop and 375 px widths); a static pass is not an observation.

## Gate design rules (S1-S6)

Six rules the published W2 decks taught, each with the failure that bought it. They bind any new gate in this pipeline.

- **S1 — a gate's denominator must be the container the reader sees.** R7-c measured ink against the author's `viewBox`, so a fix that cropped the `viewBox` doubled the on-screen air and still passed: `boltz-mrr` s01 went from 0.77 to 0.33 of its panel height while its R7-c number improved. Any new whitespace rule states which box it divides by, and that box is the rendered one. (This is also why R7-d exists beside R7-c rather than replacing it: the two together say whether the air is inside the drawing or around it.)
- **S2 — a generated raster is unverified until it is compared with its source.** A tiled PNG shipped in a published deck and every gate passed it, because nothing looked at the pixels. R9 is the mechanical form of that comparison; it needs no browser, so there is no excuse to skip it.
- **S3 — an absolute threshold in author units can be escaped by scaling.** R7-c's hollow-container test ignores any rect under 90 units, so shrinking a box below that floor hides it; re-measured at a floor of 40, the same figures showed 49-61 percent dead air. The relative form (a box at least 40 units wide and 0.08 of the figure's own `viewBox` height) is collected beside the gated one and reported by `layout_notes()`; enforcing it is Scope B's.
- **S4 — every stage records its own point scale, coordinate system and role sizes in its receipt.** Stage 1 renders at 1280 px and Stage 2 at 960 pt (x0.75), and the two were allowed to drift apart unnoticed.
  - **UD2 (decided, for `/1` and `/2`).** `/3` sets both stages at the same 20 pt body, so only the older decks drift. The drift is not a defect to average away: the HTML deck is the **review medium** (body text lands near 13.0 pt effective) and the PPTX is the **deliverable** (body 20 pt, the skill's floor). A gate that forced them equal would shrink the deliverable below the floor or blow up the review page. Unifying the table and typography treatment across the two is Scope B.
- **S5 — merged into S1.**
- **S6 — a gate is not trusted until it has been run against a known-bad fixture.** R7 shipped with unit fixtures but no slide-level negative case, which is the direct reason s01 passed. Every rule added here carries both a passing and a failing case in `tests/`, and the failing one is drawn from a real measured defect where one exists.
