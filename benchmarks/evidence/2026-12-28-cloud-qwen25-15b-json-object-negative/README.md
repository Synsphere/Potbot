# Cloud Qwen2.5-1.5B JSON-object screens (negative)

Official Qwen/Qwen2.5-1.5B-Instruct-GGUF revision 91cad51170dc346986eccefdc2dd33a9da36ead9, Apache-2.0, Q4_K_M 1,117,320,736 bytes, SHA-256 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e. Official llama.cpp b11600 CPU, commit ace20f679e30a39c09a7b17bec14199855469633. Generic predeclared JSON object constraint without answer schema/enum; unchanged prompts. Public upstream: https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF.

| Screen | Definite accepted | Known wrong | Invalid | Unresolved novel |
| --- | ---: | ---: | ---: | ---: |
| Narrative simple (3) | 1 | 1 | 1 | 0 |
| Paraphrase simple (12) | 10 | 0 | 0 | 2 |
| Paraphrase standard (12) | 8 | 2 | 0 | 2 |
| Paraphrase complex (12) | 6 | 5 | 0 | 1 |
| Total (39) | 25 | 8 | 1 | 5 |

Every receipt terminal stop, independently source-regraded. Standalone novel-only packets (2/3/6 items) received two independent assistant judgments each, not formal V4 calibrated packets or human recall. Only unanimously equivalent/fluent pairs accepted (0/1/2); agreed non-equivalent counted wrong (0/0/3); disagreement or uncertainty unresolved (2/2/1). Medium and difficult bounded coverage followed the simple advisory screen, with no narrative expansion or held-out qualification. No post-hoc format or semantic repair, no promotion, no routing changes.

Archive retains exact source, model and runner identities, HTTP request/response journals, independent regrade, all three canonical blind packets and six separate reviewer files. Source pinned at 504f64e5631d9342b8ee392fa58e6803aa014e5d; additive path absent from public main 896b72158b8fc2a73dc61cd563d7aca44ca25e06.
