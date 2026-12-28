# Host-only scoped Home outcome answer

Do not qualify an LLM on exact prose for a result the controller already
knows. The controller must still authenticate the central facts. This narrow
opt-in controller method produces a grounded natural answer without running
a model, extracting a result from arbitrary text, or executing an action.

Use ReasoningInvestigator.answer_scoped_action only from trusted host
assembly that independently selects the exact authorized ExpectedActionScope
and provides the separately reviewed IndependentOutcomeAuthority at
ReasoningInvestigator construction. Do not derive scope/authority from user
messages, model output or untrusted option fields. There is no new public
REST parameter, default route or provider authority implementation. Ordinary
ReasoningInvestigator.run and Home chat routing remain unchanged.

The method first checks the authenticated WorkspaceContext against the
host-selected actor and exact canonical scope. It calls the actual scoped
provider outcome verifier exactly once. That verifier validates the complete
registered signed ledger, exact provider/native readback, account, workspace,
principal, operation, invocation and task revision/hash, chronology and
atomic custody/replay acceptance. Only authenticated finding objects escape
that private verifier; legacy binding-only behavior remains available.
The answer method constructs the existing typed action-state projection
from those authenticated findings and literal excerpt bindings itself. No
caller-supplied projections, traces, login results or model claims enter.

The immutable internal central JSON records exact production scope,
state and evidence status. Only verified/request_rejected states carry a
verified outcome and digest inventory. Unverified/conflicting states never
carry a positive or negative assertion. The actual provider contract says
verified or request_rejected, not completed or rejected-before-effect, so
the renderer makes neither stronger claim. It never claims global
nonoccurrence. The safe human-readable operation display is derived solely
from a narrow canonical reference suffix; if not displayable the scope is
held and a generic safe status returned without exposing private scope
identifiers, arbitrary strings or raw receipt contents. The internal record
remains exact and is not an authorization token. Only the natural text is
intended for the user.

A separate model-based optional paraphrase would need independently grounded
semantic checking and a deterministic fallback for uncertain/unsafe text.
It is deliberately not implemented or scored here; no exact prose
requirement is imposed on an LLM. The controller result reports zero model
invocations and no model qualification. These synthetic tests exercise
actual verifier code and real controller wiring with test-only signed
ledger/readback/custody doubles, not external services or actual authority.
No production provider issuer, admission service or atomic custody has yet
been enrolled. Without it, the result is unverified. No live routing is
activated by this patch.
