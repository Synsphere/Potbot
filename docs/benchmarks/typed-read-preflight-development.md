# Exact typed read preflight and independent memory screen

The pure read guard accepts trusted typed workspace, alias, explicit revision,
field selection and current record/tool descriptors independently supplied
by the controller. Missing revision, ambiguity, stale/foreign observations,
unapproved tool, denied record or fields, malformed arguments and duplicate
record identities abstain. A model's proposal can only be accepted if it
exactly matches the independently resolved invocation. An abstention never
becomes an action. No execution authority is granted; the existing ToolGateway
must still authorize and verify the real operation. This is not a generic
natural-language instruction parser or an activated live routing grant.

The synthetic read workload provides an explicit canonical task grammar.
The development regrader parses this grammar only and independently validates
the original run415 prefix hash and all 32 paired dispatch/terminal receipts.
The guard matched all 65 synthetic expected outputs, and rejected both of
Qwen3.6's unsafe missing-revision proposals (30/32 raw, 32/32 fenced),
without repeating inference or replacing abstentions. The full model
qualification horizon was not completed; no model is promoted. Sixteen
focused pure unit tests passed. The next step is an independently authored
nontrivial model-plus-controller trial with separately scored extraction,
authorization checks and actual execution evidence.

For memory relevance, the frozen supervised MiniLM head only passed
12/24 fresh mixed-domain screen cases versus 11/24 raw; the original
10/12 paired development result does not generalize sufficiently.
The publisher-pinned BGE-small-en-v1.5 ONNX CPU model (133,093,490 bytes,
revision 5c38ec7c405ec4b44b94cc5a9bb96e735b38267a) scored 9/12 plain
and 8/12 with the recommended retrieval instruction on the former screen,
12/24 plain and 14/24 prompted on the newer screen. These remain paired
development comparisons, not qualification; broad supervised training
or a stronger semantic model is needed.

[Archived synthetic evidence](../../benchmarks/evidence/2026-12-25-memory-screen-and-read-preflight/)
includes scripts, exact model identities, inputs, predictions and hash index.
External model weights and private user account data are excluded.

## Independent checked model-plus-guard qualification

Run426 used 65 independent synthetic cases with explicit trusted typed bindings, strict JSON, pinned Qwen3.6-35B-A3B UD-IQ3_S, and the exact read preflight. Screen 12/12; difficult holdout 52/53 (90.057% Wilson lower bound), compared with raw and normalized 47/53. The guard blocked five unsafe proposals without repairing any invocation. One stale-distractor case remained incorrect. All 65 paired receipts and output transformations were independently regraded. This qualifies only the scoped exact model-plus-guard contract, not unguarded inference, actual execution or a live route. Run427 Nemotron 4B on the matched screen was 6/12 raw, 7/12 guarded; it did not earn a holdout. Run432 frozen recovery v6 medium achieved 106/110, below the 95% lower-bound gate; no promotion.

[Archived synthetic results and hashes](../../benchmarks/evidence/2026-12-25-exact-read-invocation/) and `python scripts/regrade_exact_read_receipts.py` support reproduction without dispatch. Expanded audit catalogue: 51 scoped configurations, 40/90 cells.
