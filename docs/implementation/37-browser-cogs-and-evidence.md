# S37 — Agent browser Cogs and durable evidence

**Status:** source-level patch, offline checks only. Base commit: `68d65e25f647652b4b4119495779ea8fb57e4cae`. The separate S36 log mount patch remains compatible; S37 does not relax its operator admission or health monitoring.

## Architecture

```
Authenticated workspace/principal + admitted task
  -> sealed SYN browser Cog (observe, act, pick, capture)
  -> ExecutionCogRuntime / existing CogWorkMonitor / journal
  -> operator's BrowserControlService; fixed Xpra session allowlist
  -> XpraApplicationSupervisor.browser_command
  -> private Chromium worker pipes (Playwright/Patchright, CDP)
  -> private ArtifactStore.put: JSON observation, optional JPEG, manifest
  -> returned artifact IDs and hashes in normal Cog receipt
```

The *only* browser target is an operator-admitted, already running sandboxed Chromium. No arbitrary host process, shell command, JS evaluation, externally provided CDP endpoint, replacement database or new audit ledger is introduced.

## Cogs and semantic types

| Cog ref suffix | SYN input type suffix | Effects | Allowed methods |
|---|---|---|---|
| `browser-observe-v1` | `browser-observe-request-v1` | read-only | state, accessibility, interactive controls, picker poll, inspect at, read-only CDP |
| `browser-act-v1` | `browser-act-request-v1` | non-idempotent | navigate, pointer/keyboard, role click/fill, CDP input |
| `browser-pick-v1` | `browser-pick-request-v1` | non-idempotent | DevTools inspect mode start/stop |
| `browser-capture-v1` | `browser-capture-request-v1` | read-only | screenshot `sample` with image data |

Each input contains `{ "schema_version": 1, "session_id": "<32 hex>", "command": {"op":"..."} }` and is additionally validated by the browser worker allowlist. All return the **same** explicit result type `syn://type/potbot-browser-evidence-result-v1` with digest-verified private artifact references. Large JPEGs never travel in the Cog output or public work telemetry. `allow_model_preview` defaults to **false**, and when an operator deliberately opts in, only bounded structural observations are surfaced.

**Operator configuration, not a model instruction:** after creating the ordinary `controlled-browser` Xpra application, bind `BrowserControlService(actor=authenticated_actor, apps=owned_xpra_supervisor, artifacts=existing_artifact_store, policy=existing_execution_policy, approved_sessions=(session_id,))`. Import and seal `browser_cog_snapshot()` through the existing SYN service, then pass `browser_service=service` to `ExecutionCogRuntime` with the *same* actor, policy and artifact store. The runtime rejects a mismatched scope and a simultaneous artifact-upload profile. Use the normal `BoundCogRegistry.browser().invoke(...)` or `ExecutionCall.child_cog(...)` with `CogRunContext` and independently configured admission rules. Installing source files does not auto-enable any agent Cog.

## Durable evidence

Every successful browser call stores a JSON observation and a separate JSON manifest with workspace, principal, session, invocation, policy, command hashes, time, and artifact UUIDs. An explicit screenshot also stores an `image/jpeg` artifact of at most 600 KiB. The recorder checks base64 decode, JPEG framing, reported size and SHA-256 before publication. All writes go through the **existing** `ArtifactStore` (normal workspace/principal access rules). Source-map, CSS, DOM and ARIA details can be sensitive; only a properly authorized artifact reader should retrieve them. The normal execution journal and event stream contain the causal Cog receipt.

## Indeterminate action protection

Prior worker behavior merged preflight rejection and post-click automation exceptions into the same ordinary failed response. S37 now marks any exception after validating a mutating command as **indeterminate**. The operator's `BrowserControlChannel` fences the session, and `XpraApplicationSupervisor.fence_browser` terminates it and keeps an uncertain receipt. If evidence persistence fails *after* an action, the service also fences the session. Controller cancellation similarly fences rather than retrying an unknown action. Invocation IDs are one-use within a service lifetime. **No click, submit, or navigation is automatically replayed after unknown completion.**

## Acceptance commands

```bash
PYTHONPATH=src python3 -m pytest -q tests/unit/test_browser_cogs_s37.py \
  tests/unit/test_xpra_browser_control.py tests/unit/test_xpra_browser_worker.py \
  tests/unit/test_xpra_application_sessions.py
PYTHONPATH=src python3 -m compileall -q src/potbot
```

These source-level tests do not qualify a host. Live gates still required: operator-only Xpra in qualified Bubblewrap + S36 monitoring, exact browser window/source-picker inspection, accessibility role click, screenshot readback through real PostgreSQL/ArtifactStore, cross-workspace rejection, and deterministic failure injection after a click which proves **zero automatic retries**. A content hash is not proof that a screenshot equals the Xpra's damage stream; pixel equivalence requires a real host fixture. Browser internet access remains network-denied until a separately qualified proxy exists.

Future work: controlled external network proxy, durable operator event gallery with scoped image retrieval, browser-session reservations for concurrent agents, richer DOM/source-map inspection and production-host adversarial qualification.

## Host-controlled authentication gate recovery

Authentication is distinct from permission denial, consent, MFA, CAPTCHA and
unknown gates. Only an explicitly approved login gate allows credential
discovery. The host issues a short-lived one-use grant binding the authenticated
workspace/principal, browser session, exact HTTPS origin (not a suffix), approved
account, task digest and allowed sources. The host controller rechecks the
current origin and grant before each native operation. The model cannot mint a
grant or call the login resolver as a Cog.

The fixed source order is:

1. Existing passkeys mediated by the connected browser's official native
   credential UI or OS authenticator.
2. The same connected browser's native/password-manager vault, via the
   approved native autofill/sign-in UI.
3. The Potbot profile-scoped native OS keystore, using a separately registered
   opaque account slot hashed over workspace, principal, account and exact
   origin. No provider API keys or arbitrary credential search are used.

`NativeCredentialManagerBridge` is the metadata-only adapter contract for an
installed trusted browser-native connector. It requires exact scope on every
receipt and rejects extra fields, including a credential value. The adapter
must implement native UI mediation and independent authenticated-account
readback before returning verified. The isolated Chromium profile does not
have access to a user's connected browser password manager; without an installed
native bridge the source is explicitly unsupported, not a claim of inspecting
the user's actual vault. Potbot's default native lookup checks only a previously
registered account slot. If a secret exists without a private fill integration,
it offers host handoff rather than returning or dispatching the password.
No SQLite database scraping, DPAPI export, credential ID extraction,
virtual authenticators in production, login brute force or plaintext fallback.

An observed user-presence/biometric prompt pauses. A submitted, denied or
uncertain outcome cannot trigger automatic password fallback or repeat.
Only a certified undispatched unavailable result may proceed to another approved
source. Normal model browser action, capture and observation are blocked while
a login is pending; trusted host reconciliation must independently verify
the outcome before resuming. This entrypoint is intentionally not part of the
public browser Cog schema or the remote Home read-only browser transport.
Native password-manager connector wiring and real platform-authenticator
qualification remain separate deployment requirements.

A disposable test-only Chromium virtual authenticator performs actual WebAuthn
registration and assertion with correct challenge, origin, RP hash, presence/
verification flags and WebCrypto ECDSA signature verification. The resolver
chooses the passkey before any password lookup. It does not install virtual
authenticators or bypass user presence on real browser sessions. Native browser
vault ordering, scope mismatch, secret-bearing reply rejection, explicit
abstention and host gating have deterministic contract tests.

### Concrete private native passkey action and registered website credentials

The controlled Chromium worker now recognizes two *private host* operations,
`auth.passkey.probe` and `auth.passkey.begin`. Ordinary browser API,
app-understanding and sealed Cog validation still deny them. The default local
controller adapter asks the admitted browser session for a unique, visible,
enabled, exact-label passkey sign-in affordance at the exact approved HTTPS
origin. It checks WebAuthn browser capability but does not claim to enumerate or
prove existence of a saved passkey. If present, it may click the specific
current element through the private worker pipe under the existing exclusive
browser reservation and signed Syn exchange; an absent/ambiguous control is an
explicit undispatched refusal. Navigation or uncertain action fences normally.
The result is a native credential ceremony awaiting user presence or
independent readback, never a guessed successful login. No model can request
these private operations through the general browser Cog contract.

A connected host-native password manager can still be registered with the
strict `NativeCredentialManagerBridge` adapter; the isolated Chromium
profile itself has no access to Chrome/Edge's saved credential vault.
It must not scrape Chromium's on-disk password database or circumvent its
native UI. Real connected password-manager deployment remains a distinct
integration requirement. Potbot now also supports explicitly registered native
website credentials via interactive operator CLI:

`potbot credentials browser-login-set --workspace WORKSPACE_UUID --principal PRINCIPAL_UUID --origin https://login.example.com --account ACCOUNT_UUID`

The same scope arguments apply to `browser-login-status` and
`browser-login-delete`. The value is prompted twice in a hidden terminal,
not accepted as an argument or exposed by a display command. It is stored only
in the existing native provider/profile namespace and bound to the same opaque
slot checked during login recovery. Actual secure autofill from that vault
remains an operator handoff unless a separately qualified private fill adapter
is present; the password is not passed to ordinary Cog logging.

The opt-in rendered tests independently verify a synthetic WebAuthn assertion
with a test-only virtual authenticator, and the new actual private worker
initiation (including denial of ordinary calls, wrong origin and ambiguous
controls). The Syn regression verifies explicit host-only admission still uses
both signed exchanges. The current installed production rootfs has not been
rebuilt, signed or qualified by this patch.


### Audited cold startup budget

A live cold-restart acceptance attempt reached the Chromium binary but expired while loading its libraries (startup phase `chromium_launch`, code `timeout`). The worker audit was complete; no navigation or sign-in occurred. Allow 90 seconds for Chromium launch, 120 for the whole guest startup, 150 for operator admission and handshake, 165 for the frontend proxy, and 175 for the native browser-start request. Ordinary application requests and browser commands retain their existing limits. An expired deadline still fails closed with an audited, non-replayable result; this is not a qualification or sign-in success. The updated guest worker must be shipped in a verified image before live retesting.
