---
name: research-ppt
description: Create or revise an editable local PPTX for research updates, method explanations, result reviews, lab seminars on a paper, and theory-heavy teaching from explicitly scoped project, result, and source paths. Use when a researcher needs evidence-grounded slides that reflect the audience, presentation purpose, technical depth, persistent preferences, and claim-specific evidence while remaining editable and visually verified. A one-line request such as "make lab seminar slides from this paper" is enough.
---

# Research PPT

Create evidence-grounded, editable PPTX decks in Claude, Codex, or Antigravity. There is one default path, `research-ppt-v4/3`: write one manifest, prove it as an HTML deck, then convert it to a native PPTX. Do not assemble slide images into a PPTX.

## Default path: `research-ppt-v4/3`

Use it for every new deck, whether the user wants a PPTX, a browser deck or both. [references/v4-html-pipeline.md](references/v4-html-pipeline.md) has the manifest fields, the limits and the gates; read it before writing the manifest.

| Step | What you do | Passes when |
|---|---|---|
| 1 | Read the source, then write the outline and the ledger | every claim has a source object and a limit |
| 2 | Extract most main paper figures and any clarity-adapted PNGs with `scripts/prepare_image.py`; write the other figures as SVG or `chart` items | you have looked at every compare sheet |
| 3 | Write `manifest.json` with `"schema": "research-ppt-v4/3"` | `v4_to_pptx.py --check-only` exits 0 |
| 4 | Build the `a2` prototype, look at it, record the approval | the prototype slide reads well |
| 5 | Build `full` with `--browser-check` | every check in `receipt.json` is `PASS` |
| 6 | Convert to PPTX and look at every slide | the saved-deck gate exits 0 |

Run these from `scripts/` (observed on Python 3.10; other versions untested). `<work>` is a folder from `mktemp -d` under `$TMPDIR`; `<out>` is the output folder.

```
# 2. one region of a PDF page; needs Poppler on PATH. For your own figure: --png plot.png, without --page, --bbox and --dpi
uv run --python 3.10 --with pillow python3 -B prepare_image.py --pdf paper.pdf --page 4 --bbox 54,72,300,260 --dpi 300 \
  --source-id doi:10.xxxx/yyyy --figure-ref "Fig. 2" --license "CC BY 4.0" --scope internal \
  --out-png <work>/deck/assets/fig2.png --out-recipe <work>/deck/assets/fig2.json --out-compare <work>/compare-fig2.png
# 3. can every panel become a native PPTX object? writes nothing and starts no browser
uv run --python 3.10 --with pydantic --with lxml --with latex2mathml --with typer --with pillow \
  python3 -B v4_to_pptx.py --manifest <work>/deck/manifest.json --check-only
# 4. prototype, then the approval record (see "Who approves the prototype")
uv run --python 3.10 --with pillow --with playwright python3 -B build_v4.py --manifest <work>/deck/manifest.json \
  --out-dir <work>/a2 --stage a2 --browser-check --contact-sheet <work>/a2/sheet.png
python3 -B -c 'import json,sys; r=json.load(open(sys.argv[1])); r.update(approved=True, approved_by=sys.argv[3]); json.dump(r, open(sys.argv[2],"w"))' \
  <work>/a2/receipt.json <work>/approval.json agent
# 5. every slide
uv run --python 3.10 --with pillow --with playwright python3 -B build_v4.py --manifest <work>/deck/manifest.json \
  --out-dir <work>/full --stage full --approval <work>/approval.json --browser-check --contact-sheet <work>/full/sheet.png
# 6. the editable PPTX, then the saved-deck gate (standard library only)
uv run --python 3.10 --with pydantic --with lxml --with latex2mathml --with typer --with pillow --with playwright \
  python3 -B v4_to_pptx.py --manifest <work>/deck/manifest.json --receipt <work>/full/receipt.json \
  --out <out>/deck.pptx --contact-sheet <out>/sheet.png
python3 -B -m v4.verify <out>/deck.pptx
```

- **Any edit to the manifest or a source makes the approval stale.** Run step 3 before step 4, and repeat steps 4 and 5 after a change.
- Step 6 refuses a receipt made without `--browser-check`. It also needs Microsoft Word's `mathml2omml.xsl` (or `--xslt PATH`), even for a deck without equations, and `research-ppt-header-template.pptx` as the package to build in. It finds that file in the vault; without a vault pass a copy with `--baseline PATH` (no other file has been tried). `/3` removes the file's header and draws its own, so its look does not reach the deck.
- `--contact-sheet` needs `soffice` and `pdftoppm` on PATH in step 6, and `playwright` with Chromium or Google Chrome in steps 4 to 6.
- When the deck was published before, add `--out <out>/deck.pptx` to step 3, so that labels its receipt already carries do not count as new failures.
- Copy `<work>/deck` to `<out>/source` before you remove `<work>`, so the deck can be rebuilt.
- For a browser deck only, stop after step 5 and deliver `deck.html`.
- The same manifest, receipt and Chrome build on one machine give the same PPTX bytes; other machines are unchecked.
- Tests, from `skills/research-ppt`: `uv run --python 3.10 --with pytest --with pydantic --with lxml --with latex2mathml --with typer --with pillow pytest -q -p no:cacheprovider tests`. Cases that need a real browser skip unless you add `--with playwright`.

### Zero-Guidance Defaults

A request such as "이 논문으로 랩 세미나 발표자료를 만들어줘" ("make lab seminar slides from this paper") runs to a finished deck on these values. Anything the request states replaces its row. Do not ask about a row; list the defaults you used in the final report.

| Decision | Default |
|---|---|
| Audience | a lab seminar: researchers, some from outside the paper's subfield, so define a term at first use |
| Purpose and depth | method explanation when the paper proposes a method, otherwise result review; research-update depth |
| Sources | the named paper and the files in its own folder; the paper is also the experimental-results source |
| Schema | `research-ppt-v4/3`, which always applies `visual_contract: 1` |
| Story | cover → Claim DAG (`wide`, role `claim_dag`) → method → results → limits → `conclusion`; 8 to 12 slides, one coherent topic per contiguous numbered section group (open a new section whenever the topic shifts), with `section` dividers only in a longer deck |
| Look | no title band: section kicker, statement title, thin accent rule |
| Colour | three chromatic roles (blue, teal, warm) with navy and neutrals, from `theme/design_tokens.json` |
| Evidence | visual-first (`visual_ratio >= 0.60`, `table_ratio <= 0.35`): pair primary figures/charts with corresponding complementary tables (`split`/`split_60_40`: matched conditions, variance/`n`, exact lookup, failure counts) and never show one-sided or cherry-picked data (pair gains with baselines and negative/failure cases); on paper decks use most main-text figures across dedicated slides (log omissions) and allow provenance-tracked clarity adaptations (`Adapted from Fig. X`) without altering underlying data |
| Titles | one claim sentence on one line, two lines at most, never shrunk |
| Picture text | `placed_text_pt` of at least 9.375; an exemption needs a stated reason |
| Language | English slides, Korean speaker notes (`notes_ko`) |
| Prototype | the densest result slide, named in `prototype`, not the cover |
| Output | a new folder `deck/<slug>/` beside the paper's note or PDF: `deck.pptx`, its `receipt.json`, `sheet.png`, and `source/` (the manifest, its data and its assets) |

**Ask only when you cannot go on without the user:**

- the source is missing or unreadable, or more than one paper fits the request;
- the work needs a path outside the authorized scope, or would write into a read-only tree or over an existing file;
- the deck will leave the group and a picture's licence does not allow that.

Put everything into one question and keep working on what it does not block. A missing tool is a fact to report, not a question: finish the stages that run and say which did not.

### Who approves the prototype

The `full` stage needs an approval record so that nobody builds a whole deck on a prototype no one looked at. When the user asked to see it first, show the a2 contact sheet and wait; write `user` in `approved_by` only after they agree. Otherwise open the a2 contact sheet yourself, fix what is wrong, and write `agent`. The tool does not read `approved_by`. In the final report, say who approved, and never describe an agent's approval as the user's.

The same holds for the compare sheets: inspect each one yourself, and hand them over with the deck. No gate can tell that a panel letter or an axis was cut off.

### When another route applies

| Request | Route |
|---|---|
| the user names a PPTX/POTX template to follow, or asks to edit an existing PPTX | the template route in "Build the deck" |
| the user wants an empty starter file to fill in by hand in PowerPoint | `scripts/init_deck.py`, which generates a new v4/3 starter deck |
| a published `/1` or `/2` deck must be rebuilt | the same commands with its own schema. Without charts or bullet `ref`s the HTML stays byte-identical. A `/2` deck that uses them picks up the shared default chart colours, markers and font, and its `ref`s move from visible text to `data-ref` attributes |

Template files that merely exist in the project folder do not change the route. Mention them in the final report. Where [references/tool-routing.md](references/tool-routing.md) or the vault's `SecondBrain/ppt/PROJECT.md` still names `@oai/artifact-tool` as the default authoring runtime, read that as the default inside the template route.

### Changing the look

| To change | Edit |
|---|---|
| any `/3` colour, size, gap or header measure, in HTML and PPTX alike | `theme/design_tokens.json`, then run `python3 -B scripts/v4/theme.py` |
| the starter pack, after a token change | `python3 -B scripts/init_deck.py --build-template-pack`; `--check-theme` then confirms that the pack and the tokens match |
| tokens taken from someone else's deck | `scripts/init_deck.py --import-theme <pptx>` prints its colours and fonts as JSON; it never edits the tokens, so choose by hand |
| banned words, leftover placeholders, contrast and title-to-body limits | `theme/policy.json` |
| which layouts exist, their slots, and where the PPTX puts them | `scripts/v4/layouts.py`, plus the layout's columns in `theme/design_tokens.json` |
| how a chart is drawn from the deck's values | `scripts/v4/chart.py` |
| which PNGs and recipes a deck accepts, and how resolution is computed | `scripts/v4/image.py` |
| how a PDF region or a PNG becomes a deck-ready picture | `scripts/prepare_image.py` |
| the readability limits: words, references, tables, diagrams | `scripts/v4/audit.py` |

`scripts/v4/shell_v3.css` is generated; never edit it by hand, because `R-token` refuses a deck whose stylesheet is not what the tokens produce. `scripts/v4/shell.css` and `scripts/v4/shell_v2.css` are frozen, and golden hashes in the tests hold `/1` decks, and `/2` decks without charts or bullet `ref`s, to the same bytes. `scripts/v4/tokens.py` and `scripts/v4/shell_v2_ext.css` still set the `/2` look; changing either re-renders `/2` decks and voids their approvals, so ask first.

## Required inputs

Require at least one source the deck can be built from: a paper, a project path, notes or results. A deck about the user's own project also needs the research-project path.

Require an experimental-results path when the purpose is research update or result review of the user's own work, or when the deck makes an empirical performance claim that the sources do not already support. For a deck about a paper, the paper is the results source. A method explanation, theory-heavy teaching deck, or decision proposal without empirical claims may omit it; record experimental results as excluded rather than inventing a placeholder path.

Accept an optional PPTX or POTX template path and an optional visual direction. Resolve every path before reading it. If a required source is absent or cannot support the claim, drop or limit the claim when the deck still stands without it; otherwise request the missing material.

Resolve audience, presentation purpose, desired takeaway or decision, technical depth, and the purpose-dependent input contract before outlining, taking what the request does not say from Zero-Guidance Defaults. For an ordinary interim update on the user's own work, use fellow researchers, the research-update purpose, and research-update depth. When the user asks to teach, defend, derive, or mathematically compare a method, select method explanation and theory-heavy depth. When a request supports two readings, take the one that fits the source best and name the other in the final report.

Resolve `VAULT_ROOT` without relying on where this skill is installed (this vault copy is the single source; a global install symlinks to it, and a machine without the vault may hold a copy outside it). Take the first candidate that contains `SecondBrain/ppt/PROJECT.md`, as `scripts/vault_root.py` does:

1. an explicit `VAULT_ROOT` environment variable or a vault path the user supplied (if given and invalid, stop; do not fall through to another vault);
2. the parent of this skill's `skills/` directory;
3. the current working directory, then its git toplevel;
4. `$HOME/PROject/vault`.

Without a vault:

- The HTML deck (steps 1 to 5) is standalone. The PPTX conversion needs `--baseline` with a copy of the header template; without one, deliver the HTML deck and say that the PPTX was not built.
- The template route continues with the built-in `references/*.md`, the 20 pt prose floor and the user's template.
- Record `SecondBrain/ppt/* unavailable` in `ppt-task-ledger.txt`.
- `scripts/validate_contract.py --standalone` checks skill-local files only; `--vault-root PATH` selects a vault explicitly.

With a resolved vault, use:

- `${VAULT_ROOT}/SecondBrain/ppt/PROJECT.md` as the project contract;
- `${VAULT_ROOT}/SecondBrain/ppt/design-profile.md` as the persistent preference profile;
- `${VAULT_ROOT}/SecondBrain/ppt/reference-template.md` as the description of the v4/3 look and of the frozen legacy header; and
- `${VAULT_ROOT}/SecondBrain/ppt/references/` only for user-approved visual references.

Read the project contract, the design profile and the reference template before planning. Do not infer visual preferences from unrelated vault content.

Read [references/tool-routing.md](references/tool-routing.md) before using the template route, or an equation or validation tool outside the v4 scripts. Record the probe results; installed files alone do not prove callable behavior.

Read [references/technical-depth-profiles.md](references/technical-depth-profiles.md) before deciding how much mathematics, derivation, and algorithm detail the deck requires. Purpose and technical depth are independent axes; do not use one as a substitute for the other.

## Classification and workflow state

Before planning, record four lists in a task-local `ppt-task-ledger.txt` created from [references/task-ledger.md](references/task-ledger.md). The installed reference remains Markdown; generated task prose uses `.txt` as required by the Presentations runtime:

- **Known:** facts, paths, decisions, and preferences directly supported by the request or files.
- **Unknown:** information unavailable from the authorized scope.
- **Needs verification:** claims, mappings, fonts, templates, measurements, or runtime behavior that can be checked.
- **Excluded:** unsupported research, unrelated content, forbidden tools, and presentation types outside the request.

Record the selected purpose profile, technical-depth profile, and the content obligation matrix in the ledger. A theory-heavy obligation is incomplete until it is satisfied, explicitly marked not applicable with a purpose-specific reason, or marked unsupported with the missing source requested.

Fingerprint resolved inputs by path, size, and modification time or content hash. Resume from the first invalid stage:

- source or result change → evidence analysis;
- audience, purpose, or message change → message and outline;
- template or persistent preference change → layout planning;
- one slide annotation → affected slide build;
- authoring implementation change → build;
- no relevant change → next incomplete stage.

Do not repeat accepted analysis, rebuild unaffected slides, or rerun a passing check whose inputs have not changed.

Run each deck as explicit **research → design → review** iterations. In the research stage, lock claims, sources, and evidence limits. In the design stage, lock message order, layout, text-box geometry, and equation roles. In the review stage, inspect the rendered deck and return only the failed slide or rule to its first invalid stage. Record the iteration number, failed evidence, and changed objects in the ledger so a visual correction does not restart source analysis.

## Scope and source boundary

1. Read the explicitly supplied project, results, and source paths first.
2. Search only explicitly authorized paths within `Paper/`, `Study/`, `wiki/`, `SecondBrain/`, and read-only `Research/` when those sources are insufficient. This list does not authorize searching the entire vault. Preserve `Research/` and all analysis-file protections; write decks and derivatives outside read-only source trees, to the folder the user named or else the default output folder.
3. Do not browse the web, fill factual gaps, or invent data.
4. Record every source path and non-trivial claim source in the relevant slide's speaker notes.

## Template and visual precedence

Treat an explicit invocation-specific direction as a current-call exception. Do not promote it to a persistent preference unless the user explicitly says it should apply to future decks. Apply visual decisions in this order:

1. Explicit direction in the current request.
2. A user-selected PPTX template.
3. Explicitly approved reference decks or slides.
4. The selected presentation-purpose profile in [references/purpose-profiles.md](references/purpose-profiles.md).
5. The persistent user design profile.
6. The v4/3 look in `theme/design_tokens.json`.

Use a template only when the user names or selects one; then copy it and edit only the copy. Otherwise the look is v4/3. Do not auto-select a style from topic keywords.

## Analysis and outline gate

Adopt the upstream analysis discipline before authoring:

1. State the deck's core message in one sentence.
2. Select at most five supporting claims, ordered for the colleague audience rather than source order, with **one declarative claim sentence per slide** (`one sentence = one slide`) paired with visual or structured evidence (**diagram, graph/chart, or table**).
3. Organize the major claims (`C1..Cn`) and their dependency edges (`→`) into a front-loaded **Claim DAG** placed immediately after the cover slide (Slide 2) so the audience grasps the full argument graph upfront.
4. Identify what the audience already knows, the decision or discussion needed, and evidence that supports it.
5. Select one primary purpose profile from [references/purpose-profiles.md](references/purpose-profiles.md).
6. Select one independent technical-depth profile from [references/technical-depth-profiles.md](references/technical-depth-profiles.md).
7. Map each claim to one primary evidence form using [references/evidence-treatments.md](references/evidence-treatments.md).
8. Record the exact source object, claim limit, intended treatment, and validation focus.
9. Fill the content obligation matrix for each explained method. For theory-heavy depth, cover definition and notation, governing equation or objective, derivation bridge, training algorithm, sampling or inference algorithm, mathematical connection or contrast, and assumptions or failure boundary.
10. Apply keep, simplify, visualize, or omit to every source section.
11. Group slides into contiguous numbered sections with one coherent topic per section (never mix unrelated topics inside one section), and for paper decks map main-text figures across slides (logging any intentional omission with reason).
12. Write the outline in a task-local temporary workspace using [references/outline-contract.md](references/outline-contract.md).

For a method paper or method-update deck, the outline must explain the mechanism before result slides. Extract mechanism details from approved source PPTX slides when available, then state: the state or representation being modified, the intervention's insertion point, when it is evaluated, and how it changes the base update. Do not substitute a generic workflow or results-only summary.

For theory-heavy depth, order the method explanation so a researcher can trace definition → governing equation or objective → non-trivial derivation bridge → training algorithm → sampling or inference algorithm → connection or contrast → assumptions and failure boundary. Assign every displayed equation a role and define its symbols at first use. Do not substitute an equation count for obligation coverage, and do not invent a missing derivation from model memory.

Do not start the manifest before the outline is complete. The visual direction needs no separate decision: it is v4/3 unless the request or a selected template says otherwise. Show outline alternatives only when the user asks for them.

## Build the deck

Create the workspace strictly under system `$TMPDIR` (via `mktemp -d`) and remove all temporary build and render artifacts before completion. **NEVER create `.research-ppt-*`, `.af3-red-*`, `.asmd-ppt-*`, or `*_tmp/` directories inside the vault root.** Check that Helvetica Neue is usable before authoring visible text; if it is unavailable, stop and report the constraint, and do not silently substitute another font.

### Writing the v4/3 manifest

1. **Show names to readers, keep keys to yourself.** Titles, bullets, captions and figure labels are display text. Slide ids, value keys, source ids, asset paths and `ref` targets are internal keys, and no reader may see one. Write "the left panel" or name what it shows, never `panel-1`.
2. **Put visual evidence on every content slide and balance prose with visual area.** Aim for ~55–75% visual area paired with 2–3 concise bullets (~12–36 words; reject both prose walls and bare unexplained figures). Pair primary graphs/figures with corresponding complementary tables when exact conditions, variance/`n`, or failure counts clarify the claim. Link a bullet to what it reads with `{"text": ..., "ref": "panel-1"}`; the link stays in the page's metadata and prints nothing.
3. **Numbers come from `values`.** Use them in a `chart` or a table cell so that the build checks them against the source file. Copy a paper's numbers into a small JSON source with the table or page they came from.
4. **Prepare pictures with `scripts/prepare_image.py`, never by hand.** Raw `--pdf` extraction allows only cropping and lossless saving. For presentation clarity on `--png`, declared adaptation transforms (`annotate`, `highlight`, `recompose`, `relabel`, `mask_clutter`) with `--adaptation-note` are allowed when labeled `Adapted from Fig. X` — alongside faithful A2-palette SVG schematic redraws and data-grounded `chart` replots. Never generate data figures with AI, and never upscale, sharpen, denoise, retouch, or alter underlying measurements, curves, error bars, or microscopy pixels. Write `not stated` as the licence when the paper gives none.
5. **Draw diagrams as SVG** with filled shapes, palette colours, a `font-size` on every label and `font-family="Helvetica Neue, Helvetica, Arial, sans-serif"` on the `<svg>` element. Without the last one the HTML deck looks right, but the PPTX draws the labels in another font.
6. **Write every equation in LaTeX**, as a `math` item or as `$...$` inside a bullet or table. Stage 2 makes it PowerPoint-native Office Math (OMML) and keeps the source in the notes. Never use plain text or Unicode math. The record stays `[native equation unverified]` until Microsoft PowerPoint has done the round trip in the routing reference.
7. **Build algorithms as numbered steps or pseudocode paired with the governing equation** (`algo_grid`). State inputs, sampled variables, target construction, loop or solver, update, stopping condition, and output as applicable. A process diagram without computation does not satisfy this requirement.
8. **Keep focus bullets short:** aim for 50 characters and at most 8 words each. Longer ones may not fit the PPTX column (`R-fit`).
9. **Keep titles to one claim.** When one needs a third line, cut words or split the slide. The build refuses it rather than shrinking the text.

Save the final files in the output folder. If the project path is under read-only `Research/`, use a separate writable destination.

### Template route

Use it only in the cases that "When another route applies" lists.

1. Use the installed `Presentations` skill with `@oai/artifact-tool` from JavaScript ES modules, and its required local documentation, when callable. Probe capabilities as the routing reference specifies.
2. When the current environment cannot import `@oai/artifact-tool`, record the import failure and edit a copy of the selected PPTX at the OOXML layer only (`unzip` -> edit `ppt/slides/slideN.xml` and related package parts -> `zip`). Mark the validation record `[artifact-tool unavailable — direct OOXML edit route]`.
3. Do not use PptxGenJS, `python-pptx`, image-to-PPTX conversion, full-slide rasterization or another PPTX generator.
4. Preserve the template's master, layouts, placeholders, typography and meaningful slide-local structure. Keep text, charts, tables, connectors and simple diagrams editable, and source figures undistorted.
5. Use `pptx-from-layouts` only to profile a template or reason about real layout semantics. Use the installed Anthropic `pptx` validator by invocation only, as a structural second opinion, preferably with `--original` against the selected template. Its proprietary files and text must not be copied or adapted into this skill.
6. Create equations with `scripts/native_equations.py`, which replaces whole named text-box slots, so give an inline expression its own slot or rewrite it as prose. Accept a result as native only after Microsoft PowerPoint opens, Linear↔Professional converts, saves and reopens it. When PowerPoint is absent or the round trip fails, use the SVG fallback: `scripts/render_latex_svg.py`, then `scripts/replace_svg_equations.py`, labelled `[native equation unverified]`. The fallback must embed both the SVG and its PNG. Structural OMML presence alone never proves PowerPoint editability. Never silently downgrade to Unicode or plain text.
7. `scripts/officecli_safe.sh` may inspect and edit the selected template copy. It enforces `OFFICECLI_NO_AUTO_INSTALL=1`, `OFFICECLI_SKIP_UPDATE=1`, and `OFFICECLI_NO_AUTO_RESIDENT=1`, blocks installation/MCP/skills/watch/update and non-allowlisted commands, and is never a second generator. Use a fresh task-owned file path to avoid an existing resident, flush with guarded `save` before another tool reads it, and validate the package after editing. See the routing reference for limits.

### Starter file for hand editing

`scripts/init_deck.py --out <draft.pptx> [--dag-spec <spec.json>] [--ledger-dir <workspace>]` generates a new v4/3 starter deck from the baseline `research-ppt-header-template.pptx` and the layout code, and fills in what the spec gives. It does not read `research-ppt-template-pack.pptx`, which is the same generator's output for all eight layouts. It is for a user who wants to write in PowerPoint, not a second way to author a deck: nothing in it is checked against a source.

`--dag-spec` is one JSON object. Only `nodes` shapes the argument map; every other field is text the starter slides show:

- top level: `title`, `core_message` and `meta` (cover), `dag_headline`, `nodes`, `conclusion_headline` or `conclusion` (the closing headline), `uncertainty`, `next_decision`;
- every node: `id`, `claim`, `depends_on`, `role`, `exhibit` (`diagram`, `equation`, `graph` or `table`), and optionally `layout`;
- by exhibit: equation `latex`, `symbols`, `assumptions`, `interpretation`, `steps`; diagram `steps` (title and body pairs), `bullets`; graph `bullets`; table `headers`, `rows`, `conclusion`.

Missing cover text, claims, equation fields, steps, graph bullets, table cells, uncertainty or decision appear as `[FILL]`. Three places show an instruction sentence instead: the table's `conclusion` strip, the diagram's `bullets`, and the graph's figure frame, which no field fills. The cover also keeps the label `RESEARCH UPDATE`. Replace all of these before delivery; no gate looks for them.

Run `scripts/validate_contract.py --preflight` with the documented Python dependencies before a local build; default contract validation remains dependency-free. Keep the nine active skill/interface/reference documents separate from `validation-record.md` (execution history); new reports go to the task output or a reports folder, not new skill documents.

## Content and visual rules

- Give each slide one main idea and a single declarative claim sentence as its headline (`one sentence = one slide`).
- Pair each slide's claim with concrete visual or structured evidence (**diagram, graph/chart, or table**) so arguments are shown visually rather than buried in prose walls; open content after the cover with a front-loaded **Claim DAG** (Slide 2) linking major claims (`C1..Cn`).
- Make comparisons, processes, hierarchies, relationships, and statistics visibly legible rather than converting them into text dumps.
- Prefer concise claims and a suitable layout over shrinking text.
- Use 20 pt as the default minimum for explanatory prose and result bullets (UD2). Titles, labels, citations, and compact diagram annotations may follow the visual hierarchy. Rewrite or recompose before using smaller narrative text.
- Before accepting a line wrap, expand the text box within the available column or panel, then shorten the sentence without losing its claim. Do not add manual line breaks merely to fill a narrow draft box; preserve one line when the layout has enough width.
- Make scientific result panels the dominant visual evidence on result slides. Crop compound source figures to the panels needed for the claim and enlarge the panels themselves; do not count a larger empty frame as figure enlargement.
- Explain results with restrained bullet points. Avoid colored cards or boxes unless they encode a real grouping, state, warning, or comparison.
- For text intended to fill aligned boxes, use native paragraph alignment plus controlled line breaks. Keep words intact and verify the saved result in PowerPoint rather than trusting a render alone.
- Keep research uncertainty, controls, and limitations visible when they affect interpretation.
- Keep notation local and stable. Define symbols before use, match notation across comparison slides, and state the verbal consequence of every displayed equation.
- Assign each displayed equation a visual role before sizing it. Keep equations with the same role at a consistent rendered glyph scale, within roughly 10 percent across the deck. v4/3 sets every display equation at the token size, 28 pt. On the template route use a restrained 28–32 pt equivalent for a primary equation and 24–28 pt for a supporting equation; preserve aspect ratio and recompose the slide instead of enlarging an equation to fill an available box.
- Use one main equation per slide by default. Use two only for a direct before-to-after derivation; otherwise split the explanation instead of shrinking equations or 20-pt prose.
- Give one slide one topic and only the content its purpose needs; do not list items for completeness. Size floors are shares of the body size (table cells 0.6, figure labels 0.46875): when content does not fit at its floor, split the slide instead of shrinking it, and shorten a figure label rather than set it smaller.
- **Visual abundance, corresponding tables, and balanced evidence:** keep at least 60% of content slides carrying a figure, chart, or diagram (`visual_ratio >= 0.60`, audited) while keeping `table_ratio <= 0.35`. Pair primary graphs/figures with corresponding complementary tables (`split`/`split_60_40`) for exact values, matched conditions, variance/`n`, or failure counts (`table_reason` when intentionally echoing exact lookup keys). Never show one-sided or cherry-picked data: pair reported gains with matched baselines/controls, variance/`n`, and negative, losing, or failure cases.
- **Balanced prose and visual proportion:** target ~55–75% visual area paired with 2–3 concise explanatory bullets (~12–36 words, `<= 14` words/bullet) per content slide; avoid both prose walls and bare unexplained figures.
- **Single topic per slide group:** keep every numbered section contiguous and dedicated to one coherent topic (`section_topic`, audited). Open a new section whenever the topic shifts.
- **Paper main-figure coverage and safe adaptation:** on paper decks, incorporate most or all main-text figures across dedicated slides and record any intentionally omitted figure with its reason in the outline/ledger. Presentation-clarity edits (`annotate`, `highlight`, `recompose`, `relabel`, `mask_clutter` via `prepare_image.py --png`, faithful A2-palette SVG schematic redraws, data-grounded `chart` replots) are allowed when labeled `Adapted from Fig. X` with provenance, while altering underlying measurements, curves, error bars, or microscopy pixels remains strictly forbidden.
- Keep whitespace purposeful and make every container hug its content. Purposeful whitespace separates groups, frames a focal exhibit, or carries the baseline grid; dead whitespace is air inside a box that nothing uses. Three classes are defects: a stretched hollow container whose drawn content leaves more than 45 percent of its height empty, a padded `viewBox` or oversized node whose ink covers less than 0.78 of the figure width or 0.72 of its height, and an orientation mismatch between the figure and its panel. Shrink the container to its content instead of stretching the content to the container.
- Choose the layout from the figure's aspect ratio, not from the slide's habit. A figure whose natural `W/H` is 2.2 or more, or that shows four or more horizontal stages, belongs in `wide` or `stack` and never in `split`, `split_60_40` or `algo_grid`; `0.8-1.8` belongs in a split family. Check the rendered label floor after placing it: every figure label must still render at 12.5 px or more on the 1280 px stage (9.375 pt at 960 pt, 0.46875 of the body), so re-author a wide pipeline rather than scaling it into a half panel.
- Avoid dashboard-card layouts, decorative gradients, generic AI wording, unsupported citations, and image-only slides.
- Use no title band in a v4/3 deck. The navy-to-slate band belongs to the frozen `/1` and `/2` look and to templates that already have it.
- Keep to three chromatic roles on a slide: blue, teal and warm. Navy and the neutrals do not count. When a chart needs more series, separate them with markers and dashes, not with a fourth colour.
- Do not write a word that `theme/policy.json` bans in any text you author, figure labels included. A mathematical symbol and the inside of a source picture are exempt.
- Add on-slide citations only when the audience needs them; keep complete provenance in speaker notes.

## Quality gate

A gate that has never been run against a known-bad slide is not evidence, and a gate proves only what it measures: state which box each number divides by. `references/v4-html-pipeline.md` records these rules as S1-S6.

Before delivery:

1. Render every slide.
2. Inspect every rendered slide at full size, and compare every generated raster with the figure it came from. A PNG that repeats itself is a tiled capture, not a drawing, and it passes every structural check; Stage 2 asserts this mechanically as R9.
3. Repair unintended overlap, clipping, wrapping, unresolved placeholders, distorted figures, broken connectors, and chart/data mismatches. Repair dead whitespace and aspect mismatch in the same pass: hollow containers with more than 45 percent empty height, padded `viewBox`es, figures whose natural `W/H` is 2.2 or more sitting in a split-family panel, and labels that render below the 12.5 px floor. `--browser-check` asserts these four as R7-a/b/c, and refuses a figure label whose contrast is too low (R-contrast: 4.5:1 in `/3`, 3.0:1 in `/2`). Judge the air **against the panel on screen, not against the figure's own `viewBox`**: a drawing can fill its `viewBox` and still reach a third of its panel (R7-d, min 0.78 of the panel width and 0.70 of its height), and the gaps between the drawings themselves are bounded ink to ink (R8-a: 48 px between a stacked pair, 64 px down to the prose). The drop from the header to the first ink is reported, not gated — when a figure's own aspect cannot fill a 16:9 slide, say so with the measurement and name it as held for a redraw rather than passing it in silence.
4. Where Microsoft PowerPoint is available, open the saved PPTX in it and inspect slides containing dense text, justified text, and large result figures. Repair native wrapping or alignment differences, then save the deck in PowerPoint when native formatting was changed. Without PowerPoint, report that native wrapping and equation editability are unverified.
5. Run OpenAI `slides_test.py` and the installed Anthropic structural validator where they are installed, and any template-specific fidelity check, after the final save. Pass the selected template as the validator baseline when supported.
   Also run the saved-deck gate: from `scripts/`, `python3 -m v4.verify DECK.pptx`, where DECK is an absolute path or relative to `scripts/`; from the vault root, `PYTHONPATH=skills/research-ppt/scripts python3 -m v4.verify DECK.pptx` with a vault-relative path. It uses the Python standard library alone, so it needs no `uv` environment and no installed package. Exit 1 means a violation (R-size, R-font, R-bold, R-face, R-fit; fix the deck), exit 0 passes with warnings and `undetermined` runs it could not judge, exit 2 means an unreadable file or a non-`.pptx` argument. `v4_to_pptx.py` already runs this gate before it publishes; run it again after every later edit or PowerPoint save. `R-fit` compares shape coordinates only (prose ends inside the body; the canvas keeps the bridge's gap above it); it cannot see text that wraps past its own box in PowerPoint.
6. Produce a contact sheet after repairs for user review.
7. Classify each new comment as a global preference, purpose-profile rule, approved reference, or invocation-only exception before changing persistent files.
8. Apply feedback promotion deliberately. Explicit future-default language promotes immediately. Otherwise keep the change invocation-only until the same preference recurs in at least two independent decks; then record it as a candidate and request confirmation before changing a persistent file. Route global visual preferences to `SecondBrain/ppt/design-profile.md`, presentation-job rules to `references/purpose-profiles.md`, evidence-specific rules to `references/evidence-treatments.md`, and call-specific fixes only to the ledger.
9. Update only invalidated stages and rerun only the checks affected by the revision.
10. Report the final PPTX path, the defaults you used, who approved the prototype, source provenance, checks performed, remaining uncertainty, contact-sheet path, and any feedback promotion or persistent preference update.

Do not declare the deck complete before the agent-side checks pass and the user has received the contact sheet for final review.
