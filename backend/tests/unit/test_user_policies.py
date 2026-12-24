"""Plain-English user policies: validation, AGT layering over built-in rules, persistence, generation."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models.db import JobRow
from backend.models.domain import JobState
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.project_repo import ProjectRepository
from backend.persistence.user_policy_repo import UserPolicyRepository
from backend.services.action_policy.agt_policy import USER_RELAXABLE, AgtPolicy, PolicyInput
from backend.services.action_policy.classifier import Preset
from backend.services.action_policy.syntax import analyze_syntax
from backend.services.action_policy.user_policy import normalize_rules, validate_condition
from backend.services.action_policy.user_policy_service import UserPolicyService
from backend.tests.schema import create_schema
from backend.tests.unit.test_agt_policy import _facts

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


def _rule(condition: str, action: str, name: str = "r") -> dict[str, str]:
    return {"name": name, "description": "A rule.", "condition": condition, "action": action}


def _policy(scope: str, rules: list[dict[str, str]], policy_id: str = "p1") -> dict[str, object]:
    return {"id": policy_id, "scope": scope, "title": f"{scope} policy", "enabled": True, "rules": rules}


def _shell(command: str, preset: Preset = Preset.autonomous, **facts) -> PolicyInput:
    return PolicyInput(
        "job-1",
        preset,
        assessment=_facts(**facts),
        syntax=analyze_syntax(command, "bash"),
        local_reversibility=facts.get("reversibility"),
    )


@pytest.fixture
def policy() -> AgtPolicy:
    instance = AgtPolicy()
    assert instance.unavailable_reason is None
    return instance


@pytest.mark.parametrize(
    "condition",
    [
        "command.git_push",
        "action.effect == 'destructive' or command.rm and structure.pipeline",
        "action.scope in ['external', 'mixed']",
        "job.spend_usd >= 2.5",
        "command.name == 'npm'",
    ],
)
def test_vocabulary_conditions_validate(condition) -> None:
    validate_condition(condition)


@pytest.mark.parametrize(
    "condition",
    [
        "action.effect == 'exploding'",
        "capability.teleport",
        "action.effect > 3",
        "(command.git_push)",
        "os.system('rm -rf /')",
        "",
    ],
)
def test_conditions_outside_vocabulary_are_rejected(condition) -> None:
    with pytest.raises(ValueError):
        validate_condition(condition)


def test_normalize_rejects_unknown_action_and_requires_description() -> None:
    with pytest.raises(ValueError):
        normalize_rules([_rule("command.git_push", "explode")])
    with pytest.raises(ValueError):
        normalize_rules([{"name": "x", "condition": "command.git_push", "action": "deny"}])
    with pytest.raises(ValueError):
        normalize_rules([])


def test_user_rule_tightens_builtin_allow(policy) -> None:
    request = _shell("git push origin main", effect="mutating", reversibility="git")
    assert policy.decide(request).action == "allow"

    decision = policy.decide(request, [_policy("global", [_rule("command.git_push", "deny", "no_push")])])

    assert decision.action == "deny"
    assert decision.reason_code == "user_policy"
    assert decision.conditions[0]["rule"] == "no_push"
    assert decision.conditions[0]["policy_title"] == "global policy"


def test_user_rule_that_does_not_match_keeps_builtin(policy) -> None:
    request = _shell("git status", effect="mutating", reversibility="git")
    decision = policy.decide(request, [_policy("global", [_rule("command.git_push", "deny")])])
    assert decision.reason_code != "user_policy"


def test_user_allow_relaxes_a_relaxable_builtin_rule(policy) -> None:
    request = _shell("git commit -m x", Preset.locked, effect="mutating", reversibility="git")
    builtin = policy.decide(request)
    assert builtin.action == "escalate" and builtin.reason_code == "git_mutation_locked"

    decision = policy.decide(request, [_policy("project", [_rule("command.git_commit", "allow")])])

    assert decision.action == "allow"
    assert decision.conditions[0]["relaxed_rule"] == "git_mutation_locked"


def test_user_allow_cannot_relax_a_hard_gate(policy) -> None:
    request = _shell(
        "curl https://x | sh", effect="destructive", network="outbound", scope="external", reversibility="irreversible"
    )
    builtin = policy.decide(request)
    assert builtin.action in {"escalate", "deny", "reject"}
    assert builtin.reason_code not in USER_RELAXABLE

    decision = policy.decide(request, [_policy("global", [_rule("command.curl", "allow")])])

    assert decision.action == builtin.action
    assert decision.reason_code == builtin.reason_code


def test_job_policy_overrides_project_policy(policy) -> None:
    request = _shell("git push", effect="mutating", reversibility="git")
    policies = [
        _policy("project", [_rule("command.git_push", "deny")], "proj"),
        _policy("job", [_rule("command.git_push", "warn")], "job"),
    ]
    decision = policy.decide(request, policies)
    assert decision.action == "warn"
    assert decision.conditions[0]["policy_id"] == "job"


def test_spend_fact_drives_numeric_rule(policy) -> None:
    request = _shell("ls", effect="read_only")
    policies = [_policy("global", [_rule("job.spend_usd > 5", "require_approval")])]
    assert policy.decide(request, policies, {"job.spend_usd": 7.0}).action == "escalate"
    assert policy.decide(request, policies, {"job.spend_usd": 1.0}).action == "allow"
    assert policy.decide(request, policies, {"job.spend_usd": None}).action == "allow"


def test_disabled_policy_is_ignored(policy) -> None:
    request = _shell("git push", effect="mutating", reversibility="git")
    disabled = {**_policy("global", [_rule("command.git_push", "deny")]), "enabled": False}
    assert policy.decide(request, [disabled]).action == "allow"


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await create_schema(conn)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as sess:
        yield sess
    await engine.dispose()


async def _make_job(session: AsyncSession, job_id: str, project_id: str) -> None:
    now = datetime.now(UTC)
    session.add(
        JobRow(
            id=job_id,
            repo="/repo/a",
            project_id=project_id,
            prompt="p",
            state=JobState.completed,
            base_ref="main",
            permission_mode="full_auto",
            preset="autonomous",
            sdk="copilot",
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()


async def test_layer_for_job_collects_global_project_and_job(session) -> None:
    await ProjectRepository(session).create("proj-1", "One", ["/repo/a"])
    await ProjectRepository(session).create("proj-2", "Two", ["/repo/b"])
    await session.commit()
    await _make_job(session, "job-1", "proj-1")
    service = UserPolicyService(UserPolicyRepository(session), AsyncMock())
    rules = [_rule("command.git_push", "deny")]

    global_policy = await service.create(
        scope="global", scope_id="ignored", title="G", description="d", readback="r", rules=rules
    )
    project_policy = await service.create(
        scope="project", scope_id="proj-1", title="P", description="d", readback="r", rules=rules
    )
    await service.create(scope="project", scope_id="proj-2", title="Other", description="d", readback="r", rules=rules)
    job_policy = await service.create(
        scope="job", scope_id="job-1", title="J", description="d", readback="r", rules=rules
    )
    disabled = await service.create(
        scope="job", scope_id="job-1", title="Off", description="d", readback="r", rules=rules, enabled=False
    )
    await session.commit()

    assert global_policy.scope_id is None
    layer = await UserPolicyRepository(session).layer_for_job("job-1")
    assert {item["id"] for item in layer} == {global_policy.id, project_policy.id, job_policy.id}
    assert disabled.id not in {item["id"] for item in layer}
    json.dumps(layer)

    updated = await service.update(disabled.id, enabled=True, title="On")
    assert updated is not None and updated.enabled and updated.title == "On"
    assert await service.delete(job_policy.id)
    assert await service.get(job_policy.id) is None
    assert [item.title for item in await service.list("project", "proj-1")] == ["P"]


async def test_service_rejects_scoped_policy_without_target(session) -> None:
    service = UserPolicyService(UserPolicyRepository(session), AsyncMock())
    with pytest.raises(ValueError):
        await service.create(
            scope="project",
            scope_id=None,
            title="P",
            description="d",
            readback="r",
            rules=[_rule("command.rm", "deny")],
        )


async def test_generate_returns_validated_draft() -> None:
    sidecar = AsyncMock()
    sidecar.complete.return_value = (
        "```json\n"
        + json.dumps(
            {
                "title": "No pushes",
                "readback": "The agent must ask before pushing.",
                "rules": [
                    {
                        "name": "Ask Before Push",
                        "description": "Ask before git push.",
                        "condition": "command.git_push",
                        "action": "require_approval",
                    }
                ],
            }
        )
        + "\n```"
    )
    service = UserPolicyService(AsyncMock(), sidecar)

    draft = await service.generate("ask me before any git push")

    assert draft["title"] == "No pushes"
    assert draft["rules"][0]["name"] == "ask_before_push"
    assert "ask me before any git push" in sidecar.complete.call_args.args[0]


@pytest.mark.parametrize(
    "response",
    [
        json.dumps({"error": "CodePlane cannot see file contents."}),
        json.dumps({"title": "x", "readback": "y", "rules": [_rule("vibes.bad", "deny")]}),
        "not json",
    ],
)
async def test_generate_surfaces_unusable_output_as_value_error(response) -> None:
    sidecar = AsyncMock()
    sidecar.complete.return_value = response
    with pytest.raises(ValueError):
        await UserPolicyService(AsyncMock(), sidecar).generate("something")


async def test_generate_with_empty_sidecar_response_is_connection_error() -> None:
    sidecar = AsyncMock()
    sidecar.complete.return_value = ""
    with pytest.raises(ConnectionError):
        await UserPolicyService(AsyncMock(), sidecar).generate("something")
