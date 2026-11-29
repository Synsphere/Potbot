"""Compose installed local and remote Cog handlers for the existing job worker."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.controller.native_cog_dispatch import configured_native_cogs
from potbot.controller.remote_cog_dispatch import RemoteCogDispatcher, RemoteCogOperation
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.jobs import CogJobInput
from potbot.persistence.artifacts import ArtifactStore, LocalArtifactBackend
from potbot.syn_release.contracts import document, fields
from potbot.syn_release.remote_broker import NativeRouteProxy
from potbot.tools.native_remote_profile import NativeRemoteProfile, protected_bytes
from potbot.tools.native_workspace_executor import NativeOperation
from potbot.workspace_sandbox import load_workspace_sandbox


class ConfiguredCogHandlers:
    def __init__(self, dispatchers: list[Any]) -> None:
        self.dispatchers = dispatchers
        self.operations: dict[str, Any] = {}
        for dispatcher in dispatchers:
            if set(self.operations) & set(dispatcher.operations):
                raise ScopeDeniedError("Installed Cog handlers have ambiguous operation references")
            self.operations.update(dispatcher.operations)

    def selected(self, lease: Any) -> Any:
        request = CogJobInput.parse(lease.input)
        matches = [
            item
            for item in self.dispatchers
            if item.profile_hash == request.profile_sha256
            and request.operation_ref in item.operations
        ]
        if len(matches) != 1:
            raise ScopeDeniedError("The exact job has no unique installed local or remote handler")
        return matches[0]

    def eligibility(self, jobs: Any, actor: Any, lease: Any, *, check: Any) -> Any:
        return self.selected(lease).eligibility(jobs, actor, lease, check=check)

    def run(self, jobs: Any, actor: Any, lease: Any, abort: Any) -> Any:
        return self.selected(lease).run(jobs, actor, lease, abort)


@contextmanager
def configured_job_cogs(database: Any, actor: Any) -> Iterator[Any]:
    with configured_native_cogs(database, actor) as local:
        selected = os.environ.get("POTBOT_REMOTE_COG_CONFIG")
        if selected is None:
            yield local
            return
        configuration = fields(document(protected_bytes(Path(selected))), {"profile", "profiles"})
        if (
            configuration["profile"] != "potbot.remote-cog-cohort/1"
            or type(configuration["profiles"]) is not list
            or not 1 <= len(configuration["profiles"]) <= 12
            or len(set(configuration["profiles"])) != len(configuration["profiles"])
        ):
            raise ScopeDeniedError(
                "Remote Cog configuration requires distinct installed node profiles"
            )
        sandbox = load_workspace_sandbox(database, actor)
        artifacts = ArtifactStore(database, LocalArtifactBackend(sandbox.path("artifacts")))
        dispatchers: list[Any] = [local] if local is not None else []
        for path in configuration["profiles"]:
            profile = NativeRemoteProfile.read(Path(path))
            if profile.context != actor:
                raise ScopeDeniedError(
                    "The installed remote Cog profile belongs to another Home principal"
                )
            operations = []
            for item in profile.value["operations"]:
                if item["kind"] == "application":
                    # Manual GUI sessions retain their own original launch and
                    # cgroup; they are not short-lived typed Cog executions.
                    continue
                deployment = None
                if item["model_deployment"] is not None:
                    from potbot.controller.model_reasoning_results import deployment_from_content

                    deployment = deployment_from_content(item["model_deployment"])
                operations.append(
                    RemoteCogOperation(
                        item["operation_ref"],
                        item["input_type_ref"],
                        item["output_type_ref"],
                        NativeOperation(
                            **{**item["native"], "argv": tuple(item["native"]["argv"])}
                        ),
                        item["repository_sha256"],
                        deployment,
                    )
                )
            if not operations:
                continue
            proxy = NativeRouteProxy(profile)
            value = profile.value
            dispatchers.append(
                RemoteCogDispatcher(
                    route=proxy,
                    operations=tuple(operations),
                    profile_sha256=profile.sha256,
                    agents=frozenset(UUID(agent) for agent in value["agents"]),
                    actor=actor,
                    target_workspace_id=UUID(value["target_workspace_id"]),
                    target_node_id=UUID(value["node_id"]),
                    source_node_id=UUID(value["source_node_id"]),
                    grant=proxy.grant,
                    artifacts=artifacts,
                )
            )
        yield ConfiguredCogHandlers(dispatchers) if dispatchers else None
