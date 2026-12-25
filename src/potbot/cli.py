"""Small, dependency-free entry point with explicit capability boundaries."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from potbot import __version__


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch commands without importing adapters for unrelated operations."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "remote-workspace":
        from potbot.api.remote_workspaces_cli import main as remote_workspace_main

        return remote_workspace_main(args[1:])

    if args and args[0] == "vision-benchmark":
        from potbot.evaluation.pixelcue_qualification import main as vision_main

        return vision_main(args[1:])

    if args and args[0] == "fixture":
        from potbot.evaluation.repository_fixture import main as fixture_main

        return fixture_main(args[1:])
    if args and args[0] == "db":
        from potbot.persistence.harness import main as database_main

        return database_main(args[1:])
    if args and args[0] == "admin":
        from potbot.persistence.admin_cli import main as admin_main

        return admin_main(args[1:])
    if args and args[0] == "task":
        from potbot.api.task_cli import main as task_main

        return task_main(args[1:])
    if args and args[0] == "worker":
        from potbot.persistence.worker_cli import main as worker_main

        return worker_main(args[1:])
    if args and args[0] == "embedding":
        from potbot.memory.embedding_cli import main as embedding_main

        return embedding_main(args[1:])
    if args and args[0] == "syn-operator":
        from potbot.syn_release.operator_cli import main as syn_operator_main

        return syn_operator_main(args[1:])
    if args and args[0] == "syn-agent":
        from potbot.syn_release.agent_cli import main as syn_agent_main

        return syn_agent_main(args[1:])
    if args and args[0] == "syn-release":
        from potbot.syn_release.cli import main as syn_release_main

        return syn_release_main(args[1:])
    if args and args[0] == "wsl-kernel":
        from potbot.wsl_kernel import main as wsl_kernel_main

        return wsl_kernel_main(args[1:])
    if args and args[0] == "syn":
        from potbot.semantics.cli import main as syn_main

        return syn_main(args[1:])
    if args and args[0] == "identity":
        from potbot.security.cli import main as identity_main

        return identity_main(args[1:])
    if args and args[0] == "execution":
        from potbot.tools.execution_cli import main as execution_main

        return execution_main(args[1:])
    if args and args[0] == "credentials":
        from potbot.credentials import main as credentials_main

        return credentials_main(args[1:])
    if args and args[0] == "operator":
        from potbot.tools.operator_cli import main as operator_main

        return operator_main(args[1:])
    if args and args[0] == "context":
        from potbot.context.cli import main as context_main

        return context_main(args[1:])
    if args and args[0] == "dependencies":
        from potbot.dependencies import main as dependencies_main

        return dependencies_main(args[1:])
    if args and args[0] == "patch":
        from potbot.tools.patch_cli import main as patch_main

        return patch_main(args[1:])
    if args and args[0] == "providers":
        from potbot.models.provider_cli import main as provider_main

        return provider_main(args[1:])
    if args and args[0] == "models":
        from potbot.models.cli import main as models_main

        return models_main(args[1:])
    if args and args[0] == "serve":
        from potbot.api.server_cli import main as server_main

        return server_main(args[1:])
    if args and args[0] == "service":
        from potbot.service import main as service_main

        return service_main(args[1:])
    if args and args[0] == "jobs":
        from potbot.api.jobs_cli import main as jobs_main

        return jobs_main(args[1:])

    if args and args[0] == "operations":
        from potbot.api.operations_cli import main as operations_main

        return operations_main(args[1:])
    if args and args[0] == "skills":
        from potbot.context.skills_cli import main as skills_main

        return skills_main(args[1:])
    if args and args[0] == "tool-acquisition":
        from potbot.tools.tool_acquisition_cli import main as acquisition_main

        return acquisition_main(args[1:])

    if args and args[0] == "discovery":
        from potbot.api.discovery_cli import main as discovery_main

        return discovery_main(args[1:])

    if args and args[0] == "mcp-discovery":
        from potbot.api.mcp_discovery_cli import main as mcp_discovery_main

        return mcp_discovery_main(args[1:])

    if args and args[0] == "mcp-qualification":
        from potbot.api.mcp_qualification_cli import main as mcp_qualification_main

        return mcp_qualification_main(args[1:])

    if args and args[0] == "task-discovery":
        from potbot.api.task_discovery_cli import main as task_discovery_main

        return task_discovery_main(args[1:])

    if args and args[0] == "task-execution":
        from potbot.api.task_execution_cli import main as task_execution_main

        return task_execution_main(args[1:])

    if args and args[0] == "research":
        from potbot.api.research_cli import main as research_main

        return research_main(args[1:])

    if args and args[0] == "atomic-graphs":
        from potbot.api.atomic_graphs_cli import main as atomic_graphs_main

        return atomic_graphs_main(args[1:])

    if args and args[0] == "reasoning":
        from potbot.api.routed_reasoning_cli import main as routed_reasoning_main

        return routed_reasoning_main(args[1:])
    if args and args[0] == "qualification-queue":
        from potbot.evaluation.qualification_queue import main as queue_main

        return queue_main(args[1:])
    if args and args[0] == "offline-qualifications":
        from potbot.evaluation.offline_model_qualifications import main as qualification_main

        return qualification_main(args[1:])
    if args and args[0] == "public-adapter-replay":
        from potbot.evaluation.public_adapter_replay import main as public_adapter_replay_main

        return public_adapter_replay_main(args[1:])
    if args and args[0] == "model-adapter-benchmark":
        from potbot.evaluation.model_adapter_benchmark import main as model_adapter_benchmark_main

        return model_adapter_benchmark_main(args[1:])
    if args and args[0] == "adjudicator-benchmark":
        from potbot.evaluation.adjudicator_benchmark import main as adjudicator_benchmark_main

        return adjudicator_benchmark_main(args[1:])
    if args and args[0] == "fork-portfolio":
        from potbot.evaluation.fork_portfolio import main as fork_portfolio_main

        return fork_portfolio_main(args[1:])
    if args and args[0] == "fork-benchmark":
        from potbot.evaluation.fork_benchmark import main as fork_benchmark_main

        return fork_benchmark_main(args[1:])
    if args and args[0] == "route-drift":
        from potbot.api.model_route_drift_cli import main as route_drift_main

        return route_drift_main(args[1:])

    parser = argparse.ArgumentParser(
        prog="potbot",
        description="Foundation for an evidence-driven, multi-model coding agent.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser(
        "providers", help="inspect and use operator-approved native provider routes"
    )
    commands.add_parser("info", help="show implemented capabilities as JSON")
    commands.add_parser("fixture", help="create, check, repair, and clean up real Git fixtures")
    commands.add_parser("db", help="manage isolated PostgreSQL integration-test schemas")
    commands.add_parser("admin", help="migrate and provision application workspaces")
    commands.add_parser(
        "remote-workspace", help="probe native host facts and review provisioning plans"
    )
    commands.add_parser("task", help="submit, inspect, revise, and control durable tasks")
    commands.add_parser("worker", help="run scoped outbox jobs and workflow revalidation")
    commands.add_parser("serve", help="serve the authenticated REST API, dashboard and job streams")
    commands.add_parser("jobs", help="inspect the durable queue and run hosted-model workers")
    commands.add_parser("operations", help="inspect, check, run and monitor scoped operations")
    commands.add_parser("skills", help="import, review, install and manage portable skill releases")
    commands.add_parser("discovery", help="discover, review and measure curated capabilities")
    commands.add_parser("mcp-discovery", help="review and reconcile installed MCP catalogues")
    commands.add_parser(
        "mcp-qualification", help="qualify MCP task cases and recover native receipts"
    )
    commands.add_parser("task-discovery", help="review task shortlists and refine with local Qwen")
    commands.add_parser("task-execution", help="execute and verify an exact discovery selection")
    commands.add_parser("research", help="run configured research and verify cited source evidence")
    commands.add_parser("atomic-graphs", help="inspect and run checked atomic DAG scheduling")
    commands.add_parser("reasoning", help="run and recover checked reasoning investigations")
    commands.add_parser(
        "qualification-queue", help="prepare and advance bounded qualification trials"
    )
    commands.add_parser(
        "offline-qualifications", help="inspect retained offline model qualifications"
    )
    commands.add_parser(
        "public-adapter-replay", help="compare raw and adapted frozen workflow cases"
    )
    commands.add_parser(
        "model-adapter-benchmark", help="compare explicit model I/O adapter contracts"
    )
    commands.add_parser(
        "adjudicator-benchmark", help="benchmark independent joining models at a fixed fork width"
    )
    commands.add_parser(
        "fork-portfolio", help="plan complementary model fork trials and show coverage"
    )
    commands.add_parser("fork-benchmark", help="benchmark matched concurrent composite models")
    commands.add_parser("route-drift", help="compare retained model-route evidence over time")
    commands.add_parser(
        "tool-acquisition", help="review, build, qualify and release executable tools"
    )
    commands.add_parser("service", help="install/start/stop the persistent user service")
    commands.add_parser("embedding", help="set up, index, and query local Qwen embeddings")
    commands.add_parser(
        "syn-release", help="verify and install independently pinned official Syn packages"
    )
    commands.add_parser(
        "wsl-kernel", help="download, verify or activate a signed WSL kernel bundle"
    )
    commands.add_parser(
        "syn-operator", help="provision a native operator host and supervise verified Syn"
    )
    commands.add_parser(
        "syn-agent", help="provision release-verified Syn Agents in native Linux/WSL sandboxes"
    )
    commands.add_parser("syn", help="import, resolve and search typed local SYN snapshots")
    commands.add_parser("identity", help="manage native signing and verify published Agent keys")
    commands.add_parser("execution", help="capture repositories and run qualified isolated tools")
    commands.add_parser("patch", help="run, resume and export the scripted verified patch workflow")
    commands.add_parser(
        "models", help="inspect model profiles, envelopes and pinned host readiness"
    )
    commands.add_parser(
        "dependencies", help="inspect and download verified local model dependencies"
    )
    commands.add_parser(
        "credentials", help="manage database, provider and API credentials in the native vault"
    )
    commands.add_parser("operator", help="run the S7 AI-history operator on a qualified host")
    commands.add_parser(
        "context", help="inspect, diff, and restore PostgreSQL MODEL/MEMORY history"
    )
    parsed = parser.parse_args(args)
    if parsed.command == "info":
        print(
            json.dumps(
                {
                    "package": "potbot",
                    "version": __version__,
                    "implementation_phase": 5,
                    "implementation_phase_status": "foundation",
                    "capabilities": [
                        "versioned_domain_contracts",
                        "real_git_fixtures",
                        "postgresql_vector_test_harness",
                        "reuse_discovery_policy",
                        "scoped_durable_tasks",
                        "immutable_evidence_and_artifacts",
                        "leased_outbox_workers",
                        "task_budget_ledger",
                        "model_deployment_and_invocation_records",
                        "local_standard_vector_embeddings",
                        "scoped_syn_references_and_exact_type_inventory",
                        "scoped_inherited_ember_contracts",
                        "public_agent_identity_and_hourly_signature_verification",
                        "native_local_identity_broker",
                        "named_embedding_spaces",
                        "immutable_repository_snapshots",
                        "fenced_candidate_workspaces",
                        "durable_execution_and_reconciliation",
                        "qualified_linux_process_isolation",
                        "versioned_semantic_registry_and_validation",
                        "semantic_task_and_context_pins",
                        "hard_supervised_local_embeddings",
                        "restartable_scripted_patch_pipeline",
                        "immutable_implementation_handoffs",
                        "baseline_and_exact_state_verification",
                        "retained_patch_verification_manifests",
                        "resumable_verified_dependency_downloads",
                        "native_credential_store_and_first_startup",
                        "uv_bootstrapped_platform_launchers",
                        "bounded_model_proposals_and_predicates",
                        "recipient_specific_context_rendering",
                        "durable_offline_inference_gateway",
                        "separate_bounded_response_repairs",
                        "model_coding_result_admission",
                        "default_model_profiles_and_offline_preflight",
                        "hosted_anthropic_openai_xai_gemini_evolink_adapters",
                        "operator_hosted_disclosure_and_rate_policy",
                        "durable_hosted_invocation_accounting",
                        "fenced_api_jobs_and_durable_progress",
                        "authenticated_rest_api_and_queue_dashboard",
                        "replayable_websocket_job_streams",
                    ],
                    "model_inference_available": True,
                    "model_downloads_required": False,
                    "embedding_model_download_required_for_local_encoding": True,
                    "live_coding_or_reasoning_inference_available": True,
                    "hosted_inference_requires_operator_policy_and_credentials": True,
                    "live_qualified_default_models": 0,
                    "automatic_reasoning_tree_available": False,
                    "scripted_patch_adapter_available": True,
                },
                sort_keys=True,
            )
        )
    else:
        parser.print_help()
    return 0
