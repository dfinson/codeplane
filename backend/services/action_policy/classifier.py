"""Application-owned action and decision contracts."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from collections.abc import Mapping

log = structlog.get_logger()


class RecommendedAction(StrEnum):
    ALLOW = "allow"
    WARN = "warn"
    ESCALATE = "escalate"
    DENY = "deny"
    TRANSFORM = "transform"


SECURITY_CRITICAL_REASON_CODES = frozenset(
    {
        "destructive_action",
        "raw_block_device_write",
        "filesystem_format",
        "persistence_mechanism_write",
        "fork_bomb_pattern",
        "credential_exposure",
        "piped_network_exec",
        "protected_path",
        "risk_score_critical",
    }
)


def is_security_critical(reason_code: str | None) -> bool:
    """Return whether a reason is non-waivable at both trust and monitor boundaries."""
    if not reason_code:
        return False
    return reason_code in SECURITY_CRITICAL_REASON_CODES or reason_code.startswith("internal_error")


class Preset(StrEnum):
    autonomous = "autonomous"
    supervised = "supervised"
    locked = "locked"


# Product-owned soft warning/escalation USD defaults; None disables that line.
USD_CEILING_DEFAULTS: Mapping[Preset, tuple[float | None, float | None]] = MappingProxyType(
    {
        Preset.autonomous: (None, None),
        Preset.supervised: (20.0, 40.0),
        Preset.locked: (5.0, 10.0),
    }
)

WAIVABLE_REASON_CODES = frozenset(
    {
        "budget_pressure",
        "external_mutation",
        "git_mutation_supervised",
        "git_mutation_locked",
        "readonly_shell_locked",
        "cp_usd_ceiling",
        "cp_usd_ceiling_warn",
    }
)


# Why an action stopped for a human, in the operator's words. Approval records carry
# this text so every surface explains the stop the same way.
REASON_TEXT: Mapping[str, str] = MappingProxyType(
    {
        "incomplete_evidence": "The safety check could not gather enough evidence to clear this action on its own.",
        "decision_timeout": "The automatic safety review did not finish in time, so it handed this action to you.",
        "budget_pressure": "The session is close to its spending limit.",
        "external_mutation": "This action changes something outside the workspace.",
        "git_mutation_supervised": "This action changes git state, which the supervised profile asks you to confirm.",
        "git_mutation_locked": "This action changes git state, which the locked profile allows only with approval.",
        "readonly_shell_locked": "The locked profile asks before running any shell command, even a read-only one.",
        "unknown_combination": "No policy rule covers this action.",
        "user_policy": "One of your own policies covers this action.",
        "hard_gate": "This action matches a dangerous capability.",
        "execution_ineligible": "This session is not allowed to run actions.",
        "policy_unavailable": "The policy engine was unavailable.",
        "unrecognized_policy_result": "The policy engine returned a result CodePlane does not recognise.",
        "incomplete_policy_result": "The policy engine returned an incomplete result.",
        "savepoint_unavailable": "A restore point could not be created before this action.",
        "cp_usd_ceiling": "The session has reached its spending ceiling.",
        "cp_usd_ceiling_warn": "The session is approaching its spending ceiling.",
        "destructive_action": "This action can destroy data.",
        "raw_block_device_write": "This action writes directly to a disk device.",
        "filesystem_format": "This action formats a filesystem.",
        "persistence_mechanism_write": "This action installs something that runs automatically on the machine.",
        "fork_bomb_pattern": "This command can exhaust the machine's processes.",
        "credential_exposure": "This action may expose credentials.",
        "piped_network_exec": "This command runs code downloaded from the network.",
        "protected_path": "This action touches a protected path.",
        "risk_score_critical": "The safety check rated this action critical risk.",
    }
)


UNKNOWN_REASON_TEXT = "The safety policy asks you to confirm this action."


def reason_text(reason_code: str) -> str:
    """Explain a policy reason code in plain language."""
    known = REASON_TEXT.get(reason_code)
    if known:
        return known
    return UNKNOWN_REASON_TEXT


def present_proposed_action(proposed_action: str | None) -> str | None:
    """Return a stored proposed action with its policy reason explained.

    A policy action records only its ``reason_code`` as fact; the plain
    language explanation is derived here so every stored record reads the
    same, whenever it was written. Anything else is returned unchanged.
    """
    if not proposed_action:
        return proposed_action
    try:
        record = json.loads(proposed_action)
    except ValueError:
        return proposed_action
    if not isinstance(record, dict) or record.get("kind") != "policy_action":
        return proposed_action
    code = record.get("reason_code")
    if not isinstance(code, str) or record.get("reason_text") == reason_text(code):
        return proposed_action
    return json.dumps({**record, "reason_text": reason_text(code)}, sort_keys=True, ensure_ascii=True)


class ActionKind(StrEnum):
    file = "file"
    sdk_tool = "sdk_tool"
    mcp_tool = "mcp_tool"
    shell = "shell"


@dataclass(frozen=True, slots=True)
class Action:
    """Describes a single agent action to be classified."""

    kind: ActionKind
    # File operations
    path: str | None = None
    is_binary: bool = False
    outside_worktree: bool = False
    # Shell
    command: str | None = None
    # SDK tool
    tool_name: str | None = None
    # MCP tool
    mcp_server: str | None = None
    mcp_tool: str | None = None
    mcp_read_only: bool = False
    # Context
    job_id: str | None = None
    workspace_path: str | None = None
    arguments_json: str = ""
    tool_definition: str = ""


@dataclass(frozen=True, slots=True)
class Classification:
    """Normalized decision with its measured risk fields."""

    recommended_action: RecommendedAction
    reason_code: str
    risk_score: int | None
    risk_band: str
    effect: str | None
    mechanism: str
    reason: str


@dataclass
class RepoPolicy:
    """Application-owned settings captured by each permission invocation."""

    preset: Preset = Preset.supervised
    batch_window_seconds: float = 5.0
    mcp_configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    usd_ceilings: dict[str, tuple[float | None, float | None]] = field(default_factory=dict)
    # Plain-English policies that apply to this job (global, project and job scope), as
    # ``{id, scope, title, enabled, rules}`` dicts. Part of the policy scope hash, so
    # editing a policy resets earlier approvals.
    user_policies: tuple[dict[str, Any], ...] = ()
