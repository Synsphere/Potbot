# Step workload classifier v2: negative diagnostic evidence

This candidate is not qualified and is not enabled in the router. It does not
change Home routing, workflow constraints, qualification policy, model grants,
approval policy, or live deployment. Explicit step requirements remain
authoritative.

## Frozen candidate

- Encoder: sentence-transformers/all-MiniLM-L6-v2, revision 5641a7880f40ebf4035d05e60c5f9b7a9c272c84.
- Existing 23,046,789-byte int8 AVX2 ONNX encoder, SHA256 b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21; CPUExecutionProvider, two intra-op threads, one inter-op thread, max 256 tokens, masked-mean L2 pooling. No model binary is included.
- Supervised logistic classifier on operation embeddings, C=10, balanced classes, seed 931. Typed facts drive a separately trained difficulty head.
- 792 training-only rows, 528 unique operations; SHA256 8683009eb45f8babd94a84260f780f079bc03c76e8f29097046f31b442c46692.
- Frozen artifact SHA256 82a57caefc76282affa087a2ea01180a69c77dae5062fd855ab155cf6e1f8954.
- Abstention thresholds: role 0.60, difficulty 0.70, margin 0.15. Frozen before the independent corpus was revealed.

## Independent Osprey diagnostics

The independent corpus author produced generated template variants across all
11 roles and three difficulty tiers, disjoint from training identities and
families. This is not independent natural-world qualification evidence.
The previous Kestrel panel was not reused, and V1 versus V2 is not a paired
comparison.

| Tier | Exact / total | Accepted | Abstained | Wrong role | Under-difficulty | Wilson lower |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Easy | 126/563 | 146 | 417 | 9 | 0 | 19.13% |
| Medium | 38/110 | 54 | 56 | 16 | 4 | 26.32% |
| Difficult | 26/53 | 29 | 24 | 3 | 0 | 36.12% |
| Total | 190/726 | 229 | 497 | 28 | 4 | — |

Independent 36-row screening panel: 10 exact, 14 accepted, 22 abstained,
3 wrong role predictions, zero difficulty underestimates.

The holdout exact-pair accuracy was 26.17%; all required confidence thresholds
(99%, 95%, 90%) were missed. Abstentions count as unsuccessful exact pairs.
No qualification claim is made. Wrong-role and under-difficulty diagnostics
count non-abstaining individual heads, even if the other head abstains.

## Reproduction and provenance

The bundled ZIP contains the exact training generator and corpus, CPU
inference/training source, model artifact, Osprey author generator and manifest,
both raw panels, per-row predictions, detailed reports, original training
fixture, existing encoder identity and SHA256 manifest. It depends on V1
workload contract/evaluator utilities; it is evidence, not executable runtime
installation.

- Archive: potbot-step-classifier-semantic-v2-negative.zip
- Archive SHA256: 26a2305c675a6738d1944caea94dd5a65a669b59a3a2b486ee059fb723394177
- 15 archive members, ZIP CRC verified.
- Screen SHA256: 73edc177c5351160c758be0e3680487da3cbcb78a06b707ec8ef076bd547cb11
- Holdout SHA256: f5472036d4e8d8daf924c67a2879a059fbc66729cb8ca1a408e4451888cc8fde

The separate JSON summaries are byte-for-byte copies of archive members for
easy review. No credentials, private user data, model weights or local paths
are included in the evidence.
