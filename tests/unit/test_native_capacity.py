"""Mixed application/job reservations share one node allowance atomically."""

import sqlite3

import pytest

from potbot.domain.errors import BudgetUnavailableError, RevisionConflictError
from potbot.tools.native_capacity import reserve


@pytest.fixture
def allocations():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE allocations(effect_id TEXT PRIMARY KEY,memory_bytes INTEGER,boot_id TEXT)"
    )
    yield connection
    connection.close()


def test_applications_and_jobs_cannot_each_spend_the_whole_node_allowance(allocations):
    reserve(
        allocations,
        "app:fixture",
        boot_id="fixture-boot",
        memory_bytes=64,
        capacity_bytes=100,
        max_active=2,
    )
    with pytest.raises(BudgetUnavailableError):
        reserve(
            allocations,
            "job-fixture",
            boot_id="fixture-boot",
            memory_bytes=64,
            capacity_bytes=100,
            max_active=2,
        )
    assert allocations.execute("SELECT count(*) FROM allocations").fetchone()[0] == 1
    reserve(
        allocations,
        "job-fixture",
        boot_id="fixture-boot",
        memory_bytes=36,
        capacity_bytes=100,
        max_active=2,
    )
    with pytest.raises(BudgetUnavailableError):
        reserve(
            allocations,
            "third-fixture",
            boot_id="fixture-boot",
            memory_bytes=1,
            capacity_bytes=100,
            max_active=2,
        )


def test_an_orphaned_same_boot_reservation_is_not_permission_to_relaunch(allocations):
    reserve(
        allocations,
        "app:fixture",
        boot_id="fixture-boot",
        memory_bytes=64,
        capacity_bytes=100,
        max_active=2,
    )
    with pytest.raises(RevisionConflictError):
        reserve(
            allocations,
            "app:fixture",
            boot_id="fixture-boot",
            memory_bytes=64,
            capacity_bytes=100,
            max_active=2,
        )
    reserve(
        allocations,
        "new-job",
        boot_id="new-kernel",
        memory_bytes=64,
        capacity_bytes=100,
        max_active=2,
    )
    assert [tuple(row) for row in allocations.execute("SELECT * FROM allocations")] == [
        ("new-job", 64, "new-kernel")
    ]
