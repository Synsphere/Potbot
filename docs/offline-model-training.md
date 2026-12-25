# Offline supervised training

Potbot includes an opt-in operator command for adapting a trusted, **local Hugging Face
causal-language-model checkpoint**. It does not change routing or start training from
the server/UI. It uses a separately provisioned Python environment with trusted PyTorch,
Transformers, PEFT, Accelerate and safetensors. QLoRA additionally needs a compatible
CUDA bitsandbytes build. The command never installs or downloads these dependencies,
model weights, datasets, or custom model code. The same interpreter must have Potbot
installed or the checkout's `src` on `PYTHONPATH`.

Prepare a UTF-8 JSONL file with exactly two text fields per record:

```json
{"prompt":"User: Explain a quaver.\nAssistant:","completion":" A quaver is an eighth note."}
```

Prompt and completion are encoded separately; the prompt and padding are masked from
the training loss. Include the exact role/separator text you want, or format your chats
into prompt/completion pairs using the specific local tokenizer before training. Examples
over the token budget fail rather than silently truncating or dropping the target.

Example `recipe.json` (paths relative to this file):

```json
{
  "base": "./base",
  "dataset": "./train.jsonl",
  "output": "./lora-run-001",
  "method": "lora",
  "device": "cuda",
  "precision": "fp16",
  "export": "adapter",
  "steps": 100,
  "max_length": 1024,
  "learning_rate": 0.0002,
  "rank": 8,
  "alpha": 16,
  "dropout": 0.05,
  "micro_batch": 1,
  "accumulation": 8,
  "target_modules": ["q_proj", "v_proj"],
  "seed": 42
}
```

```text
python -m potbot.training validate recipe.json
python -m potbot.training run recipe.json
python -m potbot.training verify lora-run-001
```

Optionally set `"validation_dataset": "./held-out.jsonl"` for held-out loss.
Training prompts may not reappear in validation (case/whitespace-normalized),
and no quality metric is reported on training data in place of validation.

Validation checks paths, recipe, dataset and checkpoint layout without importing ML
dependencies. Running also checks installed components, device, tokenizer, modules and
model compatibility. CUDA is the default and must expose exactly one GPU; use
`CUDA_VISIBLE_DEVICES` before starting Python to select it on multi-GPU machines. CPU
must be selected explicitly and uses fp32. Ordinary LoRA loads full-precision base
weights, so size the GPU for a full model plus training workspace (training is not an
8 GB guarantee). QLoRA is opt-in (`method: "qlora"`, fp16/bf16, CUDA); it reads a
local, **unquantized** safetensors checkpoint and quantizes on load. It does not train
a GGUF, an existing PEFT adapter, or an already-quantized checkpoint. Unsupported
architectures, tokenizer settings, and unavailable CUDA/4-bit acceleration fail.

A successful new run publishes `adapter/` (PEFT config, LoRA safetensors and tokenizer)
a pre-run `training-plan.json`, durable step metrics in `training-log.jsonl`,
and `training-manifest.json` (dataset SHA-256 and record count, base config SHA-256
and weight names/sizes, effective recipe, package versions, loss, steps, and artifact
SHA-256 values). Base weights are not hashed in full. Partial runs retain an
`INCOMPLETE` marker and cannot pass verify; use a different output directory for
another run. The CLI never replaces an existing output directory. The seed and deterministic training mode are logged; do not expect bit-for-bit
reproducibility across model-library versions, architectures, or devices. A merged
checkpoint is an inference artifact, not optimizer state. Optimizer resume,
distributed training and hosted backends are not supported
by this command.

Use the adapter with the exact same base in a PEFT-capable runtime. If you need a
standalone checkpoint, use `"export": "adapter-and-merged"` with **ordinary LoRA**.
This adds a separate `merged/` Hugging Face checkpoint with safe-merged weights and a
tokenizer; the adapter remains available. Quantized merging is deliberately rejected.
Hugging Face and GGUF are distinct formats: a PEFT adapter is not a GGUF adapter. For
llama.cpp or another GGUF-only runtime, convert the merged directory with your trusted
local architecture-compatible GGUF converter, then validate it in that runtime before
routing traffic. Alternatively use llama.cpp's PEFT-to-LoRA-GGUF conversion if that
specific base/adapter pair is supported by your installed converter, and use it only
with the matching base GGUF. Potbot's training command does not perform conversion
or automatically register or activate any output.


## Full-parameter checkpoint training (explicit opt-in)

Use `"method": "full"` and `"export": "checkpoint"` together. This updates the
original model's trainable weights, not a LoRA adapter, and writes a separate
`checkpoint/` with full safetensors and tokenizer files. It does not modify the
source model. Supply a positive `max_working_bytes` to authorize the working-memory
envelope; the runner compares a conservative checkpoint-size estimate (12 times
base weight size plus 64 MiB) against that budget and the available RAM or VRAM
before loading the model. CPU availability uses locally installed psutil.
This preflight is not an allocation guarantee: sequence lengths and batch
sizes affect activation memory, and training can still run out of memory.
QLoRA, optimizer resume and GGUF input are not available in full mode. The
standalone output is an inference checkpoint, not resumable optimizer state.

## Continual, verified-example training (explicit local opt-in)

Use a dedicated private local store outside the checkout and source model tree.
The ledger stores the full examples and evidence; protect its directory, SQLite
database, backups and generated candidates with OS permissions (including Windows
ACLs). No automatic collection of chats, production answers or user memory is
enabled. Only a trusted operator or verifier may call the intake. The caller
must have explicit permission to retain and train on those contents; model
self-assessment, arbitrary outputs and unreviewed data are not evidence.

Create an event document:

```json
{
  "event_id": "review-001",
  "prompt": "User: What is a quaver?\nAssistant:",
  "completion": " An eighth note.",
  "role": "reasoning",
  "scope": "verified music terminology",
  "difficulty": "simple",
  "split": "train",
  "lineage_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "evidence_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "verification": "human-reviewed",
  "verifier": "operator",
  "retention": "public-synthetic",
  "source": "reviewed synthetic example"
}
```

Replace the illustrative hashes with real independent source-family and verification
evidence digests. The caller must use the same lineage for variants of the same
source or question, and reserve prior benchmark/holdout lineages before retaining
related training examples. The ledger rejects normalized prompt duplication across
splits and any lineage crossing train, validation or qualification; it cannot
discover arbitrary semantic paraphrases, authenticate a claimed human review,
or reveal what was in a third-party model's original pretraining data. For a
trusted deterministic verifier use `retain-checked-case` instead: the built-in
adapter accepts a pinned `RoleCase` with its canonical JSON SHA-256, actual response,
event ID, scope, difficulty, source and explicit `public-synthetic` permission.
It rechecks only exact-text or exact-JSON **development** rubrics, never
shape-only or held-out results. Call `Ledger.retain_checked_case` directly from
the trusted verification process, or submit that same document via the CLI.
This is not a background listener for unreviewed server events.

Register each exact model/configuration and permitted local training method.
`pin-base` hashes every file of a standalone checkpoint tree, including tokenizer
files, or the original labelled corpus for the numeric classifier.

```json
{
  "model": "my-local-model",
  "base": "/absolute/path/to/local/checkpoint",
  "base_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "backend": "transformers",
  "supported_methods": ["lora", "qlora", "full"],
  "method": "lora",
  "role": "reasoning",
  "scope": "verified music terminology",
  "difficulty": "simple",
  "recipe": {"device": "cuda", "precision": "fp16", "steps": 100},
  "min_new_examples": 32,
  "min_validation_examples": 8,
  "enabled": true
}
```

The configured method and its parameters are immutable in this registration.
Other backends may be declared for capability inventory but are visibly
unsupported until an executor and artifact verifier are implemented. Registration
does not download weights, install packages or request paid services. Local
Transformers LoRA, QLoRA and full training use the existing trainer; the original
requirements and memory checks still apply. A missing local base or training
environment is reported separately. The fixed CPU `linear-role` backend supports
full retraining of the numeric ten-role classifier, using the pinned original
`benchmarks/role-classifier/v5/train-combined.txt` and new independently retained
classification examples. It uses the same four TF-IDF representations and
balanced logistic regression family, exports numeric JSON without executable
pickle, and rejects overlap with the original corpus. Set its recipe to `{}`,
role to `classification`, and supported and selected method to `full` only.
This is a new checkpoint, not continuation of the previous optimizer or reuse
of its qualification. External paid training, encoder fine-tuning, existing
adapter continuation, and GGUF training remain unimplemented.

```text
python -m potbot.training pin-base /absolute/path/to/local/checkpoint
python -m potbot.training continual --store /private/training retain reviewed-event.json
python -m potbot.training continual --store /private/training retain-checked-case checked-event.json
python -m potbot.training continual --store /private/training register capability.json
python -m potbot.training continual --store /private/training plan
python -m potbot.training continual --store /private/training execute JOB_SHA256
python -m potbot.training continual --store /private/training status
python -m potbot.training continual --store /private/training cycle
```

Schedule `cycle` on the operator's existing training host if continual improvement
is desired. It plans eligible jobs and executes queued candidates serially.
`plan` alone does not train. The minimum new examples threshold applies per
registered model, role, scope and difficulty; each new candidate retrains from
the exact declared base plus the cumulative retained training split, and trains
against a separate validation split. The immutable snapshot, including source
and verifier provenance, excludes qualification examples. A job is marked
running transactionally before executing. A runtime failure is terminal and
partial artifacts cannot be used as completed candidates. A killed worker
remains running; only after verifying that the process has actually stopped
may an operator use `abandon JOB_SHA256`. No automatic replay of that job
identity is performed. New evidence can trigger a fresh sealed snapshot.
Do not edit the ledger or candidate files manually.

After a candidate completes, the separate exact-answer evaluation interface
requires a fresh qualification split with independent lineages at the fixed
563 / 110 / 53 sample horizons. The frozen case export omits expected answers.
A trusted evaluator submits one response per case, its identity, and the
exact suite and artifact SHA-256 values. The gate computes the 95% Wilson
lower bound against 99% / 95% / 90%; previously sealed qualification lineages
are not recycled for the next candidate.

```text
python -m potbot.training continual --store /private/training seal-qualification JOB_SHA256
python -m potbot.training continual --store /private/training record-qualification JOB_SHA256 evaluator-receipt.json
```

The receipt contains `artifact_sha256`, `suite_sha256`, `evaluator`, and a
`responses` object mapping frozen case IDs to exact response strings. This
local gate is appropriately scoped to exact-answer cases; it is not a
replacement for the existing independently reviewed deployment-qualification
pipeline, cannot authenticate inference merely from submitted bytes, and
never changes routing. Promote only after the existing independent qualification
and deployment admission gates validate the exact candidate and runtime.

A recurring verifier can write a private trusted JSON event batch and run
`cycle --events events.json --plan-only` (queue only), or omit `--plan-only`
to train. The batch is a JSON array of `{"kind":"reviewed","event":{...}}` and
`{"kind":"checked","event":{...}}` envelopes using the two intake schemas above.
Previously retained events are idempotent; no batch file is deleted, and a
conflicting event stops the cycle. Only the trusted verification side supplies
this batch, not arbitrary model output. The host scheduler is responsible for
invoking the cycle; no paid service or production server is started by it.
