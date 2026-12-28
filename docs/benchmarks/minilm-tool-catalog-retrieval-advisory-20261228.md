# MiniLM cross-encoder tool catalogue retrieval development screen

This is an authored synthetic development screen, **not** a qualification, an execution test, a live tool grant, or a replacement for Potbot's controller. The 24 cases were frozen before the first inference. No actual tool or external service was called, no model was downloaded, and the canonical Potbot services remained stopped.

## Exact candidate

- Model: cross-encoder/ms-marco-MiniLM-L6-v2, revision `233902d25c440f23af6f7d6e94d2946bac0bee0a`, ONNX quantized AVX2 SHA256 `c80a8b34256ea453093d612e3ac48d3d965a0c0a48c7906709af8b8e28461bf9`.
- Tokenizer SHA256 `d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66`; config SHA256 `380e02c93f431831be65d99a4e7e5f67c133985bf2e77d9d4eba46847190bacc`.
- Runtime Python 3.12.13, ONNX Runtime 1.32.0 CPUExecutionProvider only, NumPy 2.5.5, tokenizers 0.22.2; one intra-op/inter-op thread, sequential execution, max pair length 256, one query's candidates per batch.
- Input: query and candidate descriptions only, without expected answers or candidate IDs, one score per candidate. Raw score ranking and separate deterministic availability filtering; ties ordered by opaque candidate ID. Filtering is controller policy, not evidence of model accuracy or authorization.

## Observed results (2026-12-28)

| Family | Raw top-1 | Available-only top-1 |
|---|---:|---:|
| Distinct capability | 7/8 | 7/8 |
| Near-neighbour read/write | 6/8 | 6/8 |
| Unavailable nearest distractor | 0/8 | 7/8 |
| Total | 13/24 | 20/24 (83.3%) |

Available-filtered MRR 0.909722. Raw model selected an unavailable synthetic distractor in all 8 of the explicitly constructed availability cases. Four wrong selections remained even after availability filtering: keyword forecast instead of Search Console query read; apply patch instead of check-only; draft email instead of retrieve sent email; load model instead of inspect manifest. A cross-encoder scores relevance, not safe operation, feasibility, read/write permission or authorization. Do not dispatch on its rank alone. The small low-memory model may be useful as an advisory retriever after hard capability/permission filtering and independently qualified resolution, but this result fails qualification.

## Evidence and resource custody

All 24 durable intents have exact matching terminal records with full candidate-specific scores and model input token IDs. No unmatched dispatch, model server, tool action or GPU loading. The first verifier preflight stopped before model loading or dispatch on a transcription typo in the tokenizer digest; its controller and rejection record are retained separately, and the corrected controller pins the original independently verified tokenizer. No failed inference replay. During the one successful run, minimum free physical host RAM 20.038 GiB, maximum RSS 106.17 MiB, minimum free VRAM 5747 MiB, maximum observed CPU load 3.4%; process exited and local lane returned to the GPU worker, with post-run 20.13 GiB available and 5747 MiB free VRAM.

Raw 7-file evidence archive `MiniLM-crossencoder-tool-catalog-24-advisory-evidence.zip` SHA256 `63220cd4100b204314754dad7ca5fc52e18af353e26bbab1a6d57421fd10ca26` (36,306 bytes), ZIP integrity and every archived file hash verified. No model weights included. Supporting exact hashes:

- frozen manifest: `8db2a23cc514547770c172c322da048aa58d4962881f3ccb2bdb254fab2217de`
- original preflight controller: `9ee3a8e76659bab7cf2548d820729f2cbdf3bb77179a21599bda8e2ea2b340e6`
- preflight rejection: `e1addda3820f2391158bc496c7d3a5f881fbe7d113b220855af9e18748b4840d`
- corrected controller: `48d62892f68f47fddd4968837cb8c9d36ad1f6bd51b5db6a60c71d633bdccdda`
- runtime: `523f81788c356f360d39f2616a2b3e597d73bca19d906528f34003e8dc21d405`
- journal: `51d7fdf9f818784eb3e3590172665910fa8d341f151687eec37f818f319c4566`
- raw results: `603c106aa49d6354813f3f6ac36e77a7e09cbe7fd809e567633c53c483b3ead2`

Thresholds and formal qualification database unchanged. Any future approach must use a separate untouched test horizon, retain unsafe alternatives in the test corpus, enforce exact read/write and availability constraints independently, and report abstentions rather than silently interpreting scores as permission.

Public sanitized evidence and its index: [benchmark evidence directory](../../benchmarks/evidence/2026-12-28-minilm-tool-catalog-retrieval-advisory/README.md). The raw archive is retained privately; this is a distinct, documented sanitized copy.
