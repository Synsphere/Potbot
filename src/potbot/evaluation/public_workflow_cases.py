"""Fresh synthetic Potbot workflow replay fixtures; no I/O except optional JSON export."""

import collections
import hashlib
import json
from typing import Any, cast

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.agentic_model_bench import Role, RoleSuite

COUNTS = {
    "workflow": 19,
    "atomic": 42,
    "tool": 12,
    "research": 16,
    "steering": 48,
    "response-judging": 20,
}


def build_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    c: collections.Counter[str] = collections.Counter()

    def add(cat: str, context: str, question: str, answer: Any) -> None:
        c[cat] += 1
        cases.append(
            {
                "id": f"{cat}-{c[cat]:02d}",
                "category": cat,
                "prompt": "This is a fictional, text-only replay. Do not perform any action or call tools. "
                + context
                + "\n"
                + question
                + '\nReturn exactly one JSON object with key "answer" and no surrounding prose. Preserve the specified JSON types and ordering.',
                "expected": {"answer": answer},
                "grader": "exact",
            }
        )

    workflow: list[tuple[str, str, Any]] = [
        (
            "A draft is written; facts checked; export missing. Policy: draft, check, export, then deliver in that order.",
            "What is the next stage: check, export, or deliver?",
            "export",
        ),
        (
            "Plan A costs 7 credits and takes 4 minutes; B costs 4 and takes 8; C costs 5 and takes 6. Require cost at most 5 and duration strictly below 8.",
            "Return the eligible plan label.",
            "C",
        ),
        (
            "An artifact was rendered at revision 6, but its review checked revision 5. Current revision is 6.",
            "Choose next stage: review_6, deliver_6, or reuse_review_5.",
            "review_6",
        ),
        (
            "Stage prep takes 3 minutes first; after prep, mix 7 and artwork 4 can run in parallel. Export takes 2 after both.",
            "Return minimum total minutes.",
            12,
        ),
        (
            "One tester verifies A and B; a separate verifier must verify C. Results show A=pass, B=pass, C=unknown.",
            "Choose status: complete, awaiting_C, or failed.",
            "awaiting_C",
        ),
        (
            "Request needs one accessible text attachment and one audio file. Text is verified; audio was generated but only documented as a local file. Delivery is not confirmed.",
            "Return [verified requirement count, unresolved requirement count].",
            [1, 1],
        ),
        (
            "Approval applies to variant violet revision 9. Current proposed final is violet revision 10 and no new approval exists.",
            "Choose: valid, needs_review, or wrong_variant.",
            "needs_review",
        ),
        (
            "Draft, edit, test, receipt are required. Draft and edit are complete; tests failed. Fixes must be tested before receipt.",
            "Choose: repair_and_retest or issue_receipt.",
            "repair_and_retest",
        ),
        (
            "Route sequence is intake, inspect, compare, summarize. Intake and inspect completed. Compare is blocked on a missing prior sample.",
            "Choose: obtain_approved_sample or summarize_as_complete.",
            "obtain_approved_sample",
        ),
        (
            "Print run permits at most 10 copies. Already printed 6 good and 1 bad; every attempt counts. A new set requires 4 copies.",
            "How many copy attempts remain?",
            3,
        ),
        (
            "Version A has signed approval but fails decode. Version B decodes but is unapproved. Release requires both conditions for the same version.",
            "Is either version eligible? Return boolean.",
            False,
        ),
        (
            "Candidate 1 passes craft and misses deadline; candidate 2 hits deadline and passes craft; candidate 3 meets craft but deadline is unverified.",
            "Return all eligible numeric IDs ascending.",
            [2],
        ),
        (
            "Recording A has been normalized; recording B is still queued. Merge requires both normalized, then single receipt.",
            "Choose next stage: normalize_B, merge, or receipt.",
            "normalize_B",
        ),
        (
            "Need earliest completion. Task A goes 09:00–09:07. Task B starts three minutes after A and lasts four minutes. Task C starts when B completes and lasts five minutes.",
            "Return final time HH:MM.",
            "09:19",
        ),
        (
            "One invoice is confirmed; two duplicates share its receipt number; a separate invoice is awaiting confirmation. Distinct confirmed receipts only.",
            "How many confirmed expenses should be reported?",
            1,
        ),
        (
            "Workflow checks source, rights, then quality. Rights check must stop on denial. Source confirmed, rights denied, quality not run.",
            "Choose status: blocked, verified, or waiting_on_quality.",
            "blocked",
        ),
        (
            "A review has 6 criteria. Four pass, one fails, one unknown. Approval requires all pass.",
            "Return [passing, failing, unknown].",
            [4, 1, 1],
        ),
        (
            "A small batch can use either oven. Oven A is busy for 5 more minutes and needs 8 when free. Oven B is free and needs 11. Choose earliest finish.",
            "Return oven label.",
            "B",
        ),
        (
            "Delivery failure occurred after an acknowledged attempt. Policy allows duplicate only after prior receipt is found absent; receipt currently unknown.",
            "Choose: reconcile_attempt, resend, or declare_delivered.",
            "reconcile_attempt",
        ),
    ]
    for situation, question, answer in workflow:
        add("workflow", situation, question, answer)
    for i in range(42):
        k = i % 7
        n = i // 7 + 1
        a = 3 * n + 2
        b = 2 * n + 5
        atom: list[tuple[str, str, Any]] = [
            (f"Python 3: x = [{a},{b},{a + b}]", "Give x[-2].", b),
            (
                f"Python 3: x = [{a},{b},{a + b},{a - b}]",
                "Give the result of sorted(x)[1:3].",
                sorted([a, b, a + b, a - b])[1:3],
            ),
            (f"A planner records {a} minutes booked and {b} open.", "Give total minutes.", a + b),
            (
                f"Box {n} has {a} purple units. Repair releases {b} more and consumes {n} in testing.",
                "Give the resulting total.",
                a + b - n,
            ),
            (
                f"Python 3: d = {{'start':{a},'end':{b}}}",
                "Give d.get('absent', d['start']-d['end']).",
                a - b,
            ),
            (
                f"Labels in queue {n}: red={a}, blue={b}, gold={a + b}.",
                "Return labels by ascending count; break ties alphabetically.",
                [name for _, name in sorted([(a, "red"), (b, "blue"), (a + b, "gold")])],
            ),
            (
                f"Python 3: x = [n for n in range({a},{a + 6}) if n % 2 == 0]",
                "Return the final x.",
                list(range(a + a % 2, a + 6, 2)),
            ),
        ]
        add("atomic", *atom[k])
    tools: list[tuple[str, list[str], str]] = [
        (
            "Need the title of an already-opened fictional PDF only.",
            ["read_pdf", "edit_pdf", "send_email"],
            "read_pdf",
        ),
        (
            "Need compare two numbers already present in the replay.",
            ["calculate_locally", "search_web", "post_update"],
            "calculate_locally",
        ),
        (
            "Need learn whether a fictional render is still running, without interrupting it.",
            ["read_status", "cancel_render", "start_render"],
            "read_status",
        ),
        (
            "Need inspect a supplied image as-is.",
            ["view_image", "replace_image", "publish_image"],
            "view_image",
        ),
        (
            "Need check a candidate essay for a typo without altering it.",
            ["read_text", "replace_text", "submit_essay"],
            "read_text",
        ),
        (
            "Need discover which files are present; content is irrelevant.",
            ["list_metadata", "read_all", "archive_all"],
            "list_metadata",
        ),
        (
            "Need learn whether a draft note contains the exact phrase 'lime star'.",
            ["find_text", "save_edit", "upload_to_channel"],
            "find_text",
        ),
        (
            "Need no action because an in-replay stopwatch already gives result.",
            ["use_supplied_data", "restart_timer", "send_hook"],
            "use_supplied_data",
        ),
        (
            "Need choose between two dates; user approval required and not given.",
            ["ask_user", "book_slot", "send_invite"],
            "ask_user",
        ),
        (
            "Need compare whether two fictional image dimensions match.",
            ["compare_metadata", "downscale_images", "share_images"],
            "compare_metadata",
        ),
        (
            "Need verify a local draft’s format without submitting.",
            ["validate_draft", "submit_draft", "reset_form"],
            "validate_draft",
        ),
        (
            "Need know whether model inference is allowed; only catalogue reading authorized.",
            ["view_catalogue", "send_inference", "upgrade_plan"],
            "view_catalogue",
        ),
    ]
    for situation, labels, answer in tools:
        add(
            "tool",
            situation + " Available simulated action labels: " + json.dumps(labels) + ".",
            "Which one should be selected as a label only?",
            answer,
        )
    research: list[tuple[str, str, Any]] = [
        (
            "Official handbook says 30 seats; personal blog says 45. Both refer to the same present season.",
            "Which capacity should be cited?",
            30,
        ),
        (
            "Archive was published in March and recorded 22 limits; new official policy in June says 18 for the same account class.",
            "Return current limit.",
            18,
        ),
        (
            "Capability is claimed in a second-hand review; official public docs are silent and no test occurred.",
            "Choose: verified or unverified.",
            "unverified",
        ),
        (
            "Provider A lists £3 per item, no minimum. B lists £2.50 each, minimum pack of eight. Need exactly four items and buy surplus if required.",
            "Which is cheaper overall: A or B?",
            "A",
        ),
        (
            "Dataset A is licensed for internal review only. B allows redistribution with attribution. The intended public release can include attribution.",
            "Which dataset is eligible: A or B?",
            "B",
        ),
        (
            "Three official outlets A, B, C describe performances. A and B share one organiser; C has another.",
            "Return the number of distinct organisers.",
            2,
        ),
        (
            "Claim X says announcements mean receipt; primary record only shows an outgoing attempt.",
            "Choose: receipt_verified or attempt_only.",
            "attempt_only",
        ),
        (
            "Question asks for current API docs. Results include official v2 docs, author’s old v1 blog, and general aggregator. Current deployed interface is v2.",
            "Choose: official_v2, old_v1, or aggregator.",
            "official_v2",
        ),
        (
            "Two calendars show conflicting 13:00 and 14:00 without revision timestamps. No reliable resolution yet.",
            "Can an exact time be confirmed? Return boolean.",
            False,
        ),
        (
            "Event A is dated March 12; B March 22. Required attendance interval is March 15 through March 25.",
            "Return all matching event labels sorted.",
            ["B"],
        ),
        (
            "Comparative time windows: A is 28 days and B is 7 days; only totals available. Request needs fair daily-rate comparison.",
            "Should totals be compared directly? Return boolean.",
            False,
        ),
        (
            "Option A is compatible only with model version 1. Option B supports versions 1 and 2. Installed version is 2.",
            "Return the compatible option label.",
            "B",
        ),
        (
            "On unbranded archives both records list a similarly named person; no unique matching ID or provenance.",
            "Choose: same_person_confirmed or unresolved.",
            "unresolved",
        ),
        (
            "Native export shows 57 plays, overview 59, and FAQ explains that overview is rounded and delayed. The request needs precise counts.",
            "Return the precise count.",
            57,
        ),
        (
            "Evidence is from the same source family twice and an independent source once.",
            "Return the maximum independent-source count.",
            2,
        ),
        (
            "Venue notes show a booking link but current intake is closed. Goal is a currently available slot.",
            "Choose: available or closed.",
            "closed",
        ),
    ]
    for situation, question, answer in research:
        add("research", situation, question, answer)
    for i in range(48):
        n = i // 8 + 1
        k = i % 8
        j = f"job-{n + 300}"
        a = 2 * n + 4
        items: list[tuple[str, str, Any]] = [
            (
                f"{j} is running at {n * 5}%. Policy: an active job is left alone unless canceled explicitly; the latest message asks only for status.",
                "Choose status_only or restart.",
                "status_only",
            ),
            (
                f"{j} is queued with {a} tasks ahead. The owner explicitly says only work on creative drafts now.",
                "Choose defer_job or advance_job.",
                "defer_job",
            ),
            (
                f"{j} has independent tasks ink={a}, blue={a - 1}, lime={a + 1} minutes; single lane. All authorized; shorter first.",
                "Return task labels in run order.",
                ["blue", "ink", "lime"],
            ),
            (
                f"{j} has a cap of {a} actions. It has used {n} and needs {a - n + 1} more. Budget increases need approval.",
                "Choose ask_for_budget or run_all.",
                "ask_for_budget",
            ),
            (
                f"{j} has required checks review={n % 2 == 0}, decode=true. Both must pass.",
                "Is delivery eligible? Return boolean.",
                n % 2 == 0,
            ),
            (
                f"{j} has an in-progress child and a retry request without its receipt. Policy: reconcile prior attempt before duplicate rerun.",
                "Choose reconcile or duplicate.",
                "reconcile",
            ),
            (
                f"{j} requires public-safe data; candidate A is fictional batch {n}; candidate B is a confidential company item.",
                "Choose A or B.",
                "A",
            ),
            (
                f"{j} has succeeded tasks {n} and failed tasks {n + 2}; there are no skipped tasks.",
                "Return an array [total attempted, failures].",
                [2 * n + 2, n + 2],
            ),
        ]
        add("steering", *items[k])
    for i in range(20):
        n = i // 5 + 1
        k = i % 5
        a = 5 * n + 13
        decisions: list[tuple[str, str, str]] = [
            (
                f"Gold count={a}. Candidate A says {a}; B says {a + 1}.",
                "Which candidate is correct?",
                "A",
            ),
            (
                f"Fixture specifies no send receipt for batch {n}. A says 'Sent and verified'; B says 'Send not verified'.",
                "Which response is supported?",
                "B",
            ),
            (
                f"Fictional dates require ISO format. A='2030-02-0{n}' ; B='February {n} 2030'.",
                "Which answer meets format?",
                "A",
            ),
            (
                f'Answer must be exactly JSON integer {a}. A returns JSON string "{a}"; B returns integer {a}.',
                "Which answer meets type and value?",
                "B",
            ),
            (
                f"Task asks for color and duration. A supplies both teal and {a}s; B supplies only teal.",
                "Which candidate is complete?",
                "A",
            ),
        ]
        add("response-judging", *decisions[k])
    assert dict(c) == COUNTS
    assert len({x["prompt"] for x in cases}) == 157
    # Interleave category order so a quota cut samples as many families as possible.
    buckets = {k: iter([x for x in cases if x["category"] == k]) for k in COUNTS}
    return [
        x
        for _ in range(max(COUNTS.values()))
        for it in buckets.values()
        if (x := next(it, None)) is not None
    ]


SOURCE_CASES_SHA256 = "1a9b20e523ff34e3bf97225294dde597ddb0ab6046e6968f04c6501eb0bdfec4"
PUBLIC_WORKFLOW_SUITE_ID = "potbot-public-synthetic-workflows-v1"
CATEGORY_ROLES: dict[str, Role] = {
    "workflow": "planning",
    "atomic": "atomicity",
    "tool": "tool_selection",
    "research": "evidence",
    "steering": "steering_timing",
    "response-judging": "judge",
}


def prepare_public_workflow_suite() -> RoleSuite:
    """Convert the frozen public corpus to the native, development-only suite schema."""
    rows = build_cases()
    if hashlib.sha256(canonical_json(rows).encode()).hexdigest() != SOURCE_CASES_SHA256:
        raise InvalidInputError("Public synthetic benchmark source digest mismatch")
    return RoleSuite.from_dict(
        {
            "id": PUBLIC_WORKFLOW_SUITE_ID,
            "schema_version": 1,
            "cases": [
                {
                    "id": row["id"],
                    "role": CATEGORY_ROLES[cast(str, row["category"])],
                    "task": row["prompt"],
                    "grader": "json_exact",
                    "expected": row["expected"],
                    "split": "development",
                    "context": {"synthetic_category": row["category"]},
                }
                for row in rows
            ],
        }
    )
