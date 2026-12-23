# Specialist automatic routing (opt-in)
 
The automatic routing settings accept `specialized_routing: true`. Default
behaviour is unchanged when the setting is absent. Explicit per-model role
grants are still required. Supported new roles are evaluation, research,
extraction, planning, steering, tool_selection, and classification, in addition
to reasoning and coding. Use `potbot-evaluation`, `potbot-research` and other
corresponding virtual model aliases (`potbot-tool-selection` for tool selection).
 
The interactive router classifies difficulty using the existing local heuristic.
The reasoning tree selects again per model node, including critique and synthesis;
the non-tree model stages also reselect. Candidate ordering favours low resource
requirements. Local CPU and preloaded GPU routes require their exact approved
manifest, and free external candidates must have explicit prompt-disclosure
permission and a currently approved connection. No surprise paid fallback.
Completed malformed JSON, incomplete or empty answers can be replaced without
publishing them. A transport exception with uncertain dispatch is not retried.
 
The additional role probes are synthetic, deterministic, non-executing screening
fixtures. They are not a substitute for real specialization and stateful workflow
validation. Existing reasoning/coding probe identities and confidence targets
(99/95/90 percent lower confidence bound) are unchanged. An explicit role grant
must only be added after broader, independent workload validation. The patch
does not add any grants or promote a model.
 
Remaining integration: durable job graph/atomic and home coding policies,
deployment-independent evidence receipts and cross-runner equivalence, and
specialist non-generative backends. Existing runner-specific evidence isolation
remains deliberately intact until equivalent configurations are established.
