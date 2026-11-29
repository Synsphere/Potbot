import pytest

from potbot.domain.errors import InvalidInputError
from potbot.memory.workflow_guards import dependencies, evaluate, parse_guard, parse_manifest

PINS = {"state": "a" * 64, "environment": "b" * 64, "contract": "c" * 64}


def guard(mode, key, value, *, op="eq", pins=None):
    return {"mode": mode, "pins": pins, "predicates": [{"key": key, "op": op, "value": value}]}


@pytest.mark.parametrize(
    ("mode", "key", "value", "pins"),
    [
        ("exact_state", "version/potbot", "1.2", PINS),
        ("dependency_guarded", "file/srclib/module.py", "d" * 64, None),
        ("project_convention", "contract/degree", "v1", None),
        ("general_procedure", "interface/read-cog", "v1", None),
    ],
)
def test_workflow_modes_require_checked_preconditions(mode, key, value, pins):
    clauses = dependencies(parse_guard(guard(mode, key, value, pins=pins)))
    values = {key: value, **{f"target/{pin}": digest for pin, digest in PINS.items()}}
    assert evaluate(clauses, values)[0] == "applicable"
    assert evaluate(clauses, {**values, key: "changed"})[0] == "inapplicable"
    assert evaluate(clauses, {**values, key: None})[0] == "unknown_requires_check"


def test_unsupported_predicate_is_an_explicit_gap():
    clauses = dependencies(
        parse_guard(guard("dependency_guarded", "version/potbot", "1.2", op="gte"))
    )
    status, reasons = evaluate(clauses, {"version/potbot": "1.9"})
    assert status == "unknown_requires_check"
    assert reasons == [{"key": "version/potbot", "reason": "unsupported_operator"}]


@pytest.mark.parametrize(
    "key", ["file/../secret", "file//etc/passwd", "file/c:\\windows", "target/state"]
)
def test_target_input_rejects_noncanonical_or_reserved_keys(key):
    with pytest.raises(InvalidInputError, match="dependency key"):
        parse_manifest({"pins": PINS, "facts": {key: "a" * 64}})


def test_convention_and_file_require_specific_evidence():
    with pytest.raises(InvalidInputError, match="contract feature"):
        parse_guard(guard("project_convention", "environment/os", "linux"))
    with pytest.raises(InvalidInputError, match="File guards"):
        parse_guard(guard("dependency_guarded", "file/uv.lock", "unknown"))


def test_exact_state_checks_the_environment_and_contract_pins():
    clauses = dependencies(parse_guard(guard("exact_state", "version/potbot", "1.2", pins=PINS)))
    values = {"version/potbot": "1.2", **{f"target/{pin}": digest for pin, digest in PINS.items()}}
    for key in ("target/environment", "target/contract"):
        assert evaluate(clauses, {**values, key: "f" * 64})[0] == "inapplicable"
