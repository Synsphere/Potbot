"""Ephemeral authors and reviewers. No operator keys or private datasets."""

import base64
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.coding_actions import PROFILE, TOOLS_SHA
from potbot.domain.coding_trial import Arm, Step
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_gold_authentication import TRUST_SCHEMA
from potbot.evaluation.coding_comparison import Case, Plan, compare
from potbot.evaluation.coding_holdout import Decision, SignedReview, Study
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.security.public import public_identity_descriptor


def identity(key):
    return public_identity_descriptor(key.public_key().public_bytes_raw())


def sign(key, message):
    return dict(
        identity=identity(key), signature=base64.b64encode(key.sign(message.encode())).decode()
    )


@pytest.fixture
def study():
    context = SimpleNamespace(workspace_id=uuid4(), principal_id=uuid4())
    request = dict(
        repository=str(uuid4()),
        revision="a" * 40,
        tracked=False,
        digest=content_hash("fresh"),
        goal="repair a synthetic function",
        acceptance="Pass checks",
        checks=["unittest"],
    )
    case = Case.freeze(request, protected=True)
    prior = Case.freeze(dict(request, digest=content_hash("old")), protected=False)
    step = Step(("apply_patch",))
    a = Arm("fixture", "a" * 64, step, step)
    b = replace(a, initial=replace(step, history=False))
    policy = HostedPolicy(
        False, (RateRule("ollama", a.model, 0, 0, ("coding",), ollama_manifest_sha256=a.pin),)
    )
    plan = Plan(
        a, b, (case,), policy.fingerprint, "grader-v1", context.workspace_id, context.principal_id
    )
    spec = Study(plan, (prior,), content_hash("fixture grader commitment"))
    author, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    trust = dict(
        schema=TRUST_SCHEMA,
        workspace_id=str(plan.workspace),
        author={"id": "writer", "signer_sha256": identity(author)["signer_hash"]},
        reviewer={"id": "reader", "signer_sha256": identity(reviewer)["signer_hash"]},
    )
    commitment = sign(author, spec.author_message(trust))
    approval = sign(reviewer, spec.release_message(trust, commitment))
    digest = spec.authenticate(trust, commitment, approval)

    def lookup(release, task, patch):
        decision = Decision(
            task, patch, patch == content_hash("+x=2"), content_hash(["private receipt", patch])
        )
        return decision, sign(reviewer, decision.message(release))

    review = SignedReview(spec, trust, commitment, approval, lambda d: d == digest, lookup)
    return SimpleNamespace(
        plan=plan,
        review=review,
        trust=trust,
        case=case,
        prior=prior,
        request=request,
        context=context,
        home=SimpleNamespace(policy=policy),
        digest=digest,
        reviewer=reviewer,
        author=author,
        spec=spec,
    )


def test_signed_comparison_and_no_private_inputs(study):
    h = study
    rows = {}

    def start(context, p, *, trial):
        assert set(p) == set(h.request) | {"model", "run"}
        binding = dict(
            h.request,
            trial=trial.packet(p["checks"]),
            workspace=str(context.workspace_id),
            model=p["model"],
            pin=trial.pin,
            tools=TOOLS_SHA,
            profile=PROFILE,
        )
        usage = dict(
            model=trial.model,
            manifest=trial.pin,
            profile=PROFILE,
            tools=TOOLS_SHA,
            step="initial",
            variant=content_hash(binding["trial"]["initial"]),
            prompt=content_hash("prompt"),
            reason="stop",
        )
        rows[p["run"]] = dict(
            binding=binding,
            id=p["run"],
            job=str(uuid4()),
            stage="review",
            jobState="succeeded",
            error=None,
            result=dict(
                turn=1,
                usage=[usage],
                diff="+x=2" if trial == h.plan.candidate else "+x=1",
                reports=[dict(check="unittest", passed=True, exit=0)],
            ),
        )

    h.home.start = start
    h.home.inspect = lambda c, run: rows[str(run)]
    for arm in (h.plan.baseline, h.plan.candidate):
        h.plan.submit(h.home, h.context, h.case, h.request, arm, release=h.review.release)
    report = compare(h.plan, h.home, h.context, h.review.grade)
    pair = report["pairs"][0]
    assert pair["baseline"]["outcome"] == "rejected" and pair["candidate"]["outcome"] == "verified"
    assert pair["candidate"]["review_sha256"] != pair["baseline"]["review_sha256"]
    assert not report["eligible"]
    assert "signature" not in str(report) and h.request["goal"] not in h.spec.author_message(
        h.trust
    )

    def foreign_plan(task, diff):
        return replace(h.review.grade(task, diff), plan_sha256=content_hash("another plan"))

    with pytest.raises(StateMismatchError):
        compare(h.plan, h.home, h.context, foreign_plan)

    def regrade(release, task, patch):
        d, _ = h.review.lookup(release, task, patch)
        d = replace(d, evidence=content_hash("corrected receipt"))
        return d, sign(h.reviewer, d.message(release))

    updated = compare(h.plan, h.home, h.context, replace(h.review, lookup=regrade).grade)
    assert updated["wins"] == report["wins"] and content_hash(updated) != content_hash(report)


@pytest.mark.parametrize(
    "change",
    [
        "workspace",
        "author",
        "reviewer",
        "same_key",
        "aliases",
        "grader",
        "commitment",
        "history",
        "task",
        "source",
        "no_development",
        "no_protected",
        "pin",
    ],
)
def test_release_rejects_changed_study(study, change):
    h = study
    spec = h.spec
    trust = h.trust.copy()
    author, reviewer = h.review.author, h.review.reviewer
    if change == "workspace":
        trust["workspace_id"] = str(uuid4())
    if change == "author":
        author = reviewer
    if change == "reviewer":
        reviewer = author
    if change == "same_key":
        trust["reviewer"] = dict(trust["author"], id="reader")
    if change == "aliases":
        trust["reviewer"] = dict(trust["reviewer"], id="WRITER")
    if change == "grader":
        spec = replace(spec, plan=replace(h.plan, grader="v2"))
    if change == "commitment":
        spec = replace(spec, grader_commitment=content_hash("other"))
    if change == "history":
        spec = replace(spec, development=(replace(h.prior, source=content_hash("other")),))
    if change in {"source", "task"}:
        spec = replace(spec, development=(replace(h.prior, **{change: getattr(h.case, change)}),))
    if change == "no_development":
        spec = replace(spec, development=())
    if change == "no_protected":
        spec = replace(spec, plan=replace(h.plan, cases=(h.prior,)))
    if change == "pin":
        spec = replace(spec, plan=replace(h.plan, baseline=replace(h.plan.baseline, pin="b" * 64)))
    with pytest.raises((InvalidInputError, ScopeDeniedError)):
        spec.authenticate(trust, author, reviewer)


@pytest.mark.parametrize(
    "mutation",
    ["pass", "type", "patch", "task", "proof", "author", "release", "evidence", "revoked"],
)
def test_verdict_is_bound_to_the_exact_review(study, mutation):
    h = study
    active = True

    def lookup(release, task, patch):
        nonlocal active
        d, proof = h.review.lookup(release, task, patch)
        if mutation == "pass":
            d = replace(d, passed=False)
        if mutation == "type":
            d = replace(d, passed=1)
        if mutation == "patch":
            d = replace(d, patch=content_hash("other"))
        if mutation == "task":
            d = replace(d, task=h.prior.task)
        if mutation == "proof":
            proof = h.review.reviewer
        if mutation == "author":
            proof = sign(h.author, d.message(release))
        if mutation == "release":
            proof = sign(h.reviewer, d.message(content_hash("old release")))
        if mutation == "evidence":
            d = replace(d, evidence=content_hash("modified receipt"))
        if mutation == "revoked":
            active = False
        return d, proof

    review = replace(h.review, current=lambda d: active, lookup=lookup)
    with pytest.raises((InvalidInputError, ScopeDeniedError)):
        review.grade(h.case.task, "+x=2")


@pytest.mark.parametrize("status", [False, None, 1])
def test_inactive_release_cannot_submit(study, status):
    h = study
    h.home.start = lambda *a, **kw: pytest.fail("protected task leaked")
    review = replace(h.review, current=lambda d: status)
    with pytest.raises(ScopeDeniedError):
        h.plan.submit(
            h.home, h.context, h.case, h.request, h.plan.candidate, release=review.release
        )
