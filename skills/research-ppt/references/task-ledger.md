# PPT task ledger

Keep this file in the task-local workspace. Update a stage immediately when its output or input changes.

## Request fingerprint

- Request summary:
- Created:
- Last updated:
- Output folder:
- Source fingerprints: <path, size, mtime or hash>
- Template fingerprint:

## Classification

### Known

### Unknown

### Needs verification

### Excluded

## Effective contract

- Audience:
- Purpose profile:
- Technical-depth profile:
- Central message:
- Desired discussion, decision, or takeaway:
- Preference precedence used:
- Call-specific exceptions:

## Content obligation matrix

| Topic or method | Definition/notation | Governing equation/objective | Derivation bridge | Training algorithm | Sampling/inference algorithm | Connection/contrast | Assumptions/failure boundary | Status |
|---|---|---|---|---|---|---|---|---|

## Stage state

| Stage | Status | Input fingerprint | Output path or evidence | Invalidated by |
|---|---|---|---|---|
| preflight | pending | | | input path or scope change |
| evidence analysis | pending | | | source or result change |
| message and outline | pending | | | audience, purpose, message, or evidence change |
| layout plan | pending | | | outline, template, or preference change |
| build | pending | | | layout or implementation change |
| rendered QA | pending | | | PPTX change |
| PowerPoint-native QA | pending | | | PPTX or native formatting change |
| structural QA | pending | | | final save |
| contact sheet | pending | | | final render change |
| user review | pending | | | new feedback |

Use only `pending`, `in_progress`, `passed`, or `invalidated`. Do not reset a passed stage unless an invalidating input changed.

## Slide issue ledger

| Slide | Issue | Failure class | Fix | Verification | Status |
|---|---|---|---|---|---|

Failure classes: content analysis, evidence selection, layout, PPTX structure, PowerPoint-native rendering, provenance.

## Feedback classification

| Feedback | Scope | Destination | Affected stage | Promotion decision | Evidence |
|---|---|---|---|---|---|

Scopes: global preference, purpose profile, approved reference, invocation-only.

Promotion decision values: `current deck only`, `candidate`, or `promoted`. Promote immediately when the user explicitly states a future default. Otherwise keep feedback invocation-only until the same preference recurs in at least two independent decks; then record it as a candidate and request confirmation before changing a persistent contract. Purpose-specific feedback updates `purpose-profiles.md`; evidence-treatment feedback updates `evidence-treatments.md`; global visual defaults update `SecondBrain/ppt/design-profile.md`; direct template edits update only the selected approved template contract.

## Completion evidence

- Individual slide renders inspected:
- PowerPoint-native inspection:
- Overflow and structural checks:
- Font, aspect ratio, notes, and provenance checks:
- Contact sheet:
- Remaining uncertainty:
