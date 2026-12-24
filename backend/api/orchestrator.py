"""App-level orchestrator endpoints.

One persistent orchestrator chat sits above every Project. It lives in a reserved,
hidden Project whose only repository is a scratch Git repository under CODEPLANE_HOME,
reads all Projects and settings through the codeplane MCP tools, and delegates work
by starting jobs in Projects.
"""

from __future__ import annotations

import asyncio

import structlog
from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.api_schemas import (
    GlobalOrchestratorResponse,
    StartCoordinatorRequest,
    StartCoordinatorResponse,
)
from backend.models.domain import GLOBAL_PROJECT_ID
from backend.services.job.job_service import JobService
from backend.services.profiles.profile_service import ExecutionProfileService, ProfileNotFoundError
from backend.services.project.project_service import ProjectService
from backend.services.runtime import RuntimeService

log = structlog.get_logger()
router = APIRouter(tags=["orchestrator"], route_class=DishkaRoute)
_orchestrator_tasks: set[asyncio.Task[None]] = set()


@router.get("/settings/orchestrator", response_model=GlobalOrchestratorResponse)
async def get_global_orchestrator(jobs: FromDishka[JobService]) -> GlobalOrchestratorResponse:
    """Return the running app-level orchestrator, if any."""
    job = await jobs.get_active_coordinator(GLOBAL_PROJECT_ID)
    return GlobalOrchestratorResponse(job_id=job.id if job else None, project_id=GLOBAL_PROJECT_ID)


@router.post("/settings/orchestrator", response_model=StartCoordinatorResponse)
async def start_global_orchestrator(
    body: StartCoordinatorRequest,
    project_service: FromDishka[ProjectService],
    profiles: FromDishka[ExecutionProfileService],
    jobs: FromDishka[JobService],
    runtime_service: FromDishka[RuntimeService],
    session: FromDishka[AsyncSession],
) -> StartCoordinatorResponse:
    """Open the app-level orchestrator, starting one when none is running."""
    try:
        pin = await profiles.resolve(body.profile_id)
    except ProfileNotFoundError as exc:
        raise HTTPException(status_code=422, detail=f"Unknown execution profile {exc.args[0]!r}") from exc
    project = await project_service.ensure_global_project()
    await session.commit()
    summaries = await project_service.summary_all()
    try:
        job, existing = await jobs.start_global_coordinator(project, pin, body.prompt, summaries)
        if not existing:
            await session.commit()
    except IntegrityError:
        # A concurrent request started the orchestrator first; ux_jobs_active_coordinator
        # rejected this insert. Return the winner.
        await session.rollback()
        job, existing = await jobs.start_global_coordinator(project, pin, body.prompt, summaries)
        if not existing:
            raise
    if not existing:

        async def _setup_and_start() -> None:
            try:
                await runtime_service.setup_and_start(job)
            except Exception:
                log.error("global_orchestrator_setup_failed", job_id=job.id, exc_info=True)

        task = asyncio.create_task(_setup_and_start(), name=f"setup-{job.id}")
        _orchestrator_tasks.add(task)
        task.add_done_callback(_orchestrator_tasks.discard)
    return StartCoordinatorResponse(job_id=job.id, existing=existing)
