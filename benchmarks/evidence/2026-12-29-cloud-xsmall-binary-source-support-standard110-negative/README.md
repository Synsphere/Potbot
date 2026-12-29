# Small binary source-support standard 110 — negative independent qualification

An independently authored and reviewed frozen R1 input-only holdout (110
distinct supplied-text proposition pairs, 55 support and 55 non-support)
was tested using the same exact CPU quantized model and p(entailment)>=0.90
decision as the preceding 15/15 development screen. The original draft
was superseded by two pre-dispatch scope clarifications; only the final
reviewed R1 was executed, with no exact pair overlap with the development
screen. No model weights, threshold or prompt adaptation occurred after
screening or during the holdout.

The independent sealed-reference scorer found **92/110** exact, Wilson
lower 95% confidence approximately 0.756115, **3 false-supported** and 15
false-unsupported cases (binary non-support, not an explicit abstention). The 95% target and zero false-support gate both
failed. A seemingly perfect tiny easy development screen did not predict
performance on the broader standard holdout. Do not tune the threshold
against this already-exposed holdout or use these data to assert another
model's qualification. This is a negative result; no catalogue row, model
promotion, production grant or general evaluator/ternary NLI claim.

All 110 independently frozen input-only cases were actually dispatched
once in five 22-case batches. Each batch was durably archived before
starting the next. Exact matched intents and terminals, raw logits,
token IDs, attention masks, input wire digests, observed latency, runtime
library hashes and model pin records are retained in the verified raw
observation ZIP. SHA-256 952a43a048f521baabef51f5483e79cc5adf19588376fe67a23a78eb5858c149.
The observation manifest binds each exact journal hash and observed
runtime profile. No reference labels were available to the runner. The
same effective threshold and CPU runtime configuration were used across
all batches; no replay, no unmatched receipts, median actual inference
14.6 ms (not end-to-end latency). The independent scoring audit is
retained separately from raw observations. Public-safe aggregate is
included; the sealed reference key remains in independent custody.

The scope is directed binary proposition support by a supplied short
synthetic evidence statement. Non-support merges contradiction and
neutral. This model does not establish authenticity, provenance,
permissions, actual external-world tool completion or generic
evaluation. No paid inference, credentials, real tools, account data,
live services or external actions were used.
