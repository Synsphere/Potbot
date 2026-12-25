# Home browser evidence: operator-prepared public verification

Home's normal reasoning graph has no browser authority. This opt-in profile binds
the exact installed browser ACT and OBSERVE SYN Cogs via the existing ExecutionCogRuntime,
sealed snapshot, repository state and private ArtifactStore journal. It is not a
general autonomous browser, login, download, arbitrary URL, DOM, screenshot or shell tool.

## Host setup

Set both environment variables on the trusted service launcher, then restart the
service to enable the local Home setup route (leave unset to disable):

- `POTBOT_HOME_BROWSER_GRANT_PATH`: absolute path in an operator-private directory,
  outside guest mounts/shared workspace, containing a single revocable grant.
  On POSIX the owner and mode are checked; the Windows operator must use a directory
  whose ACL excludes sandbox and untrusted users. Keep this directory and service
  reasoning root durable and private.
- `POTBOT_HOME_BROWSER_ARTIFACT_ROOT`: absolute existing local ArtifactStore backend root
  for the operator's sealed browser Cog snapshot and repository-state evidence.

The service gives the API child the existing private Xpra service bearer only when
this profile is configured; it does not place the grant contents in child environments,
frontend UI, logs, model messages or public inventory. This requires the managed
Xpra operator, registered agent private display, exclusive browser coordinator,
working sandbox/browser readiness, and separately provisioned operator setup credential.
The signed worker image must be rebuilt/resolved from the new source; old workers
without the exact public URL marker fail closed.

On the local API only, explicitly authorize one prepared public observation by
POSTing `/v1/ui/home-browser/prepare` with the normal workspace bearer,
approved Origin, exact `X-Potbot-Expected-Principal` and distinct
`X-Potbot-Setup-Token` headers. This is an operator action, never a model tool.
Supply a JSON object containing **exactly** the following fields (UUIDs and hashes
must refer to the operator's existing registered agent, sealed browser snapshot,
repository state and task revision; use a new grant UUID):

```json
{
  "confirm": true,
  "grant_id": "<new canonical UUID>",
  "agent_id": "<registered agent UUID>",
  "snapshot_id": "<sealed browser Cog snapshot UUID>",
  "repository_state_id": "<sealed repository state UUID>",
  "task_revision_id": "<operator task revision UUID>",
  "task_sha256": "<sha256 of exact Home prompt UTF-8 bytes>",
  "expected_display_url": "https://example.com/",
  "expected_title": "Example Domain"
}
```

The exact HTTPS URL must have a public-looking DNS name, a plain path, no credentials,
query, fragment, IP literal, or local/internal domain. Existing sandbox egress
allowlist and DNS/network checks remain authoritative. The operator must explicitly
approve this known public page and title; set `expected_title` to null to verify only
the URL. The bridge does **not** discover unexpected titles. It only releases the
exact public title the operator pinned, if the worker actually observed it at an
exact unredacted public URL.

Home authenticates the setup request, verifies the sealed snapshot and repository,
records a one-use preparation marker, requests a new registered-agent browser and
exclusive lease from the Xpra private bridge (independently checks setup authority),
then invokes one exact ACT navigate through the existing Cog runtime. Xpra consumes
the navigation permit before dispatch. Only a completed and verified private ACT
receipt can publish the short-lived one-use grant; redirects to other destinations,
ambiguous outcomes, invalid or missing receipts, journal or grant publication failures
fence the admitted browser when possible. No blind retry or lease secret is returned
to Home's operator endpoint. Allocation response loss remains indeterminate; inspect
the operator's private session/audit records before any new setup. Grant files are
hot-loaded, so no service restart is required for each preparation.

## Reasoning run

Submit the exact approved Home task before expiry. The per-run gateway checks
actor, task hash, private grant identity, current exclusive lease reachability,
sealed Cog and repository pins, and advertises only
`potbot.browser.observe.v1` on `external_tools`. The tool descriptor supplies
the exact question `verify approved browser display URL`. Only this question can
dispatch the predefined state operation; model output cannot choose a session,
URL, command or authority. No unsupported question is counted as browser evidence.

Before invoking OBSERVE, Home writes a durable exclusive grant-consumption marker
and checks that the reasoning graph owns an active evidence dispatch, not model
dispatch. The exact operator grant must still exist before and after the operation.
A successful observation has a normal typed Cog receipt and private manifest and
observation artifact bytes, verified by SHA-256. The graph gets only whether the
exact public URL matches, and the pinned title if observed. The entire granted graph
is restricted to qualified loopback Ollama routes (including fallback; external
and fork routes are disabled for this initial profile). No raw DOM, private titles,
form fields, screenshots, account content, credentials, or general browser data
are ever provided to inference. No page authenticity, login, account action or
download is inferred from this observation.

Removal or modification of the private grant revokes authority. Expired/consumed/
unavailable grants do not advertise the browser Cog; uncertain execution is fenced,
not replayed. A fresh prepared grant requires explicit operator approval.

## Evidence boundary

Unit tests run a real private HTTP route, actual supervisor/lease coordinator and
scripted worker; the integration test uses real PostgreSQL, sealed Cog journal,
ACT→grant→Home graph→OBSERVE with synthetic worker and model. Neither fixture proves
live Chromium, the signed image, WSL custody, navigation egress or GPU inference.
Live operator acceptance remains separate.

## Managed Chromium memory envelope

The managed, audited browser launch separates 96 GiB of bounded nonresident
virtual-address reservations from 2 GiB of cgroup-accounted physical memory
and zero swap. Chromium PartitionAlloc needs large PROT_NONE reservations even
when actual memory use is small. The root scoped launcher sets and reads back
both memory limits on the empty, pinned leaf before executing the exact
approved browser recipe; a missing controller, populated leaf, mismatched
recipe, or unsuccessful limit fails closed. The existing 2 GiB address-space
limit remains unchanged for terminals and other workers. Network, mount,
seccomp, identity, and audit fences remain unchanged.

Windows Home evidence publication uses checked local NTFS directory handles, an exclusive pending object, flushed atomic no-replace publication and independent full readback. Network shares and reparse traversal fail closed; unsupported chunk upload remains unchanged.
