# Research PPT Outline Contract

Write the outline before authoring the PPTX. Keep it in the task-local workspace, not in the final output directory.

```markdown
# <Deck title> — Outline

- Audience: fellow researchers
- Purpose profile: <research update | method explanation | result review | general explanation | decision proposal>
- Technical-depth profile: <overview | research update depth | theory-heavy>
- Core message: <one sentence>
- Discussion or decision needed: <specific outcome>
- Visual direction source: <request | selected template | approved reference | design profile>
- Effective preference sources: <precedence-ordered sources>
- Invocation-specific exceptions: <deck-local overrides>
- Source paths: <resolved paths>
- Output path: <authorized writable folder outside read-only source trees>

## Claim DAG (Slide 2 — placed immediately after Cover)

| Node | Claim (one declarative sentence) | Depends on | Primary exhibit (diagram / graph / table) | Slide |
|---|---|---|---|---|
| `C1` | `<single claim sentence>` | `—` | `<diagram | graph | table>` | `S3` |
| `C2` | `<single claim sentence>` | `C1` | `<diagram | graph | table>` | `S4` |

## Section / Topic Groups

Keep every numbered section contiguous and dedicated to a single coherent topic (never mix unrelated topics inside one section; open a new section when the topic shifts).

| Section number | Single topic name | Contiguous slides | Why grouped |
|---|---|---|---|
| `1` | `<Topic>` | `S1–S2` | `<single coherent topic>` |

## Paper Main-Figure Coverage (paper decks only)

Default to using most or all main-text figures from the source paper; log any intentionally omitted main figure with its reason.

| Figure | Slide | Treatment (`reproduced` / `adapted` / `schematic redraw` / `chart replot` / `omitted + reason`) |
|---|---|---|
| `Fig. 1` | `S3` | `<treatment and Adaptation note if adapted>` |

## Content obligation matrix

| Topic or method | Definition and notation | Governing equation or objective | Derivation bridge | Training algorithm | Sampling or inference algorithm | Connection or contrast | Assumptions and failure boundary | Source |
|---|---|---|---|---|---|---|---|---|
| `<topic>` | `<slide or N/A with reason>` | `<slide or N/A with reason>` | `<slide or N/A with reason>` | `<slide or N/A with reason>` | `<slide or N/A with reason>` | `<slide or N/A with reason>` | `<slide or N/A with reason>` | `<resolved path>` |

## Slide `<n>` — `<single declarative claim sentence (one sentence = one slide)>`

- Section group (single topic): `<number — topic>`
- Narrative role: `<context | claim-dag | claim | evidence | method | uncertainty | decision | close>`
- Primary exhibit: `<diagram | graph | table | equation+diagram>`
- Claim (one sentence): `<exact single sentence headline matching Claim DAG node>`
- Main idea: <one sentence>
- Claim limit: <what this slide does not establish>
- Evidence: <resolved source path and precise object, table, result, or claim>
- Evidence type: <method | compound figure | numeric comparison | result | sequence | hierarchy | equation | qualitative example | uncertainty | text>
- Equation role: <none | definition | governing equation | objective | derivation step | update rule | estimator | diagnostic>
- Symbols introduced: <symbol = meaning, domain, unit or shape>
- Derivation obligation: <none | source-backed step and assumptions | unsupported and requested>
- Algorithm obligation: <none | training | sampling or inference | both; identify inputs, loop, update, stopping, output>
- Treatment: <editable chart | table | native-shape diagram | comparison | process | source figure | concise text>
- Method obligation: <if applicable: affected state, insertion point, evaluation timing, and update effect>
- Speaker notes: <source provenance and essential explanation>
- Layout intent: <why this composition fits the evidence>
- Validation focus: <wrapping | alignment | figure scale | chart fidelity | equation | provenance>
```

Before authoring, perform a Ghost Deck check: read only the ordered action titles. They must form a source-supported argument from problem through evidence to conclusion. Repair a missing logical bridge in the outline before choosing artwork; retain uncertainty in the title when the evidence is conditional.

Use one primary exhibit per evidence slide and one explicit conclusion sentence that follows from it. Aim for `visual_ratio >= 0.60` across content slides (`table_ratio <= 0.35`), pairing primary graphs/figures with corresponding complementary tables (`split`/`split_60_40`) for exact metrics, matched conditions, variance/`n`, or failure counts. Balance ~55–75% visual area with 2–3 concise bullets (~12–36 words) per slide, and avoid one-sided or cherry-picked data by pairing gains with matched baselines and negative/losing/failure cases. An exhibit can be a matched comparison or a short derivation when the comparison itself is the claim. Keep the exhibit, action title and conclusion aligned; a theory-heavy slide still owes its definition, assumptions and algorithm obligations.

Include a cover, only the evidence-bearing slides needed for the core message, and finish the main argument with Conclusions that state the supported takeaway and next research decision or question. Place a References slide or source appendix before the final Conclusions when needed. Do not create a back cover that only says “Thank you” or “Questions?”.

Record the precise source object and whether each exhibit is reproduced, adapted, or newly drawn. Give audience-needed citations on the slide and complete provenance in notes; unresolved attribution or reuse permission remains explicit. The existing template and UD2 20 pt prose floor take precedence over external style suggestions; the 28–32/24–28 pt equation-role sizes remain unchanged.

Provenance: independently written argument/visual rules informed by [academic-pptx-skill](https://github.com/Gabberflast/academic-pptx-skill); its MIT LICENSE conflicts with SKILL YAML claiming Proprietary terms in LICENSE.txt, so no skill text, code or assets are copied or installed (including its PptxGenJS examples).

For theory-heavy decks, every method row in the content obligation matrix must be satisfied or marked `N/A` with an audience- and purpose-specific reason. Do not use a fixed equation quota as a proxy for coverage.
