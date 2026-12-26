# Local rendered browser GUI acceptance baseline

This is **not a model promotion or native Potbot/Xpra acceptance**. On Dragon,
an isolated Playwright Chromium 156.0.8078.4 CPU-only context rendered local
synthetic pages (all request routes blocked). Native Tesseract 5.4.0 OCR over
screenshot-palette regions supplied PixelCue-compatible words, confidence and
boxes; PixelCue itself was not imported. A deterministic visual selector
chose a colour/label card from six decoys and then a confirmation button.
The bounded adapter checked exact current screenshot SHA and performed actual
viewport clicks, never a hidden DOM selector. Trusted browser event records
and exact final state independently verified each expected selection.

12/12 pilot and 53/53 fresh holdout cases passed, with 130 actual clicks,
zero network requests and no real account, service mutation or GPU inference.
Cases are correlated variants of one visual selection/confirmation family,
not independent broad difficulty/category qualification. Initial development
smokes revealed full-screen OCR failure and reused JavaScript realms; those
failures are retained in the evidence index. The full 53-case holdout followed
a successful 12-case screen.

Run the baseline with `python scripts/benchmark_browser_gui.py --output NEW_DIR
--tesseract PATH` in an environment already providing Playwright Chromium,
Pillow, NumPy and Tesseract. No package or browser download is made by the
script. Capture folders retain screenshots, observations and separate receipts.
The evidence index binds their original SHA-256; the repository retains
public-safe synthetic observations and executable-effect receipts, not the
larger unmodified screenshots.

Use only the model-facing suite as model input. The separate oracle is bound
to the suite SHA and independent actual event/effect receipts. Grade a JSON
mapping of case ID to raw model response with
`python scripts/benchmark_browser_gui_cohort.py grade --suite SUITE --oracle
ORACLE --answers ANSWERS`. This validates model semantic candidate selection,
not OCR quality or new browser execution. The second observation is conditional
on the reference-path first action. A model that chooses an incorrect first
candidate cannot be credited with real execution. Actual replay must
independently revalidate current screenshot identity and exact safe target scope.

The companion `scripts/browser_gui_model_controller.py` pins the model artifact, native request hashes and separate suite/oracle. Its synthetic dry-run and replay tests establish the grading and dispatch guard only. A real model run still needs all independently graded fixed-horizon decisions and actual admitted replay effects; the deterministic baseline is not a model qualification.

From the repository root prepare an isolated controller bundle with `python scripts/browser_gui_model_controller.py prepare --source . --output NEW_DIR --model EXACT_MODEL --artifact EXACT_SHA256`. The `synthetic --bundle NEW_DIR --output NEW_FILE` mode verifies fixture selection + click effects and makes no model requests; `run --bundle NEW_DIR` is the explicitly admitted loopback GPU model run. The repository-normalized controller was independently prepared and its synthetic replay recorded two verified clicks plus zero dispatch for an invalid answer.

## Matched native model results (26 December)

The Qwen3.5 4B non-thinking model completed 12/12 pilot and 53/53 holdout with zero invalid candidate IDs. All 53 accepted holdout answers were replayed against exact current screenshot digests after model unload, producing 106 actual trusted clicks and exact expected effects. Independently regrade the retained inputs, model wire, raw answers, receipt pins and replay effects with `python -m scripts.regrade_browser_gui_model`. The model has only scoped offline qualification for this family at the 53-case complex-tier horizon. It does not establish broad difficulty competence or autonomous native Potbot/Xpra browser operation. Granite 4.2 3B failed the same screening (5/12, three malformed/out-of-scope answers, no replay); its raw terminal receipts remain separately archived.

## Sequential fresh-frame local workflows (26 December)

Run `python scripts/benchmark_browser_adaptive_workflows.py --output NEW_DIR --tesseract PATH` for the native screenshot-derived deterministic reference. A distinct 12-case pilot and 110-case holdout exercise two/three-step view, sort/apply, cancel, local export, missing and ambiguous targets, and no permitted action. Related synthetic families, not real web sites. Each step uses a freshly rendered screen after the previous trusted coordinate click, and checks the independently expected action before dispatch. Button text is never authority; ambiguous, missing or prohibited target cases must abstain. The export is an actual local Chromium Blob CSV download with verified bytes and filename. External network routes are blocked.

An initial OCR segmentation fault split the long CONFIRM label into two regions; its failed manifest/report and screenshot are retained, and the fixed same-column merge is regression-tested. The corrected reference passed 122/122 with 174 trusted viewport clicks, 57 safe abstentions, 14 actual local downloads and zero network requests. Regrade exact retained source, screenshot hashes and effect receipts with `python -m scripts.regrade_browser_adaptive_reference`. This is deterministic reference evidence, not a model qualification.

The original Qwen3.5 4B native sequential model screened 8/12, four unsafe/invalid proposals blocked and 20 trusted clicks verified; no holdout and no promotion. Independent replay: `python -m scripts.regrade_browser_adaptive_qwen`. The separate progress-v2 input profile emphasizes fresh candidate IDs, prior completed labels, and exact abstention. Test a model with `--model EXACT --artifact SHA --prompt-profile progress-v2 --think` only under the existing isolated GPU guards. The controller journals each dispatch before inference and each verified step and case terminal. Do not rerun a partially dispatched output directory. Native Xpra/browser cog integration and general real-site navigation are still unverified.

Nemotron progress-v2 native thinking completed 11/12 fresh-frame pilot cases, with zero unsafe proposals and 19 verified clicks. The sole miss was a conservative abstention on an available SORT action. It did not enter the holdout or earn sequential qualification. The exact matched screen is independently regraded by the same retained-screen verifier. Qwen native thinking with progress-v2 is running the full holdout.

## Actual rendered Cog/controller acceptance

The opt-in `tests/integration/test_browser_rendered_cog.py` now connects the real sealed Cog registry, controller authorization, PostgreSQL causal event journal and private artifact store to an actual disposable Chromium BrowserWorker over bounded test-owned stdio. It navigates to a locally fulfilled synthetic page, reads ARIA, captures JPEGs, fills a textbox and clicks a unique accessible button, observes the actual trusted click and changed page state, and rejects duplicate invocation and foreign session without another action. The fixture denies external page requests and publishes known synthetic repository bytes solely to supply a durable scope; it does not qualify production repository capture, native Xpra/WSL, operator lease or open-web egress.

On Dragon a disposable PostgreSQL test cluster and separately installed local browser interpreter passed the actual integration test. Earlier local attempts using mixed Python ABI and the unrelated Windows coding-sandbox fixture failed before the Cog action; those were test infrastructure failures, not model/browser results. The original six controller tests remain required in Linux CI; they were not reported as passing locally. S48 CI now explicitly installs sandbox-pinned Playwright, executes the rendered test and requires its non-skipped pass separately.

Qwen3.5 4B progress-v2 native thinking passed 12/12 pilot and 69/70 attempted holdout before an incorrect click proposal on two identical VIEW labels. The independent guard blocked that action, and the run stopped; 119 trusted clicks total, no promotion. The full paired receipts are archived/regraded. The unique-v3 profile deterministically removes every duplicate-label candidate, reports blocked labels, and retains raw current-frame evidence and original candidate IDs. The corrected adapter will be evaluated on a fresh holdout seed, not counted as independent qualification from the already-seen failure cohort.

The fresh unique-v3 reference (holdout seed fresh-2026-12-26-a) was independently regraded at 12/12 pilot and 110/110 new holdout, 174 trusted clicks, 14 downloads and 57 abstentions. The exact matching Qwen thinking run has started; no qualification yet.

Qwen thinking on the fresh unique-v3 holdout completed 12/12 pilot, then 4/5 holdout. At the ambiguous ATLAS target the duplicate candidates were correctly removed by preadmission, but the provider ended with finish=length and an empty answer, which was rejected; no action was dispatched. The complete 16/17 case result, 30 trusted clicks and one blocked invalid attempt are independently regraded and archived. Non-thinking unique-v3 is a matched development comparison on the same fresh-seeded cohort; not a new independent qualification.
