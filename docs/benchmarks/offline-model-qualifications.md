# Offline qualification catalogue

An earned model qualification is independent of installation availability.
`potbot offline-qualifications` reports the bundled record of exact model
artifacts, role and difficulty, fixed-horizon score, confidence threshold,
runtime configuration, scoped evidence hashes and limitations. An operator
can inspect a separately maintained audit catalogue with
`--catalogue path.json`. The command is offline and does not load a model
or contact a provider.

| Exact tested model | Scope | Difficulty | Correct | Lower 95% bound |
| --- | --- | --- | ---: | ---: |
| Gemma E4B text-offload | Reasoning | Easy | 563/563 | 99.32% |
| Gemma E4B text-offload | Coding | Easy | 562/563 | 99.00% |
| MiniCheck RoBERTa Large | Binary factual support (document/claim) | Easy | 563/563 | 99.32% |
| MiniCheck RoBERTa Large | Binary factual support (document/claim) | Difficult | 53/53 | 93.24% |

The records were regraded from the retained synthetic evidence on 23 December
2026. Exact hashes, source identities and decode settings are stored in
`src/potbot/evaluation/offline_model_qualifications.json`. MiniCheck's
medium cohort (104/110) did not meet its 95% lower-bound target and is
not qualified. Its verdicts are not a general-purpose judging or synthesis
qualification. Gemma's historical receipt contains parsed answers rather than
complete raw frames. The Wilson bounds apply to the frozen synthetic fixtures,
not to arbitrary production prompts.

The catalogue checks its fixed sample horizons and recomputes the recorded
confidence bound. It is an informational record with evidence references,
not a signed provider or deployment grant. It cannot authorize dispatch or
implicitly import a result into the live ledger. When a model is installed,
the router must still perform its normal exact-runtime, scope, policy and
resource admission checks; use the existing independent portable-quality
receipt path for a different runner. Uninstalling a model does not delete its
offline qualification.

Run `potbot offline-qualifications --coverage` to see all role/difficulty
cells, fixed sample requirements, exact scoped candidates and gaps. Multiple
qualified configurations in one cell are retained individually. A narrow
factual-support qualification is visible in the evaluation cell without
implying general evaluation or adjudication approval. An absent cell is a
qualification gap, not an assertion that no existing model is capable of it.
