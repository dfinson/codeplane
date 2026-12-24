import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.config import CPLConfig
from backend.models.domain import AgentSDK
from backend.models.events import EventKind, new_event
from backend.models.execution_contracts import ExecutionContractPin
from backend.models.session_event import EventMetadata
from backend.persistence.credential_repo import CredentialRepository
from backend.persistence.event_repo import EventRepository
from backend.services.action_policy.assessment import AssessmentService
from backend.services.adapters.adapter_registry import AdapterRegistry
from backend.services.adapters.agent_adapter import CompletionResult
from backend.services.adapters.completion_context import CompletionContext, current_completion_context
from backend.services.copilot_adapter import CopilotAdapter
from backend.services.events.activity_projection import ActivityProjection
from backend.services.events.event_bus import EventBus
from backend.services.events.title_refinement import TitleRefinement, _Request, _Title
from backend.tests.unit.test_decision_service import session_factory as session_factory
from backend.tests.unit.test_execution_contracts import _contract
from backend.tests.unit.test_inference_account import accounts as accounts


@pytest.fixture
async def file_sessions(tmp_path):
    # The titler reads while events are persisted. Concurrent sessions must not share the
    # single physical transaction of an in-memory database, so these tests use a file.
    from backend.tests.unit.test_decision_service import approval_database

    async with approval_database(f"sqlite+aiosqlite:///{tmp_path / 'data.db'}") as factory:
        yield factory


async def test_title_deletion_during_registered_receipt_preserves_worker(accounts, monkeypatch):
    config = CPLConfig()
    config.runtime.utility_sdk = "claude"
    config.runtime.copilot_only = False
    registry = AdapterRegistry(session_factory=accounts, config=config)
    copilot = CopilotAdapter(session_factory=accounts)
    registry._adapters[AgentSDK.copilot] = copilot
    original_complete = copilot.complete
    original_record = registry.record_utility_receipt
    delegated = []

    async def complete(*args, **kwargs):
        job_id = current_completion_context().job_id
        delegated.append(job_id)
        if job_id == "job-a":
            return await original_complete(*args, **kwargs)
        return CompletionResult(text='{"title":"Inspect native execution ownership"}', model="test-model")

    async def record(operation_id, phase, context, payload):
        receipt_id = await original_record(operation_id, phase, context, payload)
        if phase == "requested" and context.job_id == "job-a":
            async with accounts() as session:
                await CredentialRepository(session).delete("a")
                await session.commit()
        return receipt_id

    monkeypatch.setattr(copilot, "complete", complete)
    monkeypatch.setattr(registry, "record_utility_receipt", record)
    client_factory = MagicMock(side_effect=AssertionError("Deleted credentials must not start native inference"))
    monkeypatch.setattr("backend.services.copilot_adapter._adapter.create_copilot_client", client_factory)
    host = SimpleNamespace(
        _event_bus=EventBus(),
        _session_factory=accounts,
        _adapter_registry=registry,
        _config=config,
        execution_epoch="epoch",
    )
    assessments = AssessmentService()
    titles = TitleRefinement(host, assessments)
    titles.start()
    try:
        for job_id in ("job-a", "job-b"):
            pin = ExecutionContractPin(job_id=job_id, admission_id="run", budget_id=job_id, contract=_contract("test"))
            event = new_event(job_id, EventKind.turn_summary, {"activity_id": "activity"})
            titles._queue.put_nowait(_Request(event, pin, "Title this activity"))
        await asyncio.wait_for(titles._queue.join(), 5)
        assert delegated == ["job-a", "job-b"]
        assert not titles._task.done()
        client_factory.assert_not_called()
        async with accounts() as session:
            for job_id, expected_titles in (("job-a", 0), ("job-b", 1)):
                records = await EventRepository(session).list_after(0, job_id=job_id)
                assert sum(record.event.kind == EventKind.turn_summary for record in records) == expected_titles
    finally:
        await titles.close()
        await assessments.shutdown()


async def test_title_account_deletion_fails_closed_and_worker_processes_next_account(accounts):
    observed = []

    async def complete(*args, **kwargs):
        observed.append(current_completion_context())
        return CompletionResult(text='{"title":"Inspect native execution ownership"}', model="test-model")

    copilot = SimpleNamespace(complete=AsyncMock(side_effect=complete))
    claude = SimpleNamespace(complete=AsyncMock())
    registry = MagicMock()
    registry.get_completion_provider.side_effect = lambda sdk: copilot if sdk == "copilot" else claude
    config = CPLConfig()
    config.runtime.utility_sdk = "claude"
    config.runtime.copilot_only = False
    host = SimpleNamespace(
        _event_bus=EventBus(),
        _session_factory=accounts,
        _adapter_registry=registry,
        _config=config,
        execution_epoch="epoch",
    )
    assessments = AssessmentService()
    titles = TitleRefinement(host, assessments)
    titles.start()

    def request(job_id):
        pin = ExecutionContractPin(job_id=job_id, admission_id="run", budget_id=job_id, contract=_contract("test"))
        return _Request(
            new_event(job_id, EventKind.turn_summary, {"activity_id": "activity"}), pin, "Title this activity"
        )

    try:
        titles._queue.put_nowait(request("job-a"))
        await asyncio.wait_for(titles._queue.join(), 5)
        async with accounts() as session:
            await CredentialRepository(session).delete("a")
            await session.commit()
        titles._queue.put_nowait(request("job-a"))
        titles._queue.put_nowait(request("job-b"))
        await asyncio.wait_for(titles._queue.join(), 5)
        assert [context.job_id for context in observed] == ["job-a", "job-b"]
        assert all(
            context.role == "title" and context.response_schema == _Title.model_json_schema() for context in observed
        )
        claude.complete.assert_not_awaited()
        assert not titles._task.done()
        async with accounts() as session:
            for job_id in ("job-a", "job-b"):
                records = await EventRepository(session).list_after(0, job_id=job_id)
                records = [record for record in records if record.event.kind == EventKind.turn_summary]
                assert len(records) == 1
                assert records[0].event.payload["activity_label"] == "Inspect native execution ownership"
    finally:
        await titles.close()
        await assessments.shutdown()


@pytest.mark.parametrize(
    "text,refined",
    [
        ('{"title":"Inspect worker cancellation ownership"}', True),
        ('{"title":"one"}', False),
        (json.dumps({"title": "Inspect " + "x" * 80 + " now"}), False),
        ('{"title":"Inspect worker cancellation ownership","extra":true}', False),
        ('```json\n{"title":"Inspect worker cancellation ownership"}\n```', False),
    ],
)
async def test_title_claim_is_once_and_uses_only_closed_activity_context(session_factory, text, refined):
    events = EventBus()
    contexts: list[CompletionContext] = []

    async def complete(*args: object, **kwargs: object) -> CompletionResult:
        contexts.append(current_completion_context())
        return CompletionResult(text=text, model="claude-test")

    provider = SimpleNamespace(complete=AsyncMock(side_effect=complete))
    registry = MagicMock()
    registry.get_completion_provider.return_value = provider
    pin = ExecutionContractPin(job_id="job-1", admission_id="run", budget_id="job-1", contract=_contract("test"))
    host = SimpleNamespace(
        _event_bus=events,
        _session_factory=session_factory,
        _adapter_registry=registry,
        _config=CPLConfig(),
        _recipe_contract_pins={},
        _job_contract_pins={"job-1": pin},
        execution_epoch="epoch",
    )
    assessments = AssessmentService()
    titles = TitleRefinement(host, assessments)
    projection = ActivityProjection(events)
    titles.start()
    metadata = EventMetadata(execution_epoch="epoch")
    try:
        for event in (
            new_event("job-1", EventKind.message_user, {"content": "Inspect worker cancellation"}, metadata=metadata),
            new_event("job-1", EventKind.message_assistant, {"content": "Review ownership guards"}, metadata=metadata),
            new_event("job-1", EventKind.tool_call_completed, {"result": "PRIVATE_TOOL_RESULT"}, metadata=metadata),
            new_event("job-1", EventKind.message_user, {"content": "New unrelated instruction"}, metadata=metadata),
        ):
            await events.publish(event)
            await projection.push(event)
        await asyncio.wait_for(titles._queue.join(), timeout=2)
        provider.complete.assert_awaited_once()
        call = provider.complete.call_args
        assert json.loads(call.args[0])["snippets"] == [
            "Inspect worker cancellation",
            "Review ownership guards",
        ]
        assert call.kwargs["excluded_tools"] == ["*"]
        assert contexts[0].response_schema == _Title.model_json_schema()
        async with session_factory() as session:
            records = [row.event for row in await EventRepository(session).list_after(0, job_id="job-1")]
        assert len([record for record in records if record.kind == "activity.title.claimed"]) == 1
        updates = [record for record in records if record.kind == EventKind.turn_summary]
        assert bool(updates) is refined
        if refined:
            assert updates[0].payload["activity_label"] == "Inspect worker cancellation ownership"
        await titles.close()
        restarted = TitleRefinement(host, assessments)
        # A durable claim remains consumed even after failure or process replacement.
        close = new_event(
            "job-1",
            EventKind.turn_summary,
            {"activity_status": "done", "activity_id": records[0].payload["activity_id"]},
            metadata=metadata,
        )
        await restarted.observe(close)
        assert restarted._queue.empty()
        provider.complete.assert_awaited_once()
    finally:
        await titles.close()
        await assessments.shutdown()


async def test_plan_labelled_activity_is_not_retitled(session_factory):
    provider = SimpleNamespace(complete=AsyncMock())
    registry = MagicMock()
    registry.get_completion_provider.return_value = provider
    pin = ExecutionContractPin(job_id="job-1", admission_id="run", budget_id="job-1", contract=_contract("test"))
    host = SimpleNamespace(
        _event_bus=EventBus(),
        _session_factory=session_factory,
        _adapter_registry=registry,
        _config=CPLConfig(),
        _recipe_contract_pins={},
        _job_contract_pins={"job-1": pin},
        execution_epoch="epoch",
    )
    assessments = AssessmentService()
    titles = TitleRefinement(host, assessments)
    try:
        close = new_event(
            "job-1",
            EventKind.turn_summary,
            {"activity_status": "done", "activity_id": "a-1", "label_source": "plan"},
            metadata=EventMetadata(execution_epoch="epoch"),
        )
        await titles.observe(close)
        assert titles._queue.empty()
        async with session_factory() as session:
            records = await EventRepository(session).list_after(0, job_id="job-1")
        assert not [row for row in records if row.event.kind == "activity.title.claimed"]
    finally:
        await titles.close()
        await assessments.shutdown()


async def test_exchange_is_titled_once_when_the_agent_goes_idle(file_sessions):
    session_factory = file_sessions
    from backend.services.events.exchange_titles import WORKER_TITLE_PROMPT, ExchangeTitler

    events = EventBus()

    async def persist(event):
        async with session_factory() as session:
            await EventRepository(session).append(event)
            await session.commit()

    # Production persists every event before any ordinary subscriber sees it.
    events.subscribe(persist, required=True)
    provider = SimpleNamespace(
        complete=AsyncMock(return_value=CompletionResult(text='{"title":"Switch retries to backoff"}', model="m"))
    )
    registry = MagicMock()
    registry.get_completion_provider.return_value = provider
    pin = ExecutionContractPin(job_id="job-1", admission_id="run", budget_id="job-1", contract=_contract("test"))
    host = SimpleNamespace(
        _event_bus=events,
        _session_factory=session_factory,
        _adapter_registry=registry,
        _config=CPLConfig(),
        _recipe_contract_pins={},
        _job_contract_pins={"job-1": pin},
        execution_epoch="epoch",
    )
    assessments = AssessmentService()
    titler = ExchangeTitler(host, assessments)
    titler.start()
    published = []

    async def capture(event):
        if event.kind == EventKind.conversation_title:
            published.append(event)

    events.subscribe(capture)
    metadata = EventMetadata(execution_epoch="epoch")
    message = new_event("job-1", EventKind.message_user, {"content": "Use exponential backoff"}, metadata=metadata)
    try:
        await events.publish(message)
        await events.publish(
            new_event("job-1", EventKind.message_assistant, {"content": "Retries now back off."}, metadata=metadata)
        )
        # Nothing is titled while the reply may still grow.
        assert titler._queue.empty()
        provider.complete.assert_not_awaited()
        idle = new_event("job-1", EventKind.job_review, {}, metadata=metadata)
        await events.publish(idle)
        await asyncio.wait_for(titler._queue.join(), 2)
        provider.complete.assert_awaited_once()
        call = provider.complete.call_args
        assert json.loads(call.args[0]) == {
            "job_goal": "test",
            "message": "Use exponential backoff",
            "reply": "Retries now back off.",
        }
        assert call.kwargs["system_message"] == WORKER_TITLE_PROMPT
        assert [event.payload for event in published] == [
            {"message_event_id": message.id, "title": "Switch retries to backoff", "title_version": titler.version}
        ]
        # After a restart the stored exchange is swept again but its stored title stops a second one.
        await titler.close()
        restarted = ExchangeTitler(host, assessments)
        await restarted.observe(idle)
        assert restarted._queue.empty()
        provider.complete.assert_awaited_once()
    finally:
        await titler.close()
        await assessments.shutdown()


async def test_exchanges_stored_before_a_restart_are_titled_at_the_next_message(file_sessions):
    session_factory = file_sessions
    from backend.services.events.exchange_titles import ExchangeTitler

    provider = SimpleNamespace(
        complete=AsyncMock(
            return_value=CompletionResult(text='{"title":"Diagnosed the failing build import"}', model="m")
        )
    )
    registry = MagicMock()
    registry.get_completion_provider.return_value = provider
    pin = ExecutionContractPin(job_id="job-1", admission_id="run", budget_id="job-1", contract=_contract("test"))
    host = SimpleNamespace(
        _event_bus=EventBus(),
        _session_factory=session_factory,
        _adapter_registry=registry,
        _config=CPLConfig(),
        _recipe_contract_pins={},
        _job_contract_pins={"job-1": pin},
        execution_epoch="epoch",
    )
    metadata = EventMetadata(execution_epoch="epoch")
    first = new_event("job-1", EventKind.message_user, {"content": "Why does the build fail?"}, metadata=metadata)
    second = new_event("job-1", EventKind.message_user, {"content": "Fix it then"}, metadata=metadata)
    stored = [
        new_event("job-1", EventKind.message_assistant, {"content": "Reply to the job prompt"}, metadata=metadata),
        first,
        new_event("job-1", EventKind.message_assistant, {"content": "A missing import."}, metadata=metadata),
        second,
    ]
    async with session_factory() as session:
        for event in stored:
            await EventRepository(session).append(event)
        await session.commit()
    assessments = AssessmentService()
    titler = ExchangeTitler(host, assessments)
    titler.start()
    try:
        # The new message closes the earlier exchange, which no live titler observed. Its own stays open.
        await titler.observe(second)
        await asyncio.wait_for(titler._queue.join(), 2)
        provider.complete.assert_awaited_once()
        assert json.loads(provider.complete.call_args.args[0])["message"] == "Why does the build fail?"
        async with session_factory() as session:
            titles = await EventRepository(session).list_all_by_job("job-1", [EventKind.conversation_title])
        assert [(t.payload["message_event_id"], t.payload["title"]) for t in titles] == [
            (first.id, "Diagnosed the failing build import")
        ]
    finally:
        await titler.close()
        await assessments.shutdown()


async def _stored_exchange(session_factory):
    metadata = EventMetadata(execution_epoch="epoch")
    message = new_event("job-1", EventKind.message_user, {"content": "Why does the build fail?"}, metadata=metadata)
    async with session_factory() as session:
        await EventRepository(session).append(message)
        await EventRepository(session).append(
            new_event("job-1", EventKind.message_assistant, {"content": "A missing import."}, metadata=metadata)
        )
        await session.commit()
    return message


async def _stored_pin(session_factory):
    from backend.models.execution_contracts import ExecutionAdmission
    from backend.persistence.execution_admission_repo import ExecutionAdmissionRepository
    from backend.persistence.execution_contract_repo import ExecutionContractRepository
    from backend.services.runtime.execution_contracts import ExecutionContracts

    admission = ExecutionAdmission(id="run", job_id="job-1", origin="creation")
    async with session_factory() as session:
        await ExecutionAdmissionRepository(session).declare(admission, expected_current=None)
        await session.commit()
    contracts = ExecutionContracts(
        ExecutionContractRepository(session_factory), available={"test": _contract("test")}, selected_for_new="test"
    )
    return await contracts.fresh("job-1", admission.id)


def _host(session_factory, provider, pins):
    registry = MagicMock()
    registry.get_completion_provider.return_value = provider
    return SimpleNamespace(
        _event_bus=EventBus(),
        _session_factory=session_factory,
        _adapter_registry=registry,
        _config=CPLConfig(),
        _recipe_contract_pins={},
        _job_contract_pins=pins,
        execution_epoch="epoch",
    )


async def _wait_for(predicate):
    async with asyncio.timeout(5):
        while not await predicate():
            await asyncio.sleep(0.01)


async def test_startup_titles_stored_exchanges_with_the_stored_pin_after_transient_failures(file_sessions):
    session_factory = file_sessions
    """A finished job has no live pin, and its exchange is titled on startup after retries."""
    from backend.services.adapters.agent_adapter import UtilityCompletionError
    from backend.services.events.exchange_titles import ExchangeTitler

    message = await _stored_exchange(session_factory)
    pin = await _stored_pin(session_factory)
    outcomes = [
        UtilityCompletionError("busy"),
        TimeoutError(),
        CompletionResult(text='{"title":"Diagnosed the failing build import"}', model="m"),
    ]
    contracts = []

    async def complete(*_args, **_kwargs):
        contracts.append(current_completion_context().execution_contract)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    provider = SimpleNamespace(complete=AsyncMock(side_effect=complete))
    host = _host(session_factory, provider, {})
    assessments = AssessmentService()
    titler = ExchangeTitler(host, assessments)
    titler._retry_delays = (0, 0, 0)
    titler.start()

    async def titled():
        async with session_factory() as session:
            return await EventRepository(session).list_all_by_job("job-1", [EventKind.conversation_title])

    try:
        await _wait_for(titled)
        assert [(t.payload["message_event_id"], t.payload["title"]) for t in await titled()] == [
            (message.id, "Diagnosed the failing build import")
        ]
        assert provider.complete.await_count == 3
        # The job has no live run, so every attempt used the contract stored for its admission.
        assert contracts == [pin] * 3
    finally:
        await titler.close()
        await assessments.shutdown()


async def test_exchange_that_never_titles_gets_no_entry_and_is_not_retried_forever(file_sessions):
    session_factory = file_sessions
    from backend.services.adapters.agent_adapter import UtilityCompletionError
    from backend.services.events.exchange_titles import ExchangeTitler

    message = await _stored_exchange(session_factory)
    pin = ExecutionContractPin(job_id="job-1", admission_id="run", budget_id="job-1", contract=_contract("test"))
    provider = SimpleNamespace(complete=AsyncMock(side_effect=UtilityCompletionError("down")))
    host = _host(session_factory, provider, {"job-1": pin})
    assessments = AssessmentService()
    titler = ExchangeTitler(host, assessments)
    titler._retry_delays = (0, 0, 0)
    titler.start()

    async def failed():
        async with session_factory() as session:
            return await EventRepository(session).list_all_by_job("job-1", [EventKind.conversation_title_failed])

    try:
        await _wait_for(failed)
        assert [event.payload["message_event_id"] for event in await failed()] == [message.id]
        assert provider.complete.await_count == 4
        async with session_factory() as session:
            assert await EventRepository(session).list_all_by_job("job-1", [EventKind.conversation_title]) == []
        await titler.observe(new_event("job-1", EventKind.job_review, {}, metadata=message.metadata))
        assert titler._queue.empty()
        assert provider.complete.await_count == 4
    finally:
        await titler.close()
        await assessments.shutdown()
