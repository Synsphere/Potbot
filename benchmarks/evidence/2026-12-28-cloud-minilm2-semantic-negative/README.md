# Cloud MiniLM2 semantic screens (negative)

Screened cross-encoder/nli-MiniLM2-L6-H768, pinned revision b95119ce93d3e065de6214e38cd4a97b0f2f2c6d, Apache-2.0, official quantized AVX2 ONNX artifact (82,823,063 bytes; SHA-256 44391a5241a62e0083c1a8899a71e69a092b95aea5ba89e14062925468eceac7). CPUExecutionProvider, ONNX Runtime 1.22.1 and tokenizers 0.22.1. Public upstream: https://huggingface.co/cross-encoder/nli-MiniLM2-L6-H768.

| Authored development screen | Correct | Wrong | Abstained |
| --- | ---: | ---: | ---: |
| Directional entailment | 30/45 | 6 | 9 |
| Evaluator calibration | 33/45 | 2 | 10 |
| Contextual lexical | 20/30 | 2 | 8 |
| Total | 83/120 | 10 | 27 |

Zero false-equivalent decisions on this authored screen; this does not imply a qualified model. The frozen symmetric mapping requires both directional logits to clear 0.70 confidence and 0.20 margin, otherwise abstain. Lexical paired directions share cached logits. Extended splits untouched. No generation, narrative, or human recall claim. No routing or qualification changes.

The archive contains nine incremental screen archives, an independent source-fixture regrade summary, runtime versions, source/model checksums and exact runner scripts. A cloud reconnection occurred before the standard screen process could be created; workspace persisted, and model plus installed runtime RECORD file hashes were reverified without another download. Source fixtures are pinned to public Potbot main 504f64e5631d9342b8ee392fa58e6803aa014e5d; evidence path is absent from main 4fffe54696135c80c0f89df6efaa8d66d63295a4.

See index.json for the archive identity and per-tier evidence digests.
