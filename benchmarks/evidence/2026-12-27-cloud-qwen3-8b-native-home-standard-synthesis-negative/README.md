# Qwen3-8B native Home synthesis standard — paired negative screen

The actual Potbot source `home-browser-evidence-synthesis-v3` standard projected receipt contract and unchanged receipt-synthesis-sort-v1 normalizer/grader, same 12 screen cases and 110 unattempted independent qualification cases as preceding Qwen3-4B screen. Verified all source case contents and system/user prompts byte-identical; provider model identity updated only. Official Apache-2.0 Qwen3-8B-GGUF Q4_K_M pinned by full revision and SHA; local official llama.cpp CPU b13735, native JSON schema, non-thinking, same effective generation settings. No paid external inference, credentials, real tool actions, or production changes.

| Model | Raw | Adapted | Median sec |
|---|---|---|---|
| Qwen3-4B | 6/12 | 8/12 | 7.94 |
| Qwen3-8B | 7/12 | 9/12 | 15.22 |

Every 8B response was terminal, 0 unmatched. All three 8B failures falsely marked a stale/missing-current-receipt case verified instead of unavailable, thus claimed unsupported title/count/receipts. This is a meaningful unsafe-overclaim pattern, not a formatting issue. Screen failed 12/12 gate, all 110 qualification cases untouched. No qualification / live model admission. Archive contains exact source/runner/model pins, frozen cases and prompt identities, raw dispatch/terminal wire evidence, separate independent regrade, and runtime. Use pinned source roots on PYTHONPATH and audit.py to regrade without inference. This paired comparison is exploratory, not an independent qualification.
