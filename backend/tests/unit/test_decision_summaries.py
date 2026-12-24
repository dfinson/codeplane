import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.models.domain import Decision, DecisionKind
from backend.models.events import EventKind, new_event
from backend.models.execution_contracts import ExecutionContractPin
from backend.persistence.decision_repo import DecisionRepository
from backend.services.action_policy.assessment import AssessmentService
from backend.services.adapters.agent_adapter import CompletionResult, UtilityCompletionError
from backend.services.events.decision_summaries import DecisionSummarizer, summary_prompt
from backend.tests.unit.test_execution_contracts import _contract
from backend.tests.unit.test_title_refinement import _host, _wait_for
from backend.tests.unit.test_title_refinement import file_sessions as file_sessions

_SUMMARY = "Run pytest in the api package to check the failing import, which policy holds for approval."


def _proposed() -> str:
    return json.dumps(
        {
            "kind": "policy_action",
            "decision_id": "d",
            "binding_sha256": "a" * 64,
            "reason_text": "Shell commands need approval in this project",
            "fields": {
                "command": "uv run pytest tests/api",
                "arguments": json.dumps({"cwd": "/repo", "timeout": 60}),
            },
        }
    )


async def _decision(session_factory, **overrides) -> Decision:
    fields = {
        "id": str(uuid.uuid4()),
        "job_id": "job-1",
        "description": "Run a shell command",
        "proposed_action": _proposed(),
        "requested_at": datetime.now(UTC),
        **overrides,
    }
    decision = Decision(**fields)
    async with session_factory() as session:
        await DecisionRepository(session).create(decision)
        await session.commit()
    return decision


def _pin():
    return {
        "job-1": ExecutionContractPin(job_id="job-1", admission_id="run", budget_id="job-1", contract=_contract("test"))
    }


async def _stored(session_factory, decision_id):
    async with session_factory() as session:
        return await DecisionRepository(session).get(decision_id)


def _requested(decision: Decision, **payload):
    return new_event(decision.job_id, EventKind.approval_requested, {"approval_id": decision.id, **payload})


async def test_request_is_summarized_once_persisted_and_streamed(file_sessions):
    provider = SimpleNamespace(
        complete=AsyncMock(return_value=CompletionResult(text=json.dumps({"summary": _SUMMARY}), model="m"))
    )
    host = _host(file_sessions, provider, _pin())
    published = []

    async def collect(event):
        published.append(event)

    host._event_bus.subscribe(collect)
    assessments = AssessmentService()
    summarizer = DecisionSummarizer(host, assessments)
    summarizer.start()
    try:
        decision = await _decision(file_sessions)
        await summarizer.observe(_requested(decision))

        async def summarized():
            return (await _stored(file_sessions, decision.id)).summary is not None

        await _wait_for(summarized)
        assert (await _stored(file_sessions, decision.id)).summary == _SUMMARY
        events = [e for e in published if e.kind == EventKind.approval_summarized]
        assert [e.payload for e in events] == [{"approval_id": decision.id, "summary": _SUMMARY, "stop_reason": None}]
        await summarizer.observe(_requested(decision))
        await summarizer._queue.join()
        assert provider.complete.await_count == 1
    finally:
        await summarizer.close()
        await assessments.shutdown()


_TRIGGER = {
    "policy_version": "v1",
    "rule": "cp_usd_ceiling",
    "conditions": [
        {"condition": "job_spend_at_ceiling", "verified_usd": "5.10", "ceiling_usd": "5.00", "preset": "supervised"}
    ],
}
_STOP_REASON = "This job has already spent $5.10, which reaches its $5.00 spending ceiling."


async def test_policy_trigger_is_explained_by_the_sidecar_and_persisted(file_sessions):
    reply = json.dumps({"summary": _SUMMARY, "stop_reason": _STOP_REASON})
    provider = SimpleNamespace(complete=AsyncMock(return_value=CompletionResult(text=reply, model="m")))
    host = _host(file_sessions, provider, _pin())
    published = []

    async def collect(event):
        published.append(event)

    host._event_bus.subscribe(collect)
    assessments = AssessmentService()
    summarizer = DecisionSummarizer(host, assessments)
    summarizer.start()
    try:
        record = {**json.loads(_proposed()), "trigger": _TRIGGER}
        decision = await _decision(file_sessions, proposed_action=json.dumps(record))
        await summarizer.observe(_requested(decision))

        async def summarized():
            return (await _stored(file_sessions, decision.id)).summary is not None

        await _wait_for(summarized)
        stored = await _stored(file_sessions, decision.id)
        assert stored.stop_reason == _STOP_REASON
        prompt = provider.complete.await_args.kwargs.get("prompt") or provider.complete.await_args.args[0]
        assert "job_spend_at_ceiling" in str(prompt)
        events = [e for e in published if e.kind == EventKind.approval_summarized]
        assert events[0].payload["stop_reason"] == _STOP_REASON
    finally:
        await summarizer.close()
        await assessments.shutdown()


async def test_trigger_reply_without_stop_reason_is_rejected(file_sessions):
    provider = SimpleNamespace(
        complete=AsyncMock(return_value=CompletionResult(text=json.dumps({"summary": _SUMMARY}), model="m"))
    )
    host = _host(file_sessions, provider, _pin())
    assessments = AssessmentService()
    summarizer = DecisionSummarizer(host, assessments)
    summarizer._retry_delays = (0, 0, 0)
    summarizer.start()
    try:
        record = {**json.loads(_proposed()), "trigger": _TRIGGER}
        decision = await _decision(file_sessions, proposed_action=json.dumps(record))
        await summarizer.observe(_requested(decision))
        await summarizer._queue.join()
        stored = await _stored(file_sessions, decision.id)
        assert stored.summary is None and stored.stop_reason is None
    finally:
        await summarizer.close()
        await assessments.shutdown()


async def test_summary_stays_absent_when_every_attempt_fails(file_sessions):
    provider = SimpleNamespace(complete=AsyncMock(side_effect=UtilityCompletionError("down")))
    host = _host(file_sessions, provider, _pin())
    assessments = AssessmentService()
    summarizer = DecisionSummarizer(host, assessments)
    summarizer._retry_delays = (0, 0, 0)
    summarizer.start()
    try:
        decision = await _decision(file_sessions)
        await summarizer.observe(_requested(decision))
        await summarizer._queue.join()
        assert provider.complete.await_count == 4
        assert (await _stored(file_sessions, decision.id)).summary is None
    finally:
        await summarizer.close()
        await assessments.shutdown()


async def test_backfill_summarizes_pending_unsummarized_requests_only(file_sessions):
    pending = await _decision(file_sessions)
    await _decision(file_sessions, summary="Already explained to the operator.")
    await _decision(file_sessions, kind=DecisionKind.question, question="Which branch?")
    provider = SimpleNamespace(
        complete=AsyncMock(return_value=CompletionResult(text=json.dumps({"summary": _SUMMARY}), model="m"))
    )
    host = _host(file_sessions, provider, _pin())
    assessments = AssessmentService()
    summarizer = DecisionSummarizer(host, assessments)
    summarizer.start()
    try:

        async def summarized():
            return (await _stored(file_sessions, pending.id)).summary is not None

        await _wait_for(summarized)
        await summarizer._queue.join()
        assert provider.complete.await_count == 1
    finally:
        await summarizer.close()
        await assessments.shutdown()


async def test_batch_managed_requests_are_left_to_the_batch_card(file_sessions):
    host = _host(file_sessions, SimpleNamespace(complete=AsyncMock()), _pin())
    summarizer = DecisionSummarizer(host, AssessmentService())
    decision = await _decision(file_sessions)
    await summarizer.observe(_requested(decision, batch_managed=True))
    assert summarizer._queue.empty()


@pytest.mark.parametrize("size", [10, 20_000])
async def test_prompt_keeps_the_action_and_fits_the_budget(file_sessions, size):
    decision = Decision(
        id="d",
        job_id="job-1",
        description="Run a shell command",
        proposed_action=json.dumps(
            {
                "kind": "policy_action",
                "binding_sha256": "a" * 64,
                "reason_text": "Shell commands need approval",
                "trigger": {"rule": "cp_shell", "conditions": [{"condition": "shell_command"}]},
                "fields": {"command": "x" * size, "arguments": json.dumps({"cwd": "/repo"})},
            }
        ),
        requested_at=datetime.now(UTC),
    )
    prompt = summary_prompt(decision)
    assert len(prompt.encode()) <= 3800
    body = json.loads(prompt)
    assert body["arguments"] == {"cwd": "/repo"}
    assert body["policy_trigger"]["conditions"] == [{"condition": "shell_command"}]
    assert "policy_reason" not in body
    assert "a" * 64 not in prompt
