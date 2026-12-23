# Portable model quality

Separate model correctness from runner availability and resource use. The new
`potbot.evaluation.portable_qualification` verifier requires two exact deployment
documents, a pre-registered operator trust document, signed source observations,
and independently signed paired compatibility observations.

    python -m potbot.evaluation.portable_qualification source.json target.json trust.json quality.json equivalence.json

The workload scope covers the exact effective model configuration (including
weight/adapter digest, quantization, tokenizer/template and output protocol),
role, difficulty, suite, grader, sampling, response schema and output limit.
Trust separately pins both actual runtimes, both deployments, distinct Ed25519
assessor/observer keys, and the ordered full qualification and disjoint paired
case-digest manifests. Pre-register the trust file independently of the
benchmark; an arbitrary self-signed bundle is not an operator trust root.

Source observations must cover the frozen native confidence horizon at the
99/95/90 percent easy/medium/difficult thresholds. A second observer must attest
at least 24 fresh paired cases in the same scope, with both runners passing every
case. Source results expire at 90 days, paired observations at 30 days. Both
receipts are bound to the same trust digest, and paired evidence references the
exact signed source observation. This is deliberately conservative. A smaller
compatibility check is not an independent 99-percent statistical qualification.

The output distinguishes source-quality passage, runtime compatibility and
portable quality evidence, and returns nonzero if both do not pass. It never
claims that the target deployment is qualified for execution, automatically
changes live routing, transfers RAM/VRAM/cost measurements or grants dispatch.
Loaded identity, runner health, memory and provider/role/disclosure approval
must still be checked separately. The current live automatic routing ledger
continues to require its existing exact deployment evidence; integrating a
verified portable receipt there requires trusted deployment binding and fresh
admission. Tests use isolated generated keys, not production trust keys.
