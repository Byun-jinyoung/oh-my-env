# Evidence treatments

Map each claim to one primary treatment before layout.

| Evidence type | Preferred treatment | Required checks | Avoid |
|---|---|---|---|
| method or mechanism | native process diagram of filled shapes and arrows, plus LaTeX update | insertion point, timing, affected state, direction | generic workflow with no application point |
| compound source figure | extract exact panels with `scripts/prepare_image.py`; for clarity, apply declared `--png` adaptations (`recompose`, `highlight`, `annotate`, `relabel`, `mask_clutter` + `--adaptation-note`) labeled `Adapted from Fig. X` | panel identity, caption claim, aspect ratio, placed resolution, adaptation provenance, compare sheet seen by a person | shrinking the full page, enlarging empty frame, altering data pixels, or leaving out most main figures without reason |
| numeric comparison | chart/figure first (`visual_ratio >= 0.60`), paired with a corresponding complementary table (`split`/`split_60_40`) for exact metrics, variance/`n`, matched conditions, or failure counts (`table_ratio <= 0.35`) | units, metric direction, matched conditions, controls, negative/losing cases | one-sided/cherry-picked slices, decorative infographic, or a table that repeats the chart without `table_reason` |
| experiment result | dominant result panel balanced with 2–3 concise bullets (~12–36 words) and complementary control/variance table where helpful | run/config/split/seed, variance/`n`, matched baselines, negative/failure cases when available | unsupported causal claim, favorable-only slices, prose walls, or unexplained bare figures |
| sequence or timeline | native arrows and ordered stages | temporal order and state changes | disconnected cards |
| hierarchy | native tree or nested grouping | parent-child meaning | arbitrary boxes |
| definition or notation | PowerPoint-native Office Math (OMML) plus an adjacent symbol map | source TeX, domain, units or shape, and first-use placement | undefined symbols or notation introduced after use |
| governing equation | dominant native equation plus a verbal state-change consequence | source TeX, assumptions, affected state, and term roles | equation shown without explaining what evolves |
| objective or training loss | native objective beside target-construction steps | source TeX, expectation or sampling measure, prediction target, optimized parameters | naming a loss without specifying sampled variables |
| derivation step | matched before/after equations with the non-trivial transformation emphasized | source or derivation record, assumptions, skipped algebra, equivalence check | unexplained jump between distant formulas |
| update rule | native equation aligned with the exact algorithm step that applies it | insertion point, evaluation timing, discretization, sign and units | detached formula with no execution point |
| algorithm or pseudocode | editable numbered steps or pseudocode paired with the governing equation | inputs, sampled variables, loop, solver or stopping rule, output | process diagram that omits computation |
| equation fallback | disclosed TeX-to-SVG object plus preserved LaTeX | unsupported construct, fallback reason, and render check | Unicode/plain-text math, or undisclosed SVG fallback |
| qualitative example | source image with annotation | provenance and representative status | stock imagery |
| uncertainty or limitation | concise bullets or comparison boundary | supported versus not established | fine-print disclaimer |
| text-only claim | short statement with supporting source note | necessity and source | paragraph dump |

An equation is not decorative evidence. Assign it a role from the technical-depth contract and state its verbal consequence. If evidence is missing, mark the claim unsupported and request the missing source. Do not replace missing evidence with visual polish.

For each evidence slide, choose one primary exhibit and write one conclusion sentence that the exhibit supports. A comparison panel counts as one exhibit when its matched conditions are visible. Use the action title to advance the argument; the Ghost Deck check in the outline contract checks that the title sequence remains coherent without the figures. Keep explanatory prose at the UD2 minimum of 20 pt. v4/3 sets every display equation at 28 pt; on the template route, equation-role sizes remain 28–32 pt primary and 24–28 pt supporting.

Record author/title/year or stable source ID, the exact figure/table/page or result artifact, and reproduced/adapted/original status. Put a concise citation next to borrowed evidence when readers need it, with full source and reuse/attribution limits in notes and a References slide when useful. Do not treat a repository license as permission to reuse the paper figures it links. Unverified rights or source claims stay explicit.

## Show first, then explain (a-d)

Four habits make a slide hard to follow. Each has a rule, and the audit measures each one. A v4/3 deck always has the visual contract on, so the hard limits stop its build; `v4-html-pipeline.md` lists them.

| | Habit | Rule |
|---|---|---|
| a | too much prose or bare visuals | State the conclusion in the title and balance ~55–75% visual area with 2–3 concise bullets (~12–36 words, `<= 14` words/bullet). Move background to the notes; reject both prose walls and unexplained bare figures. |
| b | figure and text drift apart | Put the explanation beside its figure and name in plain words what it reads, such as "the left panel" or "the guided curve". Link the bullet to the panel with `ref`, which is metadata and prints nothing; never type a panel key or a bracketed tag on the slide. One bullet explains one thing the reader can point at. |
| c | numbers in a table or one-sided data | Lead with graphs/figures (`visual_ratio >= 0.60`) and pair them with a corresponding complementary table (`split`/`split_60_40`: exact values, variance/`n`, matched conditions, failure counts; `table_ratio <= 0.35`). State `table_reason` when intentionally echoing exact lookup keys, and never present favorable-only/cherry-picked slices without baselines and negative/failure cases. |
| d | method told in words or connected text boxes | Draw what changes: the state, where the step acts on it, and its direction. Use shapes with a fill and no outline; the v4 `R-box` gate refuses a box that has both. An equation stands on a soft tint strip with one teal edge, never in an outlined box. |

A lab-seminar deck on a paper mixes three kinds of exhibit: the paper's own panels for what was observed, a chart for a comparison the paper gives only in numbers, and a drawn diagram for the mechanism. Do not redraw a figure the paper already shows well.

The audit counts words, references and value keys. It cannot tell whether a chart is the right one or a diagram is correct, so a clean audit is not a review.

### Paper main-figure coverage and what may be done to a figure

For paper decks, default to incorporating **most or all main-text figures** across dedicated slides so readers see the paper's actual evidence; record any intentionally omitted main figure and the reason in the outline and task ledger.

A figure that shows data or results is evidence, so its underlying scientific content must stay faithful to what was published:

- **Core extraction (`--pdf` and `--png`):** cropping, reducing with the aspect ratio kept (`aspect_downscale`), and lossless saving (`lossless_png`). Raw `--pdf` extraction in `scripts/prepare_image.py` performs only cropping and lossless saving.
- **Allowed presentation-clarity adaptations (`--png`, provenance-tracked):** `recompose` (isolating or rearranging panels), `highlight` (focus boxes/frames), `annotate` (callouts/arrows), `relabel` (clean legible labels replacing tiny/cluttered text), and `mask_clutter` (masking non-data background clutter). Declare them in `--transforms` with `--adaptation-note`, and label the slide credit `Adapted from Fig. X`.
- **Allowed faithful redraws and replots:** redrawing a conceptual/method schematic cleanly in SVG using the A2 palette, or replotting numeric data from source tables/values as a `chart` item.
- **Never (scientific integrity):** generating or inventing data figures with AI, super-resolution/upscaling, sharpening, denoising, retouching, altering underlying measurements/curves/error bars/microscopy pixels, changing data colours to misrepresent groups, or cherry-picking favorable-only slices. When a crop is too coarse, render the PDF again at a higher `--dpi`, crop fewer panels, or place it smaller.

## Whitespace discipline and layout-aspect fit

### Purposeful versus dead whitespace

Whitespace is purposeful when it does one of three jobs: separate groups so the eye can count them, frame the one exhibit the claim rests on, or hold the baseline grid that aligns panels across slides. Air that does none of these is dead, and it reads as an unfinished slide. Three classes are defects, each with the measurement that settles it:

| Class | What it looks like | Mechanical test |
|---|---|---|
| stretched hollow container | a box drawn to fill its slot, with one label or two floating in it | drawn content occupies less than 55 percent of the container's height (more than 45 percent dead vertical air), measured over the union of the inner marks, not their outer extent |
| padded viewBox or oversized node | a figure that sits small inside its own frame, or a node drawn far larger than the text it holds | ink width below 0.78 of the `viewBox` width, or ink height below 0.72 of its height, from `getBBox()` |
| layout-orientation mismatch | a wide process diagram squeezed into a half panel, or a square chart stretched across a full row | the matrix below |

The repair is always to shrink the container to its content, never to stretch the content to the container: reduce a stage box to the text plus its padding, crop the `viewBox` to the ink, or re-author the figure for the orientation its panel offers. Adding filler marks to a hollow box is not a repair.

### Layout matrix by natural aspect ratio

Read the figure's natural `W/H` from its `viewBox` before choosing the slide layout.

| Natural `W/H` | Layout | Note |
|---|---|---|
| `>= 2.2`, or four or more horizontal stages | `wide` or `stack` | never a split family: a half panel scales it down by roughly half, crushing every label |
| `1.8-2.2` | `wide`, or a split family only after re-authoring to a taller form | borderline; check the rendered label floor before accepting a split |
| `0.8-1.8` | `split` or `split_60_40` | the chart shape the split family is built for |
| `< 0.8` | `split` with the figure in the narrow panel, or `algo_grid` | a tall figure wastes a wide row |

These rows are for drawn figures. A PNG cannot be re-authored for its panel, so its crop has to fit. In `/3`, with a one-line title and one short bullet, pictures passed from `W/H` 1.10 to 1.95 in `focus` (1.05 and 2.0 failed), from 1.0 to 2.2 in `split` (0.9 failed; nothing wider was tried), and from 2.1 to 4.5 in `wide` (1.9 failed; nothing wider was tried). In `/2`, R7-d passed pictures from `W/H` 1.15 to 1.95 in `focus` (1.05 and 2.1 failed), from 1.15 to 2.1 in `split` (1.05 failed), and from 2.4 to 4.3 in `wide` (2.1 failed). Choose the crop or the layout to match.

A horizontal stage count overrides the ratio: five 200-unit stages in a row cannot be read at half width whatever the viewBox says.

### Rendered label legibility floor

Aspect fit is not satisfied until the labels are measured in the rendered deck, because the panel, not the figure, sets the scale. Every `<text>` in a figure must render at **12.5 px or more** on the 1280 px v4 stage, which is 9.375 pt at the 960 pt PPTX size and 0.46875 of the 20 pt body: multiply the computed `font-size` by the screen CTM scale, and take the smallest run in the figure. A 602x420 chart in a split panel renders its 15 px labels at about 14.4 px and passes; the same 15 px labels inside a 1228x420 pipeline dropped into a 60 percent panel render at about 8.5 px and fail. Raising the authored `font-size` to compensate is a workaround, not a fix: the figure is in the wrong layout.

For a `/2` or `/3` deck these three rules are machine-checked as R7-a (aspect), R7-b (label floor) and R7-c (ink fill and hollow containers) by `--browser-check`; see `v4-html-pipeline.md`.

Provenance: these independently written rules draw on [academic-pptx-skill](https://github.com/Gabberflast/academic-pptx-skill); MIT LICENSE versus SKILL YAML claiming Proprietary terms in LICENSE.txt is unresolved upstream, so no text/assets/code or PptxGenJS route is imported.
