"""Plain-English user policies: Cedar generation by the sidecar and validated persistence."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

from backend.persistence.user_policy_repo import UserPolicyRecord, UserPolicyRepository
from backend.services.action_policy.user_policy import USER_SCOPES, cedar_skill, compile_check
from backend.services.sidecar.template_service import _strip_markdown_fences

if TYPE_CHECKING:
    import builtins

    from backend.services.sidecar.session import SidecarSessionManager

log = structlog.get_logger()

# A model sometimes writes Cedar that does not validate; it gets the errors and repairs it.
_ATTEMPTS = 3
_TIMEOUT_S = 60.0
# The sidecar retries a timed-out call once, so attempts alone could run for minutes.
_DEADLINE_S = 150.0
_TOO_SLOW = "The sidecar took too long to write this policy. Try again or simplify the wording."
_UNREADABLE = "The sidecar could not turn that into a policy. Try rewording it."


def _prompt(description: str, current: dict[str, Any] | None) -> str:
    if current:
        return (
            "The person is changing this existing policy. Apply their change, keep every other rule, "
            "and return the complete updated policy set.\n\nCurrent title: "
            + str(current.get("title") or "")
            + "\nCurrent Cedar:\n"
            + str(current.get("cedar") or "")
            + "\n\nRequested change:\n"
            + description.strip()
        )
    return "Write the Cedar policy set for this plain-English policy:\n" + description.strip()


def _repair_prompt(base: str, cedar: str, error: str) -> str:
    return (
        base
        + "\n\nYour previous Cedar was rejected:\n"
        + error
        + "\n\nPrevious Cedar:\n"
        + cedar
        + "\n\nReturn the corrected JSON object."
    )


class UserPolicyService:
    def __init__(self, repo: UserPolicyRepository, sidecar_sessions: SidecarSessionManager) -> None:
        self._repo = repo
        self._sidecar_sessions = sidecar_sessions

    async def generate(self, description: str, current: dict[str, Any] | None = None) -> dict[str, Any]:
        """Compile plain English into a validated draft ``{title, readback, cedar, rules}``.

        The sidecar runs with the Cedar policy skill as its system context. Cedar that fails
        to parse or validate goes back to the sidecar with the errors, up to three attempts.
        """
        if not description.strip():
            raise ValueError("Describe the policy in a sentence or two")
        try:
            async with asyncio.timeout(_DEADLINE_S):
                return await self._generate(_prompt(description, current))
        except TimeoutError as exc:
            log.warning("user_policy_generate_deadline", deadline_s=_DEADLINE_S)
            raise TimeoutError(_TOO_SLOW) from exc

    async def _generate(self, base: str) -> dict[str, Any]:
        prompt = base
        error = ""
        for attempt in range(_ATTEMPTS):
            raw = await self._sidecar_sessions.complete(prompt, timeout=_TIMEOUT_S, system_prompt=cedar_skill())
            if not raw:
                raise ConnectionError("The sidecar returned nothing")
            try:
                parsed = json.loads(_strip_markdown_fences(raw.strip()))
            except json.JSONDecodeError as exc:
                log.warning("user_policy_generate_invalid_json", response_length=len(raw), attempt=attempt)
                if attempt + 1 >= _ATTEMPTS:
                    raise ValueError(_UNREADABLE) from exc
                prompt = base + "\n\nYour previous answer was not a JSON object. Return only the JSON object."
                continue
            if not isinstance(parsed, dict):
                raise ValueError(_UNREADABLE)
            if parsed.get("error"):
                raise ValueError(str(parsed["error"]))
            cedar = str(parsed.get("cedar") or "").strip()
            try:
                rules = compile_check(cedar)
            except ValueError as exc:
                error = str(exc)
                log.info("user_policy_generate_repair", attempt=attempt, error=error)
                prompt = _repair_prompt(base, cedar, error)
                continue
            title = str(parsed.get("title") or "").strip()[:80] or "Untitled policy"
            readback = str(parsed.get("readback") or "").strip()
            if not readback:
                raise ValueError("The sidecar did not explain the policy. Try again.")
            return {"title": title, "readback": readback, "cedar": cedar, "rules": rules}
        raise ValueError(f"The sidecar could not produce a valid policy: {error}")

    async def list(self, scope: str, scope_id: str | None) -> builtins.list[UserPolicyRecord]:
        _check_scope(scope, scope_id)
        return await self._repo.list_scope(scope, scope_id)

    async def inherited(self, scope: str, scope_id: str | None) -> builtins.list[UserPolicyRecord]:
        """Enabled broader-scope policies that also govern ``scope``, evaluated alongside its own."""
        _check_scope(scope, scope_id)
        if scope == "global":
            return []
        project_id = scope_id if scope == "project" else await self._repo.project_for_job(str(scope_id))
        return [record for record in await self._repo.applicable(project_id, None) if record.scope != scope]

    async def get(self, policy_id: str) -> UserPolicyRecord | None:
        return await self._repo.get(policy_id)

    async def create(
        self,
        *,
        scope: str,
        scope_id: str | None,
        title: str,
        description: str,
        readback: str,
        cedar: str,
        enabled: bool = True,
    ) -> UserPolicyRecord:
        _check_scope(scope, scope_id)
        now = datetime.now(UTC)
        return await self._repo.create(
            UserPolicyRecord(
                id=uuid.uuid4().hex,
                scope=scope,
                scope_id=scope_id if scope != "global" else None,
                title=_title(title),
                description=description.strip(),
                readback=readback.strip(),
                cedar=cedar.strip(),
                rules=compile_check(cedar),
                enabled=enabled,
                created_at=now,
                updated_at=now,
            )
        )

    async def update(
        self,
        policy_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        readback: str | None = None,
        cedar: str | None = None,
        enabled: bool | None = None,
    ) -> UserPolicyRecord | None:
        rules = compile_check(cedar) if cedar is not None else None
        return await self._repo.update(
            policy_id,
            updated_at=datetime.now(UTC),
            title=_title(title) if title is not None else None,
            description=description.strip() if description is not None else None,
            readback=readback.strip() if readback is not None else None,
            cedar=cedar.strip() if cedar is not None else None,
            rules=rules,
            enabled=enabled,
        )

    async def delete(self, policy_id: str) -> bool:
        return await self._repo.delete(policy_id)


def _title(value: str) -> str:
    title = value.strip()[:80]
    if not title:
        raise ValueError("A policy needs a title")
    return title


def _check_scope(scope: str, scope_id: str | None) -> None:
    if scope not in USER_SCOPES:
        raise ValueError(f"Unknown policy scope '{scope}'")
    if scope != "global" and not scope_id:
        raise ValueError(f"A {scope} policy needs the {scope} it applies to")
