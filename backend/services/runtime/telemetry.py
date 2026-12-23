"""Telemetry and artifact persistence extracted from RuntimeService.

This module handles:
- Initializing telemetry rows for new jobs
- Finalizing telemetry at job completion (cost attribution, statistical analysis)
- Storing post-completion artifacts (telemetry report, plan, approvals, logs)
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog
from sqlalchemy.exc import DBAPIError

from backend.models.domain import JobState
from backend.models.events import EventKind, new_event
from backend.models.schemas.base import ExecutionPhase

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.services.adapters.agent_adapter import AgentAdapterInterface
    from backend.services.events.event_bus import EventBus
    from backend.services.job.job_service import JobService
    from backend.services.trail import TrailService

log = structlog.get_logger()


class RuntimeTelemetry:
    """Encapsulates telemetry initialization, finalization, and artifact storage."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        make_job_service: Callable[[AsyncSession], JobService],
        resolve_adapter: Callable[[str], AgentAdapterInterface],
        trail_service: TrailService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._event_bus = event_bus
        self._make_job_service = make_job_service
        self._resolve_adapter = resolve_adapter
        self._trail_service = trail_service

    def set_trail_service(self, svc: TrailService) -> None:
        self._trail_service = svc

    async def init_telemetry_row(self, job_id: str, config: object) -> None:
        """Create the initial telemetry summary row for a job."""
        from backend.models.domain import SessionConfig

        assert isinstance(config, SessionConfig)
        try:
            from backend.persistence.database import serialized_write

            async with serialized_write(self._session_factory) as session:
                from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository

                repo_path = ""
                branch_name = ""
                sdk_name = ""
                try:
                    svc = self._make_job_service(session)
                    job_for_tel = await svc.get_job(job_id)
                    if job_for_tel is not None:
                        repo_path = job_for_tel.repo or ""
                        branch_name = job_for_tel.branch or ""
                        sdk_name = job_for_tel.sdk or ""
                except DBAPIError:
                    log.warning("telemetry_init_job_lookup_failed", job_id=job_id, exc_info=True)
                await TelemetrySummaryRepository(session).init_job(
                    job_id,
                    sdk=sdk_name or "unknown",
                    model=config.model or "",
                    repo=repo_path,
                    branch=branch_name,
                    session_kind=config.session_kind,
                )
        except (Exception, BaseException):
            log.warning("telemetry_init_failed", job_id=job_id, exc_info=True)

    async def finalize_job_telemetry(self, job_id: str, wall_start: float, config: object) -> None:
        """Finalize telemetry row, run cost attribution, store artifacts."""
        import time as _time

        from backend.models.domain import SessionConfig
        from backend.services.analytics import telemetry as tel
        from backend.services.tools.parsing_utils import best_effort

        assert isinstance(config, SessionConfig)
        tel.end_job_span(job_id)

        # Emit finalization phase
        async with best_effort(log, "execution_phase_event", job_id=job_id):
            self._resolve_adapter(config.sdk).set_execution_phase(job_id, ExecutionPhase.finalization)
            await self._event_bus.publish(
                new_event(
                    session_id=job_id,
                    timestamp=datetime.now(UTC),
                    kind=EventKind.execution_phase_changed,
                    payload={"phase": ExecutionPhase.finalization},
                )
            )

        # Finalize the summary row with terminal status and duration.
        try:
            from backend.persistence.database import serialized_write

            async with serialized_write(self._session_factory) as session:
                from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository

                _TELEMETRY_STATUS: dict[JobState, str] = {  # noqa: N806
                    JobState.failed: "failed",
                    JobState.canceled: "cancelled",
                    JobState.completed: "completed",
                }
                status = "review"
                async with best_effort(log, "telemetry_finalize_status_lookup", job_id=job_id):
                    svc = self._make_job_service(session)
                    job_final = await svc.get_job(job_id)
                    if job_final is not None:
                        status = _TELEMETRY_STATUS.get(job_final.state, "review")
                duration = int((_time.monotonic() - wall_start) * 1000)

                await TelemetrySummaryRepository(session).finalize(
                    job_id,
                    status=status,
                    duration_ms=duration,
                )

            # Run post-job cost attribution pipeline
            async with best_effort(log, "cost_attribution", level="warning", job_id=job_id):  # noqa: SIM117
                async with serialized_write(self._session_factory) as session:
                    from backend.services.analytics.cost_attribution import compute_attribution

                    await compute_attribution(session, job_id, session_factory=self._session_factory)

            # Run post-job latency attribution pipeline
            async with best_effort(log, "latency_attribution", level="warning", job_id=job_id):  # noqa: SIM117
                async with serialized_write(self._session_factory) as session:
                    from backend.services.analytics.latency_attribution import compute_latency_attribution

                    await compute_latency_attribution(session, job_id)

            # Run statistical analysis (fire-and-forget, non-blocking)
            async with best_effort(log, "statistical_analysis", job_id=job_id):  # noqa: SIM117
                async with serialized_write(self._session_factory) as session:
                    from backend.services.analytics.statistical_analysis import run_analysis

                    await run_analysis(session)

            # Signal clients that final telemetry is available
            await self._event_bus.publish(
                new_event(
                    session_id=job_id,
                    timestamp=datetime.now(UTC),
                    kind=EventKind.telemetry_updated,
                    payload={"job_id": job_id},
                )
            )
        except DBAPIError:
            log.warning("telemetry_finalize_failed", job_id=job_id, exc_info=True)

    async def store_post_completion_artifacts(self, job_id: str) -> None:
        """Persist telemetry, plan, approval, and log artifacts from durable rows."""
        async with self._session_factory() as session:
            svc = self._make_job_service(session)
            job = await svc.get_job(job_id)
        if job is None:
            raise RuntimeError(f"Cannot collect durable artifacts for missing job {job_id}")
        slug = (job.worktree_name or job.title or "").strip()

        from backend.persistence.database import serialized_write

        async with serialized_write(self._session_factory) as session:
            from backend.persistence.artifact_repo import ArtifactRepository
            from backend.persistence.decision_repo import DecisionRepository
            from backend.persistence.event_repo import EventRepository
            from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository
            from backend.services.artifacts.artifact_service import ArtifactService

            artifact_svc = ArtifactService(ArtifactRepository(session))
            event_repo = EventRepository(session)

            summary = await TelemetrySummaryRepository(session).get(job_id)
            if summary is not None:
                await artifact_svc.store_telemetry_report(job_id, dict(summary), slug=slug)

            plan_events = await event_repo.list_all_by_job(job_id, [EventKind.plan_step_updated])
            latest_steps: dict[str, dict[str, object]] = {}
            for event in plan_events:
                payload = dict(event.payload)
                step_id = str(payload.get("plan_step_id") or "")
                if step_id:
                    latest_steps[step_id] = payload
            if latest_steps:
                await artifact_svc.store_agent_plan(job_id, list(latest_steps.values()), slug=slug)

            approvals = await DecisionRepository(session).list_for_job(job_id)
            if approvals:
                approval_dicts = [
                    {
                        "id": a.id,
                        "description": a.description,
                        "proposed_action": a.proposed_action,
                        "requested_at": a.requested_at.isoformat(),
                        "resolved_at": a.resolved_at.isoformat() if a.resolved_at else None,
                        "resolution": a.resolution,
                    }
                    for a in approvals
                ]
                await artifact_svc.store_approval_history(job_id, approval_dicts, slug=slug)

            log_events = await event_repo.list_all_by_job(job_id, [EventKind.log_line_emitted])
            if log_events:
                log_records = [
                    {
                        **dict(event.payload),
                        "sequence": event.metadata.sequence,
                        "timestamp": event.payload.get("timestamp", event.timestamp),
                    }
                    for event in log_events
                ]
                await artifact_svc.store_log_artifact(job_id, log_records, slug=slug)
