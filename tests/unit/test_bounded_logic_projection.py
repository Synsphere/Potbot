"""Offline deterministic evaluator tests, independent exhaustive oracle."""

from copy import deepcopy
from itertools import permutations, product

from potbot.controller.bounded_logic_projection import digest
from potbot.controller.bounded_logic_projection import project_verified_logic as p


def exhaustive_checks():
    checks = 0
    ids = ["A", "B", "C"]
    directed = [(a, b) for a in ids for b in ids if a != b]
    for bits in product([0, 1], repeat=len(directed)):
        edges = [list(e) for e, include in zip(directed, bits, strict=True) if include]
        valid = [x for x in permutations(ids) if all(x.index(a) < x.index(b) for a, b in edges)]
        for rank in range(3):
            source = {"operation": "unique_order", "items": ids, "before": edges, "rank": rank}
            actual = p(source)
            expect = valid[0][rank] if len(valid) == 1 else None
            assert (
                actual["value"] == expect
                and actual["state"] == ("verified" if expect is not None else "unverified")
                and actual["source_sha256"] == digest(source)
            )
            checks += 1
    for values in product([0, 1, 2], repeat=6):
        source = {
            "operation": "unique_min_eligible",
            "records": [
                {"id": x, "capacity": values[i * 2], "cost": values[i * 2 + 1]}
                for i, x in enumerate(ids)
            ],
            "minimum_capacity": 1,
        }
        valid = [r for r in source["records"] if r["capacity"] >= 1]
        winners = [r["id"] for r in valid if all(r["cost"] <= s["cost"] for s in valid)]
        expected = winners[0] if len(winners) == 1 else None
        assert p(source)["value"] == expected
        checks += 1
    for vals in product(["match", "mismatch", "missing"], repeat=3):
        source = {
            "operation": "unique_match",
            "required": {"color": "blue"},
            "records": [
                {
                    "id": x,
                    "attributes": {"color": "blue"}
                    if v == "match"
                    else {"color": "red"}
                    if v == "mismatch"
                    else {},
                }
                for x, v in zip(ids, vals, strict=True)
            ],
        }
        valid = [x for x, v in zip(ids, vals, strict=True) if v == "match"]
        expected = valid[0] if len(valid) == 1 and "missing" not in vals else None
        assert p(source)["value"] == expected
        checks += 1
    good = {
        "operation": "unique_min_eligible",
        "records": [{"id": "A", "capacity": 2, "cost": 1}, {"id": "B", "capacity": 3, "cost": 2}],
        "minimum_capacity": 2,
    }
    for change in [
        ("bool", lambda x: x["records"][0].update(cost=True)),
        ("duplicate", lambda x: x["records"][1].update(id="A")),
        ("extra", lambda x: x.update(untrusted_claim="A")),
        ("invalid_bound", lambda x: x.update(minimum_capacity=-4)),
        ("unsafe_label", lambda x: x["records"][0].update(id="A\nB")),
        ("missing", lambda x: x["records"][0].pop("capacity")),
    ]:
        x = deepcopy(good)
        change[1](x)
        try:
            p(x)
        except ValueError:
            checks += 1
        else:
            raise AssertionError(change[0])
    for x in [
        {"operation": "unknown"},
        {"operation": "unique_order", "items": ["A", "B"], "before": [["A", "A"]], "rank": 0},
        {
            "operation": "unique_order",
            "items": ["A", "B"],
            "before": [["A", "B"], ["A", "B"]],
            "rank": 1,
        },
        {
            "operation": "unique_match",
            "records": [{"id": "A", "attributes": {"unexpected": "value"}}],
            "required": {"x": "y"},
        },
    ]:
        try:
            p(x)
        except ValueError:
            checks += 1
        else:
            raise AssertionError(x)
    return checks


def test_exhaustive_logic_controls():
    assert exhaustive_checks() == 958


if __name__ == "__main__":
    print(exhaustive_checks(), "independent exhaustive/negative logic controls passed")
