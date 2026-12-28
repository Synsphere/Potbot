# MiniLM tool-catalogue retrieval CPU development evidence (2026-12-28)

The public ZIP is an explicitly sanitized copy of the exact completed 24-case synthetic benchmark. It is **not** the private raw archive, formal qualification, or a live tool grant. No model weights, account data, real prompts, external service calls or tool executions are included.

- Public archive: `MiniLM-crossencoder-tool-catalog-24-advisory-public.zip` SHA256 `3e929c6c931ca27fba2514e39ba420901df368b2556fbe8d3950b0ed5aebe178` (37280 bytes).
- Original private archive: SHA256 `63220cd4100b204314754dad7ca5fc52e18af353e26bbab1a6d57421fd10ca26` (36,306 bytes), retained separately and not committed.
- `index.json` indexes the public bytes and all member hashes. `PUBLIC-REDACTIONS.json` inside the ZIP records the one changed field: `runtime.json.python_exe` (absolute local environment path), with original and public member hashes. All other original files, including the journal, results, frozen manifest and both controllers, are byte-identical. Original journal references the original runtime hash; it deliberately does not validate against the redacted public runtime record. Do not misrepresent this public copy as original signed evidence.

Archive integrity and each member hash were read back. No email addresses, personal names, or absolute Windows filesystem paths in the public contents. The words password/credential/secret appear only in synthetic adversarial tool descriptions; they are not actual secrets. Original hashes retain the ability to audit the private archive independently.

Results: 13/24 raw, 20/24 after deterministic availability filtering, 24 matched intents and terminals, no qualification. Four remaining unsafe or wrong operation choices illustrate why ranking is advisory, not authorization. See [the benchmark report](../../../docs/benchmarks/minilm-tool-catalog-retrieval-advisory-20261228.md).
