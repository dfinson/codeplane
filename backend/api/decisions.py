"""Decision resolution and operator message endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog
from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.api_schemas import (
    DecisionListResponse,
    DecisionResponse,
    ResolveBatchRequest,
    ResolveBatchResponse,
    ResolveDecisionRequest,
    SendMessageRequest,
    SendMessageResponse,
    TrustJobResponse,
)
from backend.models.domain import DecisionCategory, DecisionKind
from backend.services.auth.principals import LOCAL_API_PRINCIPAL, has_human_session, human_principal
from backend.services.job.decision_service import DecisionService
from backend.services.recipe.recipe_service import RecipeService
from backend.services.runtime import RuntimeService
from backend.services.task_execution_service import parse_spawn_action
from backend.services.tracker_write_service import TrackerWriteService

if TYPE_CHECKING:
    from backend.models.domain import Decision

router = APIRouter(tags=["decisions"], route_class=DishkaRoute)
log = structlog.get_logger()


def _to_response(decision: Decision) -> DecisionResponse:
    return DecisionResponse.from_domain(decision)


@router.get("/jobs/{job_id}/decisions", response_model=DecisionListResponse)
async def list_decisions(
    job_id: str,
    decision_service: FromDishka[DecisionService],
) -> DecisionListResponse:
    """List all decisions for a job."""
    decisions = await decision_service.list_for_job(job_id)
    return DecisionListResponse(items=[_to_response(d) for d in decisions])


@router.post("/decisions/{decision_id}/resolve", response_model=DecisionResponse)
async def resolve_decision(
    decision_id: str,
    body: ResolveDecisionRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    decision_service: FromDishka[DecisionService],
    recipe_service: FromDishka[RecipeService],
    runtime_service: FromDishka[RuntimeService],
    session: FromDishka[AsyncSession],
    tracker_write_service: FromDishka[TrackerWriteService],
) -> DecisionResponse:
    """Approve or reject a pending decision.

    Story 5.4 (AC #1): when an approval created for a gated chain's dependent
    spawn (a version 1 ``spawn_task`` JSON ``proposed_action``) is
    approved, the deferred spawn is performed here and the new job is started.
    Rejection (AC #3) needs no extra handling — the TaskLink simply keeps
    ``job_id = None``, and a later dependency-satisfying event creates a fresh,
    independent approval on its own.
    """
    existing = await decision_service.get(decision_id)
    is_human = has_human_session(request)
    if existing is not None and existing.category == DecisionCategory.authorization and not is_human:
        raise HTTPException(status_code=403, detail="Authorization decisions require a human UI session")
    # A question's answer is delivered to the agent as an operator message.
    if existing is not None and existing.kind == DecisionKind.question and not is_human:
        raise HTTPException(status_code=403, detail="Agent questions require a human UI session")
    decision = await decision_service.resolve(
        decision_id,
        body.resolution,
        notes=body.notes,
        resolved_by=human_principal(request) if is_human else LOCAL_API_PRINCIPAL,
        channel="web" if is_human else "api",
    )

    tracker_write_service.notify_approval_resolved(decision)
    response = _to_response(decision)
    response.delivery_error = await runtime_service.deliver_question_answer(decision)
    # The decision is already persisted; spawn failures must not mask it.
    spawn_action = parse_spawn_action(decision.proposed_action)
    if decision.resolution == "approved" and spawn_action is not None:
        task_link_id = spawn_action["taskLinkId"]
        try:
            job = await recipe_service.spawn_approved_task_link(task_link_id, parent_job_id=decision.job_id)
            if job is not None:
                await session.commit()
        except Exception as exc:
            log.exception("approval_task_spawn_failed", decision_id=decision.id)
            await session.rollback()
            response.spawn_error = f"Approval recorded but task spawn failed: {exc}"
            return response
        if job is not None:
            response.spawned_job_id = job.id
            background_tasks.add_task(runtime_service.setup_and_start, job)

    return response


@router.post("/jobs/{job_id}/decisions/trust", response_model=TrustJobResponse)
async def trust_job(
    job_id: str,
    request: Request,
    decision_service: FromDishka[DecisionService],
    runtime_service: FromDishka[RuntimeService],
) -> TrustJobResponse:
    """Trust a job session — auto-approve all current and future permission requests."""
    if not has_human_session(request):
        raise HTTPException(status_code=403, detail="Trusting a session requires a human UI session")
    count = await decision_service.trust_job(job_id)
    await runtime_service.trust_job_policy(job_id)
    return TrustJobResponse(resolved=count)


@router.post("/jobs/{job_id}/messages", response_model=SendMessageResponse)
async def send_message(
    job_id: str,
    body: SendMessageRequest,
    runtime_service: FromDishka[RuntimeService],
) -> SendMessageResponse:
    """Inject an operator message into a running job's agent session."""
    from datetime import UTC, datetime

    from backend.services.completers.copilot_steer import NativeDeliveryError

    try:
        sent = await runtime_service.send_operator_message(job_id, body.content)
    except NativeDeliveryError as exc:
        raise HTTPException(
            status_code=503,
            detail={"reason": "delivery_unknown" if exc.uncertain else "delivery_failed", "message": str(exc)},
        ) from exc
    if not sent:
        raise HTTPException(
            status_code=409,
            detail="Job is not running and could not be auto-resumed",
        )
    return SendMessageResponse(
        seq=0,
        timestamp=datetime.now(UTC),
    )


@router.post("/jobs/{job_id}/batches/resolve", response_model=ResolveBatchResponse)
async def resolve_batch(
    job_id: str,
    body: ResolveBatchRequest,
    request: Request,
    runtime_service: FromDishka[RuntimeService],
) -> ResolveBatchResponse:
    """Resolve a pending action policy batch for a job."""
    if not has_human_session(request):
        raise HTTPException(status_code=403, detail="Resolving approvals requires a human UI session")
    resolved = await runtime_service.resolve_policy_batch(
        job_id=job_id,
        batch_id=body.batch_id,
        resolution=body.resolution,
        approved_ids=body.approved_ids,
        trust_grant_id=body.trust_grant_id,
    )
    if not resolved:
        raise HTTPException(
            status_code=404,
            detail="Batch not found or already resolved",
        )
    return ResolveBatchResponse(resolved=True)
