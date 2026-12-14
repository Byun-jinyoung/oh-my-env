# Evidence treatments

Map each claim to one primary treatment before layout.

| Evidence type | Preferred treatment | Required checks | Avoid |
|---|---|---|---|
| method or mechanism | native process diagram plus LaTeX update | insertion point, timing, affected state, direction | generic workflow with no application point |
| compound source figure | crop exact panels and enlarge them | panel identity, caption claim, aspect ratio | shrinking the full page or enlarging empty frame |
| numeric comparison | editable chart or restrained table | units, metric direction, matched conditions | decorative infographic |
| experiment result | dominant result panel plus concise bullets | run/config/split/seed when available | unsupported causal claim |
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

For each evidence slide, choose one primary exhibit and write one conclusion sentence that the exhibit supports. A comparison panel counts as one exhibit when its matched conditions are visible. Use the action title to advance the argument; the Ghost Deck check in the outline contract checks that the title sequence remains coherent without the figures. Keep explanatory prose at the UD2 minimum of 20 pt; equation-role sizes remain 28–32 pt primary and 24–28 pt supporting.

Record author/title/year or stable source ID, the exact figure/table/page or result artifact, and reproduced/adapted/original status. Put a concise citation next to borrowed evidence when readers need it, with full source and reuse/attribution limits in notes and a References slide when useful. Do not treat a repository license as permission to reuse the paper figures it links. Unverified rights or source claims stay explicit.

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

A horizontal stage count overrides the ratio: five 200-unit stages in a row cannot be read at half width whatever the viewBox says.

### Rendered label legibility floor

Aspect fit is not satisfied until the labels are measured in the rendered deck, because the panel, not the figure, sets the scale. Every `<text>` in a figure must render at **12.5 px or more** on the 1280 px v4 stage, which is about 13 pt at the 960 pt PPTX size: multiply the computed `font-size` by the screen CTM scale, and take the smallest run in the figure. A 602x420 chart in a split panel renders its 15 px labels at about 14.4 px and passes; the same 15 px labels inside a 1228x420 pipeline dropped into a 60 percent panel render at about 8.5 px and fail. Raising the authored `font-size` to compensate is a workaround, not a fix: the figure is in the wrong layout.

For a `research-ppt-v4/2` HTML deck these three rules are machine-checked as R7-a (aspect), R7-b (label floor) and R7-c (ink fill and hollow containers) by `--browser-check`; see `v4-html-pipeline.md`.

Provenance: these independently written rules draw on [academic-pptx-skill](https://github.com/Gabberflast/academic-pptx-skill); MIT LICENSE versus SKILL YAML claiming Proprietary terms in LICENSE.txt is unresolved upstream, so no text/assets/code or PptxGenJS route is imported.
