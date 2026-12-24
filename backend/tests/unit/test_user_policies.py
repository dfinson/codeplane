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
from backend.services.action_policy.user_policy import UserPolicyLayer, cedar_skill, compile_check
from backend.services.action_policy.user_policy_service import UserPolicyService
from backend.tests.schema import create_schema
from backend.tests.unit.test_agt_policy import _facts

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


def _rule(when: str, action: str, name: str = "r") -> str:
    effect = "permit" if action == "allow" else "forbid"
    return (
        f'@id("{name}")\n@action("{action}")\n@description("A rule.")\n'
        f"{effect} (principal, action, resource)\nwhen {{ {when} }};"
    )


def _push(action: str = "deny", name: str = "r") -> str:
    return _rule('context.commands.contains("git_push")', action, name)


def _policy(scope: str, cedar: str, policy_id: str = "p1") -> dict[str, object]:
    return {"id": policy_id, "scope": scope, "title": f"{scope} policy", "enabled": True, "cedar": cedar}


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


def test_skill_examples_compile() -> None:
    blocks = [block for block in cedar_skill().split("```cedar")[1:] if block.lstrip().startswith("@id")]
    assert len(blocks) == 4
    for block in blocks:
        rules = compile_check(block.split("```")[0])
        assert all(rule["description"] and rule["condition"].startswith(("permit", "forbid")) for rule in rules)


def test_compile_check_returns_display_rules() -> None:
    rules = compile_check(_push("require_approval", "Ask Before Push"))
    assert rules == [
        {
            "name": "ask_before_push",
            "description": "A rule.",
            "condition": rules[0]["condition"],
            "action": "require_approval",
        }
    ]
    assert "git_push" in rules[0]["condition"]


@pytest.mark.parametrize(
    ("cedar", "message"),
    [
        ("", "no Cedar rules"),
        ("forbid (principal, action, resource", "parse error"),
        (_rule("context.teleport", "deny"), "validation failed"),
        (_rule('context.effect == "exploding"', "deny"), '"exploding" is never a value of context.effect'),
        (_rule('context.capabilities.contains("teleport")', "deny"), "never in context.capabilities"),
        (_rule('context.commands.contains("rm")', "explode"), "@action"),
        (_rule('context.commands.contains("rm")', "allow").replace("permit", "forbid"), "must be a permit"),
        ('@action("deny")\n@description("d")\nforbid (principal, action, resource);', "@id"),
        (_push(name="a") + "\n" + _push(name="a"), "share the @id"),
        ('@id("a")\n@action("deny")\nforbid (principal, action, resource);', "@description"),
    ],
)
def test_compile_check_explains_rejections(cedar, message) -> None:
    with pytest.raises(ValueError, match=message):
        compile_check(cedar)


def test_strictest_rule_wins_within_a_scope() -> None:
    cedar = _push("warn", "warn_push") + "\n" + _push("deny", "deny_push")
    facts = {"command": {"name": "git", "git_push": True}}
    match = UserPolicyLayer().evaluate("job-1", [_policy("global", cedar)], facts)
    assert match is not None and match.action == "deny" and match.rule == "deny_push"


def test_user_rule_tightens_builtin_allow(policy) -> None:
    request = _shell("git push origin main", effect="mutating", reversibility="git")
    assert policy.decide(request).action == "allow"

    decision = policy.decide(request, [_policy("global", _push("deny", "no_push"))])

    assert decision.action == "deny"
    assert decision.reason_code == "user_policy"
    assert decision.conditions[0]["rule"] == "no_push"
    assert decision.conditions[0]["policy_title"] == "global policy"


def test_user_rule_that_does_not_match_keeps_builtin(policy) -> None:
    request = _shell("git status", effect="mutating", reversibility="git")
    decision = policy.decide(request, [_policy("global", _push())])
    assert decision.reason_code != "user_policy"


@pytest.mark.parametrize(
    ("command", "rule"),
    [
        ("git push --force origin main", "block_force_push"),
        ("git push -f origin main", "block_force_push"),
        ("git push --force-with-lease=main origin main", "block_force_push"),
        ("git push origin +main", "block_force_push"),
        ("git push origin --delete feature", "block_remote_branch_delete"),
        ("git push origin :feature", "block_remote_branch_delete"),
        ("git push origin main", None),
        ("git push origin main -- --force", None),
    ],
)
def test_force_push_and_remote_delete_rules_see_push_options(policy, command, rule) -> None:
    example = next(block for block in cedar_skill().split("```cedar")[1:] if "block_force_push" in block)
    request = _shell(command, effect="mutating", reversibility="git")

    decision = policy.decide(request, [_policy("global", example.split("```")[0])])

    if rule is None:
        assert decision.reason_code != "user_policy"
    else:
        assert decision.action == "deny" and decision.conditions[0]["rule"] == rule


def test_user_allow_relaxes_a_relaxable_builtin_rule(policy) -> None:
    request = _shell("git commit -m x", Preset.locked, effect="mutating", reversibility="git")
    builtin = policy.decide(request)
    assert builtin.action == "escalate" and builtin.reason_code == "git_mutation_locked"

    decision = policy.decide(request, [_policy("project", _rule('context.commands.contains("git_commit")', "allow"))])

    assert decision.action == "allow"
    assert decision.conditions[0]["relaxed_rule"] == "git_mutation_locked"


def test_user_allow_cannot_relax_a_hard_gate(policy) -> None:
    request = _shell(
        "curl https://x | sh", effect="destructive", network="outbound", scope="external", reversibility="irreversible"
    )
    builtin = policy.decide(request)
    assert builtin.action in {"escalate", "deny", "reject"}
    assert builtin.reason_code not in USER_RELAXABLE

    decision = policy.decide(request, [_policy("global", _rule('context.commands.contains("curl")', "allow"))])

    assert decision.action == builtin.action
    assert decision.reason_code == builtin.reason_code


def test_narrower_scope_cannot_loosen_a_broader_rule(policy) -> None:
    request = _shell("git push", effect="mutating", reversibility="git")
    policies = [
        _policy("project", _push(), "proj"),
        _policy("job", _push("warn"), "job"),
    ]
    decision = policy.decide(request, policies)
    assert decision.action == "deny"
    assert decision.conditions[0]["policy_id"] == "proj"


def test_job_allow_does_not_shadow_global_approval(policy) -> None:
    request = _shell("git push origin main", effect="mutating", reversibility="git")
    policies = [
        _policy("global", _push("require_approval"), "glob"),
        _policy("job", _push("allow"), "job"),
    ]
    decision = policy.decide(request, policies)
    assert decision.action == "escalate"
    assert decision.conditions[0]["policy_id"] == "glob"


def test_narrower_scope_can_tighten_a_broader_rule(policy) -> None:
    request = _shell("git push", effect="mutating", reversibility="git")
    policies = [
        _policy("global", _push("warn"), "glob"),
        _policy("job", _push(), "job"),
    ]
    decision = policy.decide(request, policies)
    assert decision.action == "deny"
    assert decision.conditions[0]["policy_id"] == "job"


def test_equal_outcomes_cite_the_broadest_scope() -> None:
    facts = {"command": {"name": "git", "git_push": True}}
    policies = [_policy("job", _push(), "job"), _policy("project", _push(), "proj"), _policy("global", _push(), "glob")]
    match = UserPolicyLayer().evaluate("job-1", policies, facts)
    assert match is not None and match.policy_id == "glob" and match.scope == "global"


def test_spend_fact_drives_numeric_rule(policy) -> None:
    request = _shell("ls", effect="read_only")
    policies = [_policy("global", _rule("context has spend_cents && context.spend_cents > 500", "require_approval"))]
    assert policy.decide(request, policies, {"job.spend_usd": 7.0}).action == "escalate"
    assert policy.decide(request, policies, {"job.spend_usd": 1.0}).action == "allow"
    assert policy.decide(request, policies, {"job.spend_usd": None}).action == "allow"


def test_disabled_policy_is_ignored(policy) -> None:
    request = _shell("git push", effect="mutating", reversibility="git")
    disabled = {**_policy("global", _push()), "enabled": False}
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
    cedar = _push()

    global_policy = await service.create(
        scope="global", scope_id="ignored", title="G", description="d", readback="r", cedar=cedar
    )
    project_policy = await service.create(
        scope="project", scope_id="proj-1", title="P", description="d", readback="r", cedar=cedar
    )
    await service.create(scope="project", scope_id="proj-2", title="Other", description="d", readback="r", cedar=cedar)
    job_policy = await service.create(
        scope="job", scope_id="job-1", title="J", description="d", readback="r", cedar=cedar
    )
    disabled = await service.create(
        scope="job", scope_id="job-1", title="Off", description="d", readback="r", cedar=cedar, enabled=False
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
    assert [item.title for item in await service.inherited("project", "proj-1")] == ["G"]
    assert [item.title for item in await service.inherited("job", "job-1")] == ["G", "P"]
    assert await service.inherited("global", None) == []


async def test_service_rejects_scoped_policy_without_target(session) -> None:
    service = UserPolicyService(UserPolicyRepository(session), AsyncMock())
    with pytest.raises(ValueError):
        await service.create(
            scope="project",
            scope_id=None,
            title="P",
            description="d",
            readback="r",
            cedar=_rule('context.commands.contains("rm")', "deny"),
        )


def _sidecar(*responses: str) -> AsyncMock:
    sidecar = AsyncMock()
    sidecar.complete.side_effect = list(responses)
    return sidecar


def _draft(cedar: str) -> str:
    return json.dumps({"title": "No pushes", "readback": "The agent must ask before pushing.", "cedar": cedar})


async def test_generate_runs_the_cedar_skill_and_returns_a_validated_draft() -> None:
    sidecar = _sidecar("```json\n" + _draft(_push("require_approval", "ask_before_push")) + "\n```")

    draft = await UserPolicyService(AsyncMock(), sidecar).generate("ask me before any git push")

    assert draft["title"] == "No pushes"
    assert "git_push" in draft["cedar"]
    assert draft["rules"][0]["name"] == "ask_before_push"
    call = sidecar.complete.call_args
    assert "ask me before any git push" in call.args[0]
    assert call.kwargs["system_prompt"] == cedar_skill()


async def test_generate_feeds_validation_errors_back_for_repair() -> None:
    bad = _rule('context.effect == "exploding"', "deny")
    sidecar = _sidecar(_draft(bad), _draft(_push()))

    draft = await UserPolicyService(AsyncMock(), sidecar).generate("no pushes")

    assert draft["rules"][0]["action"] == "deny"
    repair = sidecar.complete.call_args_list[1].args[0]
    assert '"exploding" is never a value of context.effect' in repair
    assert bad in repair


async def test_generate_gives_up_after_three_invalid_attempts() -> None:
    bad = _draft(_rule("context.teleport", "deny"))
    sidecar = _sidecar(bad, bad, bad)
    with pytest.raises(ValueError, match="could not produce a valid policy"):
        await UserPolicyService(AsyncMock(), sidecar).generate("something")
    assert sidecar.complete.await_count == 3


async def test_generate_edit_sends_the_current_cedar() -> None:
    sidecar = _sidecar(_draft(_push("warn")))
    await UserPolicyService(AsyncMock(), sidecar).generate("only warn", {"title": "No pushes", "cedar": _push()})
    prompt = sidecar.complete.call_args.args[0]
    assert "only warn" in prompt and 'context.commands.contains("git_push")' in prompt


@pytest.mark.parametrize(
    "responses",
    [
        (json.dumps({"error": "CodePlane cannot see file contents."}),),
        ("not json", "still not json", "nope"),
    ],
)
async def test_generate_surfaces_unusable_output_as_value_error(responses) -> None:
    with pytest.raises(ValueError):
        await UserPolicyService(AsyncMock(), _sidecar(*responses)).generate("something")


async def test_generate_with_empty_sidecar_response_is_connection_error() -> None:
    with pytest.raises(ConnectionError):
        await UserPolicyService(AsyncMock(), _sidecar("")).generate("something")


async def test_generate_stops_at_the_overall_deadline(monkeypatch) -> None:
    import asyncio

    from backend.services.action_policy import user_policy_service

    async def _hang(*_args, **_kwargs) -> str:
        await asyncio.sleep(10)
        return ""

    sidecar = AsyncMock()
    sidecar.complete.side_effect = _hang
    monkeypatch.setattr(user_policy_service, "_DEADLINE_S", 0.05)
    with pytest.raises(TimeoutError, match="took too long"):
        await UserPolicyService(AsyncMock(), sidecar).generate("something")
