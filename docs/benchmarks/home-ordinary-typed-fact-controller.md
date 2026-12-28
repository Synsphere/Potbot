# Ordinary Home supplied-context fact and logic answers

The central fact is independently calculated before synthesis. This is an
explicit host-only Home controller route for bounded supplied data, not an
external fact verifier, arbitrary natural-language reasoner or model
qualification. Existing Home run(), REST/default routing and provider
outcome evidence controller remain unchanged.

Trusted host assembly independently selects the authenticated
WorkspaceContext, requested field/type and exact typed source operation.
Create a SuppliedFactRequest with canonical source_json and its SHA256
content digest. Do not pass arbitrary prompt/LLM-produced facts or a
candidate answer as trusted source. The source record contains schema
potbot.home-supplied-fact-request/1, operation, requested_field, kind
(integer or string) and exactly the operation-specific input fields:

- lookup: fields (bounded names and literal values); missing/null requested
  field returns the exact unknown slot.
- integer_sum and integer_difference: exact bounded integer operands;
  booleans, overflow and malformed inputs are rejected.
- count_matches: bounded literal string items and exact match value.
- multiply_add, multiply_subtract, exact_divide and exact_percent: V5 data
  object containing operation and bounded integer operands. Only exact
  integer results pass, nonexact/undefined returns unknown.
- lookup_field, replace_token, replace_digits and lookup_record: V5 data
  object with its exact declared operation fields. Missing or ambiguous
  requested facts return unknown; invalid formats reject. The outer
  requested field normally equals the exact case-sensitive inner lookup label.
  An explicitly independently host-owned SuppliedFieldBinding may bind a
  different canonical ID (such as finish) to the exact literal source label
  (such as Finish) for the same actor, full canonical source digest, operation
  and requested record ID. It is not inferred by casefold, a model, a prompt
  or a caller's raw mapping. Missing/mismatched or ambiguous aliases reject.
  A missing requested literal yields the controller-unknown path; no model
  payload. The private binding digest is retained only in the controller
  result; the model-facing V5 context remains exactly the outer canonical ID
  and original case-sensitive inner source.
- unique_match: logic object containing operation, records of distinct IDs
  and exact required attributes. A possible incomplete competing match
  blocks the answer.
- unique_order: logic object containing operation, items, before edges and
  requested zero-based rank. Only a unique full topological order passes;
  ambiguous/cyclic order abstains.
- unique_min_eligible: logic object containing operation, records with
  exact integer capacity/cost, and minimum_capacity. A tied minimum or
  no eligible record returns unknown.

Logic requires kind string and identical inner/outer operation. Unsupported
types, extra claims, caller-provided answer keys, duplicate IDs or fields,
and out-of-scope inputs are rejected. The controller independently evaluates
the full exact source and binds the source digest. The answers are conditional
on the supplied data; no assertion is made that the source is true in the
external world.

ReasoningInvestigator.plan_supplied_fact takes this exact typed request
and authenticated actor before any model dispatch. It independently resolves
the central slot. An unknown result has no model context, no model system
suffix, and model_candidate_allowed=false; use the already settled
deterministic controller answer. This is a controller outcome, not a model
attempt. A malformed typed source rejects before any model context is made.

For independently verified facts only, the plan exposes the exact bounded
typed source and verified projection (state, value, source digest, rule),
central-answer contract and verified-only system addendum. No unknown
results or sealed answers enter this packet. The returned context is not
a qualification/availability/admission credential. The existing generic
Home role router does not yet establish admission to this exact scoped
model contract; no automatic live invocation is wired here.

ReasoningInvestigator.answer_supplied_fact independently rederives the
same source and slot. It can return a direct deterministic answer without
any model. A separately and exactly admitted model can instead propose exactly
the three central JSON fields status, answer, missing_field. The controller
checks settled strict JSON and exact central slot against its independently
derived typed expected result, then renders one natural sentence. The
natural prose is not a model grading criterion. No arbitrary renderer
templates or model-provided references are accepted; string labels are
quoted as data. Unverified data yields a bounded unknown response.

An unexpected model candidate for a controller-unknown case stays rejected,
including an otherwise correct unknown slot. Never dispatch that case or
count it in model-only qualification. A wrong, malformed, unresolved or length-truncated model slot is rejected
even if an explicitly requested deterministic controller fallback is used.
The result labels candidate_status=rejected and answer_origin=
deterministic_controller_fallback; with fallback disabled it holds text.
No candidate is repaired, regraded or credited because the independent
controller can calculate the answer. The result records zero model
invocations by this method, no model qualification, and external_truth_verified
false. Model role admissions and any future live automatic host scope
selection remain separate. Source-only unit tests do not establish a
formal model qualification or production permission.

The generic slot parser/renderer was verified against its author-provided
original raw SHA256 5c7f8114817e0011a19c23a0cb2444e15bb1cf4d16f0d6c0946e072556f7d5e1.
The independently implemented bounded logic source original SHA256
d94673d9b425c5bc6d223459794c5a4545a1c7591510512229e2f45c90f57cd6
and original exhaustive test SHA256
0fc1dcc3837830aa2d1d177ff35e5bc3e2d525a5694a71f44c5d40dc6f4dff13
were verified before repository typing/format adaptation. All 958
independent exhaustive/negative logic checks are retained, alongside the
actual controller integration and malformed/mismatched slot controls.


The separate verified-only V5 pure source original SHA256
b526cfc8eb52b3085fc05e8c9322b878b73a91f20073d6ac9f1d50eee1c815b6
was verified before adapting only its independent projection functions.
Its generic callback dispatch wrapper is intentionally not exposed as an
actual model route; the project-specific exact model admission remains
required. The unprefixed V5 addendum SHA256
442ff7d553f0c12d66da0b77305b6cd397e43207ad6a07efeba957bc35af584e
and exact two-newline-prefixed suffix SHA256
1b4085bf0aebf48538a3a5d1e50ed80c22fb8ce463bde274b2bcccba55b13ae2
are retained. The model-facing packet contains only the validated source
kind/typed data, exact independently computed projection and requested
central answer contract. No unverified case is in the model payload.
