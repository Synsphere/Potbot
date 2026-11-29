# One scoped Syn enrollment unlock

Potbot's optional `SynOperatorDeployment.enrollment_session(scope)` API uses the
upstream Syn enrollment controller. It requires a signed policy containing
`syn.enrollment-session/1`, `syn.operator-enrollment-controller/1` and
`scoped-enrollment-session`. Installed package verification and native deployment
acceptance remain separate from source and fixture results.

![One native owner decision with separate Agent custody and retained recovery fences](media/syn-enrollment-session.svg)

Generated protocol illustration, reused from the matching Syn implementation.
It is not a screenshot or evidence that a particular deployment is active.

Prepare the actual native Agent sessions and verified pledges first. The owner
then approves the exact operator, network, group UUID, current epoch, temporary
Agent keys and pledge digests once, for at most 30 minutes. A preselected Agent
key can be pinned; a new target delegates one checked choice from its actual HD
candidates. The session does not authorize root export, group rollover, other
targets or arbitrary signing.

```python
# deployment is the verified native SynOperatorDeployment. The scope comes
# from that deployment's independently verified configuration and Agent pledges.
with deployment.enrollment_session(scope) as enrollment:
    candidates = enrollment.exchange(
        "agent-reserve", {"offer": encrypted_offer, "operator_byte": operator_byte}
    )
    # Relay the existing public/encrypted frames to the restricted Agent
    # sessions, then grant, seal, confirm and deliver the current group epoch.
```

The authorization token stays inside the installed Syn controller. Its inherited
parent pipe carries only bounded public documents and encrypted transfers. A
refused operation or lost reply fences the controller; Potbot does not replay an
uncertain mutation. The context manager closes its exact owned child and the
upstream controller relocks on normal EOF. Native broker loss and expiry close
the authorization independently.

The controller is launched by importing its published `main` entry point in
the verified isolated interpreter. This preserves the canonical authorization
class used by Syn maintenance. Executing its class-defining module as `__main__`
would create a second class and reject an otherwise valid scoped session. A
real child-process regression checks this boundary without native credentials.

Each separately encrypted Agent keystore still owns its initial private
password setup or unlock. Keep those Syn sessions alive for the intended
deployment lifetime. Restarting them requires their native unlock again. This
does not reuse an operator password, merge Agent keystores or return private
keys to Potbot. Within the approved enrollment scope, owners no longer copy
`RESERVE`, `ADOPT`, `RECOVER` and `GROUP` phrases for each maintenance operation.

## Interrupted initial group delivery

If selected-key adoption is confirmed but initial group delivery was interrupted,
retain its `groupsealed` journal fence. The signed Agent policy must require
`syn.agent-initial-group-recovery/1` and `explicit-initial-group-recovery` before
Potbot admits `prepare-group-recovery` or `adopt-group-recovery` on the Agent pipe.

The upstream recovery uses the historical receipt, grant and original receiver
request as assignment evidence. A fresh proof from the same native selected key
and current authorization are required for delivery. Existing or partial group
custody, a changed receiver, a later group rollover and uncertain replay are
refused. No Agent identity is regenerated and no expired grant is revived.
Successful enrollment still grants no Cog execution authority.

An authenticated Windows custody refusal is reported as an answered operation.
It is distinct from a transport failure before submission. Potbot forwards only
a fixed public refusal message through its compatibility client, keeping private
vault error details out of diagnostics.

## Retained 0.11.1 deployments

The exact signed 0.11.1 to 0.11.3 forward pair is admitted for a stopped operator
and an unassigned Agent. Both operator packages must independently agree on the
anchored control and enrollment journals before registration changes. The target
Agent session must prove its unchanged native configuration before its public
release pins change. Existing registrations and policies are archived; identity,
receiver and scope fields cannot change. The packages must advertise the same
state schema. No reverse enrollment pair is admitted after new recovery events.

## WSL shared bridge mounts

With the installed scoped launcher, controller preflight defers known inherited
9p infrastructure shares to its private mount namespace. The launcher removes
those shares before creating the worker and refuses any remaining Windows
filesystem. Unscoped runs and arbitrary drive mounts remain refused. Workspace
images, homes, models and other guest sources must stay outside the shares that
will be detached; accepting a controller mount never grants a guest bind.

## Verification

The matching [Syn source and controller guide](https://github.com/Synsphere/syn/blob/c48c1ba150dbf3d7b72e06c6413578fb0d1e150c/docs/development/enrollment-session.md)
documents the cryptographic scope and journal upgrade limits. Preserve exact
old policies and packages, but do not run an older journal reader after new
recovery events have been committed.

The source fixtures cover exact scope, one synthetic owner decision, interrupted
delivery, expiry, relock, changed identity and refusal without replay. Fixture
decisions are never production consent. Native Linux/macOS credential-service
acceptance, Windows custody, signed publication, installed two-Agent readiness
and ordinary Potbot Cog execution require their own receipts.

Private password and consent windows are deliberately excluded from screenshots
and video. The diagram explains this protocol; native execution receipts and
the separate app-understanding demonstrations supply behavioral evidence without
recording credentials.
