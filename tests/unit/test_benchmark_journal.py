import json

import pytest

from potbot.evaluation.benchmark_journal import CheckpointRequested, run_grid


def grid():
    return [
        dict(
            identity={"case_id": str(index)},
            packet={"messages": [{"role": "user", "content": str(index)}], "seed": 42},
        )
        for index in range(3)
    ]


def response(packet):
    return dict(model="fixture", choices=[{"message": {"content": '{"ok":true}'}}])


def test_resume_never_calls_completed_cells_again(tmp_path):
    calls = []

    def generate(packet):
        calls.append(packet)
        return response(packet)

    args = dict(
        directory=tmp_path / "grid",
        manifest={"source": "fixed"},
        cells=grid(),
        served_alias="fixture",
        generate=generate,
    )
    first = run_grid(**args)
    second = run_grid(**args)
    assert first["complete"] and second["complete"] and len(calls) == 3


def test_checkpoint_keeps_last_cell_durable_and_resume_finishes_the_rest(tmp_path):
    calls = []

    def generate(packet):
        calls.append(packet)
        return response(packet)

    args = dict(
        directory=tmp_path / "grid",
        manifest={"source": "fixed"},
        cells=grid(),
        served_alias="fixture",
        generate=generate,
    )
    with pytest.raises(CheckpointRequested):
        run_grid(**args, should_stop=lambda: len(calls) == 1)
    result = run_grid(**args)
    assert result["complete"] and len(calls) == 3


def test_lost_dispatch_is_retained_and_never_replayed(tmp_path):
    calls = []

    def timeout(packet):
        calls.append(packet)
        raise TimeoutError("authored transport failure")

    args = dict(
        directory=tmp_path / "grid",
        manifest={"source": "fixed"},
        cells=grid(),
        served_alias="fixture",
    )
    with pytest.raises(TimeoutError):
        run_grid(**args, generate=timeout)

    def recover(packet):
        calls.append(packet)
        return response(packet)

    result = run_grid(**args, generate=recover)
    assert len(calls) == 3 and len(result["observations"]) == 2 and not result["complete"]
    assert result["blocked_cells"] == [{"case_id": "0"}]
    events = [
        json.loads(line) for line in (tmp_path / "grid/journal.jsonl").read_text().splitlines()
    ]
    assert (
        sum(row["phase"] == "possibly_dispatched" and row["case_id"] == "0" for row in events) == 1
    )


def test_unicode_inputs_and_responses_survive_windows_resume(tmp_path):
    cells = [
        dict(
            identity={"case_id": "unicode"},
            packet={"messages": [{"role": "user", "content": "caf\u00e9"}], "seed": 42},
        )
    ]
    expected = {"model": "fixture", "choices": [{"message": {"content": "caf\u00e9"}}]}
    calls = []

    def generate(packet):
        calls.append(packet)
        return expected

    args = dict(
        directory=tmp_path / "unicode",
        manifest={"description": "caf\u00e9"},
        cells=cells,
        served_alias="fixture",
        generate=generate,
    )
    run_grid(**args)
    result = run_grid(**args)
    assert len(calls) == 1 and result["observations"][0]["raw"] == "caf\u00e9"


@pytest.mark.parametrize("damage", ["missing_newline", "partial_json", "raw", "identity", "packet"])
def test_damaged_journal_is_retained_without_any_new_dispatch(tmp_path, damage):
    from potbot.domain.errors import StateMismatchError

    args = dict(
        directory=tmp_path / "grid",
        manifest={"source": "fixed"},
        cells=grid(),
        served_alias="fixture",
    )
    run_grid(**args, generate=response)
    path = tmp_path / "grid/journal.jsonl"
    raw = path.read_bytes()
    if damage == "missing_newline":
        raw = raw.rstrip(b"\n")
    elif damage == "partial_json":
        raw += b'{"phase":'
    else:
        rows = [json.loads(line) for line in raw.splitlines()]
        if damage == "raw":
            rows[1]["raw"] = "substituted text"
        elif damage == "identity":
            rows[1]["case_id"] = "another case"
        else:
            rows[0]["messages"][0]["content"] = "substituted prompt"
        raw = ("\n".join(json.dumps(row) for row in rows) + "\n").encode("utf-8")
    path.write_bytes(raw)
    with pytest.raises(StateMismatchError):
        run_grid(
            **args,
            generate=lambda packet: pytest.fail(
                "An existing damaged journal must not generate new responses"
            ),
        )
    assert path.read_bytes() == raw
