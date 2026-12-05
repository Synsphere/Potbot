# R7.3-L Protected deployment assessment

Potbot's benchmark runner can regrade a signed specialist holdout, reconstruct its blind reviewer tasks, and verify independent RAM and VRAM evidence for both runs. A passing assessment is eligible for operator review. Routing promotion remains an explicit operational decision.

```mermaid
flowchart LR
    A[Signed holdout release and frozen limits] --> B[Protected specialist run]
    B --> C[Blind output pairs in both orders]
    C --> D[Protected reviewer run]
    B --> E[Offline audit]
    D --> E
    E --> F[Study digest and run windows]
    F --> G[Independent signed device observations]
    G --> H[Offline audit with device evidence]
    H --> I[Hold or evidence ready for operator review]
```

## Freeze and run the study

1. Prepare the independent gold exchange and mode-0700 evaluator directory using [protected holdout admission](r7-3-i-protected-holdout-admission.md). Use mode-0600 ordinary files for the suite, package, gold, release, qualification policy, both plans and results, and all reviewer and device evidence submitted to the combined audit. Use the [production workflow profile](r7-3-n-protected-workflow-review.md) for typed checked research and its blind review.
2. Give **prepare-holdout-protocol** the policy with **--deployment-qualification-policy**. The gold reviewer signs the protocol that contains the policy digest as well as the original gold commitment and development-plan digest.
3. Give **prepare-experiment**, **preflight**, and **run** the same policy and original protected holdout arguments. Freeze one specialist variant and one objective role and task kind. Use 12 to 100 protected cases and enable **--measure-ollama-process-memory**. Use the measured runner's [local IPv4 Ollama configuration](r7-3-k-ollama-process-memory.md) and retain the text inside custody with **--store-text**.
4. Use **build-review-suite --holdout-custody** with the specialist run, selected IDs, and frozen variant and repeat. Select source trial one. The bundle retains the exact source report digest and protected release provenance. Freeze and run its reviewer with **--holdout-custody**, **--review-bundle**, and its released model, variant, repeat, execution order, and shuffle seed. Enable process measurement while freezing the reviewer plan. Each objectively different pass/fail pair produces two anonymous tasks with the answers exchanged.
5. Arrange monitoring before either run. Reserve the device scope for the study and record an independently attributable measurement interval for each phase. The resulting capture must cover each run's full UTC execution window. Keep the captures separate in time.

Configure the released policy as follows. Accuracy and error limits are in basis points. For example, 7500 means 75%.

| Object | Required keys |
| --- | --- |
| Top level | **schema** equal to **potbot.deployment-qualification-policy/1**, **specialist**, **reviewer**, **device** |
| **specialist** | **baseline**, **candidate**, **atomic_kind**, **role**, **variant**, **minimum_cases**, **minimum_accuracy_lower_95_bps**, **maximum_accuracy_drop_bps** |
| **reviewer** | **targets_sha256**, **variant**, **repeat**, **shuffle_seed**, **execution_order**, **minimum_pairs**, **minimum_accuracy_lower_95_bps**, **maximum_wrong_approvals_bps** |
| **device** | **scope_sha256**, **runtime_sha256**, **observer_signer_sha256**, **maximum_ram_bytes**, **maximum_vram_bytes** |

Compute **targets_sha256** with Potbot's **content_hash** over the ordered list of parsed **ModelTarget** objects converted with **dataclasses.asdict**. Pin one native Ollama **judge** with weights distinct from both specialist targets. The evaluator and observer agree on the scope and runtime digests before the study. The observer's Ed25519 signer pin must differ from both gold signers.

## Audit and attach device observations

The following shell command assumes the same specialist experiment inputs are still under evaluator custody. Each of the four reviewer inputs belongs to its separately frozen run. Run once with the reviewer inputs to get **device_observation_request**. The audit exits with status 2 while it is held. Add **--device-observations "$CUSTODY/device.json"** and use a fresh output path for the final audit.

```sh
python -m scripts.benchmark_agentic_models audit-experiment \
  --suite "$CUSTODY/specialist-suite.json" --models specialist-models.json \
  --holdout-custody "$CUSTODY" --holdout-development-suite development-suite.json \
  --holdout-release "$CUSTODY/release.json" --gold-trust gold-trust.json \
  --candidate-package "$CUSTODY/package.json" --gold-review "$CUSTODY/gold-review.json" \
  --gold-authentication "$CUSTODY/gold-authentication.json" \
  --deployment-qualification-policy "$CUSTODY/qualification.json" \
  --experiment-plan "$CUSTODY/specialist-plan.json" --results "$CUSTODY/specialist-report.json" \
  --qualification-reviewer-plan "$CUSTODY/reviewer-plan.json" \
  --qualification-reviewer-results "$CUSTODY/reviewer-report.json" \
  --qualification-reviewer-models "$CUSTODY/reviewer-models.json" \
  --qualification-reviewer-bundle "$CUSTODY/review-bundle.json" \
  --output "$CUSTODY/assessment-held.json"
```

The request contains the exact study digest, scope and runtime digests, and both run windows. The observer attaches a **potbot.qualification-device-observations/1** statement with the fields **schema**, **study_sha256**, **device_scope_sha256**, **runtime_sha256**, and **captures**. The **captures** object has **specialist** and **reviewer** entries with UTC **started_at**, **finished_at**, **ram**, and **vram**. Each peak has **basis** and **peak_bytes**. Use **kernel_high_water** for an attributable RAM high-water reading and **device_high_water** for an attributable VRAM high-water reading. Use **sampled_maximum** for polling data or **unavailable** with a null byte count when the measurement is missing. These last two values hold qualification. A verified zero VRAM peak is meaningful only when the observer can establish it for the entire declared scope.

Sign the exact UTF-8 returned by **device_measurement_signing_message(statement)** from **potbot.evaluation.agentic_deployment_qualification**. Add the standard **observer** proof with **identity** from **public_identity_descriptor** and a base64 **signature**. Keep the private signing key with the observer. This command consumes measurements from the independently operated collector. Process lifetime RSS, server-loaded bytes and server VRAM declarations stay visible as supporting evidence.

## Read the result

The specialist report keeps every scheduled case in its denominator and checks both the correctness floor and the paired quality margin. Reviewer calibration checks each task in both orientations and all repeats, and reports wrong-answer approvals separately. A source task contributes to reviewer evidence only when its two retained answers have an objective pass/fail distinction. The report shows missing attempts, missing runner evidence, missing high-water readings, and exceeded limits as holds. A changed signature, run, target configuration or pairing is rejected.

The signed synthetic fixture runs 24 specialist attempts and 24 reviewer verdicts on 12 source cases. It exercises the benchmark entry points with a fixture transport, produces a hold before the device statement, then passes the evidence gate with a matching signed statement. Its device readings are fixtures. Live qualification requires an independently controlled cohort and an observer's real high-water readings from the deployed host.

![Captured CLI results showing the unsigned-evidence hold and the operator-review decision after a matching signature](media/r7-3-l-audit-fixture.png)

*Rendered from the two CLI receipts in the same signed synthetic study.*
