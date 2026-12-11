# Rebuttal audit

Goal: prove that every reviewer comment has a response, that the response matches a real change (or a justified refusal), and that the change can be found in the revised manuscript.

## 1. Split comments

- Number every reviewer point as `R<reviewer>.<n>` (for example `R2.3`). Split a comment that asks for two things into `R2.3a`, `R2.3b`.
- Copy the comment text verbatim into the matrix. Keep the editor's points as `E.<n>`.

## 2. Matrix

| id | comment (verbatim) | response claim | change made | evidence anchor | verdict | gap / smallest fix |
|---|---|---|---|---|---|---|

- **response claim**: what the response letter says was done, in one line.
- **change made**: what actually differs in the revision (from the diff or revised text).
- **evidence anchor**: section, page/line, figure/table/supplement id, or diff hunk. Must be openable by the user.

## 3. Verdicts

| verdict | rule |
|---|---|
| `ADDRESSED` | the response claim matches a change found at the anchor |
| `PARTIAL` | some sub-requests changed, others not; or the change is weaker than the claim |
| `DISPUTED-JUSTIFIED` | no change, but the response gives a reason backed by data, citation, or scope that the user supplied |
| `DISPUTED-UNSUPPORTED` | no change and the reason is assertion only |
| `UNANSWERED` | no response to the comment |

A response that says "we revised the manuscript" without an anchor is at best `PARTIAL`.

## 4. Claim-anchor checks

- Numbers in the response (sample sizes, p-values, metrics) must equal the numbers at the anchor. Flag any mismatch.
- "Added in Section X" must point to text that exists in the revision; check the cited section, not just the response.
- New experiments or analyses named in the response must appear in methods and results, not only in the letter.
- Citations added in response must appear in the reference list.

## 5. Tone checks (point-by-point only)

- Each response starts by restating the point it answers, then the action, then the anchor.
- Thanks once per reviewer, not per point. No apology for the reviewer's misunderstanding; clarify the text instead and anchor the clarification.
- Disagreement states the evidence first, then the conclusion. Never "the reviewer is wrong".
- Flag responses that promise future work for a request the reviewer framed as required.

Tone fixes are suggestions; route full rewrites to `oma-academic-writer`.

## 6. Report order

1. Counts per verdict.
2. Blocking rows (`UNANSWERED`, `DISPUTED-UNSUPPORTED`, numeric mismatches).
3. Full matrix.
