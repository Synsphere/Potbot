# Synthetic technical audio-report interpretation

These cases test whether a model interprets an explicitly stated audio technical acceptance rule using typed observations, and returns accept, reject or need_evidence. They do not test reading raw audio, creative music understanding, actual analysis inference, or live authorization.

| Comparison | CPU-only screen | Qualification |
|---|---:|---|
| Qwen 3.5 0.8B, original development pilot | 5/12 | Not dispatched |
| Qwen 3.5 2B, matched original development pilot | 9/12 | Not dispatched |
| Qwen 3.5 2B, fresh deduplicated v2 cohort | 9/12 | Not dispatched |
| Qwen 3.5 4B, matched deduplicated v2 cohort | 10/12 | Not dispatched |

The original pilot had unique request hashes, but removing analysis_id exposed only 432 distinct underlying reports across 575 inputs, 423 of 563 unique holdout reports and three overlaps with screening. It is development-only, independent of any score. V2 generates genuinely distinct evidence records, 12 screening and 563 holdout with zero overlap, and no decorative/random analysis IDs. A separate evaluator reproduced all expected labels. Eight correlated rule families include format, duration, true peak, beat-review gating, stems, loop boundaries, source identity and reconstruction; case-level confidence does not imply independent-rule-family or unrestricted audio perception evidence.

The exact model+configuration still must pass all 12 screening cases and at least 562 of 563 holdout cases to qualify for this narrow easy scope (99% Wilson lower bound). All four recorded native screens were independently replayed from exact wire hashes and their CPU zero-VRAM receipts. No candidate received a qualification.

```bash
python scripts/regrade_audio_report_benchmark.py
```
