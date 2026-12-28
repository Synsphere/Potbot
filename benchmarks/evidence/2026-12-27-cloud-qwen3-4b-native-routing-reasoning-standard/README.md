# Qwen3 4B native routing reasoning — standard, paired output budget diagnostic

Actual Potbot AdapterPlan `reasoning / standard / raw-v1 / routing`, source ad0f00e2, official pinned Qwen3-4B GGUF Q4_K_M Apache-2.0 with llama.cpp b13735 CPU. Both exact configurations used the same 12 frozen screen prompts, native thinking with separately emitted reasoning and strict repository grader. No generated output was used as training or reference answers. The 110 qualification prompts remain unattempted; no promotion or live-admission claim.

| Context | Output tokens | Reasoning budget | Exact | Length finish | Median sec |
| --- | --- | --- | --- | --- | --- |
| 1024 | 96 | 64 | 3/12 | 8 | 5.02 |
| 4096 | 384 | 256 | 10/12 | 1 | 11.13 |

The larger output budget recovered seven paired cases, while one truncation and one stopped incorrect/invalid answer remained. The shorter profile's truncations are not evidence of semantic incapability. Larger profile is still below the 12/12 screening gate, and this paired comparison is not an independent qualification result. Each archive contains exact immutable plan, actual dispatch/terminal journal, raw wire response, server/runtime identity, frozen prompts and disjoint holdout manifest, and independent source regrade. To regrade, restore exact Potbot and FlowProviders pinned source and run `regrade.py` with their src roots on PYTHONPATH. No model inference required for regrade. No network inference, real tool execution, user input, or paid service was used.
