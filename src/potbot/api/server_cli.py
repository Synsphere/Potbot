"""Run the scoped REST API, dashboard and WebSocket service independently of workers."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from potbot.api.jobs_cli import add_scope_arguments, database_context, hosted_gateway

if TYPE_CHECKING:
    from fastapi import FastAPI


def _origins(args: argparse.Namespace) -> tuple[str, ...]:
    from potbot.domain.errors import InvalidInputError

    if not 1 <= args.port <= 65535:
        raise InvalidInputError("The listener port must be between 1 and 65535.")
    if args.host == "localhost":
        loopback = True
    else:
        try:
            loopback = ipaddress.ip_address(args.host).is_loopback
        except ValueError:
            raise InvalidInputError("Use a literal bind IP address or localhost.") from None
    if args.allowed_origin:
        return tuple(dict.fromkeys(args.allowed_origin))
    if not loopback:
        raise InvalidInputError(
            "A non-loopback listener requires explicit allowed browser origins."
        )
    host = f"[{args.host}]" if ":" in args.host else args.host
    return tuple(
        dict.fromkeys(
            (
                f"http://{host}:{args.port}",
                f"http://127.0.0.1:{args.port}",
                f"http://localhost:{args.port}",
            )
        )
    )


def application(args: argparse.Namespace) -> FastAPI:
    """Build explicit service dependencies; construction never starts a worker."""
    from potbot.api.automatic_routing import AutomaticRouting
    from potbot.api.jobs_cli import protected_values
    from potbot.api.observability import EventLogger
    from potbot.api.openai_compat import OpenAICompatibility
    from potbot.api.server import ServerSettings, create_app
    from potbot.api.tasks import DevelopmentBearerAuth
    from potbot.controller.execution_events import ExecutionEventService
    from potbot.controller.jobs import JobService
    from potbot.controller.reasoning_budget import ReasoningBudgetJournal
    from potbot.controller.reasoning_investigation import ReasoningInvestigator
    from potbot.controller.reasoning_runtime import PostgresReasoningStore, PostgresSteeringInbox
    from potbot.controller.tasks import TaskService
    from potbot.models.hosted_catalog import HostedModelDirectory
    from potbot.models.hosted_policy import HostedPolicy
    from potbot.service_credentials import ServiceCredentials

    settings = ServerSettings(allowed_origins=_origins(args))
    policy = HostedPolicy.read(args.provider_policy)
    database, context = database_context(args)
    with database.transaction(context):
        pass
    credentials = ServiceCredentials()
    token = credentials.resolve("secret://api/access-token")
    authenticate = DevelopmentBearerAuth({token: context})
    directory = HostedModelDirectory(database, policy, credentials)
    automatic = AutomaticRouting(directory, context, args.provider_policy)
    select = automatic.select if automatic.settings.enabled else None
    gateway = hosted_gateway(database, policy, credentials)
    events = EventLogger(
        log_path=args.log_file,
        log_content=args.log_content,
        protected_values=protected_values(database, credentials, policy)
        if args.log_content
        else (),
    )
    state_store = PostgresReasoningStore(database) if args.reasoning_mode == "tree" else None
    budget_journal = ReasoningBudgetJournal(database, policy) if state_store is not None else None
    browser_gateway_factory = None
    grant_path = os.environ.pop("POTBOT_HOME_BROWSER_GRANT_PATH", None)
    if grant_path is not None:
        from potbot.controller.home_browser_evidence import HomeBrowserGrantLoader
        from potbot.domain.errors import InvalidInputError
        from potbot.persistence.artifacts import ArtifactStore, LocalArtifactBackend

        if state_store is None or args.host not in {"localhost", "127.0.0.1", "::1"}:
            raise InvalidInputError("Home browser grant requires the local durable reasoning API")
        artifact_root = getattr(args, "home_browser_artifact_root", None)
        if artifact_root is None:
            raise InvalidInputError(
                "Home browser evidence requires its configured ArtifactStore root"
            )
        browser_gateway_factory = HomeBrowserGrantLoader(
            path=Path(grant_path),
            actor=context,
            database=database,
            artifacts=ArtifactStore(database, LocalArtifactBackend(artifact_root)),
            reasoning_root=args.reasoning_root,
            service_token=os.environ.pop("POTBOT_HOME_XPRA_TOKEN", ""),
            public_test_policy=policy
            if automatic.settings.enabled and automatic.settings.specialized_routing
            else None,
        )
    investigator = (
        ReasoningInvestigator(
            root=args.reasoning_root,
            state_store=state_store,
            steering_inbox=PostgresSteeringInbox(database),
            max_rounds=args.reasoning_rounds,
            budget_journal=budget_journal,
            gateway_factory=browser_gateway_factory,
        )
        if args.reasoning_mode == "tree"
        else None
    )
    from potbot.controller.home_creator_route import CreatorNativeRuntime, HomeCreatorRoute

    # Explicit trusted host configuration only. Construction loads no model.
    creator_runtime: CreatorNativeRuntime | None = None
    config = getattr(args, "home_creator_native_config", None)
    allow_memory_pressure = getattr(args, "allow_qwen_dragon_memory_pressure", False)
    if allow_memory_pressure and config is None:
        from potbot.domain.errors import InvalidInputError

        raise InvalidInputError(
            "Dragon Qwen memory pressure requires explicit native configuration"
        )
    if config is not None:
        from potbot.domain.errors import InvalidInputError
        from potbot.models.frontend_owner_pin import FrontendOwnerResolver
        from potbot.models.home_native_runtime import ManagedCreatorNativeRuntime
        from potbot.models.native_owner_session import NativeOwnerConfig

        if os.name != "nt" or args.host not in {"localhost", "127.0.0.1", "::1"}:
            raise InvalidInputError("Creator native runtime requires a Windows local host")
        creator_runtime = ManagedCreatorNativeRuntime(
            NativeOwnerConfig.read(config),
            context,
            FrontendOwnerResolver.from_environment(),
            allow_qwen_dragon_memory_pressure=allow_memory_pressure,
        )

    public_home_dispatch = None
    research_home_loader = None
    research_workbench = None
    if (
        investigator is not None
        and automatic.settings.enabled
        and automatic.settings.specialized_routing
        and args.host in {"localhost", "127.0.0.1", "::1"}
    ):
        from potbot.controller.public_home_research import PublicResearchGrantLoader
        from potbot.controller.public_home_test_dispatch import ScopedPublicHomeDispatcher
        from potbot.controller.research_workbench import ResearchWorkbench

        research_workbench = ResearchWorkbench(database)
        research_home_loader = PublicResearchGrantLoader(
            args.reasoning_root.resolve()
            / "public-research-grants"
            / str(context.workspace_id)
            / "grant.json",
            context,
            policy,
            research_workbench,
        )
        public_home_dispatch = ScopedPublicHomeDispatcher(
            automatic, investigator, events, research_gateway_factory=research_home_loader
        )
    compatibility = OpenAICompatibility(
        directory.catalog,
        policy,
        credentials,
        log=events,
        reasoning_investigator=investigator,
        home_creator_route=HomeCreatorRoute(creator_runtime),
        select=select,
        specialized_routing=automatic.settings.specialized_routing,
        select_forks=automatic.select_forks if automatic.forks else None,
        public_home_dispatch=public_home_dispatch,
    )
    events.emit(
        "server.ready",
        host=args.host,
        port=args.port,
        content_logging=args.log_content,
        compatibility_api=True,
    )
    from potbot.tools.worker_telemetry import OperatorTelemetryReader

    audit_root = os.environ.get("POTBOT_OPERATOR_AUDIT_ROOT")
    monitor_reader = OperatorTelemetryReader(Path(audit_root)) if audit_root else None
    gallery_fields = (
        "browser_gallery_index",
        "browser_artifact_root",
        "browser_rootfs",
        "browser_home",
        "browser_model_staging",
        "browser_shared_tools",
    )
    configured = tuple(getattr(args, field, None) for field in gallery_fields)
    browser_gallery = None
    if any(path is not None for path in configured):
        from potbot.domain.errors import InvalidInputError
        from potbot.persistence.artifacts import ArtifactStore, LocalArtifactBackend
        from potbot.tools.browser_gallery import BrowserEvidenceGallery

        if any(path is None for path in configured):
            raise InvalidInputError("Browser gallery needs all six explicit operator paths")
        index, artifact_root, rootfs, home, staging, tools = configured
        assert isinstance(index, Path) and isinstance(artifact_root, Path)
        assert isinstance(rootfs, Path) and isinstance(home, Path)
        assert isinstance(staging, Path) and isinstance(tools, Path)
        browser_gallery = BrowserEvidenceGallery(
            index,
            ArtifactStore(database, LocalArtifactBackend(artifact_root)),
            forbidden_roots=(rootfs, home, staging, tools, artifact_root),
        )
    oauth_registration = getattr(args, "mcp_oauth_registration", None)
    mcp_oauth = None
    if oauth_registration is not None:
        from potbot.api.hosted_mcp_oauth import read_mcp_oauth_registration
        from potbot.domain.errors import InvalidInputError

        if args.host not in {"localhost", "127.0.0.1", "::1"}:
            raise InvalidInputError("Hosted MCP OAuth requires loopback behind its HTTPS proxy")
        mcp_oauth = read_mcp_oauth_registration(oauth_registration, context, credentials)
    app = create_app(
        task_service=TaskService(database),
        job_service=JobService(database),
        authenticate=authenticate,
        model_catalog=automatic.catalog,
        discover_models=directory.discover,
        invocation_reader=gateway.inspect,
        invocation_list_reader=gateway.list_for_job,
        execution_events=ExecutionEventService(database),
        openai_compat=compatibility,
        reasoning_store=state_store,
        reasoning_budget=budget_journal,
        worker_telemetry_reader=monitor_reader,
        browser_gallery=browser_gallery,
        settings=settings,
        mcp_oauth=mcp_oauth,
    )
    from potbot.api.ui_api_setup import register_api_setup_routes
    from potbot.api.ui_atomic_graphs import register_atomic_graph_routes
    from potbot.api.ui_context import register_context_routes
    from potbot.api.ui_discovery import register_discovery_routes
    from potbot.api.ui_mcp_discovery import register_mcp_discovery_routes
    from potbot.api.ui_mcp_qualification import register_mcp_qualification_routes
    from potbot.api.ui_operation_workbench import register_operation_workbench_routes
    from potbot.api.ui_operations import register_operation_routes
    from potbot.api.ui_operator_s13 import register_operator_routes
    from potbot.api.ui_research import register_research_routes
    from potbot.api.ui_resources import register_ui_routes
    from potbot.api.ui_settings import register_settings_routes
    from potbot.api.ui_skills import register_skill_acquisition_routes
    from potbot.api.ui_task_discovery import register_task_discovery_routes
    from potbot.api.ui_task_execution import register_task_execution_routes
    from potbot.api.ui_tool_acquisitions import register_tool_acquisition_routes
    from potbot.tools.local_inventory import InventoryProfile

    register_ui_routes(app, database, authenticate, settings.allowed_origins)
    register_operator_routes(
        app, database, authenticate, settings.allowed_origins, context.workspace_id
    )
    register_context_routes(
        app, database, authenticate, settings.allowed_origins, context.workspace_id
    )
    register_operation_routes(
        app, database, authenticate, settings.allowed_origins, context.workspace_id
    )
    setup_authorizer = None
    # The separate setup-token capability is resolved at request time. Ordinary
    # workspace bearers can never mutate the host's credential vault alone.
    # The setup bridge is only enabled on an operator loopback listener.
    if args.host == "localhost" or args.host in {"127.0.0.1", "::1"}:
        register_api_setup_routes(
            app,
            database,
            authenticate,
            settings.allowed_origins,
            credentials,
            changed=automatic.invalidate,
            discover=directory.discover,
            compatible_services=policy.compatible_services,
        )
        from potbot.api.ui_api_setup import ApiSetupCredentials
        from potbot.api.ui_checked_reasoning import register_checked_reasoning_routes
        from potbot.api.ui_coding import register_coding_routes
        from potbot.api.ui_tool_upgrades import register_tool_upgrade_routes
        from potbot.controller.home_coding import HomeCoding

        register_coding_routes(
            app,
            HomeCoding(database, policy, select=select),
            authenticate,
            settings.allowed_origins,
            context.workspace_id,
        )

        setup_authorizer = ApiSetupCredentials(credentials).authorize_setup
        if browser_gateway_factory is not None:
            from potbot.api.ui_home_browser import register_home_browser_setup

            register_home_browser_setup(
                app,
                browser_gateway_factory,
                authenticate,
                setup_authorizer,
                settings.allowed_origins,
            )
        register_checked_reasoning_routes(
            app,
            database,
            authenticate,
            settings.allowed_origins,
            context.workspace_id,
            setup_authorizer,
            qualify=automatic.select
            if automatic.settings.specialized_routing and automatic.settings.enabled
            else None,
        )
        register_tool_upgrade_routes(
            app,
            database,
            authenticate,
            settings.allowed_origins,
            setup_authorizer,
        )
    inventory_path = getattr(args, "inventory_profile", None)
    inventory = (
        InventoryProfile.read(inventory_path, context.workspace_id) if inventory_path else None
    )
    register_settings_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
        inventory,
    )
    register_operation_workbench_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_skill_acquisition_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_tool_acquisition_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_discovery_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_mcp_discovery_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_mcp_qualification_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_task_discovery_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_task_execution_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_atomic_graph_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
    )
    register_research_routes(
        app,
        database,
        authenticate,
        settings.allowed_origins,
        context.workspace_id,
        setup_authorizer,
        service=research_workbench,
        home_research_loader=research_home_loader,
    )
    if automatic.settings.enabled:
        automatic.install(app)
    return app


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot serve", description=__doc__)
    add_scope_arguments(parser)
    parser.add_argument("--provider-policy", required=True, type=Path)
    parser.add_argument(
        "--home-creator-native-config",
        type=Path,
        help="explicit Windows native owner configuration for exact bundled Home V5",
    )
    parser.add_argument(
        "--inventory-profile", type=Path, help="native operator-selected project inventory roots"
    )
    parser.add_argument(
        "--mcp-oauth-registration",
        type=Path,
        help="operator registration for the hosted MCP OAuth callback",
    )
    parser.add_argument(
        "--allow-qwen-dragon-memory-pressure",
        action="store_true",
        help="explicit exact Dragon Qwen desktop-only allocation attempt despite conservative memory floors",
    )
    parser.add_argument("--host", default="127.0.0.1", help="literal bind IP, default loopback")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--allowed-origin", action="append", default=[], help="exact browser origin; repeatable"
    )
    parser.add_argument(
        "--log-file", type=Path, default=None, help="rotating structured event log path"
    )
    parser.add_argument(
        "--reasoning-mode",
        choices=("tree", "fixed"),
        default="tree",
        help="tree enables R3/R4; fixed retains the earlier three-pass model",
    )
    parser.add_argument(
        "--reasoning-rounds",
        type=int,
        default=2,
        help="bounded evidence-guided reasoning rounds (1-4)",
    )
    parser.add_argument(
        "--reasoning-root",
        type=Path,
        default=Path(".potbot/reasoning"),
        help="trusted private run snapshot directory (single writer)",
    )
    parser.add_argument(
        "--browser-gallery-index",
        type=Path,
        help="private derived SQLite browser index; requires all browser path flags",
    )
    parser.add_argument(
        "--browser-artifact-root", type=Path, help="exact existing ArtifactStore local backend root"
    )
    parser.add_argument(
        "--home-browser-artifact-root",
        type=Path,
        help="trusted existing ArtifactStore root for authorized Home browser Cogs",
    )
    parser.add_argument("--browser-rootfs", type=Path, help="qualified sandbox rootfs")
    parser.add_argument("--browser-home", type=Path, help="workspace persistent home")
    parser.add_argument("--browser-model-staging", type=Path, help="workspace model staging root")
    parser.add_argument("--browser-shared-tools", type=Path, help="shared tool root")
    parser.add_argument(
        "--log-content",
        action="store_true",
        help="opt in to redacted prompt/response logging (sensitive)",
    )
    args = parser.parse_args(argv)

    from potbot.api.wire import error_response
    from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError

    try:
        import uvicorn

        app = application(args)
        from potbot.vibeflow import start_vibeflow

        start_vibeflow()
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            ws_max_size=65536,
            ws_max_queue=16,
            timeout_keep_alive=5,
            proxy_headers=False,
            access_log=False,
        )
        return 0
    except KeyboardInterrupt:
        return 0
    except ImportError:
        response = error_response(
            CapabilityUnavailableError("Install the web/provider/database extras.")
        )
    except (OSError, ValueError, TypeError):
        response = error_response(InvalidInputError("The HTTP service configuration is invalid."))
    except Exception as error:
        response = error_response(error)
    print(json.dumps(response.body, sort_keys=True), flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
