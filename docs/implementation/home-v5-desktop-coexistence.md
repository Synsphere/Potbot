# Desktop Home V5 native owner coexistence

The qualified Windows native owner can run alongside the genuine supervised
Next.js frontend without treating arbitrary listeners as trusted. No benchmark
source, runtime qualification, model profile, or external-action permission
is changed.

The service supervisor holds its existing kernel instance lease and creates a
fresh in-memory Ed25519 signer specifically for its frontend worker. The
worker receives the private signer only for this epoch and consumes it before
building Node/npm environments. The API receives only a public key and exact
supervisor/lease identity. The worker's own launched Node root and any bounded
same-binary descendant holding the singleton IPv4 loopback port 3100 must have
exact process identity, binary digest, parent relationships and current live
listener; the signed record is rechecked by the API before every native
resource admission. Revoked, malformed, foreign, duplicate, wildcard, stale
or mismatched listener proof remains an admission failure. Other listeners,
model process IDs, GPU compute ownership and every resource floor remain
unmodified. No persistent operator signing secret is required.

## Explicit exclusive native layout

For a first practical desktop test/deployment, configure the existing service
with its exact validated native configuration and the explicit exclusive flag:

```powershell
potbot service home-creator-native --config C:\path\native-owner.json --exclusive
```

This changes next-start configuration only. It defers only the current
supervisor's own managed Ollama helper startup commands and records the exact
deferred component names. It does not terminate, adopt, probe or ignore
already-running unrelated processes or external Ollama owners. Existing GUI,
Windows API, worker and Xpra commands remain. Other generic local model
specializations may be unavailable without those helper processes; the
exclusive layout is deliberately not a claim that generic chat is fully
functional. The previous default is unchanged; omitting `--exclusive` or
disabling the configured native owner restores the nonexclusive layout at the
next authorized service start. Shared multi-model residency arbitration
remains a separate task.

Normal cold (18 GiB RAM, 5100 MiB free VRAM) and resident (12 GiB RAM, 1500 MiB
free VRAM) floors plus hard disk/temperature/utilization/device/owner/socket
requirements are still in force. A previous one-off benchmark or smoke
memory override does not change this service's policy. The exact official
profile must be independently observed; if insufficient headroom, competing
owner, or missing frontend proof holds admission, only the truly verified
bounded controller answer can be returned, not a model-backed claim.

After validating the exact profile configuration, an authorized Potbot-only
start may be tested through the authenticated desktop Home path with one
benign supplied-fact query such as the existing 8+6 one-sentence test. Verify
the returned answer, actual provider/origin/usage, one bound intent and
terminal receipt when model admission is available, and exact native owner
unloaded afterward. Do not infer generic chat, tool support, or deployment
success from a synthetic fixture or controller-only result.

The actual model-free Windows sibling fixture used the exact registry source
SHA256 400f8bb5d63d2e3900a0dc8c3795026043624c94a53d8b717b73e79be1f461e1.
It held an isolated real kernel instance lease, published an owner-bound
receipt for its worker's harmless child on the otherwise free loopback
frontend port, verified the sibling reader, revoked the proof while that
listener remained live and verified rejection, then closed every owned
process and listener. This establishes actual local OS proof/custody
mechanics, not a genuine GUI, native model invocation or live service result.
