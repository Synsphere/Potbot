# Fixed five-model semantic archive vote (development-only)

This additive diagnostic replays existing public synthetic screen results at
`da3e6d4cda5ca84d7f4ad5c99bd61be78eec825d`. It performs no model inference,
training, threshold fitting, qualification, or routing change. The archived
votes used the models' own original directional confidence/margin gates
(cloud 0.70/0.20, Dragon 0.70/0.15). The ensemble rule was fixed before inspecting
case correctness: one vote per distinct pinned model, strict majority of all
five (at least three), with uncertain predictions excluded from vote counts but
retained in the denominator. Equivalence requires at least two distinct votes
(and therefore at least three under the majority rule). No majority, including ties,
means uncertain. No model subsets or thresholds were tuned against these labels.

## Matched evidence

All five committed archives match exactly on 120 case IDs, suite, tier, raw
source/candidate pair SHA256, and original reference relation. The scope hash
is the SHA256 of sorted [suite, tier, case_id, pair_sha256, gold] rows encoded
as canonical JSON UTF-8 (sorted keys, compact separators). Each pair hash
uses canonical JSON of source and candidate, in that direction. All 600
five-way relation predictions were rederived from archived directional logits,
pinned label maps, and original thresholds. For the Dragon archives, screen
manifest bytes were checked against the plan digests, and all 360 dispatch/
terminal pairs match on tensor-input SHA256, plan, and runtime SHA256. The
cloud archives retain input text and logits but not paired tensor hashes;
different model tokenizers' tensor hashes are not directly comparable.
This is an exact raw-text case intersection, not a claim of identical
preprocessed tensors or independent verification of the upstream model weights.

## Results

Counts are correct / abstentions / false-equivalent, with all cases included in
the accuracy denominator. A false-equivalent is any predicted equivalent when
the reference differs. Covered accuracy uses the non-abstaining denominator.

| Pinned model | Simple (40) | Standard (40) | Complex (40) | Total (120) |
|---|---:|---:|---:|---:|
| MiniLM2 | 31/8/0 | 24/10/0 | 28/9/0 | 83/27/0 |
| DeBERTa-small | 33/1/0 | 27/4/2 | 30/2/2 | 90/7/4 |
| DeBERTa-base | 33/1/2 | 29/2/3 | 32/1/2 | 94/4/7 |
| DeBERTa-large | 31/7/2 | 25/12/2 | 24/12/2 | 80/31/6 |
| ModernBERT | 31/7/0 | 24/13/0 | 25/9/3 | 80/29/3 |
| Five-model majority | 33/5/0 | 28/4/2 | 29/9/0 | 90/18/2 |

The ensemble's all-case accuracy is 75.00%, versus 78.33% for best observed
single DeBERTa-base (paired delta -4 cases; one ensemble-only correct, five
base-only correct). Covered accuracy is 90/102 = 88.24% versus 94/116 = 81.03%.
The false-equivalent count is 2 versus 7, but abstentions increase from 4 to 18.
It therefore offers a trade-off, not an overall accuracy improvement or a
qualification result. The authored development cases and model families need
not be statistically independent.

Full per-tier/suite counts, per-case model directional labels and votes, exact
source archive hashes, and frozen-rule metadata are in `receipt.json`. No
live gates were changed, no archived evidence was modified, and no claims are
made about unseen cases.

## Reproduce

From the repository root, after applying this patch:

```text
python benchmarks/evidence/2026-12-28-fixed-semantic-ensemble-development/reproduce.py --check
```

The verifier reads only the Git blobs from the pinned source commit, checks
all source hashes, recomputes every vote and aggregate, and compares the
complete data with the checked-in receipt. It uses only Python's standard
library and does not invoke inference. Use `--repo /path/to/Potbot` if needed.
