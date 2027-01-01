# Purpose profiles

Select one primary profile. Combine profiles only when the request explicitly has multiple presentation jobs. Pair it with one independent technical-depth profile from [technical-depth-profiles.md](technical-depth-profiles.md); purpose determines the narrative job, while depth determines the required theory, mathematics, and algorithm detail.

## Shared deck-balance defaults (all profiles)

- Keep every numbered section group contiguous and dedicated to one coherent topic (`section_topic`). Open a new section whenever the topic shifts.
- Maintain rich visual coverage (`visual_ratio >= 0.60`, `table_ratio <= 0.35`): pair primary graphs/figures with corresponding complementary tables (exact values, variance/`n`, matched conditions, failure counts) and never present one-sided or cherry-picked data without matched baselines and negative/losing/failure cases.
- Balance prose and visual area per slide (~55–75% visual area + 2–3 concise bullets, ~12–36 words); avoid both prose walls and bare unexplained figures.
- On paper decks, incorporate most or all main-text figures across dedicated slides (logging omissions) and allow provenance-tracked presentation adaptations (`Adapted from Fig. X`) without altering underlying measurements.

## Research update

- Audience: colleagues who know the broader project.
- Order: current question → change since last update → evidence → uncertainty → discussion or next experiment.
- Emphasis: comparison fairness, run identity, controls, variance/`n`, negative/failure cases, and limitations.
- Default evidence: dominant result panels and editable comparison charts paired with corresponding control/lookup tables, plus a compact method recap.

## Method explanation

- Audience: technical peers evaluating how the method works.
- Order: problem → insertion point → affected state → mechanism → update rule → guards → evidence → limits.
- Required mechanism fields: where the intervention is applied, when it is recomputed, what baseline path remains, and what the mathematical update changes.
- Result slides support the mechanism (paired with controls and failure cases); they do not replace it.

## Result review

- Audience: collaborators deciding what the results imply.
- Order: question → evaluation contract → primary comparison → secondary evidence → alternatives → decision.
- Emphasis: exact metric direction, matched conditions, variance or replicate limits, negative/losing/failure cases, and alternative explanations.
- Default visual: dominant result panels/charts balanced with corresponding complementary tables and 2–3 concise interpretation bullets.

## General explanation

- Audience: defined by the current request; do not assume research expertise.
- Order: context → central idea → two to four supporting explanations → example or evidence → takeaway.
- Emphasis: conceptual hierarchy, terminology control, and progressive disclosure.
- Do not import research-only conventions such as experimental caveat slides unless the evidence requires them.

## Decision proposal

- Audience: people choosing among actions.
- Order: decision → criteria → options → evidence → trade-offs → recommendation → unresolved risk.
- Keep recommendation and evidence visually distinct.
- Do not hide material uncertainty or rejected alternatives.
