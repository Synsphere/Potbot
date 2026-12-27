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
