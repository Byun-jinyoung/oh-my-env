# Availability audit (FAIR data and code)

Goal: check that a reader could find, access, and reuse the data and code behind each result from what the statement and its records actually provide.

## 1. Inventory

List every dataset, model, and code artifact the results depend on (from methods, figure legends, and supplements the user supplied). Each becomes one or more checklist rows. An artifact used in results but absent from the statement is a `GAP`.

## 2. Checklist

| # | item | check | status | evidence anchor | fix |
|---|---|---|---|---|---|
| D1 | Findable | persistent identifier (DOI, accession, handle) for each dataset, not only a lab URL | | | |
| D2 | Accessible | repository name and access route; restricted data states who grants access and how | | | |
| D3 | Interoperable | open, documented formats; units and column definitions or a schema | | | |
| D4 | Reusable | explicit license (SPDX id or repository license); terms match the repository record | | | |
| D5 | Provenance | raw vs processed data identified; processing script linked to the processed files | | | |
| C1 | Code location | public repository URL plus an archived snapshot with a DOI (for example a release archive) | | | |
| C2 | Version | exact tag or commit used for the paper, matching the archived snapshot | | | |
| C3 | License | license file in the repository; matches the statement | | | |
| C4 | Environment | dependency file with pinned versions (lock file, environment spec, or container) | | | |
| C5 | Entry points | script or command per figure/table; README says which produces what | | | |
| C6 | Randomness | seeds recorded, or the statement says results are averaged over N seeds with the seeds listed | | | |
| C7 | Hardware/time | hardware and runtime noted where results depend on them (GPU type, wall time) | | | |
| S1 | Statement text | matches journal wording requirements the user supplied; no "available on request" for data that could be deposited | | | |

Statuses: `OK` (anchor proves it), `GAP` (present but incomplete or inconsistent), `MISSING` (no evidence supplied), `N/A` (with a one-line reason).

## 3. Consistency checks

- DOI or accession in the statement resolves to the same title or version the user's records show; if the user supplied no record, mark `MISSING`, do not look it up.
- License in the statement equals the license file and the repository record.
- Commit or tag in the statement equals the archived snapshot version.
- Every figure/table has at least one producing script (C5), or is marked `N/A` with a reason.

## 4. Report order

1. Counts per status.
2. `GAP` and `MISSING` rows with the smallest fix each (for example "add SPDX license id to statement", "archive tag v1.2 and cite its DOI").
3. Full checklist.
