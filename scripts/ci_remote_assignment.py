"""Provision an exclusive, disposable Actions VM for the systemd and Xpra tests.

This fixture measures the launch boundary with real target accounts and
protected files. Its synthetic package and route metadata never qualifies a
production deployment. It is excluded from the installed Potbot package.
"""

from __future__ import annotations

import hashlib
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4


@contextmanager
def assigned_target(project, user, workspace, node, source_workspace, source_node, environment):
    from potbot.tools import native_remote_services as services
    from potbot.tools import remote_prepare_program as prepare
    from potbot.tools.controlled_remote import ASSIGNMENT, ControlledRemote

    root = project.parent
    if (
        os.getuid() != 0
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("POTBOT_NATIVE_REMOTE_CI") != "1"
        or root.parent != Path("/var/lib")
        or not root.name.startswith(("potbot-remote-ci-", "potbot-xpra-ci-"))
        or root.resolve() != root
        or project != root / "workspace"
        or project.is_symlink()
        or user.pw_dir != str(project)
        or ASSIGNMENT.exists()
    ):
        raise RuntimeError("Requires a fresh, dedicated remote CI worker")
    workspace, node = str(workspace), str(node)
    service = prepare.account("potbot-node", Path("/var/lib/potbot"), existing_allowed=True)
    project.chmod(0o750)
    models = project / "models"
    models.mkdir()
    os.chown(models, user.pw_uid, user.pw_gid)
    models.chmod(0o750)
    (project / ".gitignore").write_text("models/\n")
    prepare.directory(services.ROOT)
    prepare.directory(prepare.JOURNAL, 0o700)
    attempt = str(uuid4())
    target_id = Path("/var/lib/potbot/nodes") / node
    directory = prepare.JOURNAL / node
    with ExitStack() as files:

        def install(path, raw):
            with path.open("xb") as handle:
                files.callback(path.unlink)
                handle.write(raw)
            path.chmod(0o600)
            return hashlib.sha256(raw).hexdigest()

        if directory.exists() or target_id.exists():
            raise RuntimeError("CI workspace already exists")
        prepare.directory(directory, 0o700)
        files.callback(directory.rmdir)
        prepare.directory(target_id, 0o700, service.pw_uid, service.pw_gid)
        files.callback(target_id.rmdir)
        profile = root / "runner.json"
        target = services.canonical(
            {
                "profile": "potbot.native-remote-target/1",
                "workspace_id": workspace,
                "node_id": node,
                "source_workspace_id": str(source_workspace),
                "source_node_id": str(source_node),
                "executor": {"project_root": str(project)},
                "environment_sha256": environment,
            }
        )
        runner_pin = install(profile, target)
        state = {
            "attemptId": attempt,
            "phase": "prepared",
            "packages": [],
            "manifestSha256": runner_pin,
            "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "accountUids": {"service": service.pw_uid, "workspace": user.pw_uid},
        }
        prepare.verify_resources(state, project, node, workspace)
        install(directory / (attempt + ".json"), prepare.canonical(state))
        service_pin = install(
            services.ROOT / (node + ".json"),
            services.canonical(
                {
                    "profile": services.PROFILE,
                    "workspace_id": workspace,
                    "node_id": node,
                    "prepare_receipt_sha256": prepare.sha(prepare.result_receipt(state)),
                    "manifest_sha256": runner_pin,
                    "environment_sha256": environment,
                    "account": service.pw_name,
                    "uid": service.pw_uid,
                    "gid": service.pw_gid,
                    "home": service.pw_dir,
                    "identity_root": str(target_id),
                    "credential_data_root": str(Path(service.pw_dir) / "data"),
                    "syn_python": "/usr/bin/python3",
                    "runner_python": "/usr/bin/python3",
                    "relay_config": str(root / "relay"),
                    "runner_profile": str(profile),
                }
            ),
        )
        install(
            ASSIGNMENT,
            services.canonical(
                {
                    "profile": "potbot.fully-controlled-remote-workspace/1",
                    "attempt_id": attempt,
                    "node_id": node,
                    "workspace_id": workspace,
                    "machine_id_sha256": hashlib.sha256(
                        Path("/etc/machine-id").read_bytes()
                    ).hexdigest(),
                    "runner_sha256": runner_pin,
                    "services_sha256": service_pin,
                }
            ),
        )
        yield ControlledRemote.from_target(profile, target)
