# Cloud Qwen3-8B configuration-separated advisory screens

Official Apache-2.0 Qwen/Qwen3-8B-GGUF revision 7c41481f57cb95916b40956ab2f0b139b296d974 Q4_K_M 5,027,783,488 bytes SHA-256 d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785. Public upstream https://huggingface.co/Qwen/Qwen3-8B-GGUF; official upstream Qwen3-8B tokenizer/documentation pinned b968826d9c46dd6066d109eabc6255188de91218. Official llama.cpp CPU b11600 ace20f679e30a39c09a7b17bec14199855469633.

Strict physical-resident profile: load-mode none, lazy-mode off, context1024, threads2, batch128/ubatch64; prelaunch >=8.9GiB, actual own-process VmRSS/RssAnon verified, VmSwap zero and post-load/per-case MemAvailable >=3GiB. Native hard nonthinking template explicitly validated empty closed think prefill; raw reasoning-format none prevents silent extraction.

## Configuration separation

- Generic JSON grammar profile: one HTTP400 sampler-init failure before slot launch, zero terminal receipts; uncertain intent simple-00-gen preserved, not replayed.
- Raw native profile: 15 easy entailment terminal receipts, strict0/15 (all invalid envelope). Separately labeled post-run diagnostic after freezing narrow adapter:14/15 correct,1 meaning changed. Original raw score unchanged.
- Prospectively adapted profile: no grammar, same raw prompts and explicit native hard switch; deterministic adapter SHA508bc4646bb50e190b1776243a5d38c987336f2e35905066e33b2d6fde991ab8 permits only one exact empty think envelope and entire strict JSON afterwards; no nonempty reasoning, no duplicate prefix, no answer repair or fence extraction. All 15 synthetic rejection/acceptance tests passed. Raw and normalized responses separately preserved.

| Prospective authored screen | Definite accepted | Known wrong | Unresolved |
| --- | ---: | ---: | ---: |
| Easy extended entailment (15) | 14 | 1 | 0 |
| Medium entailment (15) | 14 | 1 | 0 |
| Difficult entailment (15) | 10 | 5 | 0 |
| Easy paraphrase (11/12 assigned; one excluded) | 10 | 1 | 0 |
| Medium paraphrase (12) | 10 | 0 | 2 |
| Difficult paraphrase (12) | 9 | 1 | 2 |
| Prospective total (80) | 67 | 9 | 4 |

All 80 prospective receipts terminal stop, zero invalid after adapter, one difficult entailment false-equivalent. Exact source grader and wire/adapter output reverified independently. Standalone novel-only independent assistant reviewers are not formal V4 calibrated or human judgments; unanimous equivalent/fluent accepted, exact agreed non-equivalent wrong, relation disagreements unresolved even when both non-equivalent. No replay, post-hoc repair, further extension, qualification or routing changes.

Archive retains all 95 terminal receipts across separate raw/adapted configs, 1 failed intent, upstream proof, resident measurements, native template preflights, exact adapter+tests, disjoint plan, canonical blind packets and separate reviewer records. Source fixture commit 504f64e5631d9342b8ee392fa58e6803aa014e5d; path absent from current public main 482013a79cebacba4afff9bc14a20862b5954a4a.
