# Cloud SmolLM2-360M raw instruction screen (negative)

Official HuggingFaceTB/SmolLM2-360M-Instruct-GGUF revision 593b5a2e04c8f3e4ee880263f93e0bd2901ad47f (Apache-2.0) Q8_0 386,404,992 bytes, SHA-256 48ab3034d0dd401fbc721eb1df3217902fee7dab9078992d66431f09b7750201. Public upstream: https://huggingface.co/HuggingFaceTB/SmolLM2-360M-Instruct-GGUF. Official CPU-only llama.cpp b11600, commit ace20f679e30a39c09a7b17bec14199855469633, verified release archive SHA-256 a5ce0dfd864e2acad5922e0d508fe56aaa18298e79327f511efa93b16dcbfbcc.

| Strict authored screen | Correct | Invalid format |
| --- | ---: | ---: |
| Narrative order simple | 0/3 | 3 |
| Paraphrase generation/recognition simple | 0/12 | 12 |

All 15 terminal receipts were stop, not truncation. Raw model outputs included labelled prose and bare quoted strings instead of requested JSON; some also altered meaning. Strict grader rejects all 15. No compliant novel generation output to review. No post-hoc output repair or inferred semantic credit. Other tiers untouched. No qualification or routing changes.

Archive includes exact public fixture source, immutable model/runner identities, actual request/response journals, strict independent regrade and run configuration. The source commit is 504f64e5631d9342b8ee392fa58e6803aa014e5d; additive destination absent from main 4fffe54696135c80c0f89df6efaa8d66d63295a4.
