# Reset-safe cloud qualification: operator procedure

This is an **advisory execution procedure**, not a new benchmark, grader,
qualification authority, or permission to download weights or run inference.
Use it when a disposable cloud worker may disappear while the benchmark is
running. Prefer a storage-backed runner with equivalent guarantees if available.

## Reuse the existing journal

`potbot.evaluation.benchmark_journal.run_grid` already freezes the manifest,
hashes the exact case identity and packet, fsyncs a `possibly_dispatched` record
before `generate`, validates the terminal response/model, and fsyncs its
`terminal` or `dispatch_requires_reconciliation` record. It refuses a changed
manifest, invalid journal, changed request or duplicate dispatch. On resume it
skips both completed and held cells. `paraphrase_benchmark._run` already uses
this runner; `semantic_formal_run` independently requires authenticated holdout
and exact runtime authority. Keep those rules unchanged.

Local fsync is **not** durability across a cloud VM replacement. Publishing a
zip every three terminal responses is useful evidence, but cannot establish
which later requests were dispatched before a reset. A new worker must never
infer "not sent" from an absent local file or a missing recent checkpoint.

For an advisory cloud transport, wrap the existing journal callbacks or, where
that is not possible, have the external controller drive one case at a time.
Do not bypass a formal runner's admission, ownership, trust, or receipt rules.
The wrapper below is an operational pattern, not an implemented or tested
storage connector. It adds a cross-VM durability boundary; it does not duplicate
or replace the journal parser or grader.

## Protocol (single external controller, one outstanding case)

1. **Freeze and publish before model work.** Retain a small immutable run
   manifest containing exact model repository/revision/license/weight SHA-256
   and size, runtime binary and package pins, source commit and grader hash,
   compilation/template/adapter and sampling/finish policy, ordered case IDs
   and exact packet hashes, requested scope and cohort, hard resource limits,
   model acquisition budget, and a unique run ID. Do not send reference labels
   or answer keys to the model. Keep all reference material separately in the
   authorized audit artifact. Use only explicitly approved public synthetic
   data in the cloud; never real recovery phrases, credentials or service data.
   Upload and verify the artifact in durable storage accessible after reset.
   Record its exact immutable artifact ID, content hash and size in the
   external controller's durable state. Do not upload model weights into the
   evidence library.
2. **Acquire and admit.** Record boot ID, exact runtime/process owner, artifact
   verification, actual available disk and RAM before loading, then physical
   resident memory and swap, exact native template and input/output token
   budget after loading. No truncation, silent profile change, or unapproved
   fallback. Persist prelaunch guard decisions separately from inference
   journal records. A denied prelaunch with positive evidence of **no server
   launch and no inference request** is zero dispatched and zero scored. An
   explicitly permitted fresh attempt may recheck unchanged guards; do not
   repeatedly restore missing large weights after a VM reset. A lost download
   outcome is acquisition uncertainty, not inference evidence.
3. **Durable intent before transport.** For the next exact planned case,
   retain the existing journal's `possibly_dispatched` record with exact
   request identity/hash, boot/owner, timestamp and deadline. Upload a small
   immutable checkpoint containing the manifest, full plan (or its durable
   immutable reference + verified hash), append-only journal prefix, and latest
   resource evidence. Verify the storage acknowledgement and readback hash.
   Only then permit the external controller's one actual transport call. If
   publication fails, acknowledgement is unclear, or ownership or resources
   change, stop before transport. A durable unmatched `possibly_dispatched`
   record is fenced, even if the former controller thinks it probably never
   sent the request; only authoritative proof may resolve that.
4. **Durable outcome before another case.** Retain the existing `terminal`
   or `dispatch_requires_reconciliation` record and raw wire response/error
   with case and request identity, finish reason, model identity, timestamps,
   elapsed time and exact runtime observations. Upload the new immutable
   journal prefix; verify storage readback against its SHA-256 and size before
   attempting any next case. A nonterminal/error record is not a score. An
   uncertain response is not an automatic resubmission. Never count receipt
   text without its unique owning intent, exact runtime identity and source
   grader. Keep separate raw, adapter-normalized, advisory and formal verdicts.
5. **Reconcile before resume.** Read the latest durable artifact and its
   predecessor chain, verify exact hashes and ordered prefixes, the owning run
   and case IDs, and the controller's single-writer lease. Do not choose a
   stale snapshot while a previous owner may still run. Restore the verified
   manifest/journal pair, validate with the existing journal logic, and fence
   unresolved cases. If an old campaign lacked a durable pre-dispatch write
   for each call, the missing suffix is ambiguous: stop that candidate/cohort
   instead of replaying it or claiming unattempted cases. A distinct model or
   configuration requires its own new identity, explicit authorization and
   untouched eligible cohort; do not use it to erase an earlier ambiguity.
6. **Finalize.** Retain complete or partial evidence, aggregate only verified
   terminal results, list known never-dispatched cases and separately any
   unresolved intents. Preserve actual elapsed/completion timestamps and last
   verified case; do not substitute automation schedule labels. Respect the
   unchanged stage gate and formal qualification policy. Delete only authorized
   obsolete model artifacts after evidence is verified durable and no active,
   queued or uncertain ownership reference remains. Never delete benchmark
   evidence to make space.

### Callback pattern (advisory integration, not a formal transport)

The `generate` callback is invoked **after** `run_grid` writes/fsyncs the intent.
The `progress` callback is invoked **after** terminal retention and **before**
iteration advances. The external controller must hold the single-writer lease
and provide a storage callback that persists an immutable snapshot and checks
readback; a local disk copy, a successful HTTP status without verified bytes, or
an unverified upload ID is insufficient. Use an initial verified snapshot
before `run_grid`, even when there are zero cases dispatched. For example:

```python
# Pseudocode: retain the original runner, do not install this as a live adapter.
# publish_verified must raise if remote durable commit/readback is uncertain.
# It includes full manifest/plan, journal prefix, predecessor digest, owner/boot.
publish_verified("frozen_plan", manifest, cells, directory)

def generate_after_intent(packet):
    publish_verified("intent", manifest, cells, directory)
    require_same_owner_and_admission()  # no transport until both checks pass
    return actual_generate_once(packet)

def progress_after_terminal(_count):
    publish_verified("terminal", manifest, cells, directory)

try:
    result = run_grid(directory=directory, manifest=manifest, cells=cells,
                      served_alias=exact_served_alias,
                      generate=generate_after_intent,
                      should_stop=stop_before_next_intent,
                      progress=progress_after_terminal)
except Exception:
    # Existing runner retains a hold when generate raises. Even if the worker
    # disappears here, the prior durable intent fences the possible dispatch.
    publish_verified("stopped_or_held", manifest, cells, directory)
    raise
```

For controller-driven direct-runtime screens, write the exact same conceptual
intent and terminal boundaries externally before and after each request. Every
third-terminal zip can be retained as a convenience, but never replace the
per-case intent/terminal acknowledgement. The controller must not dispatch a
second case from a detached long-running script while a terminal upload for the
first is unresolved. This may be slower than an uncheckpointed batched run;
that is an acceptable trade-off on a volatile machine.

## Recovery table

| Last independently verified durable state | Case status | Next action |
| --- | --- | --- |
| Frozen plan only, prior exclusive controller proven not to have sent before durable intent | Known never dispatched | Recheck identity, boot ownership and admission; may start if still authorized |
| Positive prelaunch refusal, no server/transport | Zero dispatch | Retain refusal; no score; only explicitly permitted fresh preflight |
| Durable intent, no unique verified terminal | Possibly dispatched / held | Fence; no replay; seek authoritative terminal/transport reconciliation |
| Intent + terminal response matches exact packet/model | Terminal | Regrade from raw response, never regenerate; include even if wrong/invalid |
| Terminal local only, durable intent exists but worker reset | Held unless terminal independently recovered | No replay or inferred score; recover authoritative raw receipt if available |
| Missing journal suffix from a legacy batch without per-case durable intent | Ambiguous | Stop that candidate/cohort; do not guess the suffix status |
| Model files absent after boot change | Artifact missing | No automatic repeated restore; preserve evidence, reassess storage budget and candidate authorization |

This protocol does not make an unvalidated authored screen independent and does
not qualify any model. It reduces ambiguous loss on disposable workers while
preserving the existing local journal and formal authorization boundaries.
