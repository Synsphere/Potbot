"""Host-only operator process for the existing S7 /etc/ai history owner.

This entrypoint does not authorize guest execution and does not expose vault
secrets or control sockets. It runs the real AiWorkspaceOperator on a separately
provisioned Linux/WSL2 host. Other processes do NOT gain a shared Python
supervisor by virtue of this watcher process; worker attach/health IPC needs a
separately qualified cross-process controller integration.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from potbot.domain.errors import (
    CapabilityUnavailableError,
    DomainError,
    InvalidInputError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.tools.native_model_worker import EXECUTABLE as NATIVE_MODEL_EXECUTABLE
from potbot.tools.pixelcue_worker import EXECUTABLE as PIXELCUE_EXECUTABLE
from potbot.tools.rastermoves_worker import EXECUTABLE as RASTERMOVES_EXECUTABLE
from potbot.tools.stemlab_metadata_worker import EXECUTABLE as STEMLAB_METADATA_EXECUTABLE
from potbot.tools.stemlab_worker import EXECUTABLE as STEMLAB_EXECUTABLE

if TYPE_CHECKING:
    from potbot.context.projection import ContextProjectionManager
    from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime

_HEX = re.compile(r"[0-9a-f]{64}\Z")
_FIELDS = frozenset(
    {
        "workspace_id",
        "image_digest",
        "qualification_sha256",
        "rootfs",
        "home",
        "model_staging",
        "shared_models",
        "shared_tools",
        "ai_config_dir",
        "ai_history_dir",
        "controller_ledger",
    }
)
_ENTRYPOINT = re.compile(
    r"/usr/local/tools/[a-z][a-z0-9-]{1,62}/(?:environment|static)/[A-Za-z0-9_./+-]{1,220}\Z"
)
_DIAGNOSTIC_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,95}\Z")
_DIAGNOSTIC_SOURCE = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*/)*[A-Za-z_][A-Za-z0-9_]*\.py\Z")


def _failure_event(error: Exception, stage: str) -> dict[str, object]:
    """Locate a startup failure without formatting secret-bearing exceptions.

    Only this installed package's code locations are published. Never obtain
    source excerpts, frame locals, exception arguments/messages, or raw paths.
    The last package frames identify the relevant call into an external driver.
    """
    kind = type(error).__name__
    if not _DIAGNOSTIC_IDENTIFIER.fullmatch(kind):
        kind = "Exception"
    package = Path(__file__).resolve().parents[1]
    frames: deque[dict[str, object]] = deque(maxlen=8)
    count = 0
    scanned = 0
    trace = error.__traceback__
    while trace is not None and scanned < 128:
        scanned += 1
        code = trace.tb_frame.f_code
        try:
            source = Path(code.co_filename).relative_to(package).as_posix()
        except ValueError:
            source = ""
        if len(source) <= 240 and _DIAGNOSTIC_SOURCE.fullmatch(source):
            function = code.co_name
            if not _DIAGNOSTIC_IDENTIFIER.fullmatch(function):
                function = "<code>"
            frames.append(
                {"file": "potbot/" + source, "function": function, "line": trace.tb_lineno}
            )
            count += 1
        trace = trace.tb_next
    return {
        "operator": "failed",
        "error_code": error.code.value if isinstance(error, DomainError) else "internal_error",
        "stage": stage,
        "exception_type": kind,
        "frames": list(frames),
        "frames_truncated": count > 8 or trace is not None,
    }


@dataclass(frozen=True, slots=True)
class OperatorPaths:
    workspace_id: UUID
    image_digest: str
    qualification_sha256: str
    rootfs: Path
    home: Path
    model_staging: Path
    shared_models: Path
    shared_tools: Path
    ai_config_dir: Path
    ai_history_dir: Path
    controller_ledger: Path
    tool_entrypoints: tuple[tuple[str, str], ...] = ()

    def runtime(self) -> SharedWorkspaceRuntime:
        from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime

        return SharedWorkspaceRuntime(
            self.image_digest,
            self.rootfs,
            self.home,
            self.qualification_sha256,
            model_staging=self.model_staging,
            shared_models=self.shared_models,
            shared_tools=self.shared_tools,
            ai_config_dir=self.ai_config_dir,
            ai_history_dir=self.ai_history_dir,
            tool_entrypoints=self.tool_entrypoints,
        )


def parse_manifest(manifest: Path) -> OperatorPaths:
    """Operator-selected exact host paths; no values originate with a guest."""
    path = Path(manifest)
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
        or path.resolve(strict=True) != path
    ):
        raise InvalidInputError("Operator manifest must be an existing real absolute file")
    if path.stat().st_mode & 0o022:
        raise ScopeDeniedError("Operator manifest must not be group/world writable")
    if path.stat().st_size > 8192:
        raise InvalidInputError("Operator manifest exceeds size allowance")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or set(payload) not in (
            _FIELDS,
            _FIELDS | {"tool_entrypoints"},
        ):
            raise ValueError
        identity = UUID(payload["workspace_id"])
        if str(identity) != payload["workspace_id"]:
            raise ValueError
        if not all(
            isinstance(payload[name], str) and _HEX.fullmatch(payload[name])
            for name in ("image_digest", "qualification_sha256")
        ):
            raise ValueError

        def absolute(name: str) -> Path:
            raw = payload[name]
            p = Path(raw)
            if not isinstance(raw, str) or not p.is_absolute() or p.is_symlink():
                raise ValueError
            resolved = p.resolve(strict=True)
            if resolved != p:
                raise ValueError
            return resolved

        selected = payload.get("tool_entrypoints", {})
        if not isinstance(selected, dict) or len(selected) > 96:
            raise ValueError
        pins = []
        for entrypoint, digest in selected.items():
            if (
                not isinstance(entrypoint, str)
                or (
                    entrypoint
                    not in {
                        NATIVE_MODEL_EXECUTABLE,
                        PIXELCUE_EXECUTABLE,
                        STEMLAB_EXECUTABLE,
                        STEMLAB_METADATA_EXECUTABLE,
                        RASTERMOVES_EXECUTABLE,
                    }
                    and not _ENTRYPOINT.fullmatch(entrypoint)
                )
                or any(part in {"", ".", ".."} for part in entrypoint.split("/")[1:])
                or not isinstance(digest, str)
                or not _HEX.fullmatch(digest)
            ):
                raise ValueError
            pins.append((entrypoint, digest))
        fields = {
            name: absolute(name)
            for name in _FIELDS - {"workspace_id", "image_digest", "qualification_sha256"}
        }
        if fields["controller_ledger"].is_relative_to(fields["home"]):
            raise ValueError
        if fields["ai_history_dir"].is_relative_to(fields["home"]):
            raise ValueError
        return OperatorPaths(
            identity,
            payload["image_digest"],
            payload["qualification_sha256"],
            tool_entrypoints=tuple(sorted(pins)),
            **fields,
        )
    except (KeyError, ValueError, TypeError, UnicodeError, OSError):
        raise InvalidInputError("Operator manifest contains unsafe paths or identity") from None


def run_operator(
    paths: OperatorPaths,
    *,
    stop: threading.Event,
    pulse: Callable[[dict[str, object]], None] | None = None,
    socket_path: Path | None = None,
    context_manager: ContextProjectionManager | None = None,
    shared_skills: Path | None = None,
    project_agent_context: bool | None = None,
    context_refresh_seconds: int = 10,
    without_context: bool = False,
) -> None:
    from dataclasses import replace

    from potbot.context.projection import ContextProjectionManager
    from potbot.tools.ai_workspace_operator import AiWorkspaceOperator
    from potbot.tools.operator_attachment_s13 import OperatorAttachmentServer, mount_fingerprint
    from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger

    if type(without_context) is not bool or (without_context and context_manager is not None):
        raise InvalidInputError("Invalid operator context migration mode")
    if context_manager is None and not without_context:
        from potbot.context.operator_bootstrap import default_context_manager

        context_manager = default_context_manager(paths, shared_skills=shared_skills)
    if context_manager is not None and not isinstance(context_manager, ContextProjectionManager):
        raise InvalidInputError("context manager requires the trusted host type")
    from potbot.context.skill_projection import (
        SkillLibraryProjector,
        SkillProjectionBusy,
        prepare_skill_root,
    )

    if project_agent_context is None:
        project_agent_context = context_manager is not None
    if type(project_agent_context) is not bool:
        raise InvalidInputError("Agent context default must be a boolean or None")
    if type(context_refresh_seconds) is not int or not 0 <= context_refresh_seconds <= 300:
        raise InvalidInputError("Context refresh interval must be 0-300 seconds")
    if context_manager is not None:
        candidate = shared_skills or (
            paths.controller_ledger.parent / ("skills-" + paths.workspace_id.hex)
        )
        # Validate placement before creating or writing projection directories.
        physical = candidate.resolve()
        for mount in (
            paths.rootfs,
            paths.home,
            paths.model_staging,
            paths.shared_models,
            paths.shared_tools,
            paths.ai_config_dir,
            paths.ai_history_dir,
        ):
            source = mount.resolve(strict=True)
            if (
                physical == source
                or physical.is_relative_to(source)
                or source.is_relative_to(physical)
            ):
                raise ScopeDeniedError("Skill projection storage overlaps another guest mount")
        if shared_skills is None:
            shared_skills = prepare_skill_root(paths.controller_ledger.parent, paths.workspace_id)
    ledger = WorkspaceLeaseLedger(paths.controller_ledger, workspace_home=paths.home)
    if context_manager is not None:
        from potbot.context.catalogue import reconcile_installed_tools

        reconcile_installed_tools(context_manager.service, context_manager.principal, ledger)
    projector = (
        SkillLibraryProjector(shared_skills)
        if context_manager is not None and shared_skills is not None
        else None
    )
    from potbot.context.object_projection import ObjectContextProjector

    objects = (
        ObjectContextProjector(shared_skills)
        if projector is not None and shared_skills is not None
        else None
    )
    if objects is not None:
        assert context_manager is not None
        objects.sync(context_manager.service, context_manager.principal)
    if projector is not None:
        assert context_manager is not None
        projector.sync(context_manager.service, context_manager.principal)
    runtime = paths.runtime()
    if shared_skills is not None:
        runtime = replace(runtime, shared_skills=shared_skills)
    with (
        AiWorkspaceOperator(
            workspace_id=paths.workspace_id,
            ledger=ledger,
            runtime=runtime,
            context_manager=context_manager,
            project_agent_context=project_agent_context,
        ) as operator,
        ExitStack() as resources,
    ):
        # The history watcher owns the singleton lock BEFORE the socket appears.
        # Stop offering new admissions BEFORE the watcher can be shut down.
        if socket_path is not None:
            endpoint = Path(socket_path)
            for mount in (
                paths.rootfs,
                paths.home,
                paths.model_staging,
                paths.shared_models,
                paths.shared_tools,
                paths.ai_config_dir,
                paths.ai_history_dir,
            ):
                physical = mount.resolve(strict=True)
                if endpoint == physical or endpoint.is_relative_to(physical):
                    raise ScopeDeniedError("Operator endpoint overlaps a guest mount")
            resources.enter_context(
                OperatorAttachmentServer(
                    socket_path=socket_path,
                    workspace_id=paths.workspace_id,
                    image_digest=paths.image_digest,
                    qualification_sha256=paths.qualification_sha256,
                    mounts_sha256=mount_fingerprint(paths.ai_config_dir, paths.ai_history_dir),
                    status=operator.attachment_status,
                )
            )
        refresh_checked = 0.0
        while True:
            status = operator.status()
            if not status["history_healthy"]:
                raise CapabilityUnavailableError(
                    "AI history monitor faulted; guest execution fenced"
                )
            if context_manager is not None and context_refresh_seconds > 0:
                now = time.monotonic()
                if now - refresh_checked >= context_refresh_seconds:
                    refresh_checked = now
                    from potbot.context.refresh import context_is_stale

                    if projector is not None:
                        try:
                            reconcile_installed_tools(
                                context_manager.service, context_manager.principal, ledger
                            )
                            projector.sync(context_manager.service, context_manager.principal)
                            assert objects is not None
                            objects.sync(context_manager.service, context_manager.principal)
                        except SkillProjectionBusy:
                            # Only lock contention is retryable here. Corrupt files or
                            # an oversized inventory remain explicit operator failures.
                            pass

                    if context_is_stale(
                        context_manager,
                        operator.runtime,
                        ledger,
                        include_agents=operator._project_agent_context,
                    ):
                        try:
                            operator.refresh_context()
                        except StateMismatchError:
                            # Live worker/lease: do not interrupt, retry later.
                            pass
            if pulse is not None:
                pulse(status)
            # A termination signal requests quiescence but is NOT authorization
            # to abandon an active or uncertain workspace lease. Remain alive
            # until the host operator has reconciled every outstanding child.
            if stop.is_set() and not ledger.active(paths.workspace_id):
                break
            time.sleep(0.5)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot operator", description=__doc__)
    parser.add_argument("run", nargs="?", default="run")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument(
        "--socket-path",
        type=Path,
        default=None,
        help="host-private Linux operator health socket (never guest-mounted)",
    )
    parser.add_argument(
        "--context-principal-id",
        type=UUID,
        default=None,
        help="trusted PostgreSQL workspace principal for MODEL.md projections",
    )
    parser.add_argument(
        "--context-parent",
        type=Path,
        default=None,
        help="operator-private 0700 snapshot directory outside guest mounts",
    )
    parser.add_argument(
        "--shared-skills",
        type=Path,
        default=None,
        help="trusted host shared skills directory (mounted read-only)",
    )
    parser.add_argument(
        "--project-agent-context",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="per-agent triples default on when context is configured; explicit opt-out for legacy hosts",
    )
    parser.add_argument(
        "--context-schema",
        default=None,
        help="restricted application schema; defaults to service scope or POTBOT_CONTEXT_SCHEMA",
    )
    parser.add_argument(
        "--without-context",
        action="store_true",
        help="explicit legacy migration mode; does not qualify MODEL.md integration",
    )
    args = parser.parse_args(argv)
    stage = "manifest-validation"
    try:
        paths = parse_manifest(args.manifest)
        manager = None
        if args.without_context:
            if any(
                (
                    args.context_principal_id,
                    args.context_parent,
                    args.context_schema,
                    args.project_agent_context,
                )
            ):
                raise InvalidInputError("Legacy mode conflicts with context configuration")
        else:
            stage = "context-bootstrap"
            from potbot.context.operator_bootstrap import default_context_manager

            manager = default_context_manager(
                paths,
                principal_id=args.context_principal_id,
                parent=args.context_parent,
                schema=args.context_schema,
                shared_skills=args.shared_skills,
            )
        stage = "operator-runtime"
        stopped = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            if sig is not None:
                signal.signal(sig, lambda _sig, _frame: stopped.set())
        run_operator(
            paths,
            stop=stopped,
            socket_path=args.socket_path,
            context_manager=manager,
            shared_skills=args.shared_skills,
            project_agent_context=args.project_agent_context,
            without_context=args.without_context,
        )
        print(json.dumps({"operator": "stopped", "workspace_id": str(paths.workspace_id)}))
        return 0
    except Exception as error:
        print(json.dumps(_failure_event(error, stage)), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
