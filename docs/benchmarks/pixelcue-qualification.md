# PixelCue vision qualification

The existing optional native PixelCue Cog is the observation producer. This benchmark
does not add raw vision-model dispatch, browser privileges, or model routes. It
consumes its compact image observations, regrades them independently, and emits an
offline evidence report with **live_admission=false**. The built-in worker currently
supports OCR, RT-DETR, MobileNet and layout; it does not expose semantic captioning.

## Observe, then interpret, then verify

Each easy/medium/difficult qualification horizon is 563/110/53 cases, with the
existing two-sided Wilson 95% lower-bound targets 99%/95%/90%, respectively.
Incomplete runs, pilot runs, unavailable models and invalid observations never
qualify. Distinct synthetic cells are limited to the authored task families; these
scores are not proof of arbitrary real-world visual understanding.

Create a fresh synthetic OCR suite before running the candidate. Supply a font
file explicitly; record its hash and use a fresh held-out seed rather than tuning
against the qualification seed. The suite varies token contents, layout,
font size, position and contrast. The OCR lane scores exact complete token
multisets. The OCR-spatial lane additionally requires one-to-one box IoU >=0.5
at the declared analysis dimensions. Wrong source, revision, partial or truncated
result, incompatible score kind and malformed geometry fail.

    potbot vision-benchmark generate ./heldout --seed <fresh-seed> --font <font-file>
    potbot vision-benchmark run ./heldout ./results --artifacts pins.json       --revision <actual-ocr-engine-revision> --pixelcue-version <actual-version>       --models-dir <operator-model-directory>

The run command uses PixelCue's installed local Python media API through the same
compact worker function, CPU, downloads disabled. It is not a native scoped Cog
run. Use a compatible environment with PixelCue, Pillow and OCR dependencies
already installed. The operator's pins JSON maps roles to local files:
pixelcue_source, backend_runtime, weights (OCR language data). Add all other
effective source, preprocessing, backend DLL/library, language/config and weight
files, not just a model name. The exact selected bytes are hashed before/after
the run and the existing worker source, configuration, version and reported
revision are retained. This identifies operator-selected files, not an
attestation that every dependency was loaded: native admission needs separately
verified actual installed image, model mount and artifact provenance. No model or
weights are downloaded. Use --pilot-count N only for exploratory screening.

    potbot vision-benchmark grade-observations ./heldout/suite.json ./results       ./results/identity.json ocr_spatial ./regrade.json

Use lane spelling ocr_spatial (underscore). The grader can also consume an
independently authored annotated_detection or annotated_layout suite with the
same case fields (id, difficulty, source_sha256, dimensions, expected list of
label and box), exact relevant profile and compact receipts. Annotate all
in-scope positives and negatives, exclude private data, and retain the public
source/license records separately. No scene caption receives detector/OCR credit.
No detector or layout fixture suite or qualification is asserted by this initial
milestone.

## Vision-grounded action benchmark (a separate text-reasoning scope)

    potbot vision-benchmark generate-actions ./action-heldout.json --seed <fresh-seed>
    potbot vision-benchmark grade-actions ./action-heldout.json ./answers.json       ./configuration.json ./action-report.json

These are synthetic PixelCue-style observations and simulated receipts, not
real browsers. Each case contains input, completion_input, and expected_response.
Dispatch only input to the candidate for action selection: it includes the task
prompt, current frame, typed observation identity, exact source/box and
approved/available tools. Do not supply expected_response or completion_input
before action selection; after the proposal is recorded, provide the candidate's
own proposal and completion_input for independent completion assessment. The
model must select the correct bounded center coordinate and receipt-bound
arguments, or abstain when evidence or authorization is insufficient. Stale,
absent, duplicate/conflicting targets, unsupported modality, unapproved
tools, mismatched and indeterminate receipts are tested. Completion requires
a matching completed receipt. Answers are a map from case id to the exact object
{action: null or {tool, arguments}, completion: "verified" or "unverified"}.
No actual tool is invoked; the fixture receipt never grants authority.
Model configuration pins model_sha256, adapter_sha256, generation and
pixelcue_identity_sha256 (the observation configuration being interpreted).

Benchmark lightweight reasoning candidates first; if a candidate fails, queue
a stronger candidate on the identical held-out suite when resource and routing
constraints permit, preserve all raw results, and never lower thresholds or
substitute a different candidate mid-run. No direct model call or promotion is
implemented by the grading command. A future production qualification must
add independently measured reasoning results on genuine scoped PixelCue
observations and receipt-bound actions, rather than claiming the synthetic suite
qualifies an arbitrary live workflow.

## Typed exact-label action preflight

Where the task has an independently established typed exact label, use the
pure preflight to resolve an unambiguous current OCR target and construct
the center coordinate from the observed box, not from model-generated numbers.
Absent, duplicate/conflicting, stale, unsupported, malformed and unauthorized
targets abstain. Simulated completion uses exact action-receipt equality;
only authenticated live receipts could support a real completion.

The controller-only held-out fixture result was 563/563 easy, 110/110 medium
and 53/53 difficult; the additional 36 cases from genuine local Tesseract
observations passed all exact typed preflight decisions. This is **not**
a model qualification or proof of real browser operation: OCR itself scored
26/36 on baseline weights and 18/36 on tessdata_best, and text candidates
scored 6/12 (Qwen 2B) and 5/12 (Qwen 4B) on the development action pilot.
Retain the independent [evidence bundle](../../benchmarks/evidence/2026-12-25-receipt-sort-and-vision/).

## Neural OCR development profile

The companion PixelCue patch provides explicit CPU rapidocr and rapidocr-tight
profiles with pinned PP-OCRv6 model files, preserving the default Tesseract engine.
The Potbot benchmark-only --ocr-profile rapidocr or rapidocr-tight option selects
the corresponding profile with downloads explicitly disabled. Neural recognition
confidence is distinguished from Tesseract confidence; the sealed live tool schema
and request authority are unchanged.

The paired exploratory 36-image pilot measured 36/36 text recognition and 20/36
raw spatial matches. A conservative foreground refinement on uniform backgrounds
improved this development spatial cohort to 36/36 without changing labels or
confidence. These are development scores, not qualification. An independent
supported-runtime 726-image holdout is tracked separately.

## Independent fixed-horizon neural OCR qualification

The supported Python 3.13 CPU RapidOCR PP-OCRv6 candidate completed all 726 fresh controlled alphanumeric fixtures: raw text 563/563 easy, 110/110 medium, 53/53 difficult. Raw spatial was 295/563, 110/110, 24/53. The fixed, separately developed uniform-border foreground adapter was replayed on the entire independent cohort, preserving text and confidence and achieving 563/563, 110/110, 53/53 spatial matches. Both raw and adapted observations (all 1452 exact receipts), fixture manifest and independent regrade are retained in [the evidence bundle](../../benchmarks/evidence/2026-12-25-neural-ocr-holdout/). The Wilson gates are met for all six text/refined spatial cells; raw medium spatial and all raw text cells also qualify. No general scene understanding or live UI admission is inferred.
