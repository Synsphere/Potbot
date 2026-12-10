# R7.3-I protected holdout admission

Use the protected path when an independently reviewed benchmark cohort must stay outside development. The evaluator compares the exact held-out inputs with a separate development suite and accepts a release signed by the pinned gold reviewer. The same release is checked when preparing, executing and regrading the experiment.

```mermaid
flowchart LR
    D[Development-only suite and exact model settings] --> P[Blind protocol]
    C[Opaque gold assignment commitment] --> P
    P --> R[Reviewer signs release]
    R --> E[Separate evaluator account]
    H[Private holdout and signed gold] --> E
    E --> L[Local model sees task input]
    L --> A[Private benchmark report and regrade]
```

*Protocol and custody boundaries. Only the independent evaluator opens the protected files for execution.*

## Freeze settings before sharing the protected cohort

Prepare [authenticated gold](r7-3-h-authenticated-gold.md) under independent custody. Keep the proposed answers, blind request, private opening and answers with the designated holders. The development side gets the opaque assignment and pinned trust policy for this step. The development suite contains only `development` cases. Include the known development inputs used for tuning, including overlaps presented under different wording.

```sh
python -m scripts.benchmark_agentic_models prepare-holdout-protocol \
  --development-suite development.json --models exact-models.json \
  --gold-assignment gold-assignment.json --gold-trust gold-trust.json \
  --variants generic,model_role --output holdout-protocol.json
```

The protocol binds the workspace, assignment commitment, exact development prompt matrix, target definitions, variants, repeats and scheduling order. The protocol contains hashes and identifiers. Holdout tasks and gold stay with their holders. The release signs the protocol before the evaluator opens the cohort. Its signature authenticates the reviewer's approval. The holders retain separate evidence of when the approval happened and who previously had access.

The pinned reviewer's existing Ed25519 key signs the exact UTF-8 `signing_message` value from the protocol file, including its final newline. The resulting `holdout-release.json` contains these fields.

```json
{
  "schema": "potbot.atomic-holdout-release/1",
  "protocol_sha256": "<protocol digest>",
  "reviewer": {
    "identity": "<public identity descriptor object>",
    "signature": "<canonical base64 Ed25519 signature>"
  }
}
```

## Run and regrade under the evaluator account

Use a separate non-root Linux or WSL account and a local POSIX filesystem that enforces its access permissions. Create an evaluator-owned directory with mode `0700` and store the held-out suite, frozen candidate, signed gold and release there as ordinary mode-`0600` files. The runner rejects symlink aliases, multiple hard links and results placed outside that directory. Use only trusted local model endpoints with suitable request retention controls. Hosted targets are rejected for protected studies.

Use the same protected arguments for `prepare-experiment`, `preflight`, `run` and `audit-experiment`.

```sh
protected=(
  --holdout-custody "$scratch"
  --holdout-development-suite development.json
  --holdout-release "$scratch/holdout-release.json"
  --suite "$scratch/holdout-suite.json"
  --models exact-models.json
  --candidate-package "$scratch/candidate-package.json"
  --gold-review "$scratch/gold-review.json"
  --gold-authentication "$scratch/gold-authentication.json"
  --gold-trust gold-trust.json
)

python -m scripts.benchmark_agentic_models prepare-experiment \
  "${protected[@]}" --variants generic,model_role --output "$scratch/experiment.json"
python -m scripts.benchmark_agentic_models preflight \
  "${protected[@]}" --variants generic,model_role --experiment-plan "$scratch/experiment.json"
python -m scripts.benchmark_agentic_models run \
  "${protected[@]}" --variants generic,model_role --experiment-plan "$scratch/experiment.json" \
  --output-dir "$scratch" --store-text --confirm-prompt-disclosure
python -m scripts.benchmark_agentic_models audit-experiment \
  "${protected[@]}" --experiment-plan "$scratch/experiment.json" \
  --results "$scratch/$recorded_run_id/report.json" --output "$scratch/audit.json"
```

The holdout suite contains only `holdout` cases. Repeated structured reference inputs are rejected even when the case text or identifiers differ. A changed development matrix or substituted cohort requires a new independent release. The benchmark keeps private attempt receipts and preserves incomplete evidence for regrading. Reports show authenticated release evidence alongside unresolved measurements. Access before the observed run and exposure through separate copies retain their respective independent checks. [R7.3-J Ollama deployment measurements](r7-3-j-ollama-deployment-measurements.md) adds measured deployment evidence to the same benchmark and audit path.
