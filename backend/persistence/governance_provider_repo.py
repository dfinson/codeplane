"""Provider selection and per-Job provider registration in the application ledger."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from backend.models.domain import StateConflictError
from backend.models.execution_contracts import ExecutionContract, ExecutionContractPin
from backend.persistence.execution_contract_repo import _identity
from backend.persistence.governance_repo import connect_application

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Mapping
    from pathlib import Path

    from backend.persistence.governance_ownership import GovernanceRuntimeLease


class GovernanceProviderRepository:
    """Provider tables live in the Alembic-owned application database (data.db)."""

    def __init__(self, application_database: Path) -> None:
        self.application_database = application_database.resolve()

    def _connect(self) -> sqlite3.Connection:
        return connect_application(self.application_database)

    def initialize(self) -> None:
        """Provider tables are Alembic-owned (0096); only require the application database."""
        if not self.application_database.is_file():
            raise StateConflictError("The application database must be migrated before provider selection")

    def selected(self, default: ExecutionContract) -> ExecutionContract:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT contract_json FROM cp_provider_selection WHERE singleton=1").fetchone()
            return ExecutionContract.model_validate_json(row[0]) if row else default

    @staticmethod
    def _prior_contract(app: sqlite3.Connection, job_id: str) -> ExecutionContract | None:
        pins = []
        for event in app.execute(
            "SELECT event_id,payload,event_metadata FROM events"
            " WHERE job_id=? AND kind='execution.contract.pinned' ORDER BY id",
            (job_id,),
        ):
            metadata = json.loads(event["event_metadata"])
            if (
                metadata.get("source_framework") != "codeplane"
                or metadata.get("namespace") != ["control", "execution-contract"]
                or metadata.get("integration_binding_id") is not None
            ):
                continue
            pin = ExecutionContractPin.model_validate_json(event["payload"])
            if (
                pin.job_id != job_id
                or pin.budget_id != job_id
                or event["event_id"] != _identity(job_id, pin.admission_id)
            ):
                raise StateConflictError("Existing Job pin ownership requires reconciliation")
            pins.append(pin.contract)
        if pins and any(not pin.same_implementation(pins[0]) for pin in pins):
            raise StateConflictError("Existing Job has conflicting implementation pins")
        return pins[-1] if pins else None

    def for_job(
        self,
        job_id: str,
        default: ExecutionContract,
        *,
        prior: ExecutionContract | None = None,
        required_policy: str | None = None,
        persist: bool = True,
    ) -> ExecutionContract:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            retained = connection.execute(
                "SELECT contract_json FROM cp_provider_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            gate = connection.execute("SELECT blocked FROM cp_admission_control WHERE singleton=1").fetchone()
            if gate is None or gate[0]:
                raise StateConflictError("New governance admission is blocked for provider transition")
            if retained is not None:
                contract = ExecutionContract.model_validate_json(retained[0])
                if prior is not None and not contract.same_implementation(prior):
                    raise StateConflictError("An existing Job cannot change its registered governance provider")
                if prior is not None and contract != prior and persist:
                    # Same provider and versions, newer build: keep the registration on the build in use.
                    connection.execute(
                        "UPDATE cp_provider_jobs SET contract_json=? WHERE job_id=?",
                        (prior.model_dump_json(), job_id),
                    )
                    contract = prior
            elif prior is not None:
                contract = prior
            else:
                selected = connection.execute(
                    "SELECT contract_json FROM cp_provider_selection WHERE singleton=1"
                ).fetchone()
                contract = ExecutionContract.model_validate_json(selected[0]) if selected else default
            if required_policy is not None and contract.policy.id != required_policy:
                raise StateConflictError(
                    f"Execution kind requires {required_policy}; the selected Job provider is incompatible"
                )
            if persist and retained is None:
                connection.execute(
                    "INSERT INTO cp_provider_jobs VALUES(?,?,?)",
                    (job_id, contract.model_dump_json(), datetime.now(UTC).isoformat()),
                )
            return contract

    def select_new_jobs(
        self,
        lease: GovernanceRuntimeLease,
        *,
        target: ExecutionContract,
        default: ExecutionContract,
        available: Mapping[str, ExecutionContract],
        expected_generation: int,
    ) -> dict[str, Any]:
        lease.require_exclusive()
        if lease.directory != self.application_database.parent or available.get(target.id) != target:
            raise StateConflictError("Provider selection requires the exact home and available implementation")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            app = connection
            jobs = app.execute("SELECT id,state FROM main.jobs WHERE observation_only=0 ORDER BY id").fetchall()
            active = [row["id"] for row in jobs if row["state"] in {"running", "waiting_for_approval"}]
            if active:
                raise StateConflictError(f"Drain, cancel or explicitly reconcile active Jobs first: {active}")
            unresolved = app.execute(
                """SELECT event_id FROM main.events WHERE kind='execution.native.bound' AND NOT EXISTS (
                    SELECT 1 FROM main.events AS ended
                    WHERE ended.event_id=REPLACE(events.event_id,':bound',':released')) LIMIT 1"""
            ).fetchone()
            if unresolved is not None:
                raise StateConflictError("Native execution ownership requires reconciliation before provider selection")
            control = connection.execute(
                "SELECT generation,blocked FROM cp_admission_control WHERE singleton=1"
            ).fetchone()
            if control is None or control["generation"] != expected_generation or not control["blocked"]:
                raise StateConflictError("Provider selection requires the current quiesced admission generation")
            previous = connection.execute(
                "SELECT contract_json FROM cp_provider_selection WHERE singleton=1"
            ).fetchone()
            previous_contract = ExecutionContract.model_validate_json(previous[0]) if previous else default
            now = datetime.now(UTC).isoformat()
            for job in jobs:
                retained = connection.execute(
                    "SELECT contract_json FROM cp_provider_jobs WHERE job_id=?", (job["id"],)
                ).fetchone()
                prior = self._prior_contract(app, job["id"])
                if retained is not None:
                    if prior is not None and not ExecutionContract.model_validate_json(retained[0]).same_implementation(
                        prior
                    ):
                        raise StateConflictError("Registered Job and existing implementation pins disagree")
                    continue
                preserved = prior or previous_contract
                connection.execute(
                    "INSERT INTO cp_provider_jobs VALUES(?,?,?)", (job["id"], preserved.model_dump_json(), now)
                )
            lease.require_exclusive()
            connection.execute(
                """INSERT INTO cp_provider_selection VALUES(1,?,?,?)
                   ON CONFLICT(singleton) DO UPDATE SET contract_json=excluded.contract_json,
                   generation=excluded.generation,selected_at=excluded.selected_at""",
                (target.model_dump_json(), expected_generation + 1, now),
            )
            connection.execute(
                "UPDATE cp_admission_control SET generation=generation+1,blocked=0,reason=? WHERE singleton=1",
                (f"New Jobs select {target.id}; existing Job providers retained",),
            )
            return {
                "selected_for_new_jobs": target.id,
                "generation": expected_generation + 1,
                "preserved_jobs": len(jobs),
            }
