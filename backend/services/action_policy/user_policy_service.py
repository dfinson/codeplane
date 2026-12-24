"""Plain-English user policies: sidecar generation and validated persistence."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

from backend.persistence.user_policy_repo import UserPolicyRecord, UserPolicyRepository
from backend.services.action_policy.user_policy import FACT_VOCABULARY, MAX_RULES, USER_SCOPES, normalize_rules
from backend.services.sidecar.template_service import _strip_markdown_fences

if TYPE_CHECKING:
    from backend.services.sidecar.session import SidecarSessionManager

log = structlog.get_logger()

_GENERATE_PROMPT = """\
You turn a person's plain-English safety policy for a coding agent into rules for the
Microsoft Agent Governance Toolkit policy engine. CodePlane computes facts about every
action the agent attempts, and each rule's condition is tested against those facts.

{vocabulary}
Condition syntax (nothing else is accepted):
- fact == 'value' or fact != 'value' for text facts
- fact in ['a', 'b'] for text facts
- job.spend_usd > 5 (also >=, <, <=) for numbers
- a bare yes/no fact such as command.git_push or capability.network_exec
- combine with " and " and " or " (no parentheses, "and" binds tighter)

Actions: deny (block it), require_approval (ask the person first), warn (let it run but
flag it), allow (let it run without asking, only when the person clearly says so).

Rules are checked in order and the first match wins, so put specific rules before broad
ones. Use at most {max_rules} rules. Only express what the person asked for; do not add
rules they did not request. If the request cannot be expressed with these facts, return
{{"error": "<one plain-English sentence explaining what cannot be checked>"}}.

Otherwise return only JSON:
{{"title": "<short title, at most 60 characters>",
  "readback": "<two or three plain-English sentences describing exactly what the rules do,
  written for the person, no fact names or code>",
  "rules": [{{"name": "<snake_case>", "description": "<one plain-English sentence>",
             "condition": "<condition>", "action": "<action>"}}]}}
"""


def _prompt(description: str, current: dict[str, Any] | None) -> str:
    prompt = _GENERATE_PROMPT.format(vocabulary=FACT_VOCABULARY, max_rules=MAX_RULES)
    if current:
        prompt += (
            "\nThe person is changing this existing policy. Apply their change and keep the rest:\n"
            + json.dumps(current, indent=2)
            + "\n\nRequested change:\n"
        )
    else:
        prompt += "\nPolicy:\n"
    return prompt + description.strip()


class UserPolicyService:
    def __init__(self, repo: UserPolicyRepository, sidecar_sessions: SidecarSessionManager) -> None:
        self._repo = repo
        self._sidecar_sessions = sidecar_sessions

    async def generate(self, description: str, current: dict[str, Any] | None = None) -> dict[str, Any]:
        """Compile plain English into a validated draft ``{title, readback, rules}``."""
        if not description.strip():
            raise ValueError("Describe the policy in a sentence or two")
        raw = await self._sidecar_sessions.complete(_prompt(description, current))
        if not raw:
            raise ConnectionError("The sidecar returned nothing")
        try:
            parsed = json.loads(_strip_markdown_fences(raw.strip()))
        except json.JSONDecodeError as exc:
            log.warning("user_policy_generate_invalid_json", response_length=len(raw))
            raise ValueError("The sidecar could not turn that into a policy. Try rewording it.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("The sidecar could not turn that into a policy. Try rewording it.")
        if parsed.get("error"):
            raise ValueError(str(parsed["error"]))
        rules = normalize_rules(parsed.get("rules"))
        title = str(parsed.get("title") or "").strip()[:80] or "Untitled policy"
        readback = str(parsed.get("readback") or "").strip()
        if not readback:
            raise ValueError("The sidecar did not explain the policy. Try again.")
        return {"title": title, "readback": readback, "rules": rules}

    async def list(self, scope: str, scope_id: str | None) -> list[UserPolicyRecord]:
        _check_scope(scope, scope_id)
        return await self._repo.list_scope(scope, scope_id)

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
        rules: object,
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
                rules=normalize_rules(rules),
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
        rules: object | None = None,
        enabled: bool | None = None,
    ) -> UserPolicyRecord | None:
        return await self._repo.update(
            policy_id,
            updated_at=datetime.now(UTC),
            title=_title(title) if title is not None else None,
            description=description.strip() if description is not None else None,
            readback=readback.strip() if readback is not None else None,
            rules=normalize_rules(rules) if rules is not None else None,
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
