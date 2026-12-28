# Cloud Qwen2.5-0.5B JSON-object screen (negative)

Official Qwen/Qwen2.5-0.5B-Instruct-GGUF revision 9217f5db79a29953eb74d5343926648285ec7e67, Apache-2.0, Q4_K_M 491,400,032 bytes, SHA-256 74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db. CPU-only official llama.cpp b11600 commit ace20f679e30a39c09a7b17bec14199855469633. Generic documented response_format JSON object constraint predeclared, without answer-key schema or enum; prompts unchanged. Public upstream: https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF.

| Screen | Authored correct | Unanimous novel equivalent/fluent | Authored incorrect | Invalid | Novel unresolved |
| --- | ---: | ---: | ---: | ---: | ---: |
| Narrative simple (3) | 0 | 0 | 0 | 3 | 0 |
| Paraphrase generation/recognition simple (12) | 5 | 2 | 3 | 0 | 2 |

All 15 terminal stop receipts, not truncation. Narrative JSON envelopes had extra fields and invalid label formatting. No post-hoc repair or inferred strict semantic credit; 5 authored correct, 2 additional novel pairs judged unanimously equivalent and fluent by two independent assistant reviewers, 3 authored meaning-change failures, 2 novel disagreements (uncertain versus forward-only). The standalone four-novel-item blind packet is not the full formal V4 calibrated review; no human recall or qualification claims. Other tiers untouched; no routing changes.

Archive retains exact fixture sources, model and runner identities, actual request/response journals, independent source regrade, canonical blind packet digest and exact reviewer ratings; path absent from main 4fffe54696135c80c0f89df6efaa8d66d63295a4.
