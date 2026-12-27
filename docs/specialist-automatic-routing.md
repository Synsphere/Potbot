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

## Native generation profiles and GPU qualification

An exact local Ollama provider rule can include an optional operator-owned
generation profile alongside its existing manifest and loopback runner:

    "ollama_runner": {"port": 11455, "device": "gpu"},
    "ollama_generation": {
      "context_tokens": 4096, "cpu_threads": 2, "gpu_layers": 99,
      "think": true, "seed": 839,
      "qualification_output_tokens": 2048,
      "qualification_timeout_seconds": 180
    }

The values are examples, not an assertion that any existing model has qualified
this native contract. The profile is part of its route/evidence fingerprint.
An explicit sampling mismatch fails before dispatch. Native thinking text is
never emitted as assistant content, and its reported tokens still count.
GPU probes require a preloaded matching manifest; a GPU deployment receipt
must report positive bounded GPU residency on the exact configured runner.
Optional process RSS comes from that same endpoint, not the CPU default.
Previously the observer incorrectly rejected all nonzero VRAM receipts after
successful GPU calls, so those calls could never increment scored qualification.

Only the **live native suite** or the existing independently signed portable
qualification mechanism admits a live route. The offline catalogue retains
scoped results, including models not currently installed; it is not silently
imported into broader reasoning or coding branches. Operator role grants and
the opt-in specialized routing setting are still necessary. For an already
running independent GPU benchmark, keep live automatic probing off that
runner until its active cohort ends. Do not grant tool execution because a
model earned a synthetic tool-selection qualification.

## Regrade retained exact native receipts

The optional `native_quality_trust` setting maps a bounded filename in the
private `native-quality` directory beside the existing provider policy to an
operator-reviewed SHA-256 of its exact receipt bundle. The receipt includes
the original reviewed catalogue evidence ID, original manifest and journal
text, original execution settings, recorded date and scoped exact runtime pin.
The importer checks original source bytes against the bundled qualification
catalogue, reconstructs every current native routing probe and adapter packet,
regrades unique terminal replies and checks the confidence gate. It also
reconstructs the actual live provider request body to reject differences in
the profile, context, sampling or wire format. A receipt from a different
runner, generation profile, fixture, model, policy role, workspace or runner
version cannot grant selection. Only `fixture=routing` with the same native
adapter contract is eligible for this path; custom records and tool tests must
use their own exact workload integrations. The source date is bound to the
reviewed catalogue. Imported results are reported as `native_regraded`, not
as newly measured native calls. Native incorrect results, resource limits,
availability, current residency, operator grants and revocation continue to
take precedence. The signed portable-equivalence path remains unchanged.

For a separately qualified GPT-OSS native Harmony model, an explicit reasoning
effort (`low`, `medium` or `high`) may be pinned instead of a boolean thinking
flag. The exact effort, Harmony adapter, model identity, generation settings and
wire are checked by the native receipt importer. Other model families cannot
use these effort strings. This supports exact profile admission; it does not
qualify an untested model, change an existing grant or admit a different wire
contract.

For example, the retained native Nemotron and Qwen numerical/candidate-routing
qualification cohorts can be regraded without duplicating their completed
inference. They must still be loaded on the matching approved runner before
the live selector can use them. This change does not qualify a browser graph,
enable external network access, grant a tool operation or bypass the browser
lease and sandbox. A status page showing offline coverage is not proof that
an interactive workflow can execute.


## Independent synthesis qualification

Home's final synthesizer now requests its own `synthesis` specialist role,
rather than treating qualified numerical reasoning as equivalent to final-answer
synthesis. The qualification matrix has 33 cells (11 roles × three difficulty
levels). Existing recorded numerical-reasoning and other specialist results
retain their original scopes; no previous result is promoted into synthesis.

The synthesis routing probes cover the selection of completed, matching,
receipt-verified findings, agreement or conflict, unavailable evidence, and
verified versus unverified download claims. The additional
`home_synthesis_bench.stage_cases` fixture exercises the actual Home synthesis
compiler and controller projection on synthetic browser evidence. Independent
qualification horizons are 563/110/53 at the existing 99/95/90% lower-confidence
thresholds. No fixture executes a browser, downloads a file, or processes real
account data. Raw and projected experiments are distinct and must retain
separate case manifests and observed results.

For live Home synthesis, the controller retains full original investigation
history but projects only completed structurally valid EvidenceFinding records
into the final model packet. Failed/unreceipted findings are explicitly
unavailable/unverified, not source evidence; hypotheses and critiques remain
advisory. A structurally valid record is not itself a new authorization or proof
of an unverified tool action. The existing tool gateway and receipt ledger must
authenticate the evidence first. The final synthesizer does not silently fall
back to an unqualified reasoning candidate; legacy already-reviewed durable
plans retain their old role compatibility.

The historical mixed-GPU Gemma difficult numerical-reasoning result (52/53,
90.057% Wilson lower bound) may now be regraded directly from its original
reviewed 65-call manifest, execution settings and journal, using the narrow
`potbot-native-legacy-mixed-reasoning/v1` receipt format. All original source
hashes, independent screen, raw responses, exact live provider request bodies,
model/adapter/runtime, per-call residency, and confidence gates are checked.
The private operator trust pin and currently available exact deployment are
still required. This is **reasoning**, not synthesis, qualification; no browser
control or synthesis task is implied by this imported numeric result.
