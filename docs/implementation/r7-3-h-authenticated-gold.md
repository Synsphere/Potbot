# R7.3-H authenticated blind gold review

The benchmark runner can verify that two different pinned Ed25519 identities
committed to a private dataset and reviewed its exact blind inputs. The
reviewer signs the outcome of a specific assignment. An answer from a different
assignment cannot authenticate a replacement dataset with the same inputs.

```mermaid
flowchart LR
    A[Author's frozen candidate and private opening] --> C[Salted commitment]
    C --> S[Signed assignment and blind review request]
    S --> R[Reviewer verifies author and signs answers]
    R --> V[Runner opens commitment and verifies both signatures]
    V --> F[Frozen experiment evidence and independent regrade]
```

*Protocol illustration. The commitment travels with the blind inputs. The
opening stays with the candidate owner until the verification step.*

## Prepare and sign the assignment

Install the locked signature verification dependencies with
`uv sync --locked --extra security` before using the signed workflow.

Start with the frozen candidate package from
[R7.3-E](r7-3-e-private-dataset-review.md). Supply a local trust file with two
independently pinned identities. Each `signer_sha256` is the SHA-256 fingerprint
of the identity's raw 32-byte Ed25519 public key. Authenticate these pins outside
the review exchange. A signature proves control of its pinned key. The signer
and the workplace's access controls establish who had access to the labels.

```json
{
  "schema": "potbot.atomic-gold-trust/1",
  "workspace_id": "11111111-2222-4333-8444-555555555555",
  "author": {"id": "candidate-author", "signer_sha256": "<author fingerprint>"},
  "reviewer": {"id": "separate-reviewer", "signer_sha256": "<reviewer fingerprint>"}
}
```

```sh
python -m scripts.benchmark_agentic_models prepare-atomic-gold-assignment \
  --candidate-package private/candidate-package.json --gold-trust private/gold-trust.json \
  --output-dir private/assignment
```

The output contains `gold-assignment.json`, `review-request.json`,
`author-message.txt` and `private-opening.json`. The assignment binds the
workspace, trust policy, frozen blind inputs and salted package commitment.
The opening contains a fresh 256-bit random value. Keep it and the candidate
package private. Inspect the task and context before disclosing the blind
request, since a case author can still embed an answer in its input.

Sign the exact bytes of `author-message.txt` with the pinned author's Ed25519
key. An author or reviewer proof has `identity` and `signature` fields. Use the
existing public identity descriptor as `identity` and canonical base64 of the
64-byte detached Ed25519 signature as `signature`. Potbot's
`public_identity_descriptor` helper accepts the raw public key and produces the
descriptor. Only the blind request, assignment and public author proof need to
cross to the designated reviewer.

## Review and verify the evidence

The reviewer prepares the existing typed `gold-review.json` answer file. The
response command verifies the author proof and the exact blind request before
writing the reviewer message. Sign its exact bytes with the pinned reviewer key.

```sh
python -m scripts.benchmark_agentic_models prepare-atomic-gold-response \
  --gold-assignment review/gold-assignment.json --gold-trust review/gold-trust.json \
  --review-request review/review-request.json --gold-review review/gold-review.json \
  --author-proof review/author-proof.json --output review/reviewer-message.txt
```

The candidate owner assembles `gold-authentication.json` with schema
`potbot.atomic-gold-authentication/1`, `assignment` from `gold-assignment.json`,
`opening` from `private-opening.json`, and the two proof objects as `author` and
`reviewer`. Supply the trust file separately. This bundle stays private.

```sh
python -m scripts.benchmark_agentic_models audit-atomic-gold-review \
  --candidate-package private/candidate-package.json --gold-review private/gold-review.json \
  --gold-trust private/gold-trust.json --gold-authentication private/gold-authentication.json \
  --output private/gold-audit.json
```

| Evidence | Outcome |
| --- | --- |
| Both roles verify and every typed answer agrees | The audit records authenticated agreement. |
| Both roles verify and any answer is missing, uncertain or conflicting | The audit retains that verdict. The frozen experiment remains blocked. |
| A signature, identity pin, input, scope or commitment fails | The signed workflow rejects the evidence. |

Include both `--gold-trust` and `--gold-authentication` in `prepare-experiment`,
`preflight`, `run` and `audit-experiment`, alongside the same candidate and
review files. A signed run requires its exact experiment plan. The plan retains
digests of both files, and the report audit recomputes the review and checks
the retained summary. Model packets continue to contain task inputs alone.

[R7.3-I protected holdout admission](r7-3-i-protected-holdout-admission.md) adds
a signed release for separate development and holdout suites and checks local
evaluator custody. Earlier access, independent model-server measurements and
the existing promotion gates retain their separate evidence requirements.
