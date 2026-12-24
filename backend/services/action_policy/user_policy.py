"""User-authored safety policies, stored as Cedar and evaluated with cedarpy.

People write policies in plain English. A sidecar equipped with the Cedar policy skill
(``skills/cedar-policy/SKILL.md``) compiles the English into Cedar over the fixed
``CodePlane`` schema below, and every compiled policy set is parsed and validated against
that schema before it is stored. Cedar is the policy language the Microsoft Agent
Governance Toolkit's Cedar backend evaluates; CodePlane calls cedarpy directly so it can
report which annotated rule matched.

Each Cedar policy carries three annotations: ``@id`` (a snake_case rule name),
``@action`` (``deny``, ``require_approval``, ``warn`` or ``allow``) and ``@description``
(one plain-English sentence). ``allow`` rules are ``permit`` policies, the rest ``forbid``.

Global, project and job policies are evaluated together and the strictest matching rule
wins, so a narrower scope can add or tighten rules but never loosen a broader one. When
scopes tie on the outcome, the broadest scope is reported, since that is the rule a
person would have to change to change the decision.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import cedarpy
import structlog

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

log = structlog.get_logger()

UserScope = Literal["global", "project", "job"]
UserAction = Literal["allow", "warn", "require_approval", "deny"]
USER_SCOPES: tuple[UserScope, ...] = ("global", "project", "job")
USER_ACTIONS: tuple[UserAction, ...] = ("allow", "warn", "require_approval", "deny")
# Stricter actions rank higher.
ACTION_RANK: dict[str, int] = {"allow": 0, "warn": 1, "require_approval": 2, "deny": 3}
_SCOPE_BREADTH: dict[str, int] = {"job": 0, "project": 1, "global": 2}
MAX_RULES = 12
MAX_CEDAR_LENGTH = 12_000

CAPABILITIES = (
    "credential_exposure",
    "raw_device_write",
    "filesystem_format",
    "persistence_write",
    "fork_bomb",
    "network_exec",
    "privilege_change",
    "external_service_write",
)
STRUCTURES = ("pipeline", "redirection", "substitution", "encoded", "script", "compound")
ENUM_ATTRIBUTES: dict[str, tuple[str, ...]] = {
    "effect": ("read_only", "mutating", "destructive", "unknown"),
    "scope": ("workspace", "external", "mixed", "unknown"),
    "network": ("none", "outbound", "unknown"),
    "reversibility": ("not_applicable", "git", "external", "irreversible", "unknown"),
    "mechanism": ("file", "shell", "mcp", "sdk", "unknown"),
    "preset": ("autonomous", "supervised", "locked"),
}
SET_VALUES: dict[str, tuple[str, ...]] = {"capabilities": CAPABILITIES, "structures": STRUCTURES}

CEDAR_SCHEMA = """\
namespace CodePlane {
  entity Agent;
  entity Target;
  action "use" appliesTo {
    principal: [Agent],
    resource: [Target],
    context: {
      effect: String,
      scope: String,
      network: String,
      reversibility: String,
      mechanism: String,
      preset: String,
      command_name: String,
      commands: Set<String>,
      flags: Set<String>,
      capabilities: Set<String>,
      structures: Set<String>,
      budget_pressure: Bool,
      mcp_instruction: Bool,
      mcp_drift: Bool,
      path_protected: Bool,
      spend_cents?: Long,
    },
  };
}
"""

SKILL_PATH = Path(__file__).parent / "skills" / "cedar-policy" / "SKILL.md"

_IDENT = re.compile(r"[^a-z0-9_]+")
_ENUM_COMPARE = re.compile(r'context\.(\w+)\s*[!=]=\s*"([^"]*)"|"([^"]*)"\s*[!=]=\s*context\.(\w+)')
_SET_CONTAINS = re.compile(r'context\.(capabilities|structures)\)?\.contains\("([^"]*)"\)')
_SET_CONTAINS_MANY = re.compile(r"context\.(capabilities|structures)\)?\.contains(?:Any|All)\(\[([^\]]*)\]\)")


def identifier(value: str | None) -> str | None:
    """Fold a program name into the lowercase identifier form used in ``context.commands``."""
    if not value:
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1].lower()
    name = name.removesuffix(".exe")
    name = _IDENT.sub("_", name).strip("_")
    return name or None


def command_flags(arguments: Sequence[str], program: str | None = None) -> set[str]:
    """Option names a command was given, in ``context.flags`` form.

    ``--force`` and ``--force=1`` become ``force``, ``--force-with-lease`` becomes
    ``force_with_lease`` and bundled short options such as ``-rf`` become ``r`` and ``f``.
    Arguments after a bare ``--`` are operands, not options. For ``git push`` the refspec
    forms ``+ref`` (force) and ``:ref`` (delete) also add ``force`` and ``delete``.
    """
    flags: set[str] = set()
    operands: list[str] = []
    for index, argument in enumerate(arguments):
        if argument == "--":
            operands.extend(arguments[index + 1 :])
            break
        if argument.startswith("--"):
            name = identifier(argument[2:].split("=", 1)[0])
            if name:
                flags.add(name)
        elif argument.startswith("-") and len(argument) > 1 and argument[1].isalpha():
            flags.update(letter.lower() for letter in argument[1:] if letter.isalnum())
        else:
            operands.append(argument)
    if identifier(program) == "git" and operands[:1] == ["push"]:
        for refspec in operands[2:]:
            if refspec.startswith("+"):
                flags.add("force")
            elif refspec.startswith(":") and len(refspec) > 1:
                flags.add("delete")
    return flags


@lru_cache(maxsize=1)
def cedar_skill() -> str:
    """The Cedar policy skill the compiling sidecar runs with."""
    return SKILL_PATH.read_text(encoding="utf-8")


def cedar_context(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten ``agt_policy.facts_context`` output into the Cedar request context."""
    action = facts.get("action") or {}
    command = facts.get("command") or {}
    capability = facts.get("capability") or {}
    structure = facts.get("structure") or {}
    job = facts.get("job") or {}
    context: dict[str, Any] = {
        **{name: str(action.get(name) or "unknown") for name in ("effect", "scope", "network", "reversibility")},
        "mechanism": str(action.get("mechanism") or "unknown"),
        "preset": str(job.get("preset") or ""),
        "command_name": str(command.get("name") or ""),
        "commands": sorted(name for name, value in command.items() if name != "name" and value is True),
        "flags": sorted(str(flag) for flag in facts.get("flags") or ()),
        "capabilities": sorted(name for name, value in capability.items() if value),
        "structures": sorted(name for name, value in structure.items() if value),
        "budget_pressure": bool((facts.get("budget") or {}).get("pressure")),
        "mcp_instruction": bool((facts.get("mcp") or {}).get("instruction")),
        "mcp_drift": bool((facts.get("mcp") or {}).get("drift")),
        "path_protected": bool((facts.get("path") or {}).get("protected")),
    }
    spend = job.get("spend_usd")
    if isinstance(spend, int | float) and not isinstance(spend, bool):
        context["spend_cents"] = round(spend * 100)
    return context


def _parse_error(cedar: str) -> str:
    try:
        cedarpy.format_policies(cedar)
    except ValueError as exc:
        return str(exc).strip() or "the Cedar text does not parse"
    return "the Cedar text does not parse"


def _check_literals(cedar: str) -> None:
    """Reject comparisons against values CodePlane never produces, so typos cannot silently never match."""
    for match in _ENUM_COMPARE.finditer(cedar):
        attribute = match.group(1) or match.group(4)
        value = match.group(2) if match.group(1) else match.group(3)
        allowed = ENUM_ATTRIBUTES.get(attribute)
        if allowed is not None and value not in allowed:
            raise ValueError(f'"{value}" is never a value of context.{attribute}; use one of {", ".join(allowed)}')
    pairs = [(m.group(1), m.group(2)) for m in _SET_CONTAINS.finditer(cedar)]
    for match in _SET_CONTAINS_MANY.finditer(cedar):
        pairs.extend((match.group(1), item.strip().strip('"')) for item in match.group(2).split(",") if item.strip())
    for attribute, value in pairs:
        if value not in SET_VALUES[attribute]:
            raise ValueError(
                f'"{value}" is never in context.{attribute}; use one of {", ".join(SET_VALUES[attribute])}'
            )


def compile_check(cedar: str) -> list[dict[str, Any]]:
    """Parse and validate a Cedar policy set and return its rules for display.

    Raises ``ValueError`` with a message a model or a person can act on. Each returned
    rule is ``{name, description, condition, action}`` where ``condition`` is that
    policy's formatted Cedar without its annotations.
    """
    text = (cedar or "").strip()
    if not text:
        raise ValueError("The policy has no Cedar rules")
    if len(text) > MAX_CEDAR_LENGTH:
        raise ValueError(f"The Cedar policy is longer than {MAX_CEDAR_LENGTH} characters")
    try:
        parsed = json.loads(cedarpy.policies_to_json_str(text))
    except ValueError as exc:
        raise ValueError(f"Cedar parse error: {str(exc).strip() or _parse_error(text)}") from exc
    if parsed.get("templates"):
        raise ValueError("Policy templates (?principal, ?resource) are not supported; write static policies")
    policies: dict[str, Any] = parsed.get("staticPolicies") or {}
    if not policies:
        raise ValueError("The policy has no Cedar rules")
    if len(policies) > MAX_RULES:
        raise ValueError(f"A policy can have at most {MAX_RULES} rules")
    result = cedarpy.validate_policies(text, CEDAR_SCHEMA)
    if not result.validation_passed:
        errors = "; ".join(str(error) for error in result.errors) or _parse_error(text)
        raise ValueError(f"Cedar validation failed: {errors}")
    _check_literals(text)
    rules: list[dict[str, Any]] = []
    names: set[str] = set()
    for key, policy in policies.items():
        annotations = policy.get("annotations") or {}
        name = identifier(annotations.get("id"))
        if not name:
            raise ValueError(f"Rule {key} needs an @id annotation")
        if name in names:
            raise ValueError(f"Two rules share the @id {name}")
        names.add(name)
        action = str(annotations.get("action") or "")
        if action not in USER_ACTIONS:
            raise ValueError(f"Rule {name} needs @action set to one of {', '.join(USER_ACTIONS)}")
        expected = "permit" if action == "allow" else "forbid"
        if policy.get("effect") != expected:
            raise ValueError(f"Rule {name} has @action {action} so it must be a {expected} policy")
        description = str(annotations.get("description") or "").strip()
        if not description:
            raise ValueError(f"Rule {name} needs a plain-English @description")
        single = {"staticPolicies": {"p": policy}, "templates": {}, "templateLinks": []}
        formatted = cedarpy.format_policies(cedarpy.policies_from_json_str(json.dumps(single)))
        condition = "\n".join(line for line in formatted.strip().splitlines() if not line.startswith("@"))
        rules.append({"name": name, "description": description, "condition": condition, "action": action})
    return rules


@dataclass(frozen=True, slots=True)
class UserPolicyMatch:
    action: UserAction
    policy_id: str
    policy_title: str
    scope: UserScope
    rule: str
    description: str

    def condition(self) -> dict[str, object]:
        return {
            "condition": "user_policy_rule",
            "policy_id": self.policy_id,
            "policy_title": self.policy_title,
            "scope": self.scope,
            "rule": self.rule,
            "rule_description": self.description,
            "rule_action": self.action,
        }


@dataclass(frozen=True, slots=True)
class _CompiledScope:
    text: str
    # Cedar's positional policy id -> (policy record, annotations)
    owners: dict[str, tuple[Mapping[str, Any], Mapping[str, Any]]]


def _compile_scope(policies: Sequence[Mapping[str, Any]]) -> _CompiledScope:
    text = "\n\n".join(str(policy["cedar"]).strip() for policy in policies)
    parsed = json.loads(cedarpy.policies_to_json_str(text))
    statics: dict[str, Any] = parsed.get("staticPolicies") or {}
    owners: dict[str, tuple[Mapping[str, Any], Mapping[str, Any]]] = {}
    index = 0
    for policy in policies:
        count = len(json.loads(cedarpy.policies_to_json_str(str(policy["cedar"]))).get("staticPolicies") or {})
        for _ in range(count):
            key = f"policy{index}"
            owners[key] = (policy, statics[key].get("annotations") or {})
            index += 1
    return _CompiledScope(text=text, owners=owners)


class UserPolicyLayer:
    """Cedar evaluation over one job's applicable user policies, cached by content."""

    def __init__(self) -> None:
        self._cache: dict[str, _CompiledScope] = {}

    @staticmethod
    def key(policies: Sequence[Mapping[str, Any]]) -> str:
        return hashlib.sha256(json.dumps(list(policies), sort_keys=True, default=str).encode()).hexdigest()

    def _compiled(self, policies: Sequence[Mapping[str, Any]]) -> _CompiledScope:
        key = self.key(policies)
        compiled = self._cache.get(key)
        if compiled is None:
            if len(self._cache) > 64:
                self._cache.clear()
            compiled = self._cache[key] = _compile_scope(policies)
        return compiled

    def evaluate(
        self, job_id: str, policies: Sequence[Mapping[str, Any]], facts: Mapping[str, Any]
    ) -> UserPolicyMatch | None:
        """Return the deciding rule, or None when no user rule has an opinion.

        Raises when Cedar cannot evaluate a request, so the caller fails closed.
        """
        active = [
            policy for policy in policies if policy.get("enabled", True) and str(policy.get("cedar") or "").strip()
        ]
        if not active:
            return None
        request = {
            "principal": f'CodePlane::Agent::"{job_id}"',
            "action": 'CodePlane::Action::"use"',
            "resource": 'CodePlane::Target::"action"',
            "context": cedar_context(facts),
        }
        compiled = self._compiled(active)
        result = cedarpy.is_authorized(request, compiled.text, [], schema=CEDAR_SCHEMA)
        if result.diagnostics.errors:
            raise RuntimeError("Cedar could not evaluate a user policy: " + "; ".join(result.diagnostics.errors))
        matched = [compiled.owners[reason] for reason in result.diagnostics.reasons if reason in compiled.owners]
        if not matched:
            return None
        policy, annotations = max(
            matched,
            key=lambda item: (
                ACTION_RANK.get(str(item[1].get("action")), 3),
                _SCOPE_BREADTH.get(str(item[0].get("scope")), 0),
            ),
        )
        action = str(annotations.get("action"))
        scope = str(policy.get("scope"))
        return UserPolicyMatch(
            action=action if action in USER_ACTIONS else "deny",
            policy_id=str(policy["id"]),
            policy_title=str(policy.get("title") or ""),
            scope=scope if scope in USER_SCOPES else "global",
            rule=str(annotations.get("id") or ""),
            description=str(annotations.get("description") or ""),
        )
