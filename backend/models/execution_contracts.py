"""Immutable admission contracts, separate from live execution fences."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identity = Annotated[str, Field(min_length=1, max_length=256)]


class ImplementationPin(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: Identity
    sha256: Digest


class ExecutionContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: Identity
    policy: ImplementationPin
    parser: ImplementationPin
    grouping: ImplementationPin
    title: ImplementationPin
    grammars: tuple[ImplementationPin, ...] = Field(default=(), max_length=64)
    mappings: tuple[ImplementationPin, ...] = Field(default=(), max_length=64)

    @field_validator("grammars", "mappings")
    @classmethod
    def unique_implementations(cls, values: tuple[ImplementationPin, ...]) -> tuple[ImplementationPin, ...]:
        if len({value.id for value in values}) != len(values):
            raise ValueError("Implementation identities must be unique within a contract")
        return tuple(sorted(values, key=lambda value: value.id))

    def implementation_identity(self) -> tuple[object, ...]:
        """Versioned implementation identities, excluding source build fingerprints.

        Activity grouping is a display projection: every turn summary records its
        ``grouping_version`` and snapshots regroup older summaries from the
        transcript, so a grouping upgrade never needs to block a Job.
        """
        return (
            self.id,
            self.policy.id,
            self.parser.id,
            self.title.id,
            tuple(value.id for value in self.grammars),
            tuple(value.id for value in self.mappings),
        )

    def same_implementation(self, other: ExecutionContract) -> bool:
        """True when only build fingerprints differ, so a rebuild may continue the Job."""
        return self == other or self.implementation_identity() == other.implementation_identity()


class ExecutionContractPin(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: Identity
    admission_id: Identity
    budget_id: Identity
    contract: ExecutionContract


class StartIntent(BaseModel):
    """Accepted start inputs, independent of whether invocation has begun."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    instruction: str
    source_session_number: int | None = Field(default=None, ge=1)
    target_session_number: int = Field(ge=1)
    resume_sdk_session_id: str | None = None
    handoff_required: bool = False
    dispatch_prompt: str | None = None

    @model_validator(mode="after")
    def valid_handoff(self) -> StartIntent:
        if self.handoff_required and (self.source_session_number is None or self.resume_sdk_session_id is not None):
            raise ValueError("A deferred handoff requires an exact source session and no native-history target")
        if self.handoff_required and self.dispatch_prompt is not None:
            raise ValueError("Deferred handoff text cannot be presented as an already prepared prompt")
        return self


class ExecutionAdmission(BaseModel):
    """A declared non-recipe invocation, not a successful execution or SDK session."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: Identity
    job_id: Identity
    origin: Literal["creation", "continuation"]
    previous_admission_id: Identity | None = None
    start_intent: StartIntent | None = None
