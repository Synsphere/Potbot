"""Public/encrypted enrollment pipe; the scoped bearer stays inside Syn."""

from __future__ import annotations

import copy
import time
from typing import Any

from potbot.domain.errors import ScopeDeniedError, StateMismatchError

from .contracts import canonical, fields
from .private_session import PrivateSynSession

OPERATIONS = frozenset(
    {
        "agent-reserve",
        "agent-grant",
        "agent-recovery-start",
        "agent-recovery-grant",
        "agent-seal",
        "agent-confirm",
        "agent-group",
        "agent-group-recover",
    }
)


class SynEnrollmentSession(PrivateSynSession):
    def begin(self, scope: dict[str, Any], *, expected_operator: str) -> dict[str, Any]:
        if getattr(self, "_begun", False):
            raise ScopeDeniedError("An enrollment controller cannot be unlocked twice")
        self._begun = True
        self._fenced = True
        self._count = 0
        self._write({"scope": copy.deepcopy(scope)})
        # This first reply may wait for the actual native owner's one decision.
        ready = fields(
            self.read(timeout=330),
            {
                "profile",
                "operator_public_key_hash",
                "scope",
                "expires_at",
            },
        )
        if (
            ready["profile"] != "syn.operator-enrollment-controller/1"
            or ready["operator_public_key_hash"] != expected_operator
            or ready["scope"] != scope
            or type(ready["expires_at"]) is not int
            or not time.time() <= ready["expires_at"] <= time.time() + 1801
        ):
            raise StateMismatchError("Syn did not confirm the exact native enrollment scope")
        self.initial = ready
        self._fenced = False
        return ready

    def _write(self, value: dict[str, Any]) -> None:
        raw = canonical(value)
        if len(raw) > 65536 or self.process.stdin is None:
            raise ScopeDeniedError("Syn enrollment frame exceeds its bound")
        self.process.stdin.write(raw + b"\n")
        self.process.stdin.flush()

    def exchange(self, operation: str, payload: object = None) -> dict[str, Any]:
        if getattr(self, "_fenced", True) or self._count >= 64 or operation not in OPERATIONS:
            raise ScopeDeniedError("Operation is outside this live Syn enrollment session")
        try:
            self._count += 1
            self._write({"operation": operation, "payload": payload})
            return self.read(timeout=30)
        except BaseException:
            self._fenced = True
            raise

    def stop(self) -> None:
        self._fenced = True
        super().stop()
