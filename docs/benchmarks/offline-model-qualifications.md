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
| Qwen3.5 4B Q4_K_M (native chat adapter) | Evaluation: verified-candidate routing | Easy | 562/563 | 99.0008% |
| Qwen3.5 4B Q4_K_M (raw) | Evaluation: verified-candidate routing | Easy | 563/563 | 99.3223% |
| Qwen3.5 4B Q4_K_M (native chat adapter) | Planning: ready-step priority routing | Medium | 109/110 | 95.0294% |
| Qwen3.5 4B Q4_K_M (native chat adapter) | Planning: ready-step priority routing | Difficult | 53/53 | 93.2418% |
| Qwen3.5 4B Q4_K_M (semantic record adapter) | Extraction: verified record v2 | Difficult | 52/53 | 90.0571% |

The original records were regraded from retained synthetic evidence on 23 December
2026. The two Qwen3.5 4B configurations earned independent scoped receipts on
24 December; each completed a disjoint 12/12 screen followed by its own
563-case qualification horizon. The exact Ollama manifest and per-profile
execution pin are recorded, and all four source hashes were verified for each
receipt. Raw and native chat are distinct prompt profiles of the same model,
not independent model votes. Both used explicit CUDA offload with verified
full GPU residency, 2048-token context, 256 output tokens, temperature 0,
seed 839, two CPU threads and thinking disabled. The raw profile performed
one answer better; both meet the fixed lower confidence bound. This contract
selects verified candidates by the stated ranking rule, not general-purpose
judging, adjudication or stateful workflow reliability. The two additional
records expand the easy evaluation cell without increasing broad cell coverage
(4/30 covered at that point). Subsequent independent medium and difficult
planning-routing runs on the same pinned native Qwen3.5 4B configuration
passed their full horizons. These fixtures select the highest-priority step
with zero unresolved dependencies, with explicit tie-break and none-ready
rules. They do not qualify unrestricted plan generation or stateful execution.
The two planning results increased scoped coverage to 6/30 cells. The
independent verified-record extraction v2 difficult result (11/12 disjoint
screen and 52/53 qualification, all four source hashes rechecked) raises
coverage to 7/30 cells (23 gaps). This is scoped to typed literal record
projection, not general extraction, and does not grant live routing.
Exact hashes, source identities and decode settings are stored in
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
