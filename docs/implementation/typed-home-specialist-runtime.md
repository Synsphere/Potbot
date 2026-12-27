# Opt-in typed Home CPU specialists

This increment packages the exact three learned CART checkpoints and a bounded
pure-Python interpreter. It does **not** register a provider, automatic route,
grant, canary, policy, generic Home model, or autonomous tool. The existing
ordinary Home/LLM route remains separate. The qualification records are scoped
to two typed native reasoning-stage contracts and a typed receipt-only
synthesizer, not arbitrary natural language.

## Integration boundary

A future reviewed controller route may invoke:
- `run_typed_home_stage("hypothesis_generator", facts, context)` for the exact
  minimum eligible cost / two-label tally contract (three known typed records,
  unique supported record, ordinary native hypothesis JSON).
- `run_typed_home_stage("critic", facts, context)` for the same explicit typed
  task plus one to three exact prior branch statements and their original
  stage-output digest.
- `run_typed_home_synthesis(task, controller_context, verified_bindings)` for
  the exact Catalogue subject/revision task and pre-projection bounded receipt
  context (one to seven particular branch observations, supported typed
  excerpt schema). The controller must independently establish the receipt
  ledger identities, including channel, receipt reference, source reference,
  source SHA-256 and literal excerpt SHA-256. Each `VerifiedReceiptBinding`
  must come from that trusted ledger, **never from a model, arbitrary
  request field, a projected context alone, or a claimed download**. The
  adapter compares the full projected inventory to those bindings. Projection
  is a structural check, not authentication. An unsupported scope is rejected;
  never strip an extra constraint or invent a binding merely to make it fit.

The controller must still verify that the exact model, effective runtime and
contract are independently reviewed for the current step and difficulty, and
enforce the ordinary workspace grants and resource/disclosure policies. The
adapter is a local calculation, never tool execution. It loads only the packaged
SHA-256 pins and makes learned tree predictions. An independent post-prediction
fact/receipt validator rejects rather than repairs the literal response.
No reference answers are passed to inference. The returned object is only a
candidate native-role answer, not authority, and must enter ordinary controller
validation and durability/receipt handling. Unknown or unsupported context must
return to ordinary independently qualified routing or a visible held state;
never turn a rejected or uncertain output into success. No fallback replay
authority is introduced by this module.

## Exact measurements

The previous typed qualification archives were independently replayed through
this implementation. Literal outputs were byte-identical for 563 hypotheses,
563 critiques, and 563/110/53 native plus 563/110/53 distinct expanded synthesis
holdouts (2,578 total). Focused native/negative tests: 13 passed; strict mypy
and Ruff passed. This is integration equivalence evidence, not a new grant or
generic LLM qualification.

Reproduce with the two authorised synthetic stored artifact ZIPs:

```sh
PYTHONPATH=src python scripts/replay_typed_home_specialists.py \
  --stages home-typed-native-stage-qualified-evidence.zip \
  --synthesis home-synthesis-cart-qualified-evidence.zip
```

The script verifies exact archive/member hashes, uses only the original
synthetic raw task/evidence and source-bound fixture receipt identities as
input, then compares the exact literal output to retained predictions.
