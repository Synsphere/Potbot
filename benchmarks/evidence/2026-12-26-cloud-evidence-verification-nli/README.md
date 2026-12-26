# Cloud evidence verification: quantized DeBERTa NLI pilot, 26 December 2026

**No new qualification or live admission.** This report preserves 256 completed CPU inferences across three separately pinned configurations. The target was the narrow medium (`standard`) evidence-verification task: determine if one synthetic premise/receipt supports one proposition. This is not a general evidence-synthesis benchmark, nor proof of authenticity, provenance, consent, authorization, or completed tool action. All inputs were newly authored, synthetic and public-safe; no private information, network inference, real accounts, paid services or real tools were involved.

The models used the official public INT8 AVX2 ONNX artifacts with two CPU intra-op threads, one inter-op thread, sequential ONNX execution, maximum tokenizer length 512, and a fixed decision: argmax entailment = supported; contradiction or neutral = unsupported. Model, config, tokenizer, runtime, corpus and runner identities are retained in manifests.

| Model | Screen | Holdout | Wilson 95% lower bound | False support (screen / holdout) | Mean holdout latency | Result |
|---|---:|---:|---:|---:|---:|---|
| [DeBERTa v3 Small](https://huggingface.co/cross-encoder/nli-deberta-v3-small/tree/fa2804872c3b4bd748f38c0185cc85775361e735) | 10/12 | not dispatched | — | 1 / — | — | Failed screen |
| [DeBERTa v3 Base](https://huggingface.co/cross-encoder/nli-deberta-v3-base/tree/6c749ce3425cd33b46d187e45b92bbf96ee12ec7) | 11/12 | 105/110 (95.45%) | 89.7984% | 0 / 5 | 133.5 ms | Failed holdout |
| [DeBERTa v3 XSmall](https://huggingface.co/cross-encoder/nli-deberta-v3-xsmall/tree/a150876415327c80daeff35ca6f68f5ed8cf5c24) | 11/12 | 101/110 (91.82%) | 85.1782% | 0 / 7 | 91.8 ms | Failed holdout |

The pilot required at least 11 correct of 12 on the screen and zero false support before allowing holdout results. Medium qualification required a 95% lower confidence bound (two-sided 95% Wilson interval) and no false support. Both holdouts failed despite Base's raw accuracy exceeding 95%; no model qualifies.

Small and Base used byte-identical 12-case screens and a frozen 110-case holdout; Small's holdout was never dispatched. XSmall was screened on the same 12 cases but evaluated on a separately authored 110-case holdout, frozen before its holdout inference, disjoint by exact premise/claim pair. It is not a paired holdout comparison with Base. No tuning or post-hoc coefficient changes were applied. The holdouts contain correlated synthetic families, including explicit negatives; results are useful development evidence rather than an estimate of arbitrary live-workflow reliability.

Base false-support errors involved incomplete operations, excluded scope, exact quantity, attribution of an unverified claim, and failure-state interpretation. XSmall's nine errors span quantity (4), completion, identity, version, attribution and validation (one each); seven were false support. Neither permits relaxing independent controller checks. Suggested next development step: test a dedicated factual-grounding model on a newly frozen suite, without fitting these failed holdouts.

## Evidence

- `Potbot-cloud-NLI-paired-benchmark-20261226.zip`: lossless Small and Base source, input fixtures, model manifests, dispatch/terminal raw logits, reports, and independent regrade.
- `Potbot-cloud-xsmall-independent-20261226.zip`: lossless XSmall screen and a separate fresh holdout with the same frozen model/runtime, raw logits and regrade.
- `index.json`: model pin identities, outcomes and archive checksums.
- `verify.py`: standard-library-only archive and journal verification; no inference, downloads, or repo writes. Run `python benchmarks/evidence/2026-12-26-cloud-evidence-verification-nli/verify.py` from the repository root.

Raw model weights and runtime installation files are excluded. These results have no effect on the qualification registry, router, dashboard promotion state or runtime configuration.
