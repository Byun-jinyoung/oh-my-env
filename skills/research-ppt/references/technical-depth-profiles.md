# Technical-depth profiles

Select one depth independently of the presentation-purpose profile. Purpose decides why the deck exists; depth decides how much theory, mathematics, and algorithmic detail the audience needs to reproduce the explanation.

## Overview

- Use for orientation, terminology alignment, or a short cross-field introduction.
- Show the central state change, one governing relationship when essential, and the practical consequence.
- Omit derivations and pseudocode unless the audience cannot understand the mechanism without them.
- Label omitted technical details in speaker notes; do not imply completeness.

## Research update depth

- Default for colleague-facing interim results.
- Explain enough mechanism and mathematics to interpret the reported evidence: affected state, insertion point, update rule, important controls, and one training or inference distinction when relevant.
- Include the exact objective or update equation behind each changed method component.
- Summarize established derivations and algorithms, then point to their source in speaker notes.

## Theory-heavy

Use when the presentation teaches, defends, or compares a mathematical method for researchers. Build the explanation from obligations, not an arbitrary equation count.

Required method sequence:

1. **Definition and notation:** define state, time or index, distribution, model output, conditioning variables, and operators before first use.
2. **Governing equation or objective:** show the equation that specifies the method's dynamics or training target and state what each term controls.
3. **Derivation bridge:** include the non-trivial step that connects the definition to the implemented objective or update. State assumptions and skipped algebra explicitly.
4. **Training algorithm:** identify inputs, sampled variables, target construction, loss, parameter update, and computational loop.
5. **Sampling or inference algorithm:** identify initialization, local update, discretization or solver, stopping condition, and output.
6. **Connection or contrast:** show the mathematical relationship to the baseline or nearest alternative using matched notation.
7. **Assumptions and failure boundary:** distinguish what is exact, estimated, discretized, approximated, or unsupported by the supplied evidence.

For every displayed equation, assign one role: definition, governing equation, objective, derivation step, update rule, estimator, or diagnostic. Define symbols on the slide or immediately adjacent slide, then state the verbal consequence. One main equation per slide is the readability default; use two only for a direct before-to-after derivation. Split the slide instead of shrinking equations or explanatory prose.

For every algorithm slide, pair editable pseudocode or numbered native steps with the governing equation. A process diagram alone does not satisfy the algorithm obligation.

Do not fill a missing derivation from memory. Mark it unsupported, search only the authorized source scope, and request a source if the obligation remains unresolved.
