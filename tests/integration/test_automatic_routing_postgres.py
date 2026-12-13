"""Exercise real PostgreSQL routing leases, privacy and role isolation."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from potbot.evaluation.routing_evidence import Candidate, Evidence, Grade, Settings

pytestmark = pytest.mark.postgres


def test_concurrent_claims_restart_and_workspace_isolation(app_env):
    model = Candidate("ollama", "synthetic:1b", "e" * 64, ("reasoning",), 10**9, 500000000)
    settings = Settings(
        local_daily=1, measure_runner_memory=True, confirmed_free={"gemini": "fixture-free-project"}
    )

    def worker():
        return Evidence(app_env.db, app_env.context, "test", settings)

    barrier = Barrier(2)

    def claim():
        barrier.wait(timeout=10)
        return worker().inspect([model], reserve=True)[1]

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(claim) for _ in range(2)]
        (winner,) = [a for future in attempts if (a := future.result()) is not None]
    worker().finish(winner, Grade(True, 20, 50, 1000, 2000))
    worker().finish(winner, Grade(False, 33, 70, 2000, 5000))
    scores, blocked = worker().inspect([model], reserve=True)
    assert blocked is None
    assert scores[0].total == scores[0].passed == 1
    assert scores[0].loaded_max_bytes == 1000 and scores[0].runner_peak_bytes == 2000
    assert worker().confirmed("gemini", "a" * 64)
    assert not worker().confirmed("gemini", "b" * 64)
    with app_env.db.transaction(app_env.context) as conn:
        rows = conn.execute("SELECT ledger::text AS data FROM automatic_routing_state").fetchall()
        assert len(rows) == 1 and model.name not in rows[0]["data"]
        assert "fixture-free-project" not in rows[0]["data"]
    with app_env.other_db.transaction(app_env.other_context) as conn:
        assert not conn.execute("SELECT ledger FROM automatic_routing_state").fetchall()
    other = Evidence(app_env.other_db, app_env.other_context, "test", settings)
    assert other.confirmed("gemini", "b" * 64)
    scores, separate = other.inspect([model], reserve=True)
    assert separate is not None and not any(s.total for s in scores)
    other.defer(separate)
    assert other.inspect([model], reserve=True)[1] is not None
