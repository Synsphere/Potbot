# Matched classification and curation comparisons

These synthetic test-only comparisons are retained as **negative qualification evidence**. No qualification rows or live grants changed.

| Candidate | Scope | Screen | Holdout | Decision |
|---|---|---:|---:|---|
| Qwen3.5 9B, pinned native JSON, mixed GPU/CPU | Immediate explicit deliverable, easy | 12/12 | 479/481 of 563 | Second error made 562/563 impossible; 98.4968% Wilson lower bound at stop, below 99% |
| Lexical CPU v1 | Four advisory training-curation categories, medium | 8/12 | Not dispatched | Screen failed |
| Lexical CPU v2 | Same scope, new screen and 132 training examples | 10/12 | Not dispatched | Screen failed; not a paired screen improvement |
| Nemotron 3 Nano 4B, pinned native thinking + JSON | Same medium curation manifest as v2 | 11/12 | 18/20 of 110 | Second error made 109/110 impossible |

The curation classifier v2 used only twelve retired v1 screen examples and 48 new contrasts beyond the original 72 examples. The 110 protected qualification cases were unchanged and remained unscored by both lexical models; the later Nemotron comparison scored 20 before the stop. Do not use those scored holdout cases as training while retaining the same independent qualification cohort. This evaluates synthetic advisory labels only; neither a classifier nor model output grants permission to retain or train on data.

The native receipts were replayed from exact recorded wire-body hashes and strict typed responses: 493 Qwen and 32 Nemotron dispatch/terminal pairs. The adjacent curation archive contains the numeric checkpoints, original frozen inputs, and independent screen regrade. No provider calls or actual tool actions are needed to verify the native evidence:

```bash
python scripts/regrade_classification_curation.py
```

## Actual music-project workloads

The public-safe aggregate records four direct-tool acceptance passes from real local inputs: typed StemLab metadata, release asset integrity, retained beat clock integrity and anonymous HTML reconciliation. Private inputs and raw receipts remain local. These are **not** model-driven graph or sandboxed-Cog passes. The live installation lacks the configured sealed native profile and installed operator tool; pin and admit the exact deployment before testing an actual graph. No new qualification or live grant follows from this evidence.
