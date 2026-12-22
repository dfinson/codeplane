"""Admission/recovery selection over immutable, application-owned contract pins."""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.models.domain import StateConflictError
from backend.models.execution_contracts import ExecutionContract, ExecutionContractPin

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from backend.persistence.execution_contract_repo import ExecutionContractRepository


class ExecutionContracts:
    def __init__(
        self,
        repository: ExecutionContractRepository,
        *,
        available: Mapping[str, ExecutionContract],
        selected_for_new: str,
        select_for_job: Callable[[str, ExecutionContract | None, str | None, bool], Awaitable[ExecutionContract]]
        | None = None,
    ) -> None:
        self._repository = repository
        self._available = {key: value.model_copy(deep=True) for key, value in available.items()}
        if any(key != contract.id for key, contract in self._available.items()):
            raise ValueError("Contract catalog identities must match their selected implementations")
        if selected_for_new not in self._available:
            raise ValueError("Selected admission contract has no available implementation")
        self._selected = selected_for_new
        self._select_for_job = select_for_job

    def _current(self, contract: ExecutionContract) -> ExecutionContract:
        """The available build of a pinned implementation; version changes still need reconciliation."""
        current = self._available.get(contract.id)
        if current is None or not current.same_implementation(contract):
            raise StateConflictError(
                "Pinned implementation is unavailable or changed; explicit reconciliation is required"
            )
        return current

    def require_available(self, pin: ExecutionContractPin) -> None:
        self._current(pin.contract)

    def _require_policy(self, contract: ExecutionContract, required_policy: str | None) -> None:
        self._current(contract)
        if required_policy is not None and contract.policy.id != required_policy:
            raise StateConflictError(
                f"Execution kind requires {required_policy}; the selected Job provider is incompatible"
            )

    async def preview(self, job_id: str, *, required_policy: str) -> ExecutionContract:
        """Check execution-kind compatibility without creating ownership or a pin."""
        prior = await self._repository.previous_contract(job_id)
        selected = prior or self._available[self._selected].model_copy(deep=True)
        if self._select_for_job is not None:
            selected = await self._select_for_job(job_id, prior, required_policy, False)
        self._require_policy(selected, required_policy)
        return selected

    async def fresh(
        self, job_id: str, admission_id: str, *, required_policy: str | None = None
    ) -> ExecutionContractPin:
        """Only the trusted fresh-admission path calls this, after durable admission."""
        retained = await self._repository.get(job_id, admission_id)
        if retained is not None:
            self._require_policy(retained.contract, required_policy)
            if self._select_for_job is not None:
                await self._select_for_job(job_id, retained.contract, required_policy, True)
            return retained
        selected = self._available[self._selected].model_copy(deep=True)
        if self._select_for_job is not None:
            selected = await self._select_for_job(
                job_id, await self._repository.previous_contract(job_id), required_policy, True
            )
            current = self._available.get(selected.id)
            if current is None or not current.same_implementation(selected):
                raise StateConflictError("The Job's retained implementation requires explicit reconciliation")
            selected = current.model_copy(deep=True)
        self._require_policy(selected, required_policy)
        pin = ExecutionContractPin(
            job_id=job_id,
            admission_id=admission_id,
            budget_id=job_id,
            contract=selected,
        )
        return await self._repository.create(pin)

    async def recover(
        self, job_id: str, admission_id: str, *, required_policy: str | None = None
    ) -> ExecutionContractPin | None:
        """Missing provenance stays unrecorded; recovery never creates or replaces a pin.

        A rebuild of the same versioned implementations continues under the original
        pin and records which build resumed it.
        """
        pin = await self._repository.get(job_id, admission_id)
        if pin is not None:
            self._require_policy(pin.contract, required_policy)
            if self._select_for_job is not None:
                await self._select_for_job(job_id, pin.contract, required_policy, True)
            current = self._current(pin.contract)
            if current != pin.contract:
                await self._repository.record_rebuild(pin, current)
        return pin

    async def bind_handle(
        self,
        pin: ExecutionContractPin,
        *,
        sdk: str,
        session_id: str,
        live_epoch: str,
        execution_token: str,
        attempt_id: str | None = None,
    ) -> None:
        self.require_available(pin)
        await self._repository.bind_handle(
            pin,
            sdk=sdk,
            session_id=session_id,
            live_epoch=live_epoch,
            execution_token=execution_token,
            attempt_id=attempt_id,
        )
