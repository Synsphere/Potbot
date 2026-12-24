# Read-only tool choice: projected registry experiment

The model is responsible for semantic capability selection, not permissions.
Filter the registry using authoritative availability, approval and read-only
metadata before exposing candidates. A returned ID is only a proposal: the
gateway still has to re-check the current authorization. The projection helper
does not invoke tools, infer permissions, or grant models access.

## Measured development results (2026-12-24)

Two exact local 4B configurations were measured on the same 32 synthetic
lookups (16 semantic tasks, each with both eligible and blocked target):

| Configuration | Full registry | Eligible registry |
| --- | ---: | ---: |
| Qwen3.5 4B Q4_K_M, non-thinking | 10/32 | 30/32 |
| Nemotron-3 Nano 4B Q4_K_M, thinking | 22/32 | 30/32 |

This is paired development evidence, not independent qualification. Both
models chose the same two semantically related but insufficient capabilities
when NONE was the correct answer.

A fresh hard-tier holdout then used 65 independently authored requests:
12 screening and 53 frozen qualification cases, the strictly filtered
registry, dynamic enum output, and explicit abstention instructions. Qwen
screened 11/12 then passed 8/10 before the fixed-horizon gate became
unreachable. Nemotron screened 9/12 and did not advance. No qualification was
recorded. Errors were related-but-inadequate capability matches when no
eligible exact capability existed. This is a narrow semantic tool-choice
workload, not end-to-end tool use. All calls were local, synthetic, and
non-executing. The original routing and qualification tests remain unchanged.

## API boundary

Use the versioned ProjectedToolChoice to materialize a bounded candidate
snapshot, produce the prompt and per-request strict JSON schema, and parse
a complete proposed ID or explicit NONE. Invalid responses and IDs not in
the eligible offered set are rejected. Recheck the selected capability
against the current authoritative registry and gateway before any action.
The helper is not automatically enabled in live routing; qualification,
authorization, and integration remain separate.

A subsequent experiment checks individual tool descriptions for exact
semantic support before proposing a unique matching candidate. This is
development only until independent qualification succeeds.
