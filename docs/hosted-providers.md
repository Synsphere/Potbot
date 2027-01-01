# Hosted reasoning and coding providers

The hosted adapter package adds direct API transports for Claude, OpenAI, Grok,
Gemini and EvoLink. It accepts exact provider model identifiers without a fixed
model shortlist. The existing five local model profiles remain separate.

Hosted identities are `provider + model + protocol`. A provider's model alias may
change its serving implementation. The adapter records the actual response model
when supplied, alongside the requested identity. It does not invent local weight
hashes or tokenizer revisions for a remote service, and discovery never qualifies
a model as a working coding agent.

## Independent provider library

The separate `FlowProviders` library (import `flowproviders`) supplies remote
transport. Potbot retains compatibility imports and its local CPU adapter.
The library exposes a bound
`ModelProvider` adapter for each built-in or operator-approved compatible service,
with model discovery, token pricing, configuration schema, stream and stop methods.
Its encrypted-storage extra supports an injected Fernet key, while Potbot still
uses its existing native/parent credential vault and environment overrides.

Price records are advisory: xAI catalogue text prices are normalized to integer
USD micro-units per million tokens. Other providers without verified price fields
can use an exact-model, timestamped `PriceBook` rate card. Missing prices remain
unknown. The directory exposes catalogue pricing separately from conservative
operator rate ceilings; discovery never modifies the billing or disclosure policy.
The GitHub preview pins `FlowProviders` 0.2.0 to the reviewed
[merged source revision](https://github.com/kieransimkin/FlowProviders/tree/83faab6605cbb8096d5830a7aefefa3a89f49f9c).
The wheel requirement includes the archive SHA-256 so installing outside the
checkout resolves the same source. The normal launcher uses `uv.lock`.
Hosted qualification accepts canonical Cloudflare Workers AI `@cf/author/model`
identifiers unchanged, through an explicitly configured compatible service and
exact model policy. This does not grant access, paid usage or live routing.
Non-streaming compatible calls now wait for the complete JSON response within
the declared bounded timeout; native streaming retains its 30-second idle
read cap, and a possibly dispatched timeout is never automatically retried.
For development, run `uv sync --locked --extra providers --extra security --dev`.
Before enabling Potbot publication to PyPI, verify a matching indexed
FlowProviders release, switch to its exact version, remove the direct
reference allowance and regenerate the lock.

## Universal provider and access-route setup

Open `/setup/apis` in the browser, or **Settings → Provider setup** in the native
desktop, to inspect the provider catalogue from the installed FlowProviders
package. The pinned 0.2.0 catalogue contains **135 provider profiles** and **109
researched access offers**. These are separate records: several offers can use
one provider, while a supported provider can have no researched free offer.
Potbot reads the registry and configuration schemas from the library instead of
maintaining a second provider allowlist. A missing or incompatible catalogue is
an installation error, not a reason to silently show only the original providers.

| Route | Setup behavior |
| --- | --- |
| Hosted API, including specialist image, audio, video and 3D services | Shows the credential and any required account/client options declared by the library. |
| Official MCP | Shows its official endpoint, account-access guidance and credential setup. Connecting and activating it remain explicit MCP actions. |
| Gradio demo, local runtime or compute bridge | Requires the operator's endpoint and any declared endpoint name; credentials are optional where the schema permits. Setup does not provision a server or download a model. |
| Consumer web app or official desktop client | Keeps the access link, capabilities and entitlement guidance visible. An empty configuration schema does not offer an API-key form. |
| Unverified, unavailable or retired offer | Retains its status and constraints so catalogue presence cannot imply working access. |

Required fields are checked before saving. Secrets are stored under
`providers.<provider-id>` and public connection options under
`provider_options.<provider-id>` in the same operator credential profile's native
OS vault. The public options record contains only schema-approved nonsecret
fields. Neither record is written to a plaintext settings file. Managed Windows
WSL installations use the existing authenticated parent-keystore connection and
Windows DPAPI custody for both records. Setup responses never include stored
secret values. An explicit environment credential takes precedence and is not
automatically copied into the vault.

Browsing the inventory and saving configuration make no inference request.
Connectivity checks use only a registered metadata operation when one is
available; a route without such an operation keeps its documented access
guidance. Configuration completeness is distinct from successful authentication,
account entitlement and live service availability. A saved credential never
changes prompt-disclosure policy, model/rate rules or coding qualification.

The MCP discovery workbench lists the five library MCP profiles: `recraft-mcp`,
`meshy-mcp`, `tripo-mcp`, `leonardo-mcp` and `ideogram-mcp`, with links to their
setup and official documentation. This available list comes from provider
profiles, not the access-offer list. It does not automatically install, connect,
discover tools from or activate a server. An MCP access token belongs to the
official account flow; a REST API key or a consumer web session is not silently
substituted for it.

The existing hosted text transport still supports its five built-in identities
and explicitly registered `compatible-*` services. Universal configuration does
not add new identities to that transport or authorize media/tool execution.
Additional text services use the compatible-service policy and qualification
path below. Consumer free allowances, official MCP balances, developer API
credits and cloud-compute grants retain their distinct scopes. The bundled
offer descriptions are research metadata, not a live balance check or a promise
that an API request is free.

## Run a native provider operation locally

Use `potbot providers` in a trusted operator terminal with the same
`POTBOT_CREDENTIAL_PROFILE` as setup. The command reads the approved destination
and credential from that profile. It never adds model grants or agent tools.
`catalog` reads bundled profiles. `plan` reports whether the adapter has a
destination. Check the required fields in setup before using it. Only
`models` and `tools` below contact the provider for discovery.

```sh
potbot providers catalog --operation image_generation
potbot providers plan ollama-local
potbot providers models ollama-local
potbot providers tools recraft-mcp
```

```mermaid
flowchart LR
    A[Saved profile] --> B[Preview request]
    B --> C{Approve exact request?}
    C -->|No| D[Stop locally]
    C -->|Yes| E[Submit once]
    E --> F[Save result]
    F --> G[Poll or cancel by job ID]
    F --> H[Save selected artifact]
```

*The approval covers the selected action, profile, public configuration and
request, including file hashes. Changing any of these requires another preview.*

For example, set the Ollama endpoint in setup, use an installed model name
from `models`, and save this UTF-8 document as `request.json`.

```json
{"operation":"chat","model":"qwen2.5-coder:1.5b","inputs":{"prompt":"What is 19 plus 23?"},"parameters":{"max_tokens":16}}
```

In PowerShell 7, review the input file and destination before the second
command. Replace `REVIEWED_SHA256` with the approval value from the preview.
Only proceed if disclosure, any provider charges and tool effects are acceptable.
An offer in the catalogue cannot establish the price of a particular run.

```powershell
Get-Content -Raw request.json | potbot providers submit ollama-local
Get-Content -Raw request.json | potbot providers submit ollama-local --approve-disclosure-and-cost REVIEWED_SHA256 > result.json
```

For native media and retrieval requests, use the provider's documented
`operation`, `model`, `inputs` and `parameters`. Each optional `files` entry has a
plain `filename`, a `mime_type` and inline `base64`. For Firefly, Meshy, Recraft,
Runway and Tripo, the optional top-level `endpoint` selects a documented path
within the operation. Firefly image editing requires one, for example
`/v3/images/fill-async`. The provider controls the allowed paths and the origin
stays fixed. Gradio models belong in the configured API’s native `data` array.
For an official MCP call,
use `tool_call` with `inputs.name` and `inputs.arguments`. Requests accept up to
64 MiB of JSON, a 16 MiB native response and a timeout of up to 300 seconds.
See the [native request guide](https://github.com/kieransimkin/FlowProviders/blob/83faab6605cbb8096d5830a7aefefa3a89f49f9c/docs/universal-providers.md).

Keep results private. They can contain prompt material, embedded media or signed
links. For a pending job, pipe the entire saved result into `poll`, `wait` or
`cancel` with the same provider ID. Preview and approve each action separately.
Save each response to a **new** file, including any handle returned after an
error. Waiting stops after 300 seconds or 100 polls. A cancellation request
does not establish a refund. Never repeat a submission to recover an uncertain
job. To save an artifact, pipe a result into `potbot providers download PROVIDER
0 output.png`. For remote media add `--allow-host` with the exact trusted CDN
hostname. Downloads omit the provider credential and refuse existing files.

## API surfaces

| Provider key | Default text API | Catalogue API | Authentication |
| --- | --- | --- | --- |
| `anthropic` | `https://api.anthropic.com/v1/messages` | `/v1/models` | `x-api-key` and pinned `anthropic-version: 2023-06-01` |
| `openai` | `https://api.openai.com/v1/responses` | `/v1/models` | Bearer API key |
| `xai` | `https://api.x.ai/v1/responses` | `/v1/models` | Bearer API key |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse` | `/v1beta/models` | `x-goog-api-key` header |
| `evolink` | Model-family default on `https://direct.evolink.ai` (see below) | `https://api.evolink.ai/v1/models` | Bearer API key |

OpenAI and xAI also support the `chat_completions` adapter. EvoLink supports
`chat_completions`, `responses`, `messages`, and `gemini` protocol selections for
models whose provider documentation permits that protocol. When no protocol is
configured, EvoLink Claude models use `/v1/messages`, Gemini models use native
`/v1beta/models/{model}:streamGenerateContent?alt=sse`, and GPT models use
`/v1/responses`. Other EvoLink models default to `/v1/chat/completions`. An
operator rule can select a different documented protocol for that model. Unknown
and future model families require verification of the route and parameters before
use. A failed request does not trigger an attempt on another API. The Responses
adapter sends `store: false`.

EvoLink Chat requests use `max_tokens`: its Gemini, GLM and DeepSeek references
document this field, while Gemini can ignore `max_completion_tokens`. EvoLink's
GPT compatibility layer translates `max_tokens` to the newer field. Direct OpenAI
and xAI Chat requests use `max_completion_tokens`. Native Messages, Gemini and
Responses requests use their own documented output bounds. These are provider
request limits, not proof of a billing ceiling; the controller reconciles actual
reported usage and preserves uncertainty after disconnects.

Sampling parameters are omitted unless explicitly supplied. This matters because
some reasoning models reject temperature or seed parameters. A model's presence
in an account catalogue does not establish support for every optional parameter.

## Model discovery and selection

`HostedProviderClient.list_models(provider)` follows bounded native catalogue
pagination and returns all models in that response, including media models.
Anthropic cursors and Gemini page tokens are handled explicitly. Compatible
catalogues exposing `has_more` and `last_id` use cursor pagination too. Repeated
cursors, incomplete pagination metadata and size limits produce an error rather
than a partial list presented as complete.

Each catalogue entry includes `text_generation`, which is `true`, `false`, or
`null`. Explicit capability metadata is used when available. Minimal
OpenAI-compatible entries often expose only a name, so their capability remains
unknown. Recognizable image, embedding, video and audio product names are marked
outside text generation, and the same dedicated-media family guard rejects their
selection for reasoning/coding before dispatch. This conservative name guard is
not a complete capability classifier; opaque aliases and future names still need
operator verification. A multimodal input capability alone does not disqualify a
text reasoning model.
All entries retain `qualified: false`; unknown capabilities require verification.

EvoLink's changing account catalogue supplies the model identifiers, including
models released after this Potbot version. The implementation has no fixed list
of supported text model names. Image, audio, video, moderation and embedding
entries remain visible in the inventory, but their specialized generation
endpoints are not exposed as reasoning or coding inference. Potbot's hosted
reasoning/coding transport handles text; the universal setup inventory does not
add media-job execution.

Model selection also requires the operator's outbound disclosure policy and
configured model/rate rules. Catalogue discovery alone grants no right to send a
repository's content to a provider. The hosted adapter refuses generation when
its controller authorizer is absent, before reading the provider credential.

`HostedModelDirectory(database, policy, credentials)` supplies the API/CLI
directory callbacks. `catalog(context)` returns the five local advisory profiles,
provider configuration flags, explicit operator model identities and cached
discovered entries without making HTTP calls. `discover(context, provider)` uses
only the provider's model-list endpoint. It rechecks current database membership
before the request and after the response, before publishing or caching metadata.
Every cached read also requires a fresh database membership check.

The process-local cache is isolated by workspace and provider. Defaults are a
five-minute TTL, 128 entries and 32 MiB of serialized metadata, with LRU eviction.
A catalogue larger than the configured cache allowance is returned completely by
discovery but is not cached; no partial list is represented as complete. The
HTTP discovery path has a 60-second elapsed deadline checked at page and chunk
boundaries, with individual I/O timeouts capped at 15 seconds. Membership checks
do not hold a database transaction open during HTTP requests.

Each hosted directory entry distinguishes credential configuration, matching
operator rules, text capabilities and `generation_enabled`. An opaque or future
model ID with unknown capabilities requires the operator to verify its text
generation API before authorizing it. A wildcard rate rule is broad authorization
for unknown names; it is not a capability verification. Metadata-declared media
entries are disabled in the directory, while the generation transport additionally
blocks recognizable dedicated-media names. The cache is advisory metadata, not a
durable qualification record or a universal classifier for future model names.

## Understand an automatic choice

Open **Jobs & models → Automatic routing** and select **Refresh snapshot**.
Each row covers one role and difficulty. Read the preferred model and the
ordered alternatives together. In the example below, both deployments met
the simple target. The smaller model led on parameter count. For standard
requests it missed the quality target, so the larger model became the only
eligible choice. Complex coding still needs more evidence.

![Six routing decisions in the Jobs and models dashboard. Simple reasoning prefers Spruce, standard reasoning prefers Maple and complex coding awaits more tests.](implementation/media/automatic-routing-decisions.png)

*Potbot dashboard running in Qt WebEngine with synthetic models and benchmark
scores. The names and results illustrate the decision rules.*

The target is a minimum for the lower bound of a 95% Wilson interval.
Potbot sets the test count in advance so a model can pass with one wrong answer.
At the default 99%, 95% and 90% targets, this requires 563, 110 and 53
distinct probes respectively. An incomplete sample cannot qualify.
A 100% target is unattainable with finite evidence.

The authenticated `GET /v1/potbot/models` response includes
`data.automatic_routing.decisions[role][difficulty]`. Each entry reports
the target, required count, preferred choice, fallbacks and counts by
exclusion reason. A choice's `reason` gives the first ordering criterion
that separates it from the next eligible model. Runner and loaded memory
can break a local parameter tie only when every eligible peer in that
group supplied the corresponding measurements. Use `results` for individual
measurements and `held` for providers awaiting admission.

This view describes the last scan. The refresh button reads cached results
without running probes. After 120 seconds without a scan, a fresh read
reports stale data and clears the choices. Dispatch still checks current
permissions and deployment identity. Each row covers a broad role and
difficulty, with no claim about a specific workflow or protected study.

## Prefer an already-qualified local model for simple work

An optional `simple-local-preference.json` next to the active provider policy
can prefer an exact Ollama model and manifest for either simple reasoning or
simple coding. Its format is
`{"schema_version":1,"branches":{"reasoning":{"model":"MODEL_TAG","manifest_sha256":"64_LOWERCASE_HEX"}}}`.
Use `coding` for the other branch. This is only a ranking preference after
local deployment, role grant, exact manifest, fresh discovery, and native
branch evidence checks. It does not grant access, activate a different
runner, change thresholds, reuse offline benchmark records, or affect normal
ranking for standard and complex work. If the preferred deployment does
not qualify, existing eligible fallbacks retain their usual ordering.
Reload the service after changing this operator file.

## Register a local checkpoint or LoRA variant

Create or import the derivative into the registered Ollama runner first, under
a distinct, exact local tag. Keep the original base tag available. Potbot does
not download, train, merge, import or apply an adapter at inference time. An
operator inspects the local registry and adds a separate zero-fee exact model
rule to the existing policy for each imported tag, for example:

```json
{
  "provider": "ollama",
  "model": "my-model:legal-lora",
  "roles": ["reasoning"],
  "input_microunits_per_million": 0,
  "output_microunits_per_million": 0,
  "ollama_manifest_sha256": "<derived tag manifest SHA-256>",
  "local_variant": {
    "kind": "lora",
    "base_model": "my-model:base",
    "base_manifest_sha256": "<base tag manifest SHA-256>",
    "artifact_sha256": "<exact adapter layer SHA-256>",
    "base_manifest_path": "<absolute canonical path to the installed base registry manifest>",
    "deployment_manifest_path": "<absolute canonical path to the installed derived registry manifest>"
  }
}
```

Replace every digest placeholder with 64 lowercase hex digits. For a
`checkpoint`, pin the distinct full model layer in `artifact_sha256`. For a
`lora`, pin the one adapter layer; the derived tag retains the base model
layer. Manifest paths identify the named tags in the operator's local Ollama
registry. Keep this configuration on the service host, not in a task payload,
and reload the policy when changing it. The default CPU runner and explicit
registered GPU runner use the same native binding rules below.

The catalogue shows variant type, base model, runner and deployment identity
digest, not registry paths. It reports operator configuration, **not**
installation or qualification. Potbot checks the pins before using the route;
a missing or changed variant is not a request to use the stock tag instead.
Base-model qualification scores do not make the derived model qualified.

## Admit a separate live Ollama runner

Each exact Ollama model rule can optionally set
`"ollama_runner":{"port":11434,"device":"gpu"}`. Potbot constructs the endpoint
on literal IPv4 loopback; a job cannot provide a host, port, URL or GPU option.
Omitting the field preserves the dedicated CPU listener at 11438. Another
registered port may be a local runner whose weights are on shared storage.
A rule chooses one runner per exact model tag. Rebinding it creates a different
benchmark evidence identity; previous branch scores do not transfer.

Potbot checks the pinned manifest and rejects cloud-backed Ollama tags.
An explicitly GPU-backed model must already be resident on its selected
runner with positive VRAM use; Potbot checks again before returning a result.
No automatic model load, CPU fallback or runner failover is performed for the
GPU binding. An unavailable, cold or wrong-device runner remains a hold;
other attachments can still be discovered. The operator still needs to grant
the exact model roles and gather native routing evidence for that binding.

This does not start runners or infer their identity by port alone. An
OpenAI-compatible vLLM or llama.cpp service is a separate provider binding
under the policy below, not an Ollama registry. Offline or smoke-test-only
deployments are not automatically imported into the live roster.

## Explain a checked reasoning run

On the local **Jobs & models** dashboard, connect as the run owner. Under
**Checked reasoning**, enter the reasoning run ID and select **Inspect choices**.
Use the ID from the reasoning plan, since each stage has its own job ID.

![Checked reasoning report with three stages. Demo Small was selected for synthesis after two passes and the first choice had two failures. Demo Preview was held.](implementation/media/reasoning-route-report.png)

*Qt WebEngine capture of the dashboard using a synthetic venue-status run.
Draft and critique each had a single configuration. Synthesis had three
candidates, two of which were available when the plan started.*

Open **Evidence and identity** to see the runtime, recipe, evaluation and
review that applied at the start. Comparable grades count tasks that matched
the step's selection criteria. The broader stage history counts attempts,
adoptions and completed workflows separately. A decision based on usage
shows both totals and the number of matched inputs. Reported tokens alone
cannot establish a monetary saving.

The same report is available through the local authenticated
`GET /v1/ui/checked-reasoning/{run_id}/routes` endpoint or the CLI.

```sh
potbot reasoning --workspace-id "$WORKSPACE_ID" --principal-id "$PRINCIPAL_ID" routes "$RUN_ID"
```

The report uses the saved plan and omits prompts, source material and
answers. Older runs without a snapshot show unknown choices. The fallback
order reflects the alternatives available at plan start. Held and canary-only
candidates appear separately. Inspection never dispatches work or changes a
route. A later review can still block execution without changing the report.

## Credentials and outbound requests

The existing built-in hosted text transport resolves these references:

```text
secret://providers/anthropic
secret://providers/openai
secret://providers/xai
secret://providers/gemini
secret://providers/evolink
```

Resolved keys are used in authentication headers, never query strings, serialized
requests, job records or exception messages. Provider error bodies can contain
prompt text or credentials, so errors expose only a stable local classification,
HTTP status, retryability and whether dispatch may have occurred.

Built-in destinations are fixed in the provider adapter. Compatible destinations
come only from the operator policy, never from a browser or job request.
Production HTTP clients verify TLS, ignore environment proxy
configuration, disable redirects and disable implicit transport retries. Explicit
catalogue reads use the fixed provider metadata endpoint and require the matching
credential; they do not send prompts or repository content.

### Connect an OpenAI-compatible service

Add a `compatible_services` array to the installed hosted provider policy. Keep
`allow_prompt_disclosure` unchanged if you only want discovery. For example, add:

```json
"compatible_services": [
  {"id": "compatible-team", "base_url": "https://models.example.org/v1"}
]
```

Use a different `compatible-…` ID and key for each service. The URL is the API
root (including any version or gateway prefix), not the `/models` endpoint.
Only HTTPS or HTTP on literal `127.0.0.1`/`[::1]` is allowed. Do not include
user information, a key, query parameters, or a fragment in the URL. Register
only endpoints you trust to receive the service credential and any explicitly
authorized prompts. This adapter uses Bearer authentication and non-streaming
upstream Chat Completions. It defaults to `max_tokens`; set
`"output_limit_field": "max_completion_tokens"` if the service requires it.
The direct compatibility gateway requires reported token usage for a successful
response; a missing usage record is not treated as zero.

Once the service loads the policy, open **Remote API credentials**, save the key
for the new service, and confirm discovery. The workbench then requests
`GET <base_url>/models` without prompt content and adds the result to the
workspace catalogue. **Refresh models** repeats only the metadata request. A
failed listing does not undo a saved key. Operators can also save the key in an
interactive terminal (`potbot credentials service-set --name
providers.compatible-team`) and trigger discovery with the UI or the existing
`POST /v1/providers/compatible-team/models/discover` API. For headless setups,
the equivalent environment variable is `POTBOT_COMPATIBLE_TEAM_API_KEY`.

The workbench and `GET /v1/potbot/models` show discoveries even when inference
is disabled. Discovery is cached per workspace and must be refreshed after cache
expiry or service restart. To enter the compatibility API's selectable roster,
a compatible model must be in the discovered list and have disclosure enabled
and an **exact** provider/model rate rule; wildcard rules are not accepted for
compatible services. An eligible model appears in the
OpenAI-compatible `/v1/models` as `compatible-team/<model-id>`. The `reasoning`
role also makes it eligible for Potbot's general reasoning router. Discovery does
not qualify native structured/checked reasoning or establish capability, pricing,
or benchmark quality.

To benchmark, save the authenticated `GET /v1/potbot/models` response, then
export only the exact discovered model IDs you intend to test:

```powershell
python scripts/benchmark_agentic_models.py export-hosted-models --catalog roster.json --provider-policy policy.json --model compatible-team/vendor/model > benchmark-models.json
```

Use PowerShell 7 (or another shell that redirects UTF-8), and pass the output to
benchmark `preflight` or `run` with `--models`. The export does not make a network
request. A paid run still requires the same policy, explicit prompt-disclosure
and paid opt-ins, and call and cost caps.

## Streaming and accounting

The adapter normalizes native SSE into `ProviderTextDelta` and one
`ProviderCompleted`. It handles fragmented UTF-8, comments, multiline `data`
fields, and LF/CRLF/CR line endings. Raw wire size, individual SSE events, event
count, answer byte size and timeouts are bounded. A complete ordinary JSON
response is also accepted from compatible endpoints that do not stream.

Native thinking channels, encrypted reasoning and tool-call argument deltas do
not become public answer text. The completion record distinguishes `stop`,
`length`, `refusal`, `tool_calls`, and `failed`. Truncation, malformed JSON,
inconsistent terminal status or interrupted streams cannot masquerade as a
normal stop. Model-proposed tool calls never execute in this transport.

Usage is provider-reported and preserves input, output, total, cached-input,
cache-creation and reasoning counters. Anthropic cache-read and cache-creation
tokens are included in total input. Gemini thought tokens are included in total
output. OpenAI-compatible completion/output counts already include their
reasoning component, so it is not added twice. Intermediate stream usage cannot
stand in for terminal accounting.

Missing terminal usage remains unknown. The durable controller must retain its
reservation until reconciliation instead of inventing zero usage. Token usage
does not prove a billed dollar amount; monetary accounting uses the explicitly
configured conservative rate policy and identifies it as an estimate. Current
prices, cache discounts and special billing tiers are not hardcoded here.

The controller owns the durable dispatch marker, task budgets, queue lease and
result acceptance. The client makes one HTTP attempt. Closing a local stream
cannot prove that the remote model stopped or that it will not be billed, so
`stop(operation_id)` closes the connection but always returns `false` for remote
stop confirmation. Cancellation is checked before sending and at stream I/O
boundaries; individual reads are capped at 30 seconds and the requested deadline
is checked between reads. Provider completion beyond a disconnected client is
not a confirmed cancellation.

## Validation scope

The automated tests use `httpx.MockTransport` and native protocol fixtures. They
exercise all provider/protocol combinations, authentication placement, fragmented
streams, pagination, media eligibility, usage, failure, output bounds and local
cancellation. No provider key, account catalogue or billable generation request
was used to run those tests. Account permissions and the selected model's actual
parameter support require an explicitly budgeted live qualification.

## Primary API references

Checked on 22 October 2026:

- [Claude API overview](https://docs.anthropic.com/claude/reference/getting-started-with-the-api),
  [model listing](https://docs.anthropic.com/en/api/models-list), and
  [Messages streaming](https://platform.claude.com/docs/en/build-with-claude/streaming).
- [OpenAI model listing](https://developers.openai.com/api/reference/resources/models/methods/list)
  and [Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events/).
- [xAI model listing](https://docs.x.ai/developers/rest-api-reference/inference/models)
  and [Responses reference](https://docs.x.ai/developers/rest-api-reference/inference/responses).
- [Gemini model metadata and listing](https://ai.google.dev/api/models)
  and [native content generation](https://ai.google.dev/api/generate-content).
- [EvoLink CLI catalogue mapping](https://evolink.ai/docs/en/cli/reference),
  [model inventory](https://evolink.ai/models),
  [Chat Completions reference](https://evolink.ai/docs/en/api-manual/language-series/gpt/chat-completions/chat-completions-reference),
  [Responses quickstart](https://evolink.ai/docs/en/api-manual/language-series/gpt/responses/responses-quickstart),
  [Claude Messages reference](https://evolink.ai/docs/en/api-manual/language-series/claude/claude-messages-api),
  [native Gemini quickstart](https://evolink.ai/docs/en/api-manual/language-series/gemini/native-api/native-api-quickstart),
  [Gemini Chat output-limit reference](https://evolink.ai/docs/en/api-manual/language-series/gemini/openai-sdk/openai-sdk-reference),
  [DeepSeek Chat reference](https://evolink.ai/docs/en/api-manual/language-series/deepseek-v4/deepseek-v4-chat),
  [GLM Chat reference](https://evolink.ai/docs/en/api-manual/language-series/glm/chat-completions/chat-completions-reference),
  and [Messages integration guidance](https://evolink.ai/docs/en/integration-guide/pi).
