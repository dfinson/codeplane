import asyncio
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from backend.models.domain import StateConflictError
from backend.models.usage import UsageAmount
from backend.persistence.governance_repo import GovernanceLedger
from backend.tests.governance_db import application_db

JOBS = ("job", "other-job", "existing-job")

PRE_MIGRATION_LEDGER = """
    CREATE TABLE cp_governance_totals (
        job_id TEXT NOT NULL, epoch TEXT NOT NULL,
        executed_calls INTEGER NOT NULL DEFAULT 0,
        destructive_calls INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(job_id, epoch)
    );
    CREATE TABLE cp_unaccounted_tools (
        job_id TEXT NOT NULL, epoch TEXT NOT NULL, event_id TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(job_id, epoch, event_id)
    );
    INSERT INTO cp_governance_totals VALUES('job','old-epoch',3,1);
    INSERT INTO cp_unaccounted_tools VALUES('ghost-job','old-epoch','lost-event','Job was deleted');
"""


def pre_migration_governance(path):
    with sqlite3.connect(path) as connection:
        connection.executescript(PRE_MIGRATION_LEDGER)
    connection.close()
    return path


def rows(path, query):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(query).fetchall()
    finally:
        connection.close()


def pause_grant_write(monkeypatch, ledger):
    entered, release = asyncio.Event(), asyncio.Event()
    original = ledger._io

    async def paused(operation, *arguments):
        result = await original(operation, *arguments)
        if operation.__qualname__.endswith("grant_reasons.<locals>.write") and not entered.is_set():
            entered.set()
            await release.wait()
        return result

    monkeypatch.setattr(ledger, "_io", paused)
    return entered, release


@pytest.mark.parametrize("cancel", [False, True])
async def test_failed_grant_issuance_preserves_prior_and_concurrent_same_source_grants(tmp_path, monkeypatch, cancel):
    ledger = GovernanceLedger(application_db(tmp_path, *JOBS), legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    await ledger.grant_reasons("job", "policy", frozenset({"cp_usd_ceiling"}), epoch="epoch", source_id="same-source")
    before = await ledger.reason_grants("job", "policy")
    entered, release = pause_grant_write(monkeypatch, ledger)
    alive = True

    async def current():
        return alive

    task = asyncio.create_task(
        ledger.grant_reasons(
            "job",
            "policy",
            frozenset({"cp_usd_ceiling", "external_mutation"}),
            epoch="epoch",
            source_id="same-source",
            is_current=current,
        )
    )
    sibling = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        reader = asyncio.create_task(ledger.reason_grants("job", "policy"))
        await asyncio.sleep(0)
        assert not reader.done(), "An unconfirmed issuance must not be observable"
        sibling = asyncio.create_task(
            ledger.grant_reasons(
                "job",
                "policy",
                frozenset({"budget_pressure"}),
                epoch="epoch",
                source_id="same-source",
            )
        )
        alive = False
        if cancel:
            task.cancel()
        release.set()
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert await task is None
        await sibling
        await reader
        after = await ledger.reason_grants("job", "policy")
        assert set(after) == {"cp_usd_ceiling", "budget_pressure"}
        assert after["cp_usd_ceiling"] == before["cp_usd_ceiling"]
        assert after["budget_pressure"].issuance_id != after["cp_usd_ceiling"].issuance_id
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, *([sibling] if sibling is not None else []), return_exceptions=True)
        await ledger.close()


async def test_reason_grants_preserve_job_policy_scope_and_24_hour_expiry_across_restart(tmp_path):
    from datetime import UTC, datetime, timedelta

    path = application_db(tmp_path, *JOBS)
    ledger = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    await ledger.grant_reasons("job", "policy", frozenset({"cp_usd_ceiling"}), epoch="epoch", source_id="human")
    await ledger.close()
    restored = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    try:
        assert await restored.active_reason_grants("job", "policy") == {"cp_usd_ceiling"}
        assert not await restored.active_reason_grants("other-job", "policy")
        assert not await restored.active_reason_grants("job", "changed-policy")
        with restored._connect() as connection:
            row = connection.execute("SELECT created_at,expires_at FROM cp_reason_grant_issuances").fetchone()
            assert datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["created_at"]) == timedelta(
                hours=24
            )
            connection.execute(
                "UPDATE cp_reason_grant_issuances SET expires_at=?",
                ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(),),
            )
        assert not await restored.active_reason_grants("job", "policy")
    finally:
        await restored.close()


async def test_executed_failure_accrues_once_but_rejection_never_does(tmp_path) -> None:
    ledger = GovernanceLedger(application_db(tmp_path, *JOBS), legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    arguments = dict(
        job_id="job",
        epoch="epoch",
        event_id="event",
        tool_call_id="call",
        source_id="sdk-session",
        action_digest="digest",
        executed=True,
        succeeded=False,
        destructive=True,
    )
    results = await asyncio.gather(ledger.record_completion(**arguments), ledger.record_completion(**arguments))
    assert sorted(results) == [False, True]
    assert not await ledger.record_completion(**dict(arguments, tool_call_id="rejected", executed=False))
    totals = await ledger.totals("job", "epoch")
    assert totals.executed_calls == totals.destructive_calls == 1
    assert totals.verified_usd == 0 and not totals.verified_usd_present
    with pytest.raises(ValueError, match="Conflicting"):
        await ledger.record_completion(**dict(arguments, action_digest="changed"))


async def test_missing_tool_identity_marks_budget_unaccountable_across_restart(tmp_path) -> None:
    path = application_db(tmp_path, *JOBS)
    ledger = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    await ledger.record_completion(
        job_id="job",
        epoch="epoch",
        event_id="event",
        tool_call_id=None,
        source_id="sdk-session",
        action_digest="digest",
        executed=True,
        succeeded=True,
        destructive=False,
    )
    restored = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    totals = await restored.totals("job", "epoch")
    assert totals.executed_calls == 0
    assert totals.unaccounted == 1 and not totals.budget_accountable


async def test_only_verified_usd_accrues_and_zero_is_present(tmp_path) -> None:
    ledger = GovernanceLedger(application_db(tmp_path, *JOBS), legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    usage = UsageAmount(
        amount=Decimal("50"),
        unit="copilot_cost_unit",
        producer="copilot",
        model="model",
        job_id="job",
        execution_epoch="epoch",
        role="primary",
        source="assistant.usage",
    )
    await ledger.record_usage("native", usage)
    totals = await ledger.totals("job", "epoch")
    assert totals.verified_usd == 0 and not totals.verified_usd_present
    verified = usage.model_copy(update={"amount": Decimal("0"), "unit": "USD", "currency": "USD", "verified": True})
    await ledger.record_usage("verified", verified)
    assert not await ledger.record_usage("verified", verified)
    totals = await ledger.totals("job", "epoch")
    assert totals.verified_usd == 0 and totals.verified_usd_present


def test_legacy_source_must_be_separate_from_the_application_database_or_its_alias(tmp_path) -> None:
    path = application_db(tmp_path)
    with pytest.raises(ValueError, match="separate"):
        GovernanceLedger(path, legacy_source=path)
    alias = tmp_path / "alias.db"
    alias.hardlink_to(path)
    with pytest.raises(ValueError, match="separate"):
        GovernanceLedger(path, legacy_source=alias)


async def test_ledger_rows_live_in_the_application_database_and_are_bound_to_jobs(tmp_path) -> None:
    path = application_db(tmp_path, "job")
    legacy = tmp_path / "governance.db"
    ledger = GovernanceLedger(path, legacy_source=legacy)
    await ledger.initialize()
    await ledger.enqueue_decision(
        decision_id="decision", job_id="job", epoch="epoch", action_digest="digest", decision="allow", metadata={}
    )
    assert rows(path, "SELECT id, job_id FROM cp_decision_outbox") == [("decision", "job")]
    assert not legacy.exists()
    with pytest.raises(sqlite3.IntegrityError):
        await ledger.record_uncertainty("unknown-job", "epoch", "event", "No such Job")
    assert rows(path, "SELECT * FROM cp_unaccounted_tools") == []


async def test_initialize_refuses_an_application_database_without_the_ledger_migration(tmp_path) -> None:
    missing = GovernanceLedger(tmp_path / "data.db", legacy_source=tmp_path / "governance.db")
    with pytest.raises(StateConflictError, match="must be migrated"):
        await missing.initialize()
    sqlite3.connect(tmp_path / "data.db").close()
    with pytest.raises(StateConflictError, match="predates"):
        await missing.initialize()


async def test_legacy_ledger_merges_once_keeps_orphans_and_rejects_later_changes(tmp_path) -> None:
    path = application_db(tmp_path, "job")
    legacy = pre_migration_governance(tmp_path / "governance.db")
    ledger = GovernanceLedger(path, legacy_source=legacy)
    await ledger.initialize()
    merged = await ledger.job_totals("job")
    assert merged.executed_calls == 3 and merged.destructive_calls == 1
    orphans = rows(path, "SELECT table_name, job_id FROM cp_governance_orphans")
    assert orphans == [("cp_unaccounted_tools", "ghost-job")]
    assert rows(path, "SELECT merged_rows, orphaned_rows FROM cp_governance_merge") == [(1, 1)]

    await GovernanceLedger(path, legacy_source=legacy).initialize()
    assert (await ledger.job_totals("job")).executed_calls == 3
    assert len(rows(path, "SELECT * FROM cp_governance_orphans")) == 1

    with sqlite3.connect(legacy) as connection:
        connection.execute("INSERT INTO cp_governance_totals VALUES('job','later-epoch',1,0)")
    connection.close()
    with pytest.raises(StateConflictError, match="changed after"):
        await GovernanceLedger(path, legacy_source=legacy).initialize()
    assert (await ledger.job_totals("job")).executed_calls == 3


async def test_sibling_vendor_call_ids_are_distinct_and_each_replay_is_deduplicated(tmp_path) -> None:
    ledger = GovernanceLedger(application_db(tmp_path, *JOBS), legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    for source in ("attempt-first", "attempt-second"):
        arguments = dict(
            job_id="job",
            epoch="epoch",
            source_id=source,
            event_id=f"event-{source}",
            tool_call_id="vendor-shared",
            action_digest="same-action",
            executed=True,
            succeeded=True,
            destructive=False,
        )
        assert await ledger.record_completion(**arguments)
        assert not await ledger.record_completion(**arguments)
    totals = await ledger.totals("job", "epoch")
    assert totals.executed_calls == 2 and totals.unaccounted == 0


async def test_job_budget_retains_prior_epochs_and_uncertainty_after_restart(tmp_path) -> None:
    path = application_db(tmp_path, *JOBS)
    ledger = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    for job_id, epoch, call_id in (
        ("job", "first-process", "first"),
        ("job", "second-process", "second"),
        ("job", "first-process", None),
        ("other-job", "first-process", "unrelated"),
    ):
        await ledger.record_completion(
            job_id=job_id,
            epoch=epoch,
            event_id=call_id or "unknown",
            source_id="actual-session",
            tool_call_id=call_id,
            action_digest="digest",
            executed=True,
            succeeded=False,
            destructive=True,
        )
        await ledger.record_usage(
            call_id or "unknown",
            UsageAmount(
                amount=Decimal("0.125"),
                unit="USD",
                currency="USD",
                verified=True,
                producer="sdk",
                role="primary",
                source="provider.cost",
                model=None,
                job_id=job_id,
                execution_epoch=epoch,
            ),
        )
    restored = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    carried = await restored.job_totals("job")
    assert carried.executed_calls == carried.destructive_calls == 2
    assert carried.verified_usd == Decimal("0.375") and carried.verified_usd_present
    assert carried.unaccounted == 1 and not carried.budget_accountable
    current = await restored.totals("job", "second-process")
    assert current.executed_calls == 1 and current.verified_usd == Decimal("0.125")
    assert current.budget_accountable
    empty = await restored.job_totals("new-job")
    assert empty.executed_calls == 0 and not empty.verified_usd_present


async def test_admission_fence_survives_restart_and_cannot_be_released_by_a_stale_writer(tmp_path) -> None:
    path = application_db(tmp_path, *JOBS)
    ledger = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    await ledger.require_admission()
    initial = await ledger.admission_state()
    blocked = await ledger.set_admission_control(
        expected_generation=initial.generation, blocked=True, reason="Provider transition is draining"
    )
    restored = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    await restored.initialize()
    with pytest.raises(StateConflictError, match="draining"):
        await restored.require_admission()
    with pytest.raises(StateConflictError, match="generation changed"):
        await restored.set_admission_control(
            expected_generation=initial.generation, blocked=False, reason="Stale activation"
        )
    assert await restored.admission_state() == blocked
    await restored.record_completion(
        job_id="existing-job",
        epoch="existing-epoch",
        event_id="completion-during-drain",
        tool_call_id="existing-call",
        source_id="existing-session",
        action_digest="accepted-before-fence",
        executed=True,
        succeeded=True,
        destructive=False,
    )
    assert (await ledger.job_totals("existing-job")).executed_calls == 1
    await restored.set_admission_control(
        expected_generation=blocked.generation, blocked=False, reason="Drain and comparison verified"
    )
    await ledger.require_admission()


async def test_uninitialized_admission_fence_does_not_create_or_assume_an_open_gate(tmp_path) -> None:
    path = tmp_path / "missing.db"
    ledger = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    with pytest.raises(StateConflictError, match="not been initialized"):
        await ledger.require_admission()
    assert not path.exists()


async def test_native_callback_can_read_and_write_ledger_with_one_default_executor_worker(tmp_path) -> None:
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    ledger = GovernanceLedger(application_db(tmp_path, *JOBS), legacy_source=tmp_path / "governance.db")
    await ledger.initialize()

    async def policy_work() -> int:
        await ledger.require_admission()
        await ledger.record_uncertainty("job", "epoch", "source", "needs-reconciliation")
        return (await ledger.job_totals("job")).unaccounted

    def native_callback() -> int:
        return asyncio.run_coroutine_threadsafe(policy_work(), loop).result(timeout=2)

    try:
        assert await asyncio.wait_for(asyncio.to_thread(native_callback), timeout=3) == 1
    finally:
        await ledger.close()


async def test_cancelled_waiter_and_close_drain_the_actual_sql_write_and_join_worker(tmp_path, monkeypatch) -> None:
    path = application_db(tmp_path, *JOBS)
    ledger = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    await ledger.initialize()
    entered, release = threading.Event(), threading.Event()
    worker_ids: list[int] = []
    write = ledger._record_uncertainty

    def delayed(*args) -> None:
        worker_ids.append(threading.get_ident())
        entered.set()
        assert release.wait(5)
        write(*args)

    monkeypatch.setattr(ledger, "_record_uncertainty", delayed)
    pending = asyncio.create_task(ledger.record_uncertainty("job", "epoch", "source", "retained"))
    async with asyncio.timeout(2):
        while not entered.is_set():
            await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    closing = asyncio.create_task(ledger.close())
    try:
        await asyncio.sleep(0)
        closing.cancel()
        await asyncio.sleep(0)
        assert not closing.done()
        with pytest.raises(RuntimeError, match="I/O is closed"):
            await ledger.require_admission()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
    assert not any(thread.ident in worker_ids and thread.is_alive() for thread in threading.enumerate())
    restored = GovernanceLedger(path, legacy_source=tmp_path / "governance.db")
    try:
        assert (await restored.job_totals("job")).unaccounted == 1
    finally:
        await restored.close()
