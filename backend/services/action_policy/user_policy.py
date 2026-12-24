"""User-authored policies, evaluated by AGT over the facts CodePlane extracts for each action.

People write policies in plain English. The sidecar turns the English into AGT rules
whose conditions only reference the documented fact vocabulary below, and AGT's
``PolicyEngine`` evaluates them. Global policies load at AGT's ``global`` scope, project
policies at ``tenant`` and job policies at ``agent``, so AGT's ``most_specific_wins``
strategy lets a job policy override a project policy, which overrides a global one.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import structlog

if TYPE_CHECKING:
    from agentmesh.governance.policy import PolicyEngine

log = structlog.get_logger()

UserScope = Literal["global", "project", "job"]
UserAction = Literal["allow", "warn", "require_approval", "deny"]
USER_SCOPES: tuple[UserScope, ...] = ("global", "project", "job")
USER_ACTIONS: tuple[UserAction, ...] = ("allow", "warn", "require_approval", "deny")
AGT_SCOPE: dict[str, str] = {"global": "global", "project": "tenant", "job": "agent"}
MAX_RULES = 12
MAX_CONDITION_LENGTH = 600

# Fact name -> allowed string values. Booleans are listed in BOOLEAN_FACTS.
ENUM_FACTS: dict[str, tuple[str, ...]] = {
    "action.effect": ("read_only", "mutating", "destructive", "unknown"),
    "action.scope": ("workspace", "external", "mixed", "unknown"),
    "action.network": ("none", "outbound", "unknown"),
    "action.reversibility": ("not_applicable", "git", "external", "irreversible", "unknown"),
    "action.mechanism": ("file", "shell", "mcp", "sdk", "unknown"),
    "job.preset": ("autonomous", "supervised", "locked"),
}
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
BOOLEAN_FACTS: tuple[str, ...] = (
    *(f"capability.{name}" for name in CAPABILITIES),
    *(f"structure.{name}" for name in STRUCTURES),
    "budget.pressure",
    "mcp.instruction",
    "mcp.drift",
    "path.protected",
)
NUMERIC_FACTS: tuple[str, ...] = ("job.spend_usd",)
# Open families: any identifier after the prefix is a valid boolean fact.
OPEN_FAMILIES = ("command.",)
FREE_STRING_FACTS = ("command.name",)

FACT_VOCABULARY = (
    """\
Facts available for every action the agent attempts (use only these):
- action.effect: one of read_only, mutating, destructive, unknown
- action.scope: one of workspace, external, mixed, unknown (where the action lands)
- action.network: one of none, outbound, unknown
- action.reversibility: one of not_applicable, git, external, irreversible, unknown
- action.mechanism: one of file, shell, mcp, sdk, unknown
- job.preset: one of autonomous, supervised, locked
- job.spend_usd: number, verified US dollars this job has spent so far
- capability.<name>: true when the action has that capability. Names: """
    + ", ".join(CAPABILITIES)
    + """
- structure.<name>: true when the shell command uses that structure. Names: """
    + ", ".join(STRUCTURES)
    + """
- command.name: the first shell command's program name, lowercase, non-word characters replaced with _
- command.<program>: true when the shell command runs that program anywhere (for example command.curl, command.rm)
- command.<program>_<subcommand>: true when that program runs with that first argument
  (for example command.git_push, command.npm_publish, command.docker_run)
- budget.pressure: true when the job is close to its action budget
- mcp.instruction: true when an MCP tool definition carries instructions to the model
- mcp.drift: true when an MCP tool definition changed since it was first seen
- path.protected: true when the action writes to a protected path
"""
)

_IDENT = re.compile(r"[^a-z0-9_]+")
_PATH = r"[A-Za-z_]\w*(?:\.\w+)*"
_EQ = re.compile(rf"^({_PATH})\s*(==|!=)\s*'([^'\"]+)'$")
_IN = re.compile(rf"^({_PATH})\s+in\s+\[([^\]]*)\]$")
_CMP = re.compile(rf"^({_PATH})\s*(>=|<=|>|<)\s*(\d+(?:\.\d+)?)$")
_BOOL = re.compile(rf"^({_PATH})$")


def identifier(value: str | None) -> str | None:
    """Fold a program name into the identifier form AGT dotted paths accept."""
    if not value:
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1].lower()
    name = name.removesuffix(".exe")
    name = _IDENT.sub("_", name).strip("_")
    return name or None


def _check_value(path: str, value: str) -> None:
    if path in ENUM_FACTS:
        if value not in ENUM_FACTS[path]:
            raise ValueError(f"'{value}' is not a known value of {path}")
    elif path not in FREE_STRING_FACTS:
        raise ValueError(f"{path} cannot be compared with a text value")


def _check_boolean(path: str) -> None:
    if path in BOOLEAN_FACTS:
        return
    for family in OPEN_FAMILIES:
        rest = path.removeprefix(family)
        if rest != path and rest and rest != "name" and re.fullmatch(r"[a-z0-9_]+", rest):
            return
    raise ValueError(f"{path} is not a known yes/no fact")


def validate_condition(condition: str) -> None:
    """Accept only AGT condition syntax over the documented fact vocabulary."""
    if not condition or len(condition) > MAX_CONDITION_LENGTH:
        raise ValueError("Each rule needs a condition shorter than 600 characters")
    if "(" in condition or ")" in condition:
        raise ValueError("Conditions cannot use parentheses")
    for disjunct in condition.split(" or "):
        for atom in disjunct.split(" and "):
            atom = atom.strip()
            if match := _EQ.match(atom):
                _check_value(match.group(1), match.group(3))
            elif match := _IN.match(atom):
                values = [item.strip().strip("'\"") for item in match.group(2).split(",") if item.strip()]
                if not values:
                    raise ValueError("An 'in' list needs at least one value")
                for value in values:
                    _check_value(match.group(1), value)
            elif match := _CMP.match(atom):
                if match.group(1) not in NUMERIC_FACTS:
                    raise ValueError(f"{match.group(1)} is not a number")
            elif match := _BOOL.match(atom):
                _check_boolean(match.group(1))
            else:
                raise ValueError(f"'{atom}' is not a condition the policy engine understands")


def normalize_rules(raw: object) -> list[dict[str, Any]]:
    """Validate generated rules and return them in the stored shape.

    Each rule is ``{name, description, condition, action}``. Earlier rules take
    precedence, which becomes the AGT priority.
    """
    if not isinstance(raw, list) or not raw:
        raise ValueError("A policy needs at least one rule")
    if len(raw) > MAX_RULES:
        raise ValueError(f"A policy can have at most {MAX_RULES} rules")
    rules: list[dict[str, Any]] = []
    names: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("Each rule must be an object")
        name = identifier(str(item.get("name") or "")) or f"rule_{len(rules) + 1}"
        if name in names:
            name = f"{name}_{len(rules) + 1}"
        names.add(name)
        description = str(item.get("description") or "").strip()
        if not description:
            raise ValueError(f"Rule {name} needs a plain-English description")
        condition = str(item.get("condition") or "").strip()
        validate_condition(condition)
        action = str(item.get("action") or "").strip()
        if action not in USER_ACTIONS:
            raise ValueError(f"Rule {name} has an unknown action '{action}'")
        rules.append({"name": name, "description": description, "condition": condition, "action": action})
    _load_into_agt([{"id": "validation", "scope": "global", "title": "validation", "rules": rules}])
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


def _agt_policy_name(policy: Mapping[str, Any]) -> str:
    return f"user:{policy['scope']}:{policy['id']}"


def _load_into_agt(policies: Sequence[Mapping[str, Any]]) -> PolicyEngine:
    from agentmesh.governance.policy import Policy, PolicyEngine

    engine = PolicyEngine(conflict_strategy="most_specific_wins")
    for policy in policies:
        rules = list(policy.get("rules") or ())
        engine.load_policy(
            Policy.model_validate(
                {
                    "name": _agt_policy_name(policy),
                    "description": str(policy.get("title") or ""),
                    "agents": ["*"],
                    "scope": AGT_SCOPE[str(policy["scope"])],
                    # No user rule matching means the user has no opinion about this action.
                    "default_action": "allow",
                    "rules": [
                        {
                            "name": rule["name"],
                            "description": rule["description"],
                            "condition": rule["condition"],
                            "action": rule["action"],
                            "priority": 100 + len(rules) - index,
                            "stage": "pre_tool",
                        }
                        for index, rule in enumerate(rules)
                    ],
                }
            )
        )
    return engine


class UserPolicyLayer:
    """An AGT engine over one job's applicable user policies, cached by content."""

    def __init__(self) -> None:
        self._cache: dict[str, PolicyEngine] = {}

    @staticmethod
    def key(policies: Sequence[Mapping[str, Any]]) -> str:
        return hashlib.sha256(json.dumps(list(policies), sort_keys=True, default=str).encode()).hexdigest()

    def evaluate(
        self, job_id: str, policies: Sequence[Mapping[str, Any]], facts: Mapping[str, Any]
    ) -> UserPolicyMatch | None:
        active = [policy for policy in policies if policy.get("enabled", True) and policy.get("rules")]
        if not active:
            return None
        key = self.key(active)
        engine = self._cache.get(key)
        if engine is None:
            if len(self._cache) > 64:
                self._cache.clear()
            engine = self._cache[key] = _load_into_agt(active)
        result = engine.evaluate(job_id, dict(facts), stage="pre_tool")
        if result.matched_rule is None or result.action not in USER_ACTIONS:
            return None
        policy = next((item for item in active if _agt_policy_name(item) == result.policy_name), None)
        if policy is None:
            return None
        rule = next((item for item in policy["rules"] if item["name"] == result.matched_rule), None)
        return UserPolicyMatch(
            action=result.action,
            policy_id=str(policy["id"]),
            policy_title=str(policy.get("title") or ""),
            scope=policy["scope"],
            rule=str(result.matched_rule),
            description=str(rule["description"]) if rule else "",
        )
