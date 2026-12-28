# Offline qualification catalogue

## Current expanded matrix and strict/advisory boundary

The previous 30-category audit matrix remains **90/90 scoped offline cells**;
that is a historical scope denominator, not general model readiness. The
`--expanded-coverage` CLI and CI-generated public dashboard now include 13
additional benchmark scope rows (43 total), with 117 eligible cells across
129 displayed grid positions. At this catalogue revision, 90/117 eligible
cells have legacy scoped offline evidence, 27 new eligible cells have no
strict receipt, 26 of those have selected advisory results, and 12 positions
are excluded rather than counted as gaps.

True native Home free-text synthesis is separate from the existing scoped
`free_text_synthesis` and `synthesis` catalogue rows. Its actual standard
(110 case) and complex (53 case) holdout horizons are separate gates; simple
is unreachable after the mandatory projection, and the easy-intent diagnostic
is not an easy qualification. Strict paraphrase generation and recognition
have separate counts. Entailment, contextual lexical relations, evaluator
calibration, narrative ordering, ByteFables clause/story diversity and repeat,
and the step-specialization classifier each have visible independent scope
and evidence status. ByteFables plan only defines standard; repeated attempts
are not independent texts. Pragmatic paraphrase is a 14-exposed-case,
untiered development draft, excluded from strict coverage.

Development evidence is a selected committed summary, pinned by SHA-256;
its score denominator is not the formal holdout denominator. No semantic
scope is automatically qualified from legacy records, advisory AI votes,
authored screens, or the draft. Formal independently human-authenticated
semantic evidence and exact runtime receipts remain separate. No production
admission, model installation, router role, or permission changes.

An earned model qualification is independent of installation availability.
`potbot offline-qualifications` reports the bundled record of exact model
artifacts, role and difficulty, fixed-horizon score, confidence threshold,
runtime configuration, scoped evidence hashes and limitations. An operator
can inspect a separately maintained audit catalogue with
`--catalogue path.json`. The command is offline and does not load a model
or contact a provider.

| Exact tested model | Scope | Difficulty | Correct | Lower 95% bound |
| --- | --- | --- | ---: | ---: |
| Gemma E4B text-offload | Reasoning | Easy | 563/563 | 99.32% |
| Gemma E4B text-offload | Coding | Easy | 562/563 | 99.00% |
| MiniCheck RoBERTa Large | Binary factual support (document/claim) | Easy | 563/563 | 99.32% |
| MiniCheck RoBERTa Large | Binary factual support (document/claim) | Difficult | 53/53 | 93.24% |
| Qwen3.5 4B Q4_K_M (native chat adapter) | Evaluation: verified-candidate routing | Easy | 562/563 | 99.0008% |
| Qwen3.5 4B Q4_K_M (raw) | Evaluation: verified-candidate routing | Easy | 563/563 | 99.3223% |
| Qwen3.5 4B Q4_K_M (native chat adapter) | Planning: ready-step priority routing | Medium | 109/110 | 95.0294% |
| Qwen3.5 4B Q4_K_M (native chat adapter) | Planning: ready-step priority routing | Difficult | 53/53 | 93.2418% |
| Qwen3.5 4B Q4_K_M (semantic record adapter) | Extraction: verified record v2 | Difficult | 52/53 | 90.0571% |
| Qwen3.5 4B Q4_K_M (schema-constrained semantic record adapter) | Extraction: verified record v2 | Easy | 563/563 | 99.3223% |
| Qwen3.5 4B Q4_K_M (schema-constrained semantic record adapter) | Extraction: verified record v2 | Medium | 110/110 | 96.6256% |
| Nemotron 3 Nano 4B Q4_K_M (native thinking) | Research: ranked evidence routing | Difficult | 53/53 | 93.2418% |
| Nemotron 3 Nano 4B Q4_K_M (native thinking) | Evaluation: verified candidate routing | Difficult | 52/53 | 90.0571% |
| Nemotron 3 Nano 4B Q4_K_M (native thinking) | Research: ranked evidence routing | Easy | 563/563 | 99.3223% |
| Nemotron 3 Nano 4B Q4_K_M (native thinking) | Evaluation: verified candidate routing | Medium | 109/110 | 95.0294% |

The original records were regraded from retained synthetic evidence on 23 December
2026. The two Qwen3.5 4B configurations earned independent scoped receipts on
24 December; each completed a disjoint 12/12 screen followed by its own
563-case qualification horizon. The exact Ollama manifest and per-profile
execution pin are recorded, and all four source hashes were verified for each
receipt. Raw and native chat are distinct prompt profiles of the same model,
not independent model votes. Both used explicit CUDA offload with verified
full GPU residency, 2048-token context, 256 output tokens, temperature 0,
seed 839, two CPU threads and thinking disabled. The raw profile performed
one answer better; both meet the fixed lower confidence bound. This contract
selects verified candidates by the stated ranking rule, not general-purpose
judging, adjudication or stateful workflow reliability. The two additional
records expand the easy evaluation cell without increasing broad cell coverage
(4/30 covered at that point). Subsequent independent medium and difficult
planning-routing runs on the same pinned native Qwen3.5 4B configuration
passed their full horizons. These fixtures select the highest-priority step
with zero unresolved dependencies, with explicit tie-break and none-ready
rules. They do not qualify unrestricted plan generation or stateful execution.
The two planning results increased scoped coverage to 6/30 cells. The
independent verified-record extraction v2 difficult result (11/12 disjoint
screen and 52/53 qualification, all four source hashes rechecked) raises
coverage to 7/30 cells. The subsequent easy and medium schema-constrained
configuration scored 12/12 on each disjoint screen and 563/563 and 110/110
on previously unqueried qualification horizons. The JSON schema is derived
from declared field names/types only, never reference values. Both share the
new exact execution pin; it is distinct from difficult extraction. Nine of
30 cells now have scoped evidence (21 gaps). This is typed literal record
projection, not general extraction, and does not grant live routing.
Exact hashes, source identities and decode settings are stored in
`src/potbot/evaluation/offline_model_qualifications.json`. MiniCheck's
medium cohort (104/110) did not meet its 95% lower-bound target and is
not qualified. Its verdicts are not a general-purpose judging or synthesis
qualification. Gemma's historical receipt contains parsed answers rather than
complete raw frames. The Wilson bounds apply to the frozen synthetic fixtures,
not to arbitrary production prompts.

The catalogue checks its fixed sample horizons and recomputes the recorded
confidence bound. It is an informational record with evidence references,
not a signed provider or deployment grant. It cannot authorize dispatch or
implicitly import a result into the live ledger. When a model is installed,
the router must still perform its normal exact-runtime, scope, policy and
resource admission checks; use the existing independent portable-quality
receipt path for a different runner. Uninstalling a model does not delete its
offline qualification.

Run `potbot offline-qualifications --coverage` to see all role/difficulty
cells, fixed sample requirements, exact scoped candidates and gaps. Multiple
qualified configurations in one cell are retained individually. A narrow
factual-support qualification is visible in the evaluation cell without
implying general evaluation or adjudication approval. An absent cell is a
qualification gap, not an assertion that no existing model is capable of it.

Nemotron 3 Nano 4B earned two further independent difficult-routing receipts
with native thinking enabled, context 4096, 2048 output tokens, explicit CUDA,
two CPU threads, seed 839, temperature 0, and exact execution pin
abcc2dc5acfaaba73b1c380c8408348f3eafecad24913c6777710576736c2096. Both
completed 12/12 disjoint screens, followed by 53/53 research and 52/53
evaluation. All source hashes and unique dispatch/terminal IDs were rechecked.
Coverage is now 10/30 cells (20 gaps); the existing difficult factual-support
qualification and new difficult candidate-ranking qualification are distinct.
These synthetic routing contracts do not qualify autonomous research,
open-domain factuality, or unrestricted live judging.

The same pinned Nemotron thinking configuration independently completed
easy research (563/563) and medium evaluation (109/110), with 12/12 screens
and exact full-horizon journals. Coverage rises to 12/30 cells (18 gaps).
Medium research stopped at 88/90 when the remaining perfect answers could
no longer reach its fixed gate; no medium research promotion. All eight new
source hashes and complete, disjoint dispatch/terminal identities were
verified.

The complete Nemotron thinking portfolio (276 screens, 2,881 qualification
replies) yielded six more full-horizon scoped passes on the same exact pin.

| Exact tested model | Scope | Difficulty | Correct | Lower 95% bound |
| --- | --- | --- | ---: | ---: |
| Nemotron 3 Nano 4B Q4_K_M | Planning: ready-step priority routing | Easy | 563/563 | 99.3223% |
| Nemotron 3 Nano 4B Q4_K_M | Planning: ready-step priority routing | Medium | 110/110 | 96.6256% |
| Nemotron 3 Nano 4B Q4_K_M | Steering: count requested verified-success receipts | Easy | 563/563 | 99.3223% |
| Nemotron 3 Nano 4B Q4_K_M | Steering: count requested verified-success receipts | Medium | 110/110 | 96.6256% |
| Nemotron 3 Nano 4B Q4_K_M | Steering: count requested verified-success receipts | Difficult | 53/53 | 93.2418% |
| Nemotron 3 Nano 4B Q4_K_M | Evaluation: verified candidate routing | Easy | 562/563 | 99.0008% |

All 24 source hashes, disjoint complete screen and qualification journals,
and exact runtime pins were rechecked. These are 21 scoped receipts across
16/30 broad cells (14 gaps). Steering is limited to counting verified
requested successes, not arbitrary agent control or live tool execution.
Planning and evaluation receipts are additional candidate configurations
where other scoped models already passed.

The focused native-thinking reasoning/coding campaign on 24 December earned
Nemotron 3 Nano 4B's scoped medium reasoning qualification: 12/12 disjoint
screen, 109/110 qualification (95.0294% Wilson lower bound). The exact prior
model artifact and execution pin, four source hashes, and unique complete
dispatch/terminal case identities were rechecked and the journal was regraded
without inference. The medium reasoning fixture is limited to exact arithmetic,
ordering and capacity/remainder computations, not unrestricted reasoning.
This adds a new covered cell: 22 scoped records across 17/30 cells, 13 gaps.
Difficult reasoning and medium coding failed screening (10/12 each) and were
not qualified.

The extended local-thinking budget (Qwen3.5 4B Q4_K_M, native thinking,
8192 context and 4096 generated-token cap, explicit CUDA, two CPU threads,
seed 839, temperature 0) earned a second medium reasoning candidate with
110/110 on the untouched qualification horizon (96.6256% lower bound).
The 12/12 screening responses were retained from the earlier exact-budget
experiment and regraded, not regenerated. The complete qualification journal
and all five source hashes were verified. Medium coding (22/24) and research
(14/24) stopped below the fixed qualification gate. The cap remains bounded
to 4096 for native local Ollama benchmark targets; other backends retain the
2048 cap. This is a scoped synthetic arithmetic/ordering reasoning receipt,
not an unrestricted reasoning or live deployment grant.
23 scoped records now cover 17/30 cells, leaving 13 gaps.

A new independent medium research metadata-ranking contract clarified that
both explicit support and primary-source status are required, including
abstention when neither qualifies. Nemotron 3 Nano 4B completed 12/12
screening and 109/110 qualification (95.0294% lower bound) across fresh
source IDs, publication dates, ties, and ineligible decoys. All 122 request
hashes and raw terminal responses were independently regraded, and the
versioned ResearchRanking helper reproduces every frozen input and schema.
No retrieval or source-credibility evaluation was performed. This adds a
medium research cell: 24 scoped records across 18/30 cells, 12 gaps.

A fresh medium Python fix-selection contract earned Nemotron 3 Nano 4B
12/12 screening and 110/110 qualification (96.6256% lower bound) across
122 distinct specifications from 12 fixture families. Every pre-authored
pure candidate was verified against boundary examples; the model returned
only candidate IDs, never executable code. All raw response grades, request
hashes, and exact prompt/schema matching with the reusable CodingFixSelection
helper were independently verified. This is selection among supplied fixes,
not unrestricted code generation or tool execution. 25 scoped receipts now
cover 19/30 cells, leaving 11 gaps.

Gemma E4B text-offload earned the difficult Python fix-selection gate:
12/12 disjoint screen cases and 53/53 qualification cases (93.2418% Wilson
lower bound). It used the exact mixed CPU/GPU Ollama configuration
(20 requested GPU layers, 1,879,268,392 observed VRAM bytes, native
thinking, 4,096 context and 2,048 output token limit). In the same
16 common attempted cases Gemma passed 16/16, Nemotron 14/16, Qwen 13/16;
Gemma was slower (73.859 s median qualification call versus Nemotron's
3.180 s median over its 28 attempted qualification calls). Frozen cases,
request hashes, raw results and strict candidate-ID contract were regraded
independently. The model did not execute or generate executable code.
This adds a scoped difficult coding cell, not unrestricted coding or a
live routing grant: 26 receipts cover 20/30 cells, with 10 gaps.

Gemma E4B text-offload also earned the difficult numerical reasoning gate
using the native Gemma input/output adapter. The independent screen passed
12/12; the full qualification passed 52/53 (90.0571% Wilson lower bound).
Strict raw answers passed 40/53, and there were no invalid or truncated
responses after adaptation. All 65 distinct cases, request hashes, raw
grades and the exact mixed CPU/GPU settings were independently rechecked.
The adapter is part of the qualification identity: the raw configuration
did not meet this gate. This is a scoped numerical reasoning receipt,
not unrestricted reasoning or a live routing grant. 27 scoped receipts
cover 21/30 cells, leaving 9 gaps. A separate difficult workflow-intent
classification attempt passed 12/12 screening but stopped at 6/8
qualification after two valid but incorrect tool-selection classifications;
it is not qualified.

Gemma E4B text-offload also earned an adjudicator-only difficult two-way
qualification with JSON packets and the exact native Gemma chat adapter:
11/12 screening, 53/53 adapted qualification
(93.2418% Wilson lower bound), 10/53 strict raw.
All 65 request hashes, independent synthetic cases, raw response grades,
and actual mixed GPU/CPU placement were rechecked. This qualifies the
two-input joining contract only, not the constituent branch models,
composite workflow performance, wider forks, or live admission.
There are now 28 scoped receipts covering 22/30 cells, leaving eight gaps.

Nemotron 3 Nano 4B earned medium conjunctive read-only tool-selection
qualification with authoritative permission projection and an enforced
per-case JSON schema. It scored 12/12 on a separate screen and 110/110
on the complete independent qualification (96.6256% Wilson lower bound),
including 66/66 direct eligible capability matches and 44/44 abstentions.
All 122 distinct requests, request hashes, raw grades, eligibility
snapshots and exact full-GPU deployment were independently rechecked.
This tests one capability satisfying two explicit fields versus partial
alternatives; it does not qualify unrestricted tool selection, argument
generation, tool execution or live admission. There are now 29 scoped
receipts covering 23/30 cells, leaving seven gaps.

Qwen3.5 4B also earned the same scoped medium read-only tool-selection
qualification: screen 12/12, qualification 109/110 (95.0294% Wilson
lower bound), 66/66 eligible capability choices and 43/44 abstentions.
One false match selected a partial capability for the requested operating
system and runtime. Median scored request time was 0.203 seconds versus
1.187 for Nemotron on the identical suite, both fully GPU-resident.
The exact no-thinking configuration and all 122 raw responses were
independently verified. This is a second candidate in the same cell,
not wider scope or automatic live admission. There are now 30 scoped
receipts covering 23/30 cells, leaving seven gaps.

Qwen3.5 4B passed a new difficult read-only tool-selection suite with
12/12 on screening and 52/53 on independent qualification (90.0571%
Wilson lower bound), 31/32 eligible capability matches and 21/21 abstentions.
The 65 authored requests require combined temporal, provenance, identity,
or exclusion constraints rather than a single field. The sole error was
a false abstention on an eligible versioned inspection capability.
All request hashes, raw grades and permission projections were checked.
The same suite defeated Nemotron 3 Nano 4B (12/12 screen, 25/27
qualification, stopped at the second miss). Qwen's median was
0.203 seconds, fully GPU resident. This scoped evidence is not
permission to run tools or unrestricted live qualification.
There are now 31 scoped receipts across 24/30 cells, leaving six gaps.

Nemotron 3 Nano 4B passed difficult immediate-intent classification
under a contrastive ten-role taxonomy and enforced JSON enum:
11/12 screening and 52/53 qualification
(90.0571% Wilson lower bound). Each of 65 authored tasks contains
competing background or deferred tasks and explicitly specifies a current
artifact or decision. The taxonomy distinguishes scoring from adjudication,
future planning from ongoing steering, and extraction from research.
Qwen3.5 4B scored 12/12 screening and 41/43 qualification on these same
frozen cases, stopping on the second miss. Nemotron ran fully GPU-resident
with median 2.246 seconds. This does not qualify classification of
ambiguous requests or difficulty estimation; live admission remains
separate. 32 scoped receipts cover 25/30 cells, leaving five gaps.

The trained Potbot linear role specialist v5 passed medium immediate-intent
classification: 12/12 screening, 109/110 on an entirely fresh,
independent qualification set (95.0294% Wilson lower confidence bound).
Its predecessor scored 106/110 on those identical cases. The frozen
CPU checkpoint uses word/character TF-IDF and logistic regression, trained
on 639 authored synthetic requests; it does not generate or execute
answers. The one failure confused a numerical reasoning request with
planning. Median observed classification time was 0.019s.
The [checkpoint and exact evidence](../../benchmarks/role-classifier/v5/)
can be checked with its verifier using the recorded dependencies.
The 122 qualification cases are retired for future independent
qualification. No deployment is automatically activated. There are now
33 scoped records covering 26/30 cells, with four gaps remaining.

Gemma E4B text-offload passed medium width-two keyed-choice adjudication
(12/12 screening, 109/110 qualification, 95.0294% Wilson lower bound).
The 122 independently authored synthetic questions use three uniquely
namespaced option IDs; both candidate answers are wrong on half.
Gemma passed 55/55 qualification cases where both candidate answers
were wrong, and 54/55 where one was correct. On 48 matched observations,
Gemma scored 47/48 versus Nemotron's 46/48.
The scoped receipt is not a general join-model or live fork qualification.
A parallel CPU-only development pilot yielded Qwen3.5 0.8B 13/40 and
Qwen3.5 2B 34/40 on the same simple intent set, with no GPU residency.
[Exact retained evidence](../../benchmarks/evidence/2026-12-25-keyed-adjudication/)
includes request manifests, journals and independent regrades.
34 scoped receipts cover 27/30 cells; three simple-level gaps remain.

Nemotron 3 Nano 4B passed the simple keyed-choice two-way adjudication
contract: 12/12 screening and 563/563 qualification
(99.3223% nominal Wilson lower bound). The cases use distinct domain-field
records with separate screening domains, explicit confirmed values and
untrusted candidate choices; both proposed answers are wrong on half.
All 575 raw receipts, request hashes, answer labels and actual GPU
placement were independently checked. This fixed synthetic contract is
not a general live-join or wider fork qualification. The
[retained audit and comparison evidence](../../benchmarks/evidence/2026-12-25-easy-adjudication/)
also includes the subsequent development benchmarks and continual
training results; those are not new qualification receipts.
35 scoped qualifications cover 28/30 cells. Only simple classification
and simple tool selection remain uncovered.

Nemotron 3 Nano 4B passed simple typed-domain vocabulary tool selection:
12/12 screen, 562/563 joint field-and-tool qualification
(99.0008% Wilson lower bound). Its independent trusted field vocabulary
contains no tool IDs, approval or availability flags; the exact field
proposal is resolved only against current eligible read-only metadata.
All 563 final tool choices, including abstentions, were correct.
One out-of-vocabulary case misclassified a field but safely abstained;
the strict joint score preserves that failure. The tested contract uses
distinct domain-field requests and separated screen domains, not arbitrary
tool semantics. Live admission and authorization remain required.
The [retained typed-field evidence](../../benchmarks/evidence/2026-12-25-typed-tool-selection/)
includes all 575 actual request/response receipts, independent regrades,
the reusable exact vocabulary adapter, other development results and the
v9 classifier's failed independent qualification (535/563).
36 scoped qualifications cover 29/30 cells; only simple classification
remains uncovered.

## Structured Home synthesis (25 December)

Qwen 3.5 4B, fixed native JSON schema and exact Home evidence packet, passed 12/12 screen and 563/563 independent simple synthesis cases (99.3223% Wilson lower bound). All original model replies, request hashes, case identities, scope and measured GPU placement were independently regraded. This qualifies synthesis:home-receipt-json-schema, not unschematized free-text synthesis or live browser execution. The same model's difficult typed-scope trial passed screening 11/12 but failed at 8/10 independent replies, reaching the early failure gate. Larger candidates are being tested.

See [exact synthetic manifests, journals, retained failures and regrades](../../benchmarks/evidence/2026-12-25-home-synthesis/). The existing 36 configurations plus this earned scope cover 30/33 cells; simple classification, standard synthesis and complex synthesis remain open.

## Receipt-order repair and typed visual preflight (25 December)

GPT-OSS 20B failed the initial difficult receipt holdout after 32/34 correct raw answers; both misses contained the correct receipts in reverse order. The fresh, independent cohort used an exact output-sort adapter preserving every value and duplicate. Screen 12/12; qualification 53/53 (93.2418% Wilson lower bound), raw 52/53. This is a narrow offline synthesis qualification for the exact native profile, not a live model grant. 38 scoped configurations now cover 31/33 original role cells. See [the retained raw and adapted scores](../../benchmarks/evidence/2026-12-25-receipt-sort-and-vision/).

A separate controller-only typed exact-label preflight passed all 726 synthetic cases and 36 cases based on genuine PixelCue OCR observations with simulated receipts. The OCR engine itself did not qualify, nor did the Qwen 2B or 4B action model pilots (6/12 and 5/12). The deterministic preflight does not establish general natural-language grounding, observation authenticity, or live operation.

## Medium typed receipt synthesis (25 December)

GPT-OSS 20B completed a fresh 110-case independent medium holdout: screen 12/12 adapted (11/12 raw), qualification 110/110 adapted (106/110 raw), Wilson lower bound 96.6256%. The exact sorted receipt profile, native wire, all 122 raw/adapted responses and fixed test identity were independently verified. 39 scoped configurations cover 32/33 existing role cells; only simple classification remains. No live grant or generic synthesis qualification. [Retained evidence](../../benchmarks/evidence/2026-12-25-medium-synthesis-and-neural-ocr/).

Qwen 4B difficult tool-argument simulation failed its screen (7/12, incorrectly abstaining on all five valid requests), no holdout or promotion. The stronger GPT-OSS candidate is queued separately.

The proposed expanded 30-category audit matrix has 90 cells. PixelCue RapidOCR text and refined spatial each now pass all three difficulties, giving 38 covered cells including the 32 of 33 original text-model roles. Ten scoped vision configurations are preserved separately from live model roles. See the documented neural OCR holdout and exact evidence.
At that point the original expanded audit grid contained 30 categories
and 90 difficulty cells, without adding new roles to the live router.
The current expanded grid is available through
`potbot offline-qualifications --expanded-coverage` (see the current summary above). The
six qualified vision cells come from raw and refined PixelCue OCR evidence.

The first trained recovery-cause classifier (500 authored synthetic training
examples, 175405-byte numeric weights) scored 52/60 on a separate development
phrase family. A second 800-example, 324377-byte checkpoint scored 60/60
on a new development set but **did not qualify** on its fresh independent
holdout (538/563 easy, 102/110 medium, 46/53 difficult). The full holdout is now
retired from qualification, and the [raw training and failed evidence](../../benchmarks/evidence/2026-12-25-recovery-model-development/)
is retained. Cause classification is not authority to retry a real action.

### Small specialist development (25 December, 17:53 UTC)

The [retained synthetic evidence](../../benchmarks/evidence/2026-12-25-small-recovery-and-memory-development/)
records typed current-event recovery classification and a tiny memory-relevance ranker.
Recovery v3, trained only on retired families and the current event rather than unrelated
history, scored 539/563 easy, 107/110 medium and 51/53 difficult. V4 (297 unique training
events, 163,009-byte coefficients) scored 555/563, 105/110 and 43/53 on fresh phrase
families; easy improved but medium and difficult regressed. Repeated variants within a
phrase family are correlated; V4 reports both per-case descriptive Wilson bounds and
distinct-family all-correct bounds. Neither candidate passes the existing gates.

The 784-byte lexical memory ranker (plus feature vocabulary) trained on 576 pairs,
then evaluated 12 separate held-out query wordings and same-domain distractors across
Search Console, keyword analysis, Git and browser tasks. It ranked the correct
evidence first on 3/12, the same as an unfitted cosine baseline; MRR 0.399.
It is not a qualified memory selector. Investigate semantic encoders or substantially
broader supervised training, and keep memory access authority separate from ranking.

These runs are synthetic development, not live workflow results or deployment grants.
The scoped catalogue and expanded matrix remain unchanged at 49 configurations and
38/90 proposed covered cells.

The paired semantic-memory development comparison used publisher-pinned
[MiniLM-L6-v2 INT8 embeddings](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/5641a7880f40ebf4035d05e60c5f9b7a9c272c84/onnx)
(23,046,789 bytes) and
[MS MARCO MiniLM-L6-v2 INT8 cross-encoder](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2/tree/233902d25c440f23af6f7d6e94d2946bac0bee0a/onnx)
(23,200,716 bytes), each CPU-only ONNX Runtime, one thread. Both scored 8/12
top-one on the same development set; MRR 0.819 and 0.804 respectively.
A 9,355-byte supervised head fitted on the earlier 576 synthetic training pairs
over the MiniLM embedding features improved to 10/12 top-one, MRR 0.892. This
is promising but only a paired development result; independent new cohorts and
the applicable lower-bound gates remain required. Exact model hashes, scripts,
tokenized synthetic inputs and all scores are archived; model weights are not redistributed.

Qwen3.6 35B-A3B mixed 30-layer CPU/GPU typed read-only invocation experiment
settled 12/12 screening and 18/20 independent difficult holdout cases, then
stopped at the second miss (minimum 52/53). Run 417 preserves the settled
8-request prefix from run 415 and resumes only undispatched cases after the
resource guard, with paired journals and exact placement and admission receipts.
No promotion; neither actual external action nor general tool invocation was qualified.

### Medium typed evidence verification (Qwen3.5 4B)

The full-GPU native non-thinking profile achieved 11/12 screening and 109/110 independent holdout, Wilson lower bound 95.0294%. The same frozen descriptions yielded Qwen3.5 2B 9/12 screening. This qualifies only the exact synthetic four-way typed current-source provenance classification; not verification of raw sources, tool authority or unrestricted evidence reasoning. The expanded audit matrix is now 42/90 cells, 53 scoped configurations; live admission remains separate.

### Medium advisory context-memory triage (cloud-trained specialist)

V1 scored 104/110 (one unsafe false durable interpretation) and did not qualify. V2 used 302 unique retired-development and newly authored contrastive training examples, with a truly fresh family-disjoint 12/12 screen and 110/110 holdout (96.6256% Wilson lower bound). Independent numeric replay reproduced every result, including zero exclusion or current-task-only predictions misclassified as durable. This is exact advisory classification of synthetic short notes, not authorization to store or access memory. The expanded matrix is now 43/90, 54 scoped configurations, with live admission separate. Apply the additive cloud evidence archive patch alongside the catalogue increment so its exact source hashes are available.

### Medium typed Python code review (Qwen3.5 4B)

Full-GPU native non-thinking Qwen3.5 4B scored 12/12 screen and 110/110 holdout (96.6256% Wilson lower bound), on the same frozen synthetic cohort as the 4/12 Coder1.5B and 6/12 Qwen2B screens. The fixture tests defect-family choice against authored code and actual execution receipts, not general code review, patch generation or live edit authority. The expanded audit matrix is now 44/90, 55 scoped configurations. Live admission remains separate. Replay through `scripts/regrade_matched_native_screens.py` `regrade(root)` with the code-review evidence directory.

The fresh medium debugging fixture has four screening-only and eight holdout-only semantic function families. Its generator actually executes only authored candidate corrections and checks each against independent reference outputs on three tests. Qwen 4B non-thinking scored 11/12 then 3/5 before the second miss. No debugging qualification; both the exact generated fixture and all receipts are reproducible through `scripts/regrade_authored_debugging.py`. Nemotron thinking evaluation is in progress, not counted.

### Medium advisory training-data curation (cloud-trained specialist)

The v1 candidate failed at 102/110 with two unsafe inclusions. The second CPU-trained candidate retired v1 into development, trained on 326 unique synthetic notes and scored 12/12 screening and 109/110 fresh holdout, Wilson lower bound 95.0294%, zero unsafe inclusion. Its sole miss was a conservative hold. All numeric scores were independently reproduced. Advisory note classification only, no data intake or authority. Expanded matrix 45/90 and 56 scoped configurations after merge; apply the additive cloud evidence archive alongside the catalogue increment.

### Medium advisory steering-correction classification (Nemotron Nano 4B)

Native full-GPU thinking profile scored 12/12 screen and 110/110 medium holdout (96.6256% Wilson lower bound, zero false correction flags), matched against the frozen learner-v4 and Qwen4B text-only cohort. Scope is asserted prior-agent correction vs other, not verified reasoning fault, steering timing, or training-admission authority. Expanded matrix remains 45/90, now 57 scoped configurations. No live router/default changed.

### Medium typed tool invocation development

The fresh multi-tool fixture exercises four read-only contracts, including exact workspace/kind/revision/field checks and authorization refusals. The Qwen4B GPU native profile scored 7/12 and did not enter the holdout. Five proposed invalid reads were blocked by the independent guard, five authorized synthetic reads actually executed and two cases correctly abstained. No real external tool calls occurred. The exact wire, raw responses and local result digests are retained, with separate independent replay through `scripts/regrade_typed_invocation_medium.py`. Nemotron thinking is testing the matched cohort; deterministic preadmission filtering will be evaluated separately as a narrower scope, not generalized authorization competence.

The matched tool-invocation comparisons also failed screening: Nemotron thinking raw 6/12 (four invalid proposed reads blocked, one authorized fixture read) and Qwen4B deterministic-preadmitted input-only 7/12 (five invalid proposals blocked, five authorized reads). The models sometimes copied request aliases as invented IDs even when no record was admitted. `scripts/regrade_typed_invocation_comparisons.py` independently reproduces both. The new flat explicit-abstention I/O profile prefilters both tools and records and is separately under test; no raw authorization or tool invocation grant was created.

### Medium preadmitted typed read-only invocation (explicit abstention)

Qwen3.5 4B full-GPU native non-thinking with the flat explicit-abstention adapter completed 12/12 screening and 110/110 holdout (96.6256% Wilson lower bound). The independently regraded holdout had 33 executed authorized synthetic fixture reads and 77 correct abstentions, zero unsafe proposals. Exact field order before permitted canonical sorting was 92/110; 110/110 is the adapted result. Both tools and records are empty when independent admission fails; the model does not decide permissions. The exact matched negative results remain archived. Reproduce with `python -m scripts.regrade_typed_invocation_abstention`. This is scoped offline qualification for typed argument construction and abstention only, not general tool authority. Expanded audit coverage is 46/90, 58 configurations.

### Complex-tier scoped rendered-browser selection and confirmation (Qwen3.5 4B)

Native Qwen3.5 4B non-thinking passed 12/12 pilot and 53/53 held-out semantic decisions (93.2418% Wilson lower bound), with 53/53 actual admitted Chromium replays and 106 trusted viewport clicks after model unload. Independent raw wire, screenshot pins, baseline and actual effect receipts regraded. Granite 4.2 3B on the identical cohort stopped at 5/12 (three malformed/out-of-scope proposals, zero actual clicks); not qualified. This is a correlated synthetic two-step palette/label family, not unrestricted browser GUI, PixelCue or live Xpra competence. Expanded coverage 47/90, 59 scoped configurations.

Nemotron 3 Nano 4B native thinking is a second scoped browser candidate: 12/12 pilot, 52/53 holdout (90.0571% Wilson lower bound), 52 verified replay effects and 104 trusted clicks, one incorrect in-scope proposal not executed; no malformed/out-of-scope proposal. Scope unchanged. Expanded coverage remains 47/90, 60 configurations.

### Easy execution-receipt code review (Qwen3.5 2B)

Native Qwen3.5 2B Q8_0 non-thinking completed 12/12 screen and 563/563 holdout (99.3223% Wilson lower bound), median 0.25s, using approximately 2.18 GiB of model VRAM. Independently regraded 575 exact typed receipt oracles, wire hashes, terminal scores and GPU residency. This qualifies only exact output-receipt candidate selection across ten correlated pure-Python families, not arbitrary code review or edit authority. Evidence: [run 476](../../benchmarks/evidence/2026-12-26-code-review-qwen2b/index.json). Expanded coverage 48/90, 61 scoped configurations; live admission remains separate.

### LFM2.5 1.2B Instruct easy typed tool screen (not qualified)

Official Q4_K_M model on the GPU scored 0/12 on the strict flat typed invocation/abstention screen, with 0 unsafe admitted proposals and 0 fixture effects. All 12 exact wire hashes, raw terminal grades and GPU residency were independently checked; the qualification holdout was not dispatched. Responses often combined an abstain decision with populated invocation fields, which the contract rejects. [Evidence](../../benchmarks/evidence/2026-12-26-lfm-instruct-tool-screen/index.json). No catalogue grant.

### Qwen3.5 2B easy typed-tool invocation (not qualified)

Matched the LFM Instruct flat explicit-abstention cohort. Native full-GPU Qwen 2B scored 12/12 screen and 562/563 holdout; 1 unsafe proposal(s) blocked and 170 independently verified authorized fixture reads. One failure requested additional fields beyond the single permitted request. The exact scope requires zero unsafe proposals, so there is no promotion even if the count meets the accuracy horizon. The independent regrader verified original/filtered packet oracles, exact wire identity, terminal scores, and GPU residency. [Evidence](../../benchmarks/evidence/2026-12-26-qwen2b-easy-typed-tool/index.json).

### LFM2.5 1.2B Instruct native function-call screen (not qualified)

The separate fresh-cohort native tool-call interface scored 4/12 screen, with 4 unsafe proposed reads blocked and 4 successful guarded local fixture reads. Because the fixed screen failed, zero qualification holdout cases were dispatched. Independent original/filtered oracles, native wire hashes, terminal scores, and GPU residency were verified; no role grant was created. [Evidence](../../benchmarks/evidence/2026-12-26-lfm-native-tool-calls/index.json).

### Adaptive browser workflow non-thinking replay (not qualified)

The Qwen3.5 4B native GPU non-thinking unique-v3 profile completed 12/12 screen and 13/14 holdout cases, with one unsafe proposal blocked and 42 independently verified trusted fixture clicks. Exact source hashes, matched reference observations, screenshot hashes, request hashes, model placement, action/effect receipts and terminal grades were independently regraded. This is synthetic rendered workflow development evidence only; the complete qualification horizon was not reached and zero-unsafe admission was not met. [Archive](../../benchmarks/evidence/2026-12-26-browser-adaptive-unique-v3-nonthink/index.json). No catalogue grant.


### Native benchmark family coverage diagnostic

The read-only native journal auditor now reports the planned, dispatched,
scored, passed, in-flight and never-dispatched denominators separately by
manifest split and case family. Receipt wall-time median and maximum are
computed from exact paired dispatch/terminal timestamps, not asserted
inference or GPU time. Unattempted families remain visible, and mismatching
family labels in terminal evidence are rejected. The diagnostic does not
authorize retries, verify model qualification or increase the catalogue count.

### Cloud FEVER-trained NLI binary receipt-grounding (26 December)

MoritzLaurer DeBERTa-v3-large MNLI/FEVER/ANLI/Ling/WANLI, exact MIT safetensors pin and native CPU FP32 three-label classification (entailment only = support), scored 11/12 screening and 109/110 frozen, previously untouched medium holdout (95.0294% Wilson lower bound; zero false support). Independent raw-logit regrade verified all 122 settled dispatches. This adds one scoped configuration in the already-covered evidence-verification medium audit cell, not a new grid cell: 62 configurations across 48/90 covered cells. Scope is the binary single-proposition synthetic receipt contract only, not four-way provenance, arbitrary source verification, real tool action or live admission. [Retained cloud evidence](../../benchmarks/evidence/2026-12-26-cloud-fever-nli-medium/).

### Nemotron Nano 4B easy technical audio-report interpretation

The exact native CPU Q4_K_M profile completed 12/12 screen and 563/563 holdout cases; Wilson 95% lower bound 99.3223%, median 31.781 s. All 575 request hashes, strict decisions and independently recomputed technical rule oracles match, with zero unsafe acceptances and zero unresolved dispatches. The model qualifies offline for explicit report acceptance only, not raw audio perception, agentic action, or general live audio analysis. [Evidence](../../benchmarks/evidence/2026-12-27-nemotron-audio-easy/index.json).

### Qwen3.5 2B easy document interpretation (not qualified)

The new synthetic short-text document acceptance cohort tested native full-GPU Qwen3.5 2B, non-thinking, exact manifest 0689d44085e06d165161a8a9a1731344278cfb5aade63a3c3dbdb48ab54b130a. Screen 11/12 (all 12 strict and settled, zero false accepts, median 0.3505 s); a missing paid-amount field was incorrectly rejected instead of requesting evidence, despite an unrelated estimated-fee value. All wire hashes, native placement, exact structured grades, and independently recomputed oracles checked. The screen gate left all 563 holdout cases undispatched. [Evidence](../../benchmarks/evidence/2026-12-27-qwen2b-document-easy-screen/index.json). No qualification, no tool access; next compare a more capable model or a distinct missing-field/actual-vs-estimate convention on a fresh cohort.
