# Use portable model quality in automatic selection

Portable quality is opt-in. In the server's existing automatic-routing.json:

```json
{
  "specialized_routing": true,
  "portable_quality_trust": {
    "approved-equivalence.json": "<operator independently pinned trust SHA-256>"
  }
}
```

Place the named bounded JSON bundle in the `portable-quality` directory beside
the provider policy. Its fields are source and target DeploymentSpec documents,
trust, quality and equivalence (the signed receipts accepted by the portable
qualification verifier). Every file needs a separate pre-registered trust digest.
The live automatic-routing catalogue exposes a scoped runtime_sha256 for each
exact discovered route, binding the workspace/principal, provider, model,
revision and effective runner/variant profile; use this as the independently
observed target_runtime_sha256 when preparing the trust policy. It is not a
credential or approval token.

The router verifies both signatures, the full confidence-qualified source
and independent paired compatibility evidence, the pinned target runtime,
workspace, granted specialization, difficulty and current threshold. A verified
portable cell can enter the normal qualified shortlist without consuming another
full native benchmark. Source evidence appears separately in the dashboard;
native scored counts, latency, token and memory observations are not fabricated
or copied from the source. Native contradictory results suspend portable
eligibility. On dispatch selection the router rechecks file bytes, expiry,
current runtime and local RAM/residency admission. Revoking the pin requires the
existing config reload; deleting or changing the bundle prevents its selection
immediately. An invalid bundle does not suppress native routes.

The portable path only admits currently discoverable pinned local manifests:
opaque hosted connection IDs alone cannot establish the loaded weight revision.
Hosted models remain eligible through their ordinary independent qualification.
When strict native runner-memory measurement is configured, retain native
qualification until equivalent target-specific resource evidence is available.
This patch creates no live grants and installs no evidence or trust keys.
