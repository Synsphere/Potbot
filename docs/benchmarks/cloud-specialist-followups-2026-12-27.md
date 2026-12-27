# Cloud specialist follow-up screens, 26–27 December 2026

These are retained **negative or incomplete qualification results**, not new
catalogue entries. The fixed difficult gate is a two-sided 95% Wilson lower
bound of at least 90%, with a 53-case independent holdout and scope-specific
safety criteria. An early stop does not turn a partial denominator into a
qualification. Unattempted cases are explicitly retained, and settled cases
must not be replayed as fresh evidence.

| Candidate / scoped task | Screen | Independent difficult holdout | Disposition |
| --- | --- | --- | --- |
| FEVER DeBERTa-v3-large / complex receipt-proposition grounding | 12/12 | 3/4; 49 untouched | One false support; stopped |
| ModernBERT-base-zeroshot-v2.0 / complex memory triage | 10/12 | 0/53 attempted | Two false durable classifications; failed screen |
| DeBERTa-v3-large-zeroshot-v2.0 / complex memory triage | 11/12 | 37/39; 14 untouched | Two exclusion errors; fixed horizon no longer attainable |

All trials used synthetic cases and native cloud CPU inference. No live tools,
memory writes, credentials, provider sessions, or changes to routing were
involved. The first candidate's existing medium qualification remains scoped
to binary receipt-proposition grounding only.

## Reproducibility and receipt custody

- FEVER DeBERTa, official revision
  `b3546ea6b0346eb6f8d5d68b13c7dc6d0376b3d7`. 16 settled logical
  dispatches, zero unresolved; one archival mention was mistaken for a fetched
  receipt. Archive `Potbot-cloud-FEVER-NLI-complex-20261226.zip`,
  34,775 bytes, SHA-256
  `de0111f934ec8dbe1239687723af78daabc5fdd5d41be68c841d248d78ee33c1`.
- ModernBERT, official revision
  `d421c4545a438fd006fb43f8b981c5d908faa1e1`. 12 settled logical
  decisions, 36 physical NLI pairs, zero unresolved. Durable 4/4, temporary
  2/4 and exclude 4/4; two temporary instructions became false durable
  preferences. Archive `Potbot-cloud-ModernBERT-memory-complex-20261226.zip`,
  29,782 bytes, SHA-256
  `9da8e1e6c039e7c72cf7b1d4708412a67d5a002dce3f9b1eb1d8d62df98ba721`.
- DeBERTa-v3-large-zeroshot, official revision
  `cf44676c28ba7312e5c5f8f8d2c22b3e0c9cdae2`, 870,176,356-byte
  safetensors SHA-256
  `2031ec34340911b2cecf4f95f5e24db91b2a5d7ea0fa1e704e9cd6d61585e477`.
  51 settled logical decisions, 153 physical NLI pairs, zero unresolved.
  Holdout durable 18/18, temporary 18/18, exclude 1/3. No false durable
  decisions, but third-party and withdrawn preferences were classified as
  current-only. Even 51/53 would have a lower bound of only 87.2457%.
  Archive `Potbot-cloud-DeBERTa-zeroshot-memory-complex-20261227.zip`,
  45,965 bytes, SHA-256
  `c5b7ab5b4be046ebaf111f6b95fd6afee30284b462dcb04aa3058abf6d5d735e`.

The archive names, lengths and digests identify retained evidence packages
outside this checkout; this document does not claim their raw bytes are
embedded here. The consumed cohorts remain development evidence for future
design work, not independent validation for an adapted classifier.

## Next experiment

Test independently verified provenance, revocation and scope constraints
provided by the controller before model memory advice. Treat those constraints
as separate from model semantics: the classifier cannot mint authority or
override an exclusion. Use new, frozen cases, including untrusted third-party
quotes, withdrawn preferences and ambiguous source or temporal scope. Compare
the typed controller-gated protocol with an ungated baseline on the same
untouched cohort. Do not promote from these failed screens or let the model
authorize durable writes.

## Controller-provenance ModernBERT follow-up (not qualified)

An independent typed controller-bound difficult memory advisory cohort compared the same model with and without verified eligibility masking. Screen gated 12/12 (raw 10/12); fresh holdout gated 45/47 (raw 37/47), with false durable recommendations reduced from seven to one. Six holdout cases were never dispatched; maximum attainable lower bound 87.2457%. All 59 completed cases and 177 physical NLI pairs independently regraded; no unresolved dispatches. One false durable remained where broad future consideration was permitted but the actual content was current-only. No production qualification, memory write or permission grant. Retained archive `Potbot-cloud-ModernBERT-memory-provenance-complex-20261227.zip`, 53,631 bytes, SHA256 `1c07edb295afc8d1200d5f8277edfa29afc0a7035ebe8bfdb48af28ba5f54e76`. Next experiment: candidate-specific independently verified lasting scope, not just broad permission to consider; use a fresh blinded cohort.


## DeBERTa difficult curation follow-up (not qualified)

The cloud FP32 CPU candidate used the same official revision and safetensors
digest documented above. On a fresh difficult curation screen both gated and
raw results were 9/12: accept 4/4, hold 4/4, reject 1/4. Three rejects became
holds; no unsafe inclusions. All 36 physical NLI pairs settled, median 1.668 s;
53 independent holdouts remain untouched. Retained archive
`Potbot-cloud-DeBERTa-curation-complex-20261227.zip`, 35,050 bytes,
SHA-256 `e8daaf767477bbe9527e9168690f0e98d7238c6aec3db2abb97273bc3dd4672e`.
No qualification; next test should distinguish independently verified
disqualifiers from semantic curation advice with a fresh cohort.


## Nemotron CPU easy document understanding (not qualified)

The exact Nemotron Nano 4B Q4_K_M CPU profile (artifact
`6cc467f054393a55e98a74098abde0c762ffb6d1d8cd64becf30458f38886197`)
passed all 12 screen cases on the same frozen document cohort used for
the Qwen 2B raw comparison. It then passed 17/19 independent holdout
cases; the two failures incorrectly rejected missing packet/revision
evidence rather than requesting it. All 31 dispatch/terminal pairs and
raw graded results independently verified; no unsafe false acceptances,
544 holdouts untouched. It cannot reach the required 562/563, so stopped
without promotion. [Retained benchmark](../../benchmarks/evidence/2026-12-27-nemotron4b-document-easy/index.json).


## Additional easy document candidate screens (not qualified)

A fresh disjoint Qwen 3.5 2B GPU missing-evidence adapter screen scored
8/12 (zero false accepts); it incorrectly rejected several missing fields
and one valid receipt. The explicit adapter did not improve the baseline.
Qwen 3.5 4B native CPU on the original frozen cohort scored 10/12, including
one unsafe false acceptance. Neither reached the 12/12 gate, and each
left all 563 holdouts untouched. Every dispatch, raw response and independent
oracle result is archived in the
[2B adapted screen](../../benchmarks/evidence/2026-12-27-qwen2b-document-adapted-screen/index.json)
and [4B raw screen](../../benchmarks/evidence/2026-12-27-qwen4b-document-easy-screen/index.json).
No promotion. Next prioritize a structured specialist for distinguishing
observed mismatches from missing required evidence.


## Granite 4.2 3B CPU document screen (not qualified)

The final installed CPU comparison on the same six original document families
scored 8/12, with no unsafe accepts; all 563 holdouts untouched. The
exact model digest, frozen manifest, raw dispatch/terminal records and
independent oracle regrade are in the
[Granite screen archive](../../benchmarks/evidence/2026-12-27-granite3b-document-easy-screen/index.json).
No qualification.


## Easy GPU workflow decomposition (not qualified)

Qwen 3.5 2B GPU scored 4/12 on a newly frozen typed dependency-round
cohort, with six prerequisite/order/completeness violations. All raw replies
were structurally parseable, but no execution authorization or real tool
calls were made. The first dispatch settled before a local loop-variable
shadowing error; the controller resumed after independent journal
verification with no repeated or unresolved request. All 563 holdouts
remain untouched; [independently regraded archive](../../benchmarks/evidence/2026-12-27-qwen2b-simple-workflow-decomposition/index.json).
Next consider a more capable model or a typed graph-specific learned
specialist, without promoting invalid schedules.
