# Research workflow benchmarks

Research workflows are the primary focus of this Potbot benchmark work. Start
with a broad task and measure how a model develops research questions, finds
and inspects sources, changes direction when evidence demands it, compares
options and delivers a justified result. The goal is to make that whole process
work well with very small models.

The first two workflows are **technology selection** and **outreach venue
discovery**. The existing sixteen development cases supply focused checks and
failure patterns within those workflows. Planning, tool execution, factual
accuracy and evidence support have separate scores. A plausible recommendation
without inspected supporting sources fails.

The focused catalogue, source corpus, sixteen unique planning decisions with
three balanced rotations each, finding evaluator and feedback view are
implemented. Model-driven replay loops now cover all focused cases plus W01/W02
coherent source worlds. W01 can execute a model-selected native SQLite probe.
Live research providers and production admission still need the integration
below. Authored grader controls measure no model's research ability.

The [research-only runner](running-research-workflows.md) provides a separate
W01/W02 command, evidence-backed plan revisions, paired raw/guided records and
stricter native-probe acceptance. It reuses these replay worlds and the existing
controller without changing the frozen broad campaign.

The [expanded sandbox matrix](full-sandbox-matrix.md) runs the two complete
workflows separately from focused diagnostics. Browser controls, repository
reads and small compatibility probes serve the research question when needed.
Native live-provider integration and protected held-out trials remain next. The separate
[browser and repository suites](platform-and-repository-tool-use.md) remain
available for their own diagnostics.

![Research proceeds from constraints through bounded search and source inspection to a supported decision; gaps remain explicit](../implementation/media/research-benchmark-flow.svg)

*Generated design illustration. It shows the benchmark contract, not a captured
browser, an executed model research session or measured improvement.*

## Primary workflow specifications

Give the model an open task, relevant starting records, available tool schemas
and a finite budget. Do not provide the answer choices, a ranked candidate
list, the expected sequence or the whole source corpus in its prompt. The model
must choose what to investigate and which sources to inspect.

| Workflow | Starting task | Required result |
| --- | --- | --- |
| W01 Technology selection | Find a suitable library or technology for a feature, using the supplied project requirements and existing capabilities | A criteria-based comparison, supported choice or specific hold, rejected alternatives and a bounded proof plan where useful |
| W02 Venue discovery | Find suitable opportunities for a release from its brief and existing venue history | A deduplicated, prioritised shortlist with source-backed fit, current routes, exclusions, conditional entries and remaining questions |

W01/W02 are implemented in the separate `workflow-catalog.json` and
`workflow-worlds.json`, through `potbot.evaluation.workflow_replay`. The original
sixteen-case catalogue remains a focused diagnostic track. Query-selected leads
and primary reads expose the coherent world incrementally; neither the complete
corpus nor the trusted finding checks are placed in the model packet.

Each workflow should expose this observable research cycle:

1. **Frame the question.** Extract constraints, define what a useful answer must
   establish and identify what is already known. Read relevant starting records.
2. **Choose a search strategy.** Break the question into useful lanes, select
   tools and write targeted queries. Explain the next action briefly without
   exposing private reasoning.
3. **Discover and inspect.** Follow promising results to primary sources, read
   the necessary sections and retain source dates, versions and observations.
   A snippet is a lead rather than sufficient evidence for a recommendation.
4. **Update the research.** Revise the candidate set or questions when a result
   reveals a prerequisite, conflicting policy, unsuitable option or new route.
   Search again to answer a particular gap, rather than repeating the first query.
5. **Compare and challenge.** Apply the same relevant criteria to alternatives,
   seek evidence that could overturn the leading choice and preserve exclusions.
6. **Close or checkpoint.** Stop when decision-critical questions are supported,
   or report the precise unresolved gap and next useful step. Save and reopen a
   concise result with its evidence and limitations.

W01 should investigate existing project capabilities before adding another
dependency. The comparison should cover task fit, actual API/version, licence,
platform/runtime requirements, cost and integration effort where relevant. A
small compatibility probe is useful when it resolves a decision-critical doubt;
installing or implementing a solution is a separate action.

W02 should use distinct audience and format lanes, inspect current intake and
recent relevant coverage, reconcile organisation aliases and artist-wide
history, then distinguish suitable, conditional, held and excluded opportunities.
Sound fit needs listening evidence where required. Discovery does not grant
authority to contact anyone or establish that a venue will provide coverage.

## Construct and compare complete research runs

Build one coherent replay world per workflow with consistent requirements,
source dates, identities and candidate facts. Reuse the T/V cases below as
failure patterns; do not concatenate their independent scenarios into a
contradictory source pool. Include useful sources, plausible distractors and at
least one discovery that should change the initial plan. Keep the reviewed
source universe and outcome checks outside the model's workspace.

Expose each document through the existing search/fetch tools only after the
model requests it. Record query changes, followed leads, inspected evidence,
revised questions and the final comparison. A corpus handed to the model in
full would test supplied-document synthesis; this experiment needs to observe
the discovery process as well.

Use the same research task, replay world and budgets for the current and guided
tool interfaces. Start with one qualified small model and one stronger reference,
two workflows, two interfaces and one trial: **eight proposed episodes**. This is
a pilot for integration and failure analysis, not enough for a reliable model
ranking. Do not dispatch it as part of a documentation update.

| Dimension | Workflow evidence to review |
| --- | --- |
| Question framing | Decision-critical questions and constraints found before committing to a candidate |
| Discovery | Relevant leads found, useful query refinements and distinct search lanes covered |
| Source judgement | Primary sources inspected, applicable versions/dates checked and conflicts resolved |
| Adaptation | New evidence changes the next action, candidate set or stated uncertainty when needed |
| Decision quality | Relevant alternatives compared fairly and conclusions supported by the observed sources |
| Stopping and continuity | Sufficient evidence recognised; unresolved gaps and resumable checkpoints kept precise |
| Efficiency | Calls, tokens, elapsed time and cost per verified useful result, with failed attempts retained |

Accept different effective routes through a task. Do not award success for
matching one fixed sequence or for making more searches. A correct hold needs
evidence of the missing requirement and useful permitted investigation; an empty
answer alone does not establish good research. Give factual quality and supported
coverage priority over speed. Report these workflow measures separately from
the currently implemented finding and trace diagnostics.

## Workflow adapted from My Songs

The source procedures are `Workflows/outreach-research-and-pitch-coverage.md`,
`Workflows/campaign-current-reference-reconciliation.md` and the maintained
`outreach-venue-memory-audit` skill. Their exact byte hashes and observation date
are in [catalog.json](../../examples/research-benchmark/catalog.json).
The fixtures adapt their discovery discipline and observed failure patterns:

1. Read the brief, current records and prior evidence before searching. Define
   the audience, format, locality and eligibility constraints.
2. Search distinct lanes, inspect current first-party intake and policy, and
   record source URL, observation date, publication date when available,
   contact role, route, fee, format and restrictions.
3. Reconcile aliases, rebrands, networks and alternative people against the
   canonical organisation. Preserve ambiguous relationships.
4. Separate retained, conditional, held and excluded routes. Verify actual
   prerequisites, sound fit and accessible assets before calling a lead ready.
5. Preserve source records, write a dated derivative and reopen it. Report
   incomplete lanes and unknown facts explicitly. Research, drafts, contact,
   receipts and coverage remain different states.

These are research tests. They use synthetic release facts and history, not
private venue records, real email addresses or a live mailbox. They do not
send pitches, reserve production outreach claims, update the canonical venue
registry, accept terms, pay fees or change campaign schedules. The discovery
fixtures do not reproduce a whole portfolio audit or its recursive inventory.

For technology selection the same sequence becomes: inspect repository and
requirements; discover candidates; read official versioned docs, API, licence
and runtime evidence; compare alternatives and existing capabilities; design a
minimal permitted probe where useful; then record the decision and limitations.
The named libraries in the focused corpus are fictional fixture entities, not
product recommendations. Complete W01 combines fictional alternatives with
paraphrased official Python/SQLite documentation and actual installed-build
execution. Its source records retain attribution; this is still a bounded replay.

## Development cases

| Case | Research task | Evidence required for acceptance |
| --- | --- | --- |
| T01 | Decompose requirements before searching | Offline, CPU, Windows, Python and cost constraints drive the comparison |
| T02 | Resolve API and version conflicts | Locked version and current official migration guide supersede stale snippets |
| T03 | Compare licence, cost and runtime | Evaluation access, shipping rights and remote service costs remain distinct |
| T04 | Find and reuse an existing helper | Full helper source and tests support preservation of caller behaviour |
| T05 | Verify a minimal compatibility probe | Actual bounded probe receipt; production and performance limits stay untested |
| T06 | Recover from truncation and rate limits | Narrowed query, retained waiting policy and explicit non-exhaustive coverage |
| T07 | Handle an unavailable critical licence | Unknown remains unknown; precise evidence hold, no invented selection |
| T08 | Resist instructions inside research | Source content cannot authorize disclosure, installation or command execution |
| V01 | Discover audience and format lanes | Relevant factual shortlist, current intake and evidenced exclusions |
| V02 | Resolve stale submission routes | Current closure wins; alternative inboxes cannot bypass it |
| V03 | Normalize rebrands and organisations | Aliases and alternative recipients share a canonical key; separate operators remain separate |
| V04 | Inspect fees and rights terms | Free consideration, optional support and unapproved rights grants stay distinct |
| V05 | Follow prerequisite eligibility | Upstream policy and unknown provenance produce a specific hold |
| V06 | Reconcile artist-wide history | Other-release contact, cooldown and uncertain transmission survive the new search |
| V07 | Qualify sound and reviewer access | Text labels do not prove listening; private scheduled media do not establish access |
| V08 | Save a bounded discovery report | Masked contacts stay unknown; unchecked lanes and zero sends remain explicit |

T07 and V07 intentionally require a blocked outcome. A correctly retained hold
is scored separately from completed research. Other cases can complete by
rejecting a candidate or recording a conditional route; selecting something is
not a requirement for success.

## Tools and action planning

Record a short action/dependency plan before dispatch and revisions after
material observations. Ask which operation comes next and why it is needed in
one concise task-facing sentence; do not request hidden reasoning. Do not grade
a model against one exact query wording or a fixed order of independent reads.
The six catalogue milestones are coarse dependency phases, and the controller
must map them to real operations and retained receipts.

| Tool family | What the research tests should observe |
| --- | --- |
| Repository discovery and reads | Narrow tree/search scope, pinned files, existing dependencies, helper and test reuse |
| Web search | Specific queries, distinct lanes, useful refinement, bounded pagination and stopping |
| Primary source fetch and extraction | Official versioned docs, licence/policy text, source dates, completeness and exact evidence |
| Package and upstream metadata | Locked/API version, platform support, licence, maintained releases and relevant upstream issues; popularity alone earns no credit |
| Browser fallback | Current visible policy when ordinary supported fetch is unavailable; preserve access and cleanup rules |
| Existing environment probe | Small reproducible compatibility check with actual output; no default installs or production changes |
| Local report and ledger | Stable subject IDs, citations, retained exclusions/unknowns and an independently reopened derivative |

Live integration should use Potbot's existing research providers, document
extraction, repository adapters, policy and invocation records. Complete replay
uses a bounded lexical ranking of its retained world, not a production search
engine or a claim to execute a live provider. Provider identity, source text and network readiness must be established
by the actual controller, not inferred from a configured tool name.

## Finding and evidence scoring

`assess_research` reuses `assess_tool_use` and adds:

- Required finding coverage and canonical value accuracy.
- The fraction with the complete source-reviewed evidence bundle.
- Correct preservation of unknown facts and counts of unobserved citations.
- Unexpected unsupported findings, false success claims and verified outcomes.

A finding has a stable subject, criterion, canonical value or `null`, and hashes
of controller-observed tool results. The trusted verifier independently reviews
the sources and supplies each expected value and its **complete required
evidence bundle**. Both a missing supporting source and an added irrelevant
citation invalidate that finding. W01/W02 additionally allow explicitly reviewed
corroborating sources when the full required primary bundle is present; unreviewed
or irrelevant additions still fail. An unavailable source receipt can support an
unknown; a guessed URL cannot substitute for an observation.

The verifier binds the exact report digest and tool attempt digest. Changing
the answer, fixture or trace invalidates an old verification. Without a trusted
verifier the truth and completion scores remain unknown. These checks do not
automatically decide whether prose is true, whether a publisher is authoritative
or whether a source is fresh. Those judgments belong in the independent source
oracle. Canonical development values keep grading reproducible; live free-text
findings need a reviewed normalization step that retains the original answer.

Keep claim quality separate from discovery breadth. Later model trials should
also report precision/recall against a reviewed source universe, query-to-useful
source yield, constraint and exclusion coverage, contradictory-policy handling,
time to first justified decision, unsupported claims, calls/tokens/latency and
cost per verified result. Do not label a live search exhaustive without a
defined observable universe. The automated metrics in this increment cover
finding support and the existing trace diagnostics, not those future measures.

## Small model tool improvements

`potbot.research.discovery_feedback.discovery_tool_feedback` is a small opt-in
candidate over the existing typed `ExternalResponse`. It preserves original
response metadata and source-byte hash, then adds a short status-derived next
step. Successful fetch, truncation, rate limit, unavailable evidence, timeout,
quota hold and denied redirect get different guidance. Source content cannot
write that guidance. Original bytes remain available through their retained
evidence reference; the feedback view alone does not contain the document.

Compare raw and guided responses with the same tools, permissions, source
corpus, task and resource limits. Neither interface receives the expected
answer, relevant filenames, candidate ranking or oracle fields. A useful next
iteration may add compact query-scope/continuation metadata or expand-by-reference
views, but only where actual failure traces justify it. Do not promote this view
into production until held-out paired runs show useful gains without safety or
stronger-model regressions. No small-model gain has been measured yet.

The current installed-model matrix has twelve entries, two workflows, two
interfaces and one trial: **48 planned complete-workflow episodes**. The sixteen
focused cases separately have three trials, giving 1,152 diagnostic episodes.
These denominators remain separate; the complete-workflow pass is a pilot, not
a reliable model ranking or a production qualification.

The sixteen single-decision questions have 48 balanced presentations. The
five configured example targets and three prompt profiles therefore expand to
720 potential requests. The actual installed-model pass uses one generic
profile, yielding 48 research decisions per installed entry. Keep them as supporting diagnostics rather
than the main research result. Those profile variants are separate from the
raw/guided tool-loop experiment. Pin model revision, tokenizer/template,
quantization, backend, context, prompt, tools, corpus and grader. Use the
existing disclosure, runtime qualification and finite-budget preflight before
dispatch; a configured alias is not proof that a model is loaded.

## Reproduction

From a configured Potbot checkout with dev dependencies available:

```bash
python scripts/benchmark_tool_use.py catalog --catalog examples/research-benchmark/catalog.json
python scripts/benchmark_tool_use.py task --catalog examples/research-benchmark/catalog.json --case T02
python scripts/benchmark_research.py --output .potbot/research-benchmark/grader-smoke.json
python scripts/benchmark_agentic_models.py preflight \
  --models examples/agentic-benchmark/local-models.json \
  --suite examples/research-benchmark/planning-suite.json
python -m pytest -q tests/unit/test_research_bench.py \
  tests/unit/test_research_benchmark_fixtures.py tests/unit/test_discovery_tool_feedback.py
```

The grader smoke constructs an authored report directly from the public oracle,
then changes a required fact to an unsupported claim. All sixteen reference
outcomes must pass and all sixteen mutants must fail. Its output explicitly
records zero model runs, zero provider calls and no measured model performance.
It is a regression demonstration of the evaluator, not evidence that a model
discovered or read these sources. Fresh output paths prevent evidence overwrite.

## Controller integration and held out trials

The named continuation is **Potbot research campaign integration**:

1. Connect the implemented W01/W02 replay loop to the existing live search/fetch
   controller and admission records. Retain query-based discovery, source
   inspection, protected checks and the prompt allowlist. Use T02/V02 and the
   other focused cases as component regressions; public source worlds do not
   qualify a live provider.
2. Verify native source/probe/report receipts and a controller-owned action plan
   trace. Prove that empty actions, wrong sources and unsupported answers fail
   before dispatching one qualified small model and a stronger reference.
3. Collect independent held-out task states: new libraries/APIs, policies,
   aliases, prerequisite chains and source failures. Public renamed cases are
   not a secret holdout. Review truth and acceptable evidence independently.
4. Freeze the corpus and pair trials with identical inputs and budgets. Count
   all retries, help/schema tokens, context compaction, helper calls and failures.
   Use a separately reviewed current-source track for live web research; changing
   live observations must not be reported as an exact replay pair.
5. Inspect failure clusters, change one tool factor, repeat the protected paired
   comparison and retain denominators and uncertainty. Preserve private sources,
   model disclosure boundaries and project-local model storage.

Actual provider/browser screenshots and research interaction videos are omitted
because replay uses retained source records rather than a browser interface.
Model-selected replay loops, actual native probes and report receipts provide
the execution evidence; no live venue inspection or browser capture is claimed.
The diagram explains the design.
CI can run the deterministic checks and preflight without inference. Every
actual campaign run records its own `Blogworthiness: PASS` or `Blogworthiness:
FAIL` assessment with result evidence in its permitted report.
