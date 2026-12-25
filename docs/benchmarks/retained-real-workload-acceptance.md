# Retained real workload acceptance (25 December 2026)

This is **actual local execution against previously captured native data**, not
a new authenticated Search Console visit, model benchmark or production sandbox
qualification. Private source exports, paths, property identity, queries and
individual results are deliberately not committed.

## Execution

Run the host-only harness using the installed Potbot environment and trusted
KeywordMoves source checkout:

```sh
python scripts/run_retained_keywordmoves_acceptance.py \
  --keywordmoves-checkout /path/to/keywordmoves \
  --inputs /private/retained-monitoring-evidence \
  --output /private/fresh-acceptance-output \
  --trust-local-source
```

The input folder contains the eight canonical native GSC snapshots named
`{7d,28d}-{query,page}-{previous,current}-canonical.json` and one reviewed
`reviewed-source-observations.json` document. The operator supplies this
folder explicitly. Nothing is downloaded or written there. The runner binds
a local source fingerprint, a fixed six-stage plan and an explicit host policy;
it does not grant any general online Google Search operation. Report dates,
units, nulls and exact row identities are checked independently so missing
evidence is not manufactured. All 12 before/after/change metrics per returned
comparison row must agree. The explicit 500-row bound covers this cohort;
other larger inputs fail verification rather than being silently truncated.
The raw outputs and receipts are private; aggregate-report.json contains only
counts, source identity and coverage boundaries. Resume must dispatch nothing.

## Recorded actual acceptance

Potbot base `d1f2d6a`, actual local KeywordMoves 0.6.4 source at base
`d126ca5c8166b0e70ed03601903a11740f0aec27` with local changes; complete
source-tree fingerprint
`b294baeb1d2cc17122aec7c7af062c22631bac7ed0b6b6923d0e0d3611c834bf`.
Retained native observations date 17 December, so this is not current traffic.

| Stage | Independently verified rows |
| --- | ---: |
| 7-day queries | 7 |
| 7-day pages | 54 |
| 28-day queries | 26 |
| 28-day pages | 109 |
| Keyword opportunities | 1 |
| Reviewed keyword import | 31 |

Six stages completed, 2,352 independently checked before/after/change metric
entries (196 comparison rows × 12), zero external requests, zero repeat
dispatches. The first experiment reproduced prior saved results, but its
100-row default truncated 9 page rows. The explicit limit corrected that gap.
No publication, indexing, search-console account action, live model inference,
or keyword register modification occurred.

## Isolated Python/Git acceptance

An actual Potbot-owned fixture was created through
`create_repository_fixture`. Two real unittest failures reproduced the bug;
`repair_repository_fixture` fixed it, two tests passed, only the calculator
source changed, a local fix commit was made, and its worktree was clean with
zero remotes. An authored fixture demonstrates the tool execution and
verification path, not autonomous model-driven debugging.

This run exposed two Windows-specific fixture bugs: generating CRLF despite
`core.autocrlf=false` caused `git diff --check` to reject the exact repair,
and Git's read-only loose objects blocked validated cleanup. New fixture
sources are now deliberately LF; repair preserves existing line endings,
including mixed unrelated bytes. Cleanup retries only regular, single-link
read-only objects in the verified owned fixture's .git/objects tree and never
follows links or junctions. Fourteen non-PostgreSQL integration tests passed.

## Remaining native acceptance

At the initial check the configured Potbot HTTP and Xpra bridge listeners
refused connections and supervisor state was stopped. Actual native browser
session launch, account/property verification, fresh monitoring and actual
model-driven Git/Python task execution remain separate acceptance gates.
