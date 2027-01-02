# Scoped public hosted Home tests

This feature keeps global hosted disclosure disabled. It adds a request-local
directory, exact free-project and existing live-score selection, native browser
evidence gateway and confined transport. The ordinary Home route and v1
local-only grant remain unchanged; v2 is installed only for an authenticated
loopback durable native browser service with specialized automatic routing.
No live policy or production settings were changed during these tests.

## Explicit one-use scope

The authenticated local operator prepares exactly one public/synthetic task
(hash of actual canonical Home user text including the USER: prefix), public
URL and title, five-minute expiry, actor workspace/principal, and exact
provider/model/role/difficulty, runtime profile hash, connection hash, protocol
and response format. The operator explicitly confirms that the exact task and
projected observation are public/synthetic. The base policy fingerprint, fixed
output bound (16–2048), maximum 12 model invocations and raw-v1 profile are
bound to consent. Exact zero-rate rules are required; a wildcard, paid rate,
different connection, provider, policy, role or difficulty does not authorize
inference. No local fallback, fork, steering context, supplied fact, caller
system, sampling override or prior chat turn participates. Scope does not
itself qualify a model.

The private /v1/ui/home-browser/prepare endpoint retains bearer, trusted
origin, expected principal and separate operator setup token. Its bounded v2
payload includes the existing URL/title, task/snapshot/repository IDs and the
public_test_scope object using schema potbot-public-home-test/v1,
purpose browser_public_observation, confirm_public_synthetic true,
io_profile raw-v1, policy_sha256, max_invocations, max_output_tokens and routes.
Policy validation and normal sealed ACT admission precede navigation.
The one-use private native grant requires a matching opaque marker in the
single Home user turn. Host custody retains the actual signed/scoped native
observations and checks hashes; the hosted projection carries only matching
public target/title facts, a public source alias and opaque receipt digests.
It omits private workspace artifact/session identifiers, DOM contents, full
page text, credentials, lease tokens, login, download or arbitrary action.
Durable write-before-dispatch claim and current grant verification prevent
reuse; unavailable or changed scope fails closed.

## Scoped Home API and BFF

The compatibility Home BFF accepts only workspaceId, one user messages entry,
publicTestGrant (exact UUID returned by setup), and maxOutputTokens (exact
approved bound). The actual durable Home send BFF has the same marker/bound on the existing requestId/text/workspaceId payload and requires a new empty chat, rechecked against the atomic admitted user turn. It forwards potbot_public_test_grant and max_tokens only
for the potbot Home model. Without a valid prepared grant, current policy or
exact qualified routes, the service denies the test; it never silently uses
ordinary Home or local fallback.

The scoped selector derives an immutable, request-local confined policy from
the global base only after verifying the precise scope and zero-rate rules.
It uses a separate nonpersistent HostedModelDirectory, exact credential
connection hash, provider metadata and explicit Evidence.confirmed free-project
binding. It calls canonical Evidence.inspect with reserve=False and existing
portable/native receipt loaders. It never starts an idle benchmark, downloads
a model, changes the global automatic routing cache or accepts a provider
because of an offline summary. Recheck current operator configuration, grant
and connection immediately before each node. Transport requires exact
reported model, stop completion and provider-reported token usage;
nonmatching or missing terminal evidence is fenced without replay. Ordinary
local/Home routing and global disclosure remain as-is.

## Remaining live validation

1. Configure only exact zero-rate provider/model/role/protocol rules and
   explicit free-project confirmation under the operator account (global
   allow_prompt_disclosure remains false). Independently qualify the exact
   current runtime profile for actual Home role/difficulty, including
   hypothesis generator, critic and synthesis; research model/investigator
   needs separate qualification if used. Offline role results alone do not
   grant live Home. Current scope permits no mixed local fallback; local
   models remain unavailable during rendering.
2. Operator approves exact public/synthetic task, public target,
   provider/model, config, maximum calls/output and one-use grant. No
   private research, ordinary chat, external actions, login or future model
   disclosure is authorized.
3. CI runs the new v2 case of existing Linux/PostgreSQL sealed ACT/OBSERVE
   integration test with native receipts and scripted model callbacks;
   not run locally while WSL is stopped for rendering. After it passes and
   RAM permits WSL/Xpra, test actual authenticated native Home UI/BFF, real
   harmless browser target and exact model replies, receipt settlement and
   failed-provider no-replay. Actual live browser navigation, model inference
   and Home UI display remain unverified here.
4. Real research is a separate scope: approved official public sources,
   bounded retrieval and verified citation projections; untrusted page
   instructions and unrelated content are data, not operator instructions.
   Test missing/inconsistent receipts, scope change, source provenance,
   citation correctness and no private context. Generic live browsing and
   research are not claimed by this URL/title browser profile.

## Verified model-free evidence

24 isolated Python tests and two actual Node BFF route tests passed. Existing
14 Home browser/reasoning-controller regressions green. Exact scope and
policy derivation, protected projection, claim/current grant validation,
canonical score filter and connection rotation, API-to-dispatcher-to-real
graph composition with four simulated model calls, exact stop/model/usage
terminal validation, native v2 grant reading, and fail-closed missing
service were tested. The Node BFF tests use the actual compatibility and durable session routes and schema with
mocked upstream SSE, verifies origin/history/model rejection and compares
ordinary chat payload unchanged. The durable route verifies a fresh empty session before turn admission, rechecks the authoritative admitted context and persists terminal SSE before success; a race marks the turn indeterminate with no model request. Repository-config Ruff passed. No real
provider, GPU, browser, production service or live policy changes occurred.
Linux/PostgreSQL CI integration coverage added but not locally executed.
