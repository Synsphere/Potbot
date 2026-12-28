# Typed scoped external-action state projection (development only)

The current Home projection retains structurally valid EvidenceFinding records
from completed investigations. It does not authenticate a receipt. A valid
source hash, invocation fingerprint, an advisory hypothesis, or a terminal
worker status is not proof of an external outcome.

The opt-in function project_scoped_action_state is a standalone development
contract, not a router role, model, or issuer. It consumes an exact
ExpectedActionScope selected by a trusted host and existing
VerifiedReceiptBinding records **independently** issued from an authenticated
provider-outcome ledger. It checks every supplied completed external-tools
finding against the full literal excerpt digest and all seven scope fields.
An unbound, absent, malformed, mixed-authority, noncompleted, noncanonical
or foreign observation returns only unverified; contradictory exact
verified outcomes from distinct receipts return conflicting. Identical
repeated records are deduplicated, but conflicting content under one receipt
identity is unverified. The only explicit negative is request_rejected for
that precise invocation; it is not a statement of global nonoccurrence.
It returns just the schema and closed state enum. No raw excerpt, account,
identifier, mismatching values or error details enter this state result.

## Actual authority boundary and missing production issuer

- ToolContractRuntime.from_workspace requires an authenticated actor, exact
  installed snapshot, repo state and trusted admission callback. CogReceipt
  binds the typed input/output/task revision and invocation; CogWorkMonitor
  stores private output and the receipt. canonical_cog_search_tool then
  flattens search output into EvidenceFinding with a receipt fingerprint,
  not an authenticated external action outcome ledger record.
- ExecutionReceiptService reads scoped artifacts and verifies the native
  signature, matching actor, policy and immutable digests. Its signed
  manifest and public summary deliberately say outcome_verification =
  not_assessed. Complete native execution history is not outcome proof.
- LoginGrant binds workspace/principal/session/origin/account/task hash.
  NativeCredentialManagerBridge scope-checks a host-provided response;
  LoginResolver returns a public status and hides account/secret values.
  BrowserControlService.reconcile_login requires host independent account
  verification and closes private input before ordinary browser command
  resumption, but does not persist an outcome receipt with task revision and
  invocation. A PrivateSignInInbox revision tracks approval, not execution.
- BrowserEvidenceScope binds actor, session, invocation and policy to
  browser observation artifacts, not a provider's authoritative action
  result for the full account/task/operation scope.

There is no existing issuer for the complete proposed external-action
outcome record. No production binding construction, live route changes, or
formal benchmark qualification are included. A future approved integration
must obtain native authenticated provider readback for the exact action and
scope, bind it to the existing actor/work/task/repository/event ledger,
retain the typed outcome bytes and digest under authenticated custody, and
verify that custody independently before constructing VerifiedReceiptBinding.
A denial or absence must be explicitly distinguished from an independently
verified provider rejection, and no speculative retry of unknown actions is
permitted. Do not create bindings from the same untrusted context being
checked, or use a synthetic HMAC/fixture key as an authentication mechanism.

Projection tests use clearly synthetic in-memory ledger-binding doubles to
test structural behavior only. They do not claim real provider verification.
Existing native browser login and historical trace authority tests remain
separate. All findings are development-only.
