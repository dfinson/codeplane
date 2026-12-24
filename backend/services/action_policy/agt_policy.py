"""Stateless AGT rule selection over locally constructed, evidence-bound facts."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any, Literal

import structlog

from backend.services.action_policy.classifier import Preset
from backend.services.action_policy.user_policy import (
    CAPABILITIES,
    STRUCTURES,
    UserPolicyLayer,
    command_flags,
    identifier,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agentmesh.governance.policy import PolicyEngine

    from backend.models.action_assessment import ActionAssessment
    from backend.services.action_policy.syntax import SyntaxFacts
    from backend.services.git.git_service import GitRecoveryWitness

log = structlog.get_logger()
POLICY_VERSION = "cp-policy-v1"
Condition = dict[str, object]


@dataclass(frozen=True, slots=True)
class PolicyInput:
    job_id: str
    preset: Preset
    assessment: ActionAssessment | None = None
    syntax: SyntaxFacts | None = None
    terminal: bool = False
    paused: bool = False
    disabled: bool = False
    stale: bool = False
    hard_gate: bool = False
    protected_write: bool = False
    mcp_instruction: bool = False
    mcp_drift: bool = False
    budget_pressure: bool = False
    accounting_unresolved: bool = False
    trusted_file_read: bool = False
    local_effect: Literal["read_only", "mutating", "destructive", "unknown"] | None = None
    local_network: Literal["none", "outbound", "unknown"] | None = None
    local_scope: Literal["workspace", "external", "mixed", "unknown"] | None = None
    local_reversibility: Literal["not_applicable", "git", "external", "irreversible", "unknown"] | None = None
    git_recovery: GitRecoveryWitness | None = None


@dataclass(frozen=True, slots=True)
class FactDecision:
    action: Literal["allow", "warn", "escalate", "deny", "reject"]
    reason_code: str
    individual_human: bool
    monitor_eligible: bool = False
    policy_version: str = POLICY_VERSION
    risk_score: int | None = None
    risk_band: str = "unknown"
    # The matched rule's conditions that held, as structured facts (see _conditions).
    conditions: tuple[Condition, ...] = ()

    def trigger(self) -> dict[str, object]:
        """The structured record of what made policy reach this decision."""
        rule = next(((action, priority) for name, action, priority in _RULES if name == self.reason_code), None)
        trigger: dict[str, object] = {
            "policy_version": self.policy_version,
            "rule": self.reason_code,
            "conditions": [dict(condition) for condition in self.conditions],
        }
        if rule is not None:
            trigger["rule_action"], trigger["rule_priority"] = rule
        elif self.reason_code == "user_policy" and self.conditions:
            trigger["rule_action"] = self.conditions[0].get("rule_action")
        return trigger


_RULES = (
    ("execution_ineligible", "deny", 1000),
    ("hard_gate", "deny", 900),
    ("incomplete_evidence", "require_approval", 800),
    ("budget_pressure", "require_approval", 750),
    ("external_mutation", "require_approval", 700),
    ("git_mutation_autonomous", "allow", 630),
    ("git_mutation_supervised", "warn", 620),
    ("git_mutation_locked", "require_approval", 610),
    ("readonly_shell_locked", "warn", 510),
    ("known_read", "allow", 500),
    ("unknown_combination", "require_approval", 0),
)
_HARD_CAPABILITIES = frozenset(
    {
        "credential_exposure",
        "raw_device_write",
        "filesystem_format",
        "persistence_write",
        "fork_bomb",
        "network_exec",
        "privilege_change",
    }
)


def _context(request: PolicyInput) -> dict[str, bool]:
    return {rule: bool(fired) for rule, fired in _conditions(request).items()}


def _resolved(request: PolicyInput) -> dict[str, str]:
    """The effect, network, scope and reversibility after merging assessment and local inspection."""
    facts = request.assessment
    effect = facts.effect if facts is not None else "read_only" if request.trusted_file_read else "unknown"
    network = facts.network if facts is not None else "none" if request.trusted_file_read else "unknown"
    scope = facts.scope if facts is not None else "workspace" if request.trusted_file_read else "unknown"
    reversibility = facts.reversibility if facts is not None else "not_applicable"
    if request.local_effect == "destructive" or (
        request.local_effect == "mutating" and effect in {"read_only", "unknown"}
    ):
        effect = request.local_effect
    if request.local_network == "outbound":
        network = request.local_network
    if request.local_scope == "mixed" or (request.local_scope == "external" and scope in {"workspace", "unknown"}):
        scope = request.local_scope
    if request.local_reversibility == "irreversible" or (
        request.local_reversibility == "external" and reversibility in {"not_applicable", "git", "unknown"}
    ):
        reversibility = request.local_reversibility
    if effect == "mutating" and reversibility == "git" and request.local_reversibility != "git":
        reversibility = "unknown"
    return {"effect": effect, "network": network, "scope": scope, "reversibility": reversibility}


def facts_context(request: PolicyInput, extra: Mapping[str, object] | None = None) -> dict[str, object]:
    """The documented action facts (see the cedar-policy skill) as an AGT context."""
    resolved = _resolved(request)
    facts = request.assessment
    capabilities = set(facts.capabilities) if facts is not None else set()
    structures = set(facts.structure) if facts is not None else set()
    if request.syntax is not None:
        structures |= set(request.syntax.structures)
    commands: dict[str, object] = {}
    flags: set[str] = set()
    first: str | None = None
    if request.syntax is not None:
        for command in request.syntax.commands:
            name = identifier(command.name)
            if name is None or name == "name":
                continue
            first = first or name
            commands[name] = True
            sub = identifier(next((arg for arg in command.arguments if arg and not arg.startswith("-")), None))
            if sub:
                commands[f"{name}_{sub}"] = True
            flags |= command_flags([arg for arg in command.arguments if arg], command.name)
    commands["name"] = first
    context: dict[str, object] = {
        "action": {
            **resolved,
            "mechanism": facts.mechanism if facts is not None else "file" if request.trusted_file_read else "unknown",
        },
        "capability": {name: name in capabilities for name in CAPABILITIES},
        "structure": {name: name in structures for name in STRUCTURES},
        "command": commands,
        "flags": sorted(flags),
        "job": {"preset": str(request.preset), "spend_usd": None},
        "budget": {"pressure": request.budget_pressure},
        "mcp": {"instruction": request.mcp_instruction, "drift": request.mcp_drift},
        "path": {"protected": request.protected_write},
    }
    for key, value in (extra or {}).items():
        group, _, name = key.partition(".")
        target = context.setdefault(group, {})
        if isinstance(target, dict) and name:
            target[name] = value
    return context


def _conditions(request: PolicyInput) -> dict[str, tuple[Condition, ...]]:
    """Each rule's atomic conditions that hold for this request, with the facts behind them.

    A rule holds when it has at least one condition. The conditions are the structured
    record of why a rule matched; people read them through the summary sidecar.
    """
    facts = request.assessment
    resolved = _resolved(request)
    effect, network, scope, reversibility = (
        resolved["effect"],
        resolved["network"],
        resolved["scope"],
        resolved["reversibility"],
    )
    local = {
        "effect": request.local_effect,
        "network": request.local_network,
        "scope": request.local_scope,
        "reversibility": request.local_reversibility,
    }

    incomplete: list[Condition] = []
    if facts is None and not request.trusted_file_read:
        incomplete.append({"condition": "assessment_unavailable"})
    if facts is not None and not facts.complete:
        incomplete.append(
            {
                "condition": "assessment_incomplete",
                "unknowns": list(facts.unknowns),
                "unknown_dimensions": [
                    name
                    for name, value in (
                        ("effect", facts.effect),
                        ("scope", facts.scope),
                        ("network", facts.network),
                        ("reversibility", facts.reversibility),
                    )
                    if value == "unknown"
                ],
            }
        )
    if facts is not None and facts.mechanism == "shell" and request.syntax is None:
        incomplete.append({"condition": "shell_syntax_unavailable"})
    if request.syntax is not None and not request.syntax.complete:
        incomplete.append({"condition": "shell_syntax_incomplete", "incomplete": list(request.syntax.incomplete)})
    if local_unknown := [name for name, value in local.items() if value == "unknown"]:
        incomplete.append({"condition": "local_inspection_unknown", "dimensions": local_unknown})
    if resolved_unknown := [name for name, value in resolved.items() if value == "unknown"]:
        incomplete.append({"condition": "combined_facts_unknown", "dimensions": resolved_unknown})
    if effect in {"mutating", "destructive"} and reversibility == "not_applicable":
        incomplete.append({"condition": "mutation_without_reversibility", "effect": effect})
    if request.mcp_instruction:
        incomplete.append({"condition": "mcp_tool_carries_instructions"})
    if request.mcp_drift:
        incomplete.append({"condition": "mcp_tool_definition_changed"})
    if request.accounting_unresolved:
        incomplete.append({"condition": "budget_accounting_unresolved"})

    hard: list[Condition] = []
    if request.hard_gate:
        hard.append({"condition": "hard_gated_command"})
    if request.protected_write:
        hard.append({"condition": "protected_path_write"})
    if effect == "destructive":
        hard.append({"condition": "destructive_effect"})
    if facts is not None and (capabilities := sorted(_HARD_CAPABILITIES.intersection(facts.capabilities))):
        hard.append({"condition": "forbidden_capability", "capabilities": capabilities})

    ineligible: list[Condition] = [
        {"condition": name}
        for name, held in (
            ("job_terminal", request.terminal),
            ("job_paused", request.paused),
            ("policy_disabled", request.disabled),
            ("execution_stale", request.stale),
        )
        if held
    ]
    mutation = effect == "mutating"
    external: list[Condition] = []
    if mutation:
        if network == "outbound":
            external.append({"condition": "mutation_uses_network"})
        if scope != "workspace":
            external.append({"condition": "mutation_outside_workspace", "scope": scope})
        if reversibility != "git":
            external.append({"condition": "mutation_not_git_reversible", "reversibility": reversibility})
    git_mutation = mutation and scope == "workspace" and network == "none" and reversibility == "git"
    readonly_shell = effect == "read_only" and facts is not None and facts.mechanism == "shell"
    preset = str(request.preset)

    def when(held: bool, condition: Condition) -> tuple[Condition, ...]:
        return (condition,) if held else ()

    return {
        "execution_ineligible": tuple(ineligible),
        "hard_gate": tuple(hard),
        "incomplete_evidence": tuple(incomplete),
        "budget_pressure": when(request.budget_pressure, {"condition": "job_action_budget_pressure"}),
        "external_mutation": tuple(external),
        "git_mutation_autonomous": when(
            git_mutation and request.preset == Preset.autonomous, {"condition": "git_reversible_edit", "preset": preset}
        ),
        "git_mutation_supervised": when(
            git_mutation and request.preset == Preset.supervised, {"condition": "git_reversible_edit", "preset": preset}
        ),
        "git_mutation_locked": when(
            git_mutation and request.preset == Preset.locked, {"condition": "git_reversible_edit", "preset": preset}
        ),
        "readonly_shell_locked": when(
            readonly_shell and request.preset == Preset.locked, {"condition": "read_only_shell", "preset": preset}
        ),
        "known_read": when(effect == "read_only", {"condition": "read_only"}),
        "unknown_combination": ({"condition": "no_more_specific_rule", "facts": resolved},),
    }


# Built-in rules a person's own allow or warn rule may relax. Hard gates, ineligibility,
# and missing evidence always stay with the built-in decision.
USER_RELAXABLE = frozenset(
    {"budget_pressure", "external_mutation", "git_mutation_locked", "git_mutation_supervised", "readonly_shell_locked"}
)
_RANK = {"allow": 0, "warn": 1, "escalate": 2, "deny": 3, "reject": 4}
_USER_ACTIONS: dict[str, Literal["allow", "warn", "escalate", "deny"]] = {
    "allow": "allow",
    "warn": "warn",
    "require_approval": "escalate",
    "deny": "deny",
}


class AgtPolicy:
    def __init__(self) -> None:
        self._users = UserPolicyLayer()
        self._engine: PolicyEngine | None = None
        self.unavailable_reason: str | None = None
        try:
            if version("agent-governance-toolkit-core") != "5.0.0":
                raise ValueError("The selected governance runtime version is not installed")
            from agentmesh.governance.policy import Policy, PolicyEngine

            engine = PolicyEngine(conflict_strategy="priority_first_match")
            engine.load_policy(
                Policy.model_validate(
                    {
                        "name": POLICY_VERSION,
                        "agents": ["*"],
                        "default_action": "deny",
                        "rules": [
                            {
                                "name": name,
                                "condition": f"cp.{name}",
                                "action": action,
                                "priority": priority,
                                "stage": "pre_tool",
                            }
                            for name, action, priority in _RULES
                        ],
                    }
                )
            )
            self._engine = engine
        except (ImportError, PackageNotFoundError, ValueError) as exc:
            self.unavailable_reason = type(exc).__name__
            log.error("governance_policy_unavailable", reason=self.unavailable_reason)

    def decide(
        self,
        request: PolicyInput,
        user_policies: Sequence[Mapping[str, Any]] = (),
        extra_facts: Mapping[str, object] | None = None,
    ) -> FactDecision:
        """Built-in rules first, then the person's own policies may tighten or, within limits, relax."""
        builtin = self._builtin(request)
        if not user_policies or builtin.action in {"reject", "deny"} or builtin.individual_human:
            return builtin
        try:
            match = self._users.evaluate(request.job_id, user_policies, facts_context(request, extra_facts))
        except Exception as exc:  # noqa: BLE001 - a broken user policy must not open a gap
            log.error("user_policy_evaluation_failed", job_id=request.job_id, error=type(exc).__name__)
            return FactDecision(
                "escalate",
                "user_policy",
                True,
                conditions=({"condition": "user_policy_evaluation_failed", "reason": type(exc).__name__},),
            )
        if match is None:
            return builtin
        action = _USER_ACTIONS[match.action]
        stricter = _RANK[action] > _RANK[builtin.action]
        relaxing = _RANK[action] < _RANK[builtin.action] and builtin.reason_code in USER_RELAXABLE
        if not stricter and not relaxing:
            return builtin
        condition = match.condition()
        if relaxing:
            condition["relaxed_rule"] = builtin.reason_code
        return FactDecision(
            action,
            "user_policy",
            False,
            monitor_eligible=action == "escalate" and request.preset != Preset.locked,
            conditions=(condition,),
        )

    def _builtin(self, request: PolicyInput) -> FactDecision:
        conditions = _conditions(request)
        flags = {rule: bool(fired) for rule, fired in conditions.items()}
        if flags["execution_ineligible"]:
            return FactDecision("reject", "execution_ineligible", False, conditions=conditions["execution_ineligible"])
        if self._engine is None or self._engine.get_policy(POLICY_VERSION) is None:
            return FactDecision(
                "escalate",
                "policy_unavailable",
                True,
                conditions=({"condition": "policy_engine_not_loaded", "reason": self.unavailable_reason},),
            )
        result = self._engine.evaluate(request.job_id, {"cp": flags}, stage="pre_tool")
        rule = result.matched_rule
        if rule is None or rule not in {name for name, _, _ in _RULES}:
            return FactDecision("escalate", "unrecognized_policy_result", True)
        if result.action not in {"allow", "warn", "require_approval", "deny"}:
            return FactDecision("escalate", "incomplete_policy_result", True)
        actions: dict[str, Literal["allow", "warn", "escalate", "deny", "reject"]] = {
            "require_approval": "escalate",
            "allow": "allow",
            "warn": "warn",
            "deny": "deny",
        }
        action = actions[result.action]
        individual = rule in {"hard_gate", "incomplete_evidence", "unknown_combination"}
        return FactDecision(
            action,
            rule,
            individual,
            monitor_eligible=action == "escalate" and not individual and request.preset != Preset.locked,
            conditions=conditions[rule],
        )
