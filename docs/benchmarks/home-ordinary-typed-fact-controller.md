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

ReasoningInvestigator.answer_supplied_fact takes this exact typed request
and authenticated actor. It can return a direct deterministic answer
without any model. A separately admitted model can instead propose exactly
the three central JSON fields status, answer, missing_field. The controller
checks settled strict JSON and exact central slot against its independently
derived typed expected result, then renders one natural sentence. The
natural prose is not a model grading criterion. No arbitrary renderer
templates or model-provided references are accepted; string labels are
quoted as data. Unverified data yields a bounded unknown response.

A wrong, malformed, unresolved or length-truncated model slot is rejected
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
