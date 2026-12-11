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

Provenance: these independently written rules draw on [academic-pptx-skill](https://github.com/Gabberflast/academic-pptx-skill); MIT LICENSE versus SKILL YAML claiming Proprietary terms in LICENSE.txt is unresolved upstream, so no text/assets/code or PptxGenJS route is imported.
