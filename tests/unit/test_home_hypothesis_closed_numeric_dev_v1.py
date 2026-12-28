"""Prospective bounded development controls; not a released semantic scorer."""

import re


def _literal_closed_assertion(text, record, fields, values):
    """Accept only a tiny explicit positive grammar, not arbitrary prose."""
    if not re.fullmatch(r"R[A-Z][0-9]{2}", record):
        return False
    if tuple(fields) not in (("amber", "azure"), ("capacity", "cost")):
        return False
    if len(values) != 2 or any(type(v) is not int or v < 0 for v in values):
        return False
    prefix = f"Record {record}: "
    if not text.startswith(prefix) or not text.endswith("."):
        return False
    body = text[len(prefix) : -1]
    clauses = body.split("; ")
    captured = {f: set() for f in fields}
    field = "|".join(fields)
    for clause in clauses:
        m = re.fullmatch(rf"({field}):? ([0-9]+)|([0-9]+) ({field})", clause)
        if not m:
            return False
        f, v = (m[1], m[2]) if m[1] else (m[4], m[3])
        if str(int(v)) != v:
            return False
        captured[f].add(int(v))
    return all(captured[f] == {v} for f, v in zip(fields, values, strict=False))


def test_closed_numeric_control():
    cases = [
        ("Record RK82: amber 4; azure 9.", True),
        ("Record RK82: 4 amber; 9 azure.", True),
        ("Record RK82: 9 azure; amber: 4.", True),
        ("Record RK82: amber 4; azure 9; 4 amber; 9 azure.", True),
        ("Record RK82: amber 4; azure 9; amber 5.", False),
        ("Record RK82: amber 9; azure 4.", False),
        ("Record RK82: amber 4.", False),
        ("Record RK82: amber -4; azure 9.", False),
        ("Record RK82: amber 4.1; azure 9.", False),
        ("Record RK82: not amber 4; azure 9.", False),
        ("Record RK82: amber 4; azure 9; contradicted.", False),
        ("Record RK82: amber 04; azure 9.", False),
        ("Record RP83: amber 4; azure 9.", False),
        ("Record RK82: amber 4; azure 9; azure 8.", False),
    ]
    for text, expected in cases:
        assert _literal_closed_assertion(text, "RK82", ("amber", "azure"), (4, 9)) == expected, text


def test_scope_other_field_pair():
    assert _literal_closed_assertion(
        "Record RX93: capacity 26; 71 cost.", "RX93", ("capacity", "cost"), (26, 71)
    )
    assert not _literal_closed_assertion(
        "Record RX93: capacity 71; 26 cost.", "RX93", ("capacity", "cost"), (26, 71)
    )
    assert not _literal_closed_assertion(
        "Record RX93: capacity 26; 71 cost.", "RX93", ("capacity", "price"), (26, 71)
    )


if __name__ == "__main__":
    test_closed_numeric_control()
    test_scope_other_field_pair()
    print("17 development-only controls passed")
