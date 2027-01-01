# Research PPT skill validation record

## 2026-08-10 — Direct OOXML fallback exception

- Change basis: explicit user approval on 2026-08-10 to add a narrow §Build 3 exception and proceed with the Raygun deck build.
- Changed contract: `SKILL.md` §Build 3 keeps `@oai/artifact-tool` as the required default authoring runtime and adds only one fallback for environments that cannot import it: direct OOXML editing of a copy of the selected template PPTX.
- Allowed fallback surface: unzip the selected template copy, edit `ppt/slides/slideN.xml` and required related OOXML package parts, then zip the package back to PPTX.
- Still forbidden: PptxGenJS, `python-pptx` as a generator, image-to-PPTX assembly, full-slide rasterization, and template-ignoring new generation.
- Required invariant: editable text, charts, tables, shapes, selected template structure, and slide-local structure remain preserved.
- Required validation marker: `[artifact-tool unavailable — direct OOXML edit route]` whenever the fallback route is used.
- `references/tool-routing.md` now carries the same route boundary so runtime selection and the SSOT build rule remain consistent.

- Validation date: 2026-08-06
- Target: `skills/research-ppt/` (vault-relative)
- Generalized contract:
  - Three independent technical-depth profiles: overview, research-update depth, and theory-heavy.
  - Seven theory-heavy obligations: definition/notation, governing equation/objective, derivation bridge, training algorithm, sampling/inference algorithm, connection/contrast, and assumptions/failure boundary.
  - Purpose-dependent input contract: experimental-results path required only for research updates, result reviews, or empirical claims.
  - Feedback promotion distinguishes explicit future defaults, recurring candidates, and invocation-only corrections.
- Contract validator:
  - Command: `uv run skills/research-ppt/scripts/validate_contract.py`
  - Observed output: `Contract validation passed`, including three technical-depth profiles and all referenced resources.
- Theory-heavy outline dry run:
  - Artifacts: `.research-ppt-skill-eval-20260806/ppt-task-ledger.txt` and `.research-ppt-skill-eval-20260806/theory-heavy-outline.txt`.
  - Observed result: PASS; 12 slide roles, 13 required fields per slide, seven content obligations, three existing local source paths, and correct exclusion of an experimental-results path for a non-empirical method explanation.
  - Scope: validates generalized intake, evidence analysis, and outline behavior. It does not claim a new PPTX render or PowerPoint-native QA.
- Equation regression suites:
  - Command: `uv run --with pytest --with pydantic --with lxml --with latex2mathml --with typer pytest -q skills/research-ppt/tests/test_native_equations.py skills/research-ppt/tests/test_svg_equations.py`
  - Observed output: `........... [100%]` and `11 passed in 3.47s`.
  - Native coverage: candidate OMML creation, absent-slot failure, shipped `frac`/`sqrt`/`mathcal`/`lVert` constructs, non-identity and absolute OOXML relationships, notes-only provenance migration, and idempotent rerun.
  - Headless coverage: manifest-selected slot replacement, paired SVG and PNG fallback embedding, Office SVG extension relationship, centered contain-fit geometry, and aspect-ratio preservation.
  - Portability: XSLT-dependent cases use a `skipif` when Microsoft Word's `mathml2omml.xsl` is absent. Native acceptance still requires an observed PowerPoint open, Linear↔Professional conversion, save, close, and reopen cycle; structural tests alone do not certify it.
- Theory-heavy headless E2E:
  - Artifact: `Study/GenerativeModel_study/Diffusion_and_Flow_Matching_Study_v2.pptx`; the original `Diffusion_and_Flow_Matching_Study.pptx` retained SHA-256 `5b80c2c348c6c4aea2ebbb98b9015a26d98ab20a9ef35928e438310ec13a1863`.
  - Scope: three local MIT6.S184 Study notes only; 13 slides cover notation, governing equations, derivation bridges, training, inference, score–velocity connection, and evidence limits.
  - Package result: 13 slides, 13 speaker-note parts, 17 LaTeX provenance records, 17 SVG originals, 17 PNG compatibility fallbacks, zero remaining equation slots, and a clean ZIP package.
  - Visual result: macOS Quick Look produced a 13-slide HTML preview; it was normalized to one slide per page and rendered to 13 PNGs. Every full slide and the contact sheet were inspected. One clipped title and four narrow double-digit page-number boxes were corrected and re-rendered.
  - Equation status: `[native equation unverified]`. External OMML candidates failed the PowerPoint save round-trip, so the accepted deck uses LaTeX-derived SVG with PNG compatibility fallback. Equations remain visually faithful but are not editable Office Math.
  - PowerPoint automation status: the final post-processed deck could not be re-saved through AppleScript because the running PowerPoint automation channel returned error `-9074`; Quick Look render and package checks are the verified headless acceptance surface.
- Ruff:
  - Command: `uv run --with ruff ruff check` over all equation scripts and both equation test modules.
  - Observed output: `All checks passed!`.
- Python rule checker:
  - Command: `python3 .../skills/programming/scripts/python/check-no-excuse-rules.py` over the contract validator, all equation scripts, and both equation test modules.
  - Observed output: `no violations in 7 file(s)`.
- Skill package validator:
  - Command: `uv run --with pyyaml .../skill-creator/scripts/quick_validate.py skills/research-ppt`
  - Observed output: `Skill is valid!`
- Interface YAML: `openai.yaml parse passed` with PyYAML.
- Whitespace gate: 12 changed artifacts checked; zero trailing-whitespace findings.
- Size gate: the no-excuse checker reports no oversized module; SVG fallback tests are separated from native-equation tests by responsibility.
- Unavailable checks:
  - `basedpyright` and `yaml-ls` are unavailable because their installation was previously declined; runtime, Ruff, YAML parse, and package checks provide the available local coverage.
  - The OMA CLI is unavailable, and `research-ppt` is a vault Codex skill rather than a `.agents/` OMA package; Codex `quick_validate.py` is the package gate used here.

## 2026-11-30 — Wave 1 U5 guarded local route and equation regression

- Scope: existing Stage 2B worktree only; no live-vault publication or commit. Active skill/interface/reference documents remain 8/10; this existing execution record stays at its inbound-linked location. New run outputs belong in task output/reports folders.
- Changes: UD2 20 pt prose floor, shared logical-slide relationship resolver for native and SVG routes, resolved-part SVG read/write/relationship updates, duplicate native-slot refusal, guarded OfficeCLI wrapper, opt-in runtime preflight, provider-neutral source/routing and independently written argument/attribution rules.
- Baseline: Python 3.10 equation suite had 7 passes and 4 failures because current template no longer contains `slide-title`; tests now address existing `section-name` instead. The template binary was preserved. New duplicate-slot and reordered-slide tests reproduced four additional failures before the code repair. Default validation initially rejected the already-current 20 pt design profile because of its stale 24 pt assertion.
- Contract: `python3 skills/research-ppt/scripts/validate_contract.py` PASS. Default validation does not probe or require authoring dependencies.
- Local readiness: `uv run --python 3.13 --with lxml --with latex2mathml --with pydantic --with typer skills/research-ppt/scripts/validate_contract.py --preflight` PASS. Checks cover Python dependencies, Word XSLT, LibreOffice/Poppler/TeX/ImageMagick commands, guarded OfficeCLI behavior, design profile and home-path scan. uv provisioned the minimum-test Python 3.13 runtime and ephemeral dependencies; OfficeCLI and skill/config installation were not performed by this worker.
- Regression: `uv run --python 3.10 --with pytest --with pydantic --with lxml --with latex2mathml --with typer pytest -q skills/research-ppt/tests` — 36 passed. Includes relative/absolute non-identity slide relationships, SVG multi-equation write-back and relationship IDs, external/invalid target rejection, draft/idempotent duplicate-slot refusal, wrapper guard forcing and operation refusal, missing-binary error and default/preflight separation.
- Lint: `uv run --with ruff ruff check skills/research-ppt/scripts skills/research-ppt/tests` PASS. Shell syntax (`sh -n scripts/officecli_safe.sh`) and Codex `quick_validate.py` PASS.
- Runtime probe: `@oai/artifact-tool` import returned `ERR_MODULE_NOT_FOUND`; demo uses `[artifact-tool unavailable — direct OOXML edit route]` on a copy of the approved template. No alternative generator was used.
- Disposable two-slide E2E directory basename: `ppt_u5_e2e.CPEBRRiF` (under host TMPDIR, outside vault). Guarded OfficeCLI edits headers, removes `직사각형 8`, adds 20 pt body/conclusion text and named equation slots, and flushes before external readers. Logical slide 2 deliberately points to `ppt/slides/slide9.xml` with its own notes part.
- Native candidate: two candidate OMML equations plus two exact LaTeX note records survived a subsequent guarded OfficeCLI header edit/flush; OfficeCLI validation and the installed Anthropic validator with `--original` both PASS. This proves package preservation only.
- Headless output: two SVG originals plus PNG compatibility fallbacks and two LaTeX note records; final OfficeCLI and Anthropic `--original` validation PASS. LibreOffice exported a two-page PDF; Poppler rendered both PNGs. Both full slides were inspected. Initial excessive/different equation scale was corrected to a shared 30 pt equivalent TeX glyph scale, then both slides were rendered and inspected again with no clipping or guide outline.
- Package audit: ZIP integrity, resolved slide/notes paths, zero guide shapes, body/conclusion runs >=20 pt, and per-slide equation/provenance all PASS. Read-only template matches live/WT SHA-256 `9c879934b3a3609bd4f36920227a49d256377470bc393dbab42cd3bde215362d`.
- Remaining certification: `[native equation unverified]`. Microsoft PowerPoint open/Linear↔Professional/save/close/reopen was not performed; no native-editability acceptance is claimed. OpenAI `slides_test.py` was unavailable with the local Artifact Tool runtime. LibreOffice/Poppler inspection certifies only the observed headless rendering.
- Upstream attribution check: fetched `academic-pptx-skill` SKILL and LICENSE directly; MIT LICENSE conflicts with the SKILL YAML's Proprietary/LICENSE.txt declaration. Retained only independently written planning/visual rules, no imported skill text, scripts, assets or PptxGenJS route.
- Protected-path audit found nine Python 3.12 bytecode cache files created by the installed validator invocation; removed only those newly generated files and added `PYTHONDONTWRITEBYTECODE=1` guidance for future validator calls. A concurrent hook session changed only project `.agents/state/` runtime records; those records were preserved, so no claim of byte-identical runtime state is made.
