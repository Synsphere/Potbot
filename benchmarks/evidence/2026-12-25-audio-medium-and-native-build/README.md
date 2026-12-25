# Medium audio-report benchmark and signed-image build evidence

## Qualification evidence

The new medium cohort contains 12 screening and 110 holdout records. It asks for a decision about a proposed local clip export by interpreting three typed reports: source identity and metadata, mix integrity, and an observed beat grid. Known source, mix and timing contradictions have explicit precedence; absent or pending evidence never means success. All 122 canonical technical evidence records are distinct with zero screen-to-holdout overlap, and all five target labels are balanced in the holdout. The independent auditor checks every label. The criterion is 11/12 screening and at least 109/110 holdout with a 95% Wilson lower confidence bound. The first Gemma medium inference hit a transport read timeout without a terminal result: zero scored examples. Its exact dispatch is preserved separately as indeterminate, never scored or replayed; the controller exited and the owned model naturally expired. This scope is technical report reconciliation only, not raw audio perception, audio generation or an authorization to export.

The Qwen 9B native-thinking easy classification trial was stopped by a transport read timeout after nine terminal results (7/9, two output-length truncations). The tenth dispatch has no terminal receipt and is retained as indeterminate, **not scored or replayed**. The controller exited; the owned endpoint was observed with no active connection and its matching model naturally expired. No qualification was granted.

```bash
python scripts/audit_medium_audio_and_timeout.py
```

## Actual build-only CI

Canonical repository: Synsphere/Potbot. Main revision f4faf339c28d0ed4e976ffeb4b71590b0582e4aa. Build-only run [51855118803](https://github.com/Synsphere/Potbot/actions/runs/51855118803) passed on 25 December 2026. The exact base signature, actual isolated synthetic StemLab metadata smoke, immutable OCI archive/manifest identity and retained build receipt succeeded. Publication was skipped. The build receipt records the unsigned image manifest digest and explicitly states runtime_qualified=false and signature_verified_by_host=false. A build-only digest is not eligible to install as a signed image or admit a live Cog.

## Signed publication

After the user explicitly approved publication, the same source revision was built and tested again in CI run [51855512496](https://github.com/Synsphere/Potbot/actions/runs/51855512496), then its exact tested OCI archive was published and signed. The publication-run digest is not the earlier unsigned build-only digest. Its two run artifacts are equal and the independent registry/identity/Cosign verification confirms the immutable image reference:

`ghcr.io/synsphere/potbot-sandbox@sha256:e7bfd194c5cf1e1db7d107d08858580afa9ec2e959c23857d9c624ed6f5a197e`

The exact workflow signer and source revision match. No image layer was installed on the host; the CI manifest and independent verification retain runtime_qualified=false. Signature verification of the registry image does not establish a configured host grant or successful live Cog dispatch.
