---
name: research-ppt
description: Create or revise an editable local PPTX for research updates, method explanations, result reviews, and theory-heavy teaching from explicitly scoped project, result, and source paths. Use when a researcher needs evidence-grounded slides that reflect the audience, presentation purpose, technical depth, persistent preferences, and claim-specific evidence while remaining editable and visually verified.
---

# Research PPT

Create evidence-grounded, editable PPTX decks in Claude, Codex, or Antigravity. Use OpenAI Presentations with `@oai/artifact-tool` as the default authoring runtime; when it is unavailable, use the approved template-copy Direct OOXML fallback in the routing contract. Use other presentation skills only for bounded planning, profiling, or validation. Do not assemble slide images into a PPTX.

## Required inputs

Require all of the following before creating any deck:

- research-project path;
- one or more source paths.

Require an experimental-results path when the purpose is research update or result review, or when the deck makes an empirical performance claim. A method explanation, theory-heavy teaching deck, or decision proposal without empirical claims may omit it; record experimental results as excluded rather than inventing a placeholder path.

Accept an optional PPTX or POTX template path and an optional visual direction. Resolve every path before reading it. If any required input is absent or the evidence is insufficient, stop and request the missing path or material.

Resolve audience, presentation purpose, desired takeaway or decision, technical depth, and the purpose-dependent input contract before outlining. For an ordinary interim update, use fellow researchers, the research-update purpose, and research-update depth unless the request says otherwise. When the user asks to teach, defend, derive, or mathematically compare a method, select method explanation and theory-heavy depth. Ask one focused question when the request supports more than one materially different choice.

Resolve `VAULT_ROOT` without relying on where this skill is installed (a global install links to a copy outside the vault). Take the first candidate that contains `SecondBrain/ppt/PROJECT.md`, as `scripts/vault_root.py` does:

1. an explicit `VAULT_ROOT` environment variable or a vault path the user supplied (if given and invalid, stop; do not fall through to another vault);
2. the parent of this skill's `skills/` directory;
3. the current working directory, then its git toplevel;
4. `$HOME/PROject/vault`.

Without a vault, the routes differ:

- The v4 HTML/SVG route (`scripts/build_v4.py`, [references/v4-html-pipeline.md](references/v4-html-pipeline.md)) is standalone and needs no `VAULT_ROOT`.
- The editable PPTX route continues with the built-in `references/*.md` and the 20 pt prose floor, using a user-supplied or project-folder PPTX/POTX template; record `SecondBrain/ppt/* unavailable` in `ppt-task-ledger.txt`. If no template exists either, stop and ask for a template path, or offer the standalone v4 HTML/SVG route.
- `scripts/validate_contract.py --standalone` checks skill-local files only; `--vault-root PATH` selects a vault explicitly.

With a resolved vault, use:

- `${VAULT_ROOT}/SecondBrain/ppt/PROJECT.md` as the project contract;
- `${VAULT_ROOT}/SecondBrain/ppt/design-profile.md` as the persistent preference profile; and
- `${VAULT_ROOT}/SecondBrain/ppt/reference-template.md` as the screen-derived visual contract when no PPTX/POTX is selected; and
- `${VAULT_ROOT}/SecondBrain/ppt/references/` only for user-approved visual references.

Read the project contract, design profile, and reference-screen template before planning. Do not infer visual preferences from unrelated vault content.

Read [references/tool-routing.md](references/tool-routing.md) before probing runtimes or choosing an authoring path. Record the probe results; installed files alone do not prove callable behavior.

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
2. Search only explicitly authorized paths within `Paper/`, `Study/`, `wiki/`, `SecondBrain/`, and read-only `Research/` when those sources are insufficient. This list does not authorize searching the entire vault. Preserve `Research/` and all analysis-file protections; write decks and derivatives to a separately authorized output folder outside read-only source trees.
3. Do not browse the web, fill factual gaps, or invent data.
4. Record every source path and non-trivial claim source in the relevant slide's speaker notes.

## Template and visual precedence

Apply visual decisions in this order:

Treat an explicit invocation-specific direction as a current-call exception. Do not promote it to a persistent preference unless the user explicitly says it should apply to future decks.

1. Explicit direction in the current request.
2. A user-selected PPTX template.
3. Explicitly approved reference decks or slides.
4. The selected presentation-purpose profile in [references/purpose-profiles.md](references/purpose-profiles.md).
5. The persistent user design profile.
6. The conservative research-colleague default.

If no template path is supplied, search only the research-project folder for PPTX or POTX candidates. Show the candidates and ask the user to choose one. Copy and edit only the selected template. If no candidate exists and a vault was resolved, bootstrap from `${VAULT_ROOT}/SecondBrain/ppt/research-ppt-template-pack.pptx` (built directly from the canonical header baseline `research-ppt-header-template.pptx` with `직사각형 8` already stripped) using `scripts/init_deck.py`, or copy `research-ppt-header-template.pptx` directly, following its exact geometry in `reference-template.md`; do not auto-select a style from topic keywords.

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
11. Write the outline in a task-local temporary workspace using [references/outline-contract.md](references/outline-contract.md).

For a method paper or method-update deck, the outline must explain the mechanism before result slides. Extract mechanism details from approved source PPTX slides when available, then state: the state or representation being modified, the intervention's insertion point, when it is evaluated, and how it changes the base update. Do not substitute a generic workflow or results-only summary.

For theory-heavy depth, order the method explanation so a researcher can trace definition → governing equation or objective → non-trivial derivation bridge → training algorithm → sampling or inference algorithm → connection or contrast → assumptions and failure boundary. Assign every displayed equation a role and define its symbols at first use. Do not substitute an equation count for obligation coverage, and do not invent a missing derivation from model memory.

When neither a selected template nor approved references resolve the visual direction, present up to three distinct research-appropriate outline directions for user selection. Do not start PPTX authoring before the outline and visual direction are resolved.

## Build the deck

1. Use the installed `Presentations` skill and its required local documentation when callable; apply the same contract in Claude, Codex, and Antigravity. Probe capabilities as specified in the routing reference.
2. Create a task-local workspace strictly under system `$TMPDIR` (via `mktemp -d`) and remove all temporary build/render artifacts before completion — **NEVER create `.research-ppt-*`, `.af3-red-*`, `.asmd-ppt-*`, or `*_tmp/` directories inside the vault root**. Initialize the Artifact Tool workspace before running a generated module. Record an actual import failure before selecting the approved Direct OOXML fallback.
3. Use `@oai/artifact-tool` from JavaScript ES modules. Do not use PptxGenJS, `python-pptx`, image-to-PPTX conversion, or another PPTX generator. Exception: when the current execution environment cannot import `@oai/artifact-tool`, a user-approved fallback may directly edit a copy of the selected template PPTX at the OOXML layer only (`unzip` -> edit `ppt/slides/slideN.xml` and related package parts -> `zip`). This fallback must preserve editable text, charts, tables, shapes, the selected template, and slide-local structure; it must not use PptxGenJS, image-to-PPTX assembly, full-slide rasterization, or template-ignoring new generation. Mark the validation record `[artifact-tool unavailable — direct OOXML edit route]` whenever this fallback is used.
4. Use `pptx-from-layouts` only to profile a template or reason about real layout semantics. Never hand it authorship of the default deck route.
5. Use the installed Anthropic `pptx` validator by invocation only as a structural second opinion, preferably with `--original` against the selected template. Its proprietary files and text must not be copied or adapted into this skill.
6. Keep text, charts, tables, connectors, and simple diagrams editable. Preserve source figures without distortion.
7. For a selected template, preserve its master, layout, placeholders, typography, and meaningful slide-local structure. Edit the copied template; do not flatten or recreate it as images.
8. Without a selected PPTX/POTX, prefer `scripts/init_deck.py --out <workspace/draft.pptx> [--dag-spec <spec.json>] [--ledger-dir <workspace>]` to instantiate the approved multi-layout starter pack (`research-ppt-template-pack.pptx`) built directly on `research-ppt-header-template.pptx`, OR copy `research-ppt-header-template.pptx` directly and edit its named native header objects in place. Preserve the exact positions, title-band gradient, text alignment, vertical anchors, and default text-frame margins recorded in `reference-template.md`. Remove the copied `직사각형 8` safe-area guide before adding body content (`init_deck.py` strips it automatically); the safe area is a placement rule, never a visible frame. Inspect actual shape names; the current baseline embeds its title text in `title-band` and need not contain `slide-title`. Do not add a top rule or the `LCDD` laboratory ribbon. Treat the screenshot body as example content only; choose each body layout from the claim and evidence rather than copying its figure-table arrangement.
9. Check that Helvetica Neue is usable before authoring visible text. If it is unavailable, stop and report the constraint; do not silently substitute another font.
10. Create every equation from LaTeX source. The bridge replaces whole named text-box slots, so it supports display-equation objects rather than run-level inline math. Promote any inline symbolic expression to its own named equation slot, or rewrite it as prose; never leave it as plain-text or Unicode math. Preserve the exact LaTeX source in speaker notes. Choose the strongest equation route the machine can verify: (a) generate candidate Office Math (OMML) with `scripts/native_equations.py`, then accept it as native only after Microsoft PowerPoint opens, Linear↔Professional converts, saves, and reopens it; (b) when PowerPoint exists without Computer Use, perform the same certification manually or through available platform automation; (c) when PowerPoint is absent or any native round-trip fails, use the SVG fallback with `scripts/render_latex_svg.py`, replace the manifest-selected slots with `scripts/replace_svg_equations.py`, and label the validation record `[native equation unverified]`. The SVG fallback must embed both the SVG original and its generated PNG compatibility fallback; a direct SVG-only image relationship is invalid for cross-renderer acceptance. Structural OMML presence alone never proves PowerPoint editability. Never silently downgrade to Unicode or plain text.
11. Build algorithms as editable numbered steps or pseudocode paired with the governing equation. State inputs, sampled variables, target construction, loop or solver, update, stopping condition, and output as applicable. A process diagram without computation does not satisfy this requirement.
12. Save the final PPTX in the authorized output folder supplied for that invocation; if the project path is under read-only `Research/`, resolve a separate writable output destination. Keep scratch files in the task-local workspace.

In the approved Direct OOXML route only, `scripts/officecli_safe.sh` may inspect and edit the selected template copy. It enforces `OFFICECLI_NO_AUTO_INSTALL=1`, `OFFICECLI_SKIP_UPDATE=1`, and `OFFICECLI_NO_AUTO_RESIDENT=1`, blocks installation/MCP/skills/watch/update and non-allowlisted commands, and is never a second generator. Use a fresh task-owned file path to avoid an existing resident, flush with guarded `save` before another tool reads it, and validate the package after editing. See the routing reference for limits. Run `scripts/validate_contract.py --preflight` with the documented Python dependencies before a local build; default contract validation remains dependency-free. Keep the nine active skill/interface/reference documents separate from `validation-record.md` (execution history); new Stage 2B reports go to the task output or a reports folder, not new skill documents.

### Offline HTML deck (v4)

When the requested deliverable is a browser deck rather than an editable PPTX, build it with `scripts/build_v4.py` (a2 prototype → approved full deck) and follow [references/v4-html-pipeline.md](references/v4-html-pipeline.md).
The PPTX route, its template and its 20 pt prose floor are unchanged; the v4 gates and px floors apply only to the HTML deck.

## Content and visual rules

- Give each slide one main idea and a single declarative claim sentence as its headline (`one sentence = one slide`).
- Pair each slide's claim with concrete visual or structured evidence (**diagram, graph/chart, or table**) so arguments are shown visually rather than buried in prose walls; open content after the cover with a front-loaded **Claim DAG** (Slide 2) linking major claims (`C1..Cn`).
- Make comparisons, processes, hierarchies, relationships, and statistics visibly legible rather than converting them into text dumps.
- Prefer concise claims and a suitable layout over shrinking text.
- Use 20 pt as the default minimum for explanatory prose and result bullets (UD2). Titles, labels, citations, and compact diagram annotations may follow the visual hierarchy. Rewrite or recompose before using smaller narrative text.
- Before accepting a line wrap, expand the text box within the available column or panel, then shorten the sentence without losing its claim. Do not add manual line breaks merely to fill a narrow draft box; preserve one line when the layout has enough width.
- Make scientific result panels the dominant visual evidence on result slides. Crop compound source figures to the panels needed for the claim and enlarge the panels themselves; do not count a larger empty frame as figure enlargement.
- Explain results with restrained bullet points. Avoid colored cards or boxes unless they encode a real grouping, state, warning, or comparison.
- For text intended to fill aligned boxes, use native paragraph alignment plus controlled line breaks. Keep words intact and verify the saved result in PowerPoint rather than trusting the Artifact Tool render alone.
- Keep research uncertainty, controls, and limitations visible when they affect interpretation.
- Keep notation local and stable. Define symbols before use, match notation across comparison slides, and state the verbal consequence of every displayed equation.
- Assign each displayed equation a visual role before sizing it. Keep equations with the same role at a consistent rendered glyph scale, within roughly 10 percent across the deck. Use a restrained 28–32 pt equivalent for a primary equation and 24–28 pt for a supporting equation; preserve aspect ratio and recompose the slide instead of enlarging an equation to fill an available box.
- Use one main equation per slide by default. Use two only for a direct before-to-after derivation; otherwise split the explanation instead of shrinking equations or 20-pt prose.
- Keep whitespace purposeful and make every container hug its content. Purposeful whitespace separates groups, frames a focal exhibit, or carries the baseline grid; dead whitespace is air inside a box that nothing uses. Three classes are defects: a stretched hollow container whose drawn content leaves more than 45 percent of its height empty, a padded `viewBox` or oversized node whose ink covers less than 0.78 of the figure width or 0.72 of its height, and an orientation mismatch between the figure and its panel. Shrink the container to its content instead of stretching the content to the container.
- Choose the layout from the figure's aspect ratio, not from the slide's habit. A figure whose natural `W/H` is 2.2 or more, or that shows four or more horizontal stages, belongs in `wide` or `stack` and never in `split`, `split_60_40` or `algo_grid`; `0.8-1.8` belongs in a split family. Check the rendered label floor after placing it: every figure label must still render at 12.5 px or more on the 1280 px stage (about 13 pt at 960 pt), so re-author a wide pipeline rather than scaling it into a half panel.
- Avoid dashboard-card layouts, decorative gradients, generic AI wording, unsupported citations, and image-only slides.
- The reference template's restrained navy-to-slate title band is permitted. Do not add other decorative gradients.
- Add on-slide citations only when the audience needs them; keep complete provenance in speaker notes.

## Quality gate

A gate that has never been run against a known-bad slide is not evidence, and a gate proves only what it measures: state which box each number divides by. `references/v4-html-pipeline.md` records these rules as S1-S6.

Before delivery:

1. Render every slide.
2. Inspect every rendered slide at full size, and compare every generated raster with the figure it came from. A PNG that repeats itself is a tiled capture, not a drawing, and it passes every structural check; Stage 2 asserts this mechanically as R9.
3. Repair unintended overlap, clipping, wrapping, unresolved placeholders, distorted figures, broken connectors, and chart/data mismatches. Repair dead whitespace and aspect mismatch in the same pass: hollow containers with more than 45 percent empty height, padded `viewBox`es, figures whose natural `W/H` is 2.2 or more sitting in a split-family panel, and labels that render below the 12.5 px floor. For a v4/2 HTML deck `--browser-check` asserts these four as R7-a/b/c. Judge the air **against the panel on screen, not against the figure's own `viewBox`**: a drawing can fill its `viewBox` and still reach a third of its panel (R7-d, min 0.78 of the panel width and 0.70 of its height), and the gaps between the drawings themselves are bounded ink to ink (R8-a: 48 px between a stacked pair, 64 px down to the prose). The drop from the title band to the first ink is reported, not gated — when a figure's own aspect cannot fill a 16:9 slide, say so with the measurement and name it as held for a redraw rather than passing it in silence.
4. Open the saved PPTX in Microsoft PowerPoint and inspect slides containing dense text, justified text, and large result figures. Repair native wrapping or alignment differences, then save the deck in PowerPoint when native formatting was changed.
5. Run OpenAI `slides_test.py`, the installed Anthropic structural validator, and any template-specific fidelity check after the final save. Pass the selected template as the validator baseline when supported.
6. Produce a contact sheet after repairs for user review.
7. Classify each new comment as a global preference, purpose-profile rule, approved reference, or invocation-only exception before changing persistent files.
8. Apply feedback promotion deliberately. Explicit future-default language promotes immediately. Otherwise keep the change invocation-only until the same preference recurs in at least two independent decks; then record it as a candidate and request confirmation before changing a persistent file. Route global visual preferences to `SecondBrain/ppt/design-profile.md`, presentation-job rules to `references/purpose-profiles.md`, evidence-specific rules to `references/evidence-treatments.md`, and call-specific fixes only to the ledger.
9. Update only invalidated stages and rerun only the checks affected by the revision.
10. Report the final PPTX path, source provenance, checks performed, remaining uncertainty, contact-sheet path, and any feedback promotion or persistent preference update.

Do not declare the deck complete before the agent-side checks pass and the user has received the contact sheet for final review.
