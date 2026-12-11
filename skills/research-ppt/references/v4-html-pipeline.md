# v4 HTML/SVG deck pipeline

An offline, single-file HTML deck on a fixed 1280×720 stage, built from a JSON manifest with the Python standard library. It sits beside the editable-PPTX route and does not replace it: use it when the deliverable is a browser deck (review, screen share, print to PDF), and keep the PPTX route, its template and its 20 pt prose floor for every editable-PPTX request.

## Command

```
python3 -B scripts/build_v4.py --manifest <deck>/manifest.json --out-dir <out> --stage a2|full \
    [--approval <approval.json>] [--browser-check]
```

- `a2` renders only the prototype slide (`prototype`, default the first slide) and writes `deck.html` + `receipt.json`.
- `full` renders every slide. It needs `--approval`: the a2 `receipt.json` copied with `"approved": true` added after a person has looked at the prototype. `--approval` with `a2` is rejected.
- `--browser-check` opens the written deck in headless Chromium (Playwright; falls back to an installed Chrome) and clicks Prev, Next, the slide select, Notes and Print All. A console error, page error, non-file request or wrong counter fails the build.
- Exit 0 on success. Exit 2 when the manifest (including a wrong JSON shape), any gate, the browser check or the approval is rejected, or on output I/O failure. Both files are built in a private `.stage-*` folder inside `<out>` and published together only after every check passes; on validation/browser rejection, or when a backup/install failure rolls back cleanly, the existing `deck.html` + `receipt.json` pair stays unchanged. If a restore step itself fails (partial rollback) or the process is killed mid-swap, un-restored originals remain preserved in the named `.stage-*/previous` folder and `receipt.json`'s `output_sha256` exposes any `deck.html`/`receipt.json` mismatch.

Write `<out>` under the task workspace (`$TMPDIR`), never inside the vault or under `Research/`.

## Manifest (`schema: research-ppt-v4/1`)

| Field | Rule |
|---|---|
| `deck_id`, `title` | id matches `[a-z][a-z0-9_-]{0,31}` |
| `sources.<id>` | `{path, sha256}`; JSON file inside the manifest folder; bytes must match `sha256` |
| `values.<key>` | `{source, pointer, format, unit}`; RFC 6901 pointer to a scalar, Python `format()` spec |
| `slides[]` | `id`, `title`, `layout`, `section {number, name}`, `canvas[]`, `bullets[]`, `notes_ko` |
| `prototype` | optional slide id for the a2 stage |

- Layouts and canvas slots: `wide` 1, `split` 2, `split_60_40` 2, `stack` 2, `dense_table` 1 (table only), `algo_grid` 2.
- Canvas items: `{"kind": "svg", "path": ...}`, `{"kind": "html", "html": ...}`, or `{"kind": "table", "columns": [...], "rows": [...]}` where a cell `{"value": key}` shows a computed value.
- A number on a slide is written as `<span data-value="key"></span>` (or a table value cell) and is filled from the source; never type the number into the snippet.
- Snippets are parsed (entities decoded) and rejected for blocked tags (`script`, `style`, `iframe`, `object`, `embed`, `link`, `meta`, `base`, `form`, `foreignObject`), any `on*` handler or `style` attribute, `javascript:`/`vbscript:`/`data:` values, URL attributes (`href`, `xlink:href`, `src`, ...) that are not a local `#fragment`, `url()` that is not `url(#...)`, plain-text network URLs and `@import`. The same parser check runs on the rendered slides (`inert` gate).
- `bullets`: 1-4 complete English sentences, shown below the figure in Light weight. `notes_ko`: Korean speaker notes, shown only in the Notes drawer.

## Gates (all must PASS; recorded in `receipt.checks`)

| Gate | Rejects |
|---|---|
| `R-font` | any family other than the `"Helvetica Neue"` stack |
| `R-header` | missing title; 0 or more than 4 bullets; a bullet that is not a sentence |
| `R-size` | tokens below body 17.33 px, chart label 14.67 px, dense table 15 px; any text below 14.67 px |
| `R-bold` | `<b>`, `<strong>`, weight 600+ |
| `R-box` | card/callout/box classes, inline borders or backgrounds, filled and outlined SVG rects, box-shadow |
| `R-face` | paths, commit hashes, ticket ids and code tokens in visible slide text (notes and provenance excluded) |
| `offline` | any network URL in the output |
| `inert` | handlers, executable or external URLs, or blocked tags inside the slide stage |
| `parity` | `#deck-computed-values` or a DOM value that differs from the value recomputed from the SHA-checked source; rendered slide ids or order that differ from the stage's slides; a key or hook count that differs from what those slides expect, including a value missing from both |

Slide CSS comes only from `scripts/v4/shell.css`; there is no per-slide CSS. The CSP allows only the shipped runtime by hash (`script-src 'sha256-...'`, no `unsafe-inline`), so an injected handler or `javascript:` URL is blocked by the browser even if a gate missed it. The `#deck-provenance` island records the manifest SHA, every source path and SHA, and which sources each slide uses.

## Approval binding

`full` accepts the approval only if `approved` is `true`, `stage` is `a2`, and `schema`, `deck_id`, `prototype_slide`, `manifest_sha256` and `sources` equal the current manifest, and the prototype re-rendered now hashes to the approved `output_sha256`. Output is byte-deterministic (no timestamps, sorted JSON), so any edit to the manifest, a source or the shared shell makes the approval stale; re-run `a2` and approve again. The full receipt records `approval_sha256`.

## Verification

- `python3 -B -m unittest discover -s tests -p 'test_v4.py' -v` covers the six layouts, manifest boundaries, every R-* rule (pass and fail), parity tampering (including a value dropped from both island and DOM), active-content payloads on input and output, the CSP hash, every wrong JSON type at every manifest node, omitted slides, stage approval, preserved outputs on a rejected rebuild or a failed publish and determinism.
- Open the deck in a real browser before delivery (`--browser-check`, or a manual look at desktop and 375 px widths); a static pass is not an observation.
