# Formal semantic qualification (operator-reviewed, not automatic deployment)

This gate consumes a separately frozen, human-reviewed natural-language holdout,
the existing v4 durable manifest/report/journal and independent human attestations.
It never converts the public advisory screens, generated fixture banks, repeated
variants or model-authored pilots into production evidence. A semantic quality
receipt still requires separate deployment/availability/resource/security review.
No role, permission, approval or router registration is changed.

## Select and freeze the experiment

1. Operator records the scope in the adjacent JSON criteria template. Populate the
   exact ModelTarget (all fields, canonical model/revision/backend/provider/URL,
   role, output budget), adapter profile, model-configuration/runtime/transport
   SHA256, actual sampling SHA256 and grader SHA256. Compute the latter with
   `semantic_formal_run.grader_sha256()`. Default sampling is
   `content_hash({})`; for repetitions use `sampling_for(scope,cases)`.
   Runtime and transport identity include actual command/model/hash, tokenizer,
   quantization, context/sampling/output settings and provider revision: a
   pinned operator-approved observer must independently verify these, not merely
   trust an alias. Never include API keys.
2. Assign one workload x tier x unit and separate candidate configuration per
   holdout. Entailment, lexical relation, evaluator calibration, narrative
   reconstruction, recognition, paraphrase generation, diversity and repeat
   generation are distinct. Scope model transport role remains synthesis; that
   does not confer a general synthesis or evaluator grant.
3. Gold author and distinct human reviewer independently validate natural-language
   cases, labels, difficulty, source/fixture origins, language and ambiguity.
   Preserve documented source provenance/licensing and a frozen exclusion
   ledger of all training, development, advisory screen and previous inspected
   families and normalized source fingerprints. Only assign independent
   natural source families; a reverse pair, multiple prompts, paired codec
   outputs and repeated samples belong to **one** independent group, with one
   family per group. No synthetic generation or model-produced gold can be
   marked human_validated_natural. Signatures authenticate the pre-pinned
   people; the operator must independently verify they really are human,
   independent, qualified and blind. Cryptography cannot establish those
   social facts or detect an undisclosed reused source family.
4. Freeze exactly 563 easy, 110 medium, or 53 difficult independent groups,
   not attempts. For closed classes, cover all class labels, each with at
   least ten groups and count imbalance <=2, and require each class's observed
   group accuracy at least the tier's threshold. Narrative gold is a DAG of
   explicit constraints; cover both unique and multiple valid-order cases.
   Repetitions and reverse pairs are grouped and all required attempts must pass.
5. Generation is scored only when two distinct calibrated blinded human
   reviewers unanimously judge equivalent AND fluent. Both need >=10 independent
   human-validated calibration controls per relation class, complete control
   coverage, and >= tier target observed accuracy per relation class plus balanced fluent/nonfluent controls with the same per-class accuracy. Do not give model
   identity, author labels or each other's ratings to reviewers. All valid non-copy
   generations including finite reference matches are reviewed. For the
   diversity/repeat workload, use exactly three attempts per source,
   at least two distinct normalized accepted non-copy rewrites, mean normalized
   source token edit distance >=0.20. Pair edit distance is separately reported;
   no surface metric may establish meaning preservation. This criterion was
   explicitly approved by the operator on 2026-12-28 at 03:06:56 UTC, for
   **metrics only**, not execution, human provenance or qualification. Plain
   single-rewrite generation has semantic and non-copy gates only.

## Documents and proof workflow

- Holdout schema `potbot.semantic-holdout/1`: exact keys schema, evidence_kind,
  suite, mode, tier, unit, development, cases, review_controls. development:
  manifest_sha256, families (all excluded family IDs), source_sha256 (excluded
  `content_hash(normalize(source))` values). Each case: id, family,
  source_group, reference (JSON form of corresponding existing EntailmentCase,
  OrderCase, or ParaphraseCase; id equals reference.case_id). For generation
  review_controls: list of id, family, source, candidate, relation, fluent (boolean gold), each
  genuinely independent from candidate/training/other control families.
- Trust schema `potbot.semantic-trust/1` binds holdout hash, scope, criteria,
  frozen_at UTC and distinct pre-registered identities (author, gold_reviewer,
  run_observer, and exactly two output_reviewers for generation). The operator
  must keep this trusted document independently from runner-supplied artifacts.
  An unsigned or self-appointed trust document must never be accepted.
  Set evidence_kind=synthetic_test for developer fixtures, which cannot emit
  a qualification receipt.
- Each signer returns envelope {statement, proof}, with proof in the exact
  existing public identity + Ed25519 signature format. The signed bytes are
  `signed_message(statement).encode("utf-8")`. Author/gold statement:
  kind (author or gold_reviewer), trust_sha256, holdout_sha256, frozen_at,
  evidence_kind, attests_independent_gold_and_disjoint_families=true,
  attests_no_candidate_results_seen=true. Sign only after human verification.
- Use `semantic_formal_run.run_formal` with the signed holdout and exact target
  transport, explicit confirm_inference=True, callable resource admission,
  and optionally bounded max_new_cases. It uses the same v4 journal
  semantics, one writer, no replay; repeated sampling requires explicit
  loopback OpenAI sampling transport. No model calls are made by this gate.
  Scope changes require a new frozen run and output directory.
- Run observer independently verifies actual scope and execution and signs
  kind=run_observer, trust_sha256, manifest_sha256, report_sha256,
  journal_sha256 (canonical JSON array of committed records), completed_at UTC,
  attests_exact_runtime_transport_model_and_no_replay=true. Retain raw
  journal on trusted storage and never sign a fabricated/replayed response.
- For generation, obtain adapted responses through `verified_answers`;
  call `blind_packet` to create only the blind packet shared with each
  reviewer. Keep private index, candidate identity and control truth private.
  Each reviewer signs kind=output_reviewer, trust_sha256, reviewed_at UTC,
  attests_blinded_independent_review=true, rating={reviewer_id, packet_sha256,
  ratings:[{review_id, relation, fluent}]}. Distinct signed identities bind
  every rating to the same packet. Record reviewer qualifications and
  independence with the operator; controls must be human validated, not
  the public advisory fixtures. Missing controls fail calibration. No model
  judge self-certification.

Use a private JSON bundle with exact keys holdout, author_proof, gold_proof,
observer_proof, reviews (array). Keep operator-owned trust separate and pin its
canonical SHA-256 before execution. Pass the committed actual run directory:

```sh
python -m potbot.evaluation.semantic_formal_qualification --trust trust.json \
  --trust-sha256 <independently-pinned-canonical-digest> --bundle bundle.json \
  --run-dir qualification-run --output result.json
```
The gate reconstitutes expected request hashes and adapters, validates observed
terminal identity and regrades responses. Missing, held, uncertain, malformed,
length-truncated and unreviewed replies cannot pass their group. Duplicate,
replayed, or inconsistent receipts reject. All dispatches must also have settled terminal records. Wilson 95% lower confidence is
computed from all independent groups with targets 99/95/90%. All criteria
must pass before a receipt is emitted. Synthetic fixtures produce a diagnostic
would_pass flag only, never evidence. The receipt is not a deployment approval.

## Actual human-review checklist

- [ ] Operator-pinned signer identities, actual human/independence verified.
- [ ] Gold independently checked before any candidate results; source origins,
  licensing, families, labels, difficulty and ambiguity checked; no gold or
  expected answer leaked inside candidate prompts.
- [ ] Independent source groups and excluded exposure ledger verified; no
  generated variants counted as independent, no real mnemonic secrets.
- [ ] Exact configuration, sampler, adapter, grader, target and observation
  provenance pinned. No resources or permission transferred by receipt.
- [ ] For generation, two independent calibrated human reviewers sign
  blinded packet; no leaked candidates or shared ratings.
- [ ] Review result and scope; deployment review separately required.

Never use real recovery phrases or private account material. A generated pilot
cannot be relabelled human-validated to increase coverage.
