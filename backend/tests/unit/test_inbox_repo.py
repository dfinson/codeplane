"""Tests for InboxRepository: which rows need the operator, and project scoping."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from structlog.testing import capture_logs

from backend.models.db import (
    Base,
    DecisionRow,
    JobRow,
    ProjectRow,
    RecipeDefinitionRow,
    RecipeRevisionRow,
    RecipeRunRow,
    TrackerOperationRow,
)
from backend.models.domain import RESTART_MANUAL_RECOVERY_REASON, RESTART_PLAN_APPROVAL_LOST_REASON
from backend.persistence import inbox_repo
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.inbox_repo import InboxRepository

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as sess:
        for pid in ("p1", "p2"):
            sess.add(ProjectRow(id=pid, name=pid.upper(), repo_paths="[]", created_at=NOW, updated_at=NOW))
        await sess.flush()
        yield sess
    await engine.dispose()


def _job(job_id: str, project_id: str = "p1", **fields: Any) -> JobRow:
    defaults: dict[str, Any] = {
        "repo": "/r",
        "prompt": "p",
        "state": "running",
        "base_ref": "main",
        "title": job_id,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return JobRow(id=job_id, project_id=project_id, **{**defaults, **fields})


def _decision(decision_id: str, job_id: str, project_id: str = "p1", **fields: Any) -> DecisionRow:
    return DecisionRow(
        id=decision_id,
        job_id=job_id,
        project_id=project_id,
        description="Run migration?",
        requested_at=NOW,
        requested_by="agent",
        **fields,
    )


def _delivery(op_id: str, state: str, project_id: str = "p1", **fields: Any) -> TrackerOperationRow:
    return TrackerOperationRow(
        id=op_id,
        source_key=op_id,
        project_id=project_id,
        project_ref=project_id,
        job_ref="j",
        tracker_link_ref="t",
        provider="github",
        base_url="https://github.com",
        external_ref="o/r#1",
        credential_id_ref="c",
        ticket_ref="o/r#1",
        action="comment",
        target_kind="comment",
        value="done",
        state=state,
        created_at=NOW,
        updated_at=NOW,
        **fields,
    )


async def _kinds(session: AsyncSession, project_id: str | None = None) -> dict[str, str]:
    return {item.id: item.kind for item in await InboxRepository(session).items(project_id)}


@pytest.mark.asyncio
async def test_open_decisions_only(session: AsyncSession) -> None:
    session.add(_job("j1", role="coordinator", worktree_path="/w/j1"))
    await session.flush()
    session.add_all(
        [
            _decision("d-open", "j1", alternatives='["a","b"]'),
            _decision("d-done", "j1", resolution="approved", resolved_at=NOW),
        ]
    )
    await session.flush()

    items = await InboxRepository(session).items(None)

    assert [i.id for i in items] == ["decision:d-open"]
    assert items[0].alternatives == ["a", "b"]
    assert items[0].from_coordinator is True
    assert items[0].worktree_path == "/w/j1"


@pytest.mark.asyncio
async def test_failed_vs_interrupted_and_archived_excluded(session: AsyncSession) -> None:
    session.add_all(
        [
            _job("j-fail", state="failed", failure_reason="tests broke"),
            _job("j-word", state="failed", failure_reason="Agent could not interrupt the dev server restart loop"),
            _job("j-int", state="failed", failure_reason=RESTART_MANUAL_RECOVERY_REASON),
            _job("j-plan", state="failed", failure_reason=RESTART_PLAN_APPROVAL_LOST_REASON),
            _job("j-arch", state="failed", archived_at=NOW),
            _job("j-ok", state="completed"),
        ]
    )
    await session.flush()

    assert await _kinds(session) == {
        "job:j-fail": "failed",
        "job:j-word": "failed",
        "job:j-int": "interrupted",
        "job:j-plan": "interrupted",
    }
    details = {i.id: i.detail for i in await InboxRepository(session).items(None)}
    # The stored text says to re-run, but the inbox offers Resume, which continues the same job.
    assert details["job:j-plan"] == (
        "Interrupted by a server restart while its plan awaited approval. Resume it to continue."
    )
    assert details["job:j-fail"] == "tests broke"


@pytest.mark.asyncio
async def test_pr_attention_kinds(session: AsyncSession) -> None:
    pr = {"pr_url": "https://github.com/o/r/pull/1", "pr_state": "OPEN", "state": "completed"}
    session.add_all(
        [
            _job("j-checks", **pr, pr_checks="failure", pr_review_decision="CHANGES_REQUESTED"),
            _job("j-changes", **pr, pr_checks="success", pr_review_decision="CHANGES_REQUESTED"),
            _job("j-review", **pr, pr_review_decision="REVIEW_REQUIRED"),
            _job("j-green", **pr, pr_checks="success", pr_review_decision="APPROVED"),
            _job("j-merged", **{**pr, "pr_state": "MERGED"}, pr_checks="failure"),
        ]
    )
    await session.flush()

    assert await _kinds(session) == {
        "pr:j-checks": "checks_failed",
        "pr:j-changes": "review_finding",
        "pr:j-review": "pr_attention",
    }


@pytest.mark.asyncio
async def test_tracker_deliveries_skip_those_already_shown_as_decisions(session: AsyncSession) -> None:
    session.add(_job("j1"))
    await session.flush()
    session.add(_decision("d1", "j1"))
    await session.flush()
    session.add_all(
        [
            _delivery("op-failed", "failed", error_detail="403"),
            _delivery("op-uncertain", "uncertain"),
            _delivery("op-approval", "awaiting_approval"),
            _delivery("op-approval-decided", "awaiting_approval", decision_id="d1"),
            _delivery("op-applied", "applied"),
        ]
    )
    await session.flush()

    kinds = await _kinds(session)

    assert {k for k, v in kinds.items() if v == "tracker_delivery"} == {
        "delivery:op-failed",
        "delivery:op-uncertain",
        "delivery:op-approval",
    }
    assert kinds["decision:d1"] == "decision"


@pytest.mark.asyncio
async def test_project_scope(session: AsyncSession) -> None:
    session.add_all([_job("a", "p1", state="failed"), _job("b", "p2", state="failed")])
    session.add_all([_delivery("op1", "failed", "p1"), _delivery("op2", "failed", "p2")])
    await session.flush()

    assert set(await _kinds(session, "p2")) == {"job:b", "delivery:op2"}
    assert len(await _kinds(session)) == 4


@pytest.mark.asyncio
async def test_truncated_source_is_logged(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inbox_repo, "_LIMIT", 2)
    session.add_all([_job(f"j{i}", state="failed", failure_reason="x") for i in range(3)])
    await session.flush()

    with capture_logs() as logs:
        kinds = await _kinds(session)

    assert len(kinds) == 2
    assert [entry["source"] for entry in logs if entry["event"] == "inbox_source_truncated"] == ["failed"]


@pytest.mark.asyncio
async def test_decision_keeps_why_separate_from_proposed_action(session: AsyncSession) -> None:
    session.add(_job("j1"))
    await session.flush()
    session.add_all(
        [
            _decision("d-both", "j1", proposed_action="rm -rf cache", why="Stale build output"),
            _decision("d-why", "j1", why="Needs a product call"),
        ]
    )
    await session.flush()

    items = {i.id: i for i in await InboxRepository(session).items(None)}

    assert items["decision:d-both"].why == "Stale build output"
    assert items["decision:d-both"].detail != "Stale build output"
    # Without a proposed action the reason stays in `why` instead of posing as the action.
    assert items["decision:d-why"].detail is None
    assert items["decision:d-why"].why == "Needs a product call"


@pytest.mark.asyncio
async def test_resume_offered_only_for_managed_jobs_not_superseded(session: AsyncSession) -> None:
    lost = {"state": "failed", "failure_reason": RESTART_MANUAL_RECOVERY_REASON}
    session.add_all(
        [
            _job("j-managed", **lost),
            _job("j-cli", **lost, source="copilot_cli"),
            _job("j-old-orch", "p1", **lost, role="coordinator"),
            _job("j-new-orch", "p1", role="coordinator"),
            _job("j-lone-orch", "p2", **lost, role="coordinator"),
            _job("j-recipe", **lost),
        ]
    )
    await session.flush()
    session.add(RecipeDefinitionRow(id="def", definition_json="{}", version=1, created_at=NOW, updated_at=NOW))
    await session.flush()
    session.add(
        RecipeRevisionRow(
            id="rev",
            definition_id="def",
            revision=1,
            definition_json="{}",
            blocks_json="[]",
            checksum="0" * 64,
            published_at=NOW,
        )
    )
    await session.flush()
    session.add(
        RecipeRunRow(
            id="run",
            job_id="j-recipe",
            start_request_key="k",
            revision_id="rev",
            snapshot_json="{}",
            snapshot_checksum="0" * 64,
            inputs_json="{}",
            state="failed",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    await session.flush()

    resumable = {i.id: i.resumable for i in await InboxRepository(session).items(None) if i.kind == "interrupted"}

    assert resumable == {
        "job:j-managed": True,
        "job:j-cli": False,
        "job:j-old-orch": False,
        "job:j-lone-orch": True,
        "job:j-recipe": False,
    }
