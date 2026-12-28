# Home semantic advisory v2.1 (case-derived development draft)

The existing v1 exact grader and the separately versioned v2 advisory
implementation remain unchanged. The v2 first assay of a retained 12-case
standard screen produced six objective matches and six unresolved, novel
wordings (three exact colour/label inversions, three statements that no
evidence verifies the sample download). The v1 exact source grade was 3/12.
The exact first v2 assay is retained separately, SHA-256
`42d8ab22e06268b8319ddd260488d42cd2e7c3dfdd1d3fbea3178bded0f6f500`;
the raw screen archive SHA-256 is
`ab69e2ce40626121f5dea69b3d5d211857c4739950ddae662c743a0c138b9349`.

This new extension is deliberately **derived from the observed screen
wordings**, not independent evaluation and not a new holdout. It adds
two whole-sentence grammar hypotheses:

- “The label that is amber is L….” Check the exact requested colour,
  actual supplied label and correct selected ID. In complex label
  cases an explicit current status is required, not just the colour.
- “No evidence is provided to verify whether sample … was downloaded.”
  Check the exact sample ID in the task and the projected evidence lane.
  Require no retained completed findings and actual unavailable, failed
  or indeterminate investigation statuses. A completed receipted case,
  wrong sample, negative rewrite, unsupported success claim or extra
  clause is not automatically accepted.

The extension runs only on v2's unresolved novel wording. It never overrides
a v2 objective match, known mismatch or invalid format. For every result
it records the independent v2 manifest/status and v1 strict boolean.
Unknown language remains unresolved. Full-match patterns do not grant
credit for a correct identifier hidden inside a contradiction or appended
unsupported claim.

```sh
PYTHONPATH=src python -m potbot.evaluation.home_free_text_dev_v21 manifest --split screen --level standard
printf '%s' '{"response":"The label that is amber is L20001A.","finish":"stop"}' |
    PYTHONPATH=src python -m potbot.evaluation.home_free_text_dev_v21 audit --split screen --level standard CASE_ID
```

As in v2, the separate `blind` command exports only unresolved novel
wording with the exact projected context and evidence, bound to an opaque
review ID and the v2.1 manifest. No model identity or reference grade is
included.

Never retroactively update the v1 3/12 or the frozen first v2 6/6 assay.
Any v2.1 result on the same archive is a development screen diagnostic,
because the grammar was derived after seeing those outputs. Formal
qualification requires an independent validated holdout, protected
evidence safety gate and exact independently verified runtime receipts.
No automatic promotion, training admission or threshold change.
