"""One leased hosted-generation job at a time, with durable streamed progress."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from potbot.controller.jobs import JobService
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import DomainError, InvalidInputError, RevisionConflictError
from potbot.domain.jobs import CHECK_JOB, CODING_JOB, COG_JOB, JobLease, lease_duration
from potbot.models.hosted_gateway import HostedAdmissionError, HostedInferenceGateway
from potbot.persistence.database import DATABASE_INTERRUPTION_ERRORS
from potbot.queue_telemetry import QueueTelemetry
from potbot.vibeflow import notify_event

if TYPE_CHECKING:
    from potbot.controller.home_coding import HomeCoding
    from potbot.controller.native_cog_dispatch import NativeCogDispatcher


class HostedJobRunner:
    def __init__(
        self,
        jobs: JobService,
        gateway: HostedInferenceGateway,
        logger: Any | None = None,
        *,
        native_cogs: NativeCogDispatcher | None = None,
        coding: HomeCoding | None = None,
        operation_setup_token: Callable[[], str | None] | None = None,
        job_types: tuple[str, ...] | None = None,
        lease_seconds: float = 45,
    ) -> None:
        self.jobs, self.gateway, self.logger = jobs, gateway, logger
        self._telemetry = QueueTelemetry(
            logger if os.environ.get("POTBOT_QUEUE_TELEMETRY") == "1" else None
        )
        self.native_cogs = native_cogs
        self.coding = coding
        self.operation_setup_token = operation_setup_token
        self.job_types = job_types
        self.lease_seconds = lease_duration(lease_seconds)
        self._claim_kinds()

    def _claim_kinds(self) -> tuple[str, ...]:
        available: tuple[str, ...] = ("model.generate", CHECK_JOB)
        if self.coding is not None:
            available += (CODING_JOB,)
        if self.native_cogs is not None:
            available += (COG_JOB,)
        selected = available if self.job_types is None else self.job_types
        if (
            type(selected) is not tuple
            or not selected
            or any(not isinstance(kind, str) for kind in selected)
            or len(set(selected)) != len(selected)
            or any(kind not in available for kind in selected)
        ):
            raise InvalidInputError("Worker job types must select distinct configured handlers.")
        return selected

    def _finish(
        self, context: WorkspaceContext, lease: JobLease, state: str, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            result = self.jobs.finish(context, lease, state, **kwargs)
            self._telemetry.finished(result)
            notice = "job." + state
            if lease.job_type == CODING_JOB:
                stage = (kwargs.get("result") or {}).get("finish_reason")
                if state == "succeeded" and stage in ("review", "question", "paused"):
                    notice = "coding." + stage
                elif state == "failed" and stage in ("stale_source", "exhausted"):
                    notice = "coding." + stage
            notify_event(notice)
            if self.logger:
                self.logger.emit("job.finished", run_id=str(lease.job_id), state=state)
            return result
        except RevisionConflictError:
            return self.jobs.inspect(context, lease.job_id)

    def _heartbeat(
        self,
        context: WorkspaceContext,
        lease: JobLease,
        stopped: threading.Event,
        abort: threading.Event,
    ) -> None:
        confirmed_until = lease.lease_until
        renewal = time.monotonic() + 10
        delayed = False
        while not stopped.wait(1):
            if datetime.now(UTC) >= confirmed_until:
                abort.set()
                return
            try:
                if self.jobs.cancelled(context, lease):
                    abort.set()
                if time.monotonic() >= renewal and not stopped.is_set():
                    confirmed_until = self.jobs.renew(
                        context, lease, lease_seconds=self.lease_seconds
                    )
                    renewal = time.monotonic() + 10
            except DATABASE_INTERRUPTION_ERRORS:
                # A failed heartbeat is not evidence that the current generation
                # has expired. The renewal itself still checks the database fence.
                renewal = 0
                if not delayed and self.logger:
                    self.logger.emit("job.heartbeat_delayed", run_id=str(lease.job_id))
                delayed = True
            except Exception:
                abort.set()
                return
            else:
                if delayed and self.logger:
                    self.logger.emit("job.heartbeat_resumed", run_id=str(lease.job_id))
                delayed = False

    def run_once(self, context: WorkspaceContext, worker_id: str) -> dict[str, Any] | None:
        lease = self.jobs.claim(
            context, worker_id, kinds=self._claim_kinds(), lease_seconds=self.lease_seconds
        )
        if lease is None:
            return None
        with self._telemetry.job(context, getattr(lease, "generation", 0)):
            return self._execute(context, lease)

    def _execute(self, context: WorkspaceContext, lease: JobLease) -> dict[str, Any]:
        stopped, abort = threading.Event(), threading.Event()
        if self.logger:
            self.logger.emit(
                "job.claimed", run_id=str(lease.job_id), models=len(lease.selected_models)
            )

        monitor = threading.Thread(
            target=self._heartbeat,
            args=(context, lease, stopped, abort),
            name="potbot-job-heartbeat",
            daemon=True,
        )
        monitor.start()
        try:
            from potbot.controller.operation_checks import runner_checks

            if lease.job_type == CODING_JOB and self.coding is not None:
                result = self.coding.execute(context, lease, abort)
                if abort.is_set() or self.jobs.cancelled(context, lease):
                    from potbot.domain.errors import OperationCancelledError

                    raise OperationCancelledError("The active coding workspace or task changed")
                if result["finish_reason"] in {"stale_source", "exhausted"}:
                    return self._finish(
                        context,
                        lease,
                        "failed",
                        result=result,
                        error_code="state_mismatch"
                        if result["finish_reason"] == "stale_source"
                        else "budget_exhausted",
                    )
                return self._finish(context, lease, "succeeded", result=result)
            if lease.job_type == CHECK_JOB:
                report = runner_checks(self).evaluate(context, lease)
                if abort.is_set() or self.jobs.cancelled(context, lease):
                    from potbot.domain.errors import OperationCancelledError

                    raise OperationCancelledError("Operation check cancelled before publication.")
                return self._finish(context, lease, "succeeded", result={"operation_check": report})
            runner_checks(self).revalidate(context, lease)
            if lease.job_type == COG_JOB and self.native_cogs is not None:
                result = self.native_cogs.run(self.jobs, context, lease, abort)
                return self._finish(context, lease, "succeeded", result=result)
            return self._run(context, lease, abort)
        except RevisionConflictError:
            # A lost/expired generation is already terminal or owned elsewhere.
            return self.jobs.inspect(context, lease.job_id)
        except DomainError as error:
            current = self.jobs.inspect(context, lease.job_id)
            state = "indeterminate" if current["dispatched_at"] is not None else "failed"
            if (
                error.code.value == "cancelled"
                and (current["dispatched_at"] is None or lease.job_type == CODING_JOB)
                and current["cancellation_requested"]
            ):
                state = "cancelled"
            return self._finish(context, lease, state, error_code=error.code.value)
        except Exception:
            current = self.jobs.inspect(context, lease.job_id)
            state = "indeterminate" if current["dispatched_at"] is not None else "failed"
            return self._finish(context, lease, state, error_code="internal_error")
        finally:
            stopped.set()
            # Give the last coding heartbeat time to release its database
            # connection on slow disks, with a bound for a stalled database.
            monitor.join(timeout=30 if lease.job_type == CODING_JOB else 1)

    def _run(
        self, context: WorkspaceContext, lease: JobLease, abort: threading.Event
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        totals: dict[str, int] = {}
        completed = 0
        state, error_code = "succeeded", None
        accounting = "conservative_estimate"
        ordinal = -1
        generation_in_progress = False
        flush: Callable[[], None] | None = None
        try:
            for ordinal, selection in enumerate(lease.selected_models):
                flush = None
                if abort.is_set() or self.jobs.cancelled(context, lease):
                    if self.jobs.inspect(context, lease.job_id)["cancellation_requested"]:
                        state, error_code = "cancelled", "cancelled"
                    else:
                        state, error_code = "indeterminate", "indeterminate"
                    break
                self.jobs.progress(
                    context, lease, "generating", ordinal, len(lease.selected_models)
                )
                if self.logger:
                    self.logger.emit(
                        "model.start",
                        run_id=str(lease.job_id),
                        provider=selection["provider"],
                        model=selection["model"],
                        ordinal=ordinal,
                    )
                buffered = ""
                emitted_at = time.monotonic()

                def emit(
                    text: str, *, final: bool = False, selected: dict[str, str] = selection
                ) -> None:
                    nonlocal buffered, emitted_at
                    buffered += text
                    if self.logger and text:
                        self.logger.emit(
                            "model.delta",
                            run_id=str(lease.job_id),
                            model=selected["model"],
                            bytes=len(text.encode()),
                            content=text,
                        )
                    if (
                        not final
                        and len(buffered.encode()) < 1024
                        and time.monotonic() - emitted_at < 0.1
                    ):
                        return
                    while buffered:
                        # UTF-8 characters fit the queue's 64 KiB delta bound.
                        chunk, buffered = buffered[:8192], buffered[8192:]
                        self.jobs.output(
                            context,
                            lease,
                            chunk,
                            provider=selected["provider"],
                            model=selected["model"],
                            role=selected["role"],
                        )
                    emitted_at = time.monotonic()

                flush = partial(emit, "", final=True)
                generation_in_progress = True
                result = self.gateway.generate(
                    context, lease, ordinal, on_delta=emit, cancelled=abort.is_set
                )
                generation_in_progress = False
                # Retain known accounting before publishing the final output
                # buffer or progress; either database write can itself fail.
                results.append(result)
                if result.get("accounted_amounts"):
                    for dimension, amount in result["accounted_amounts"].items():
                        totals[dimension] = totals.get(dimension, 0) + amount
                if result["status"] == "completed" and result["finish_reason"] == "stop":
                    completed += 1
                if result["accounting"] == "pending_reconciliation":
                    accounting = "pending_reconciliation"
                flush()
                flush = None
                if result["status"] == "indeterminate":
                    state, error_code = "indeterminate", "indeterminate"
                    break
                if result["status"] == "rejected":
                    state, error_code = "failed", result.get("error_code") or "model_unavailable"
                    if (
                        error_code == "cancelled"
                        and self.jobs.inspect(context, lease.job_id)["cancellation_requested"]
                    ):
                        state = "cancelled"
                    break
                if result["finish_reason"] != "stop":
                    state, error_code = (
                        "failed",
                        "provider_refused"
                        if result["finish_reason"] == "refusal"
                        else "model_unavailable",
                    )
                    break
                self.jobs.progress(
                    context, lease, "model_completed", completed, len(lease.selected_models)
                )
        except HostedAdmissionError as error:
            # This ordinal was never admitted. Earlier successful calls retain
            # their receipts, model count and accounted usage.
            state, error_code = "failed", error.code.value
        except Exception as error:
            state = "indeterminate"
            error_code = error.code.value if isinstance(error, DomainError) else "internal_error"
            if generation_in_progress:
                # Persistence failures during generation cannot establish that
                # the remote request was unsent or that usage was settled.
                accounting = "pending_reconciliation"
            if flush is not None:
                try:
                    flush()
                except Exception:
                    pass
            if ordinal >= 0:
                try:
                    invocation = self.gateway.inspect(
                        context, self.gateway.operation_id(context, lease, ordinal)
                    )
                except Exception:
                    pass
                else:
                    if invocation["id"] not in {value["invocation_id"] for value in results}:
                        results.append({"invocation_id": invocation["id"]})
        metadata: dict[str, Any] = {
            "invocation_ids": [value["invocation_id"] for value in results],
            "completed_models": completed,
            "accounting": accounting,
            "usage": totals,
        }
        return self._finish(context, lease, state, result=metadata, error_code=error_code)
