# Cloud DeBERTa v3 base semantic screens (negative)

Screened cross-encoder/nli-deberta-v3-base, revision 6c749ce3425cd33b46d187e45b92bbf96ee12ec7, Apache-2.0, official quantized AVX2 ONNX artifact (244,422,412 bytes; SHA-256 36784d97274ef019db9f54fd16812f9a460e787703658b0f3b2200999692680b). CPUExecutionProvider, ONNX Runtime 1.22.1 and tokenizers 0.22.1. Public upstream: https://huggingface.co/cross-encoder/nli-deberta-v3-base.

| Authored development screen | Correct | Wrong | Abstained |
| --- | ---: | ---: | ---: |
| Directional entailment | 38/45 | 6 | 1 |
| Evaluator calibration | 36/45 | 6 | 3 |
| Contextual lexical | 20/30 | 10 | 0 |
| Total | 94/120 | 22 | 4 |

Seven false-equivalent judgments (one calibration and six lexical), compared with zero in the earlier MiniLM2 run. The higher aggregate accuracy is not evidence of a safe equivalence evaluator. The frozen symmetric mapping requires both directional logits to clear 0.70 confidence and 0.20 margin, otherwise abstain. Lexical paired directions share cached logits; direction consistency is not independent correctness. Extended splits untouched. No generation, narrative, or human recall claim. No qualification or routing changes.

The archive contains nine incremental screen archives, an independent source-fixture regrade summary, runtime versions, source/model checksums and exact runner script. Cloud disconnected after completing simple entailment but before upload; original receipt and model persisted and were recovered without repeating inference. Package RECORD/model hashes were verified after reconnect. Source fixture commit is 504f64e5631d9342b8ee392fa58e6803aa014e5d; destination path absent from main 4fffe54696135c80c0f89df6efaa8d66d63295a4.

See index.json for per-tier evidence digests.
