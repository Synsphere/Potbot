"""One atomic node capacity reservation for native jobs and application sessions."""

from __future__ import annotations

from typing import Any

from potbot.domain.errors import BudgetUnavailableError, RevisionConflictError


def reserve(
    connection: Any,
    reservation_id: str,
    *,
    boot_id: str,
    memory_bytes: int,
    capacity_bytes: int,
    max_active: int,
) -> None:
    # Caller owns the Root-private SQLite transaction and records the durable
    # effect/application intent in that SAME transaction. Never reclaim a
    # same-boot reservation just because its acknowledgement was lost.
    if (
        type(memory_bytes) is not int
        or memory_bytes <= 0
        or type(capacity_bytes) is not int
        or capacity_bytes < memory_bytes
        or type(max_active) is not int
        or not 1 <= max_active <= 32
    ):
        raise BudgetUnavailableError("The native operation exceeds its node resource allowance")
    connection.execute("DELETE FROM allocations WHERE boot_id<>?", (boot_id,))
    if connection.execute(
        "SELECT 1 FROM allocations WHERE effect_id=?", (reservation_id,)
    ).fetchone():
        raise RevisionConflictError(
            "The native reservation already requires original-intent reconciliation"
        )
    usage = connection.execute(
        "SELECT count(*) AS count,COALESCE(sum(memory_bytes),0) AS bytes FROM allocations"
    ).fetchone()
    if usage["count"] >= max_active or usage["bytes"] + memory_bytes > capacity_bytes:
        raise BudgetUnavailableError("The native node has no free execution reservation")
    connection.execute(
        "INSERT INTO allocations VALUES(?,?,?)", (reservation_id, memory_bytes, boot_id)
    )
