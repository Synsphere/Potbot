from __future__ import annotations

import argparse
import json
import stat
import time
from pathlib import Path
from uuid import UUID

from potbot.context.placeholder_recovery import recover_stopped_context_placeholders
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger
from potbot.tools.xpra_lease_recovery import kernel_boot_id
from potbot.wsl_core_runtime import _core_runtime_lock, _monitor_environment


def main():
    parser = argparse.ArgumentParser(
        description="Reconcile exactly one expired completed placeholder operation after a verified cold restart."
    )
    parser.add_argument("--workspace-id", type=UUID, required=True)
    parser.add_argument("--agent-id", type=UUID, required=True)
    parser.add_argument("--generation", type=int, required=True)
    parser.add_argument("--prior-boot-id", type=UUID, required=True)
    parser.add_argument("--host-stop-receipt", type=Path, required=True)
    args = parser.parse_args()
    # WSL distro termination can preserve the shared kernel boot ID. The
    # trusted Windows host independently observes this specific distro stopped.
    # A fresh root-held receipt binds exactly this manual recovery operation.
    receipt_path = args.host_stop_receipt
    info = receipt_path.lstat()
    if (
        receipt_path.resolve(strict=True) != receipt_path
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or info.st_size > 2048
    ):
        raise RuntimeError("Host stop receipt custody invalid")
    receipt = json.loads(receipt_path.read_bytes())
    if (
        set(receipt)
        != {"distribution", "observedStopped", "workspace", "agent", "generation", "checkedUtc"}
        or receipt["distribution"] != "Potbot-SynOperator"
        or receipt["observedStopped"] is not True
        or receipt["workspace"] != str(args.workspace_id)
        or receipt["agent"] != str(args.agent_id)
        or receipt["generation"] != args.generation
        or not time.time() - 600 <= receipt["checkedUtc"] <= time.time() + 5
    ):
        raise RuntimeError("Exact fresh owned distro stop proof required")
    base = Path("/home/synoperator/.local/share/potbot/core") / str(args.workspace_id)
    with _core_runtime_lock():
        ledger = WorkspaceLeaseLedger(base / "private/leases.sqlite", workspace_home=base / "home")
        groups = Path(_monitor_environment()["POTBOT_OPERATOR_CGROUP_ROOT"])
        actual = recover_stopped_context_placeholders(
            ledger,
            args.workspace_id,
            worker_cgroups=groups,
            distro_was_stopped=True,
            exact_generation=args.generation,
            exact_agent=args.agent_id,
        )
    print(
        json.dumps(
            {
                "recovered": actual,
                "boot_changed": kernel_boot_id() != args.prior_boot_id,
                "distro_observed_stopped": True,
                "content_read": False,
                "effect_replayed": False,
            }
        )
    )


if __name__ == "__main__":
    main()
