"""Deterministic activity projection that builds the job's table of contents.

An activity is a plan step, or (without a plan) one operator request. Each agent
turn inside it is a child entry titled from what that turn actually did: the
agent's reported intent or tool description, the files it changed, its first
sentence of prose, or the command it ran.
Labels improve monotonically as stronger evidence arrives, so the TOC never
shows a generic placeholder.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from backend.models.events import TRANSCRIPT_KINDS, EventKind, SessionEvent, is_admission_receipt, new_event
from backend.services.action_policy.credential_filter import filter_credentials
from backend.services.events.observation import has_source_grouping, is_observation_revision, observation_label

if TYPE_CHECKING:
    from datetime import datetime

    from backend.services.events.event_bus import EventBus

# Evidence strength, weakest first. A title only changes to stronger evidence.
# The agent's own words for an action (report_intent, a tool's description)
# outrank the files it changed, which outrank its narration and bare commands.
_TOOL, _PROSE, _FILES, _INTENT, _AUTHORED = 0, 1, 2, 3, 4

_SHELL = ("bash", "shell", "powershell", "terminal", "exec", "command")
_EDIT = ("edit", "create", "write", "patch", "replace", "multiedit")
_READ = ("view", "read", "cat", "open")
_SEARCH = ("grep", "glob", "search", "find", "rg")
_TOOL_ACTIONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (_SHELL, "Running commands"),
    (_EDIT, "Editing files"),
    (_READ, "Reading files"),
    (_SEARCH, "Searching the code"),
    (("fetch", "web", "browse", "http"), "Looking things up online"),
    (("test", "pytest", "vitest", "jest"), "Running tests"),
    (("task", "agent", "delegate"), "Delegating to a helper agent"),
)
_INTERNAL_TOOLS = frozenset({"report_intent"})
# Placeholder names for calls whose start was never seen (for example a call in
# flight when the server stopped). They say nothing about the work.
_GENERIC_TOOL_NAMES = frozenset({"tool"})
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")
_COMMAND_SPLIT = re.compile(r"\s*(?:\|\||&&|[|;\n])\s*")
_PATH_KEYS = ("path", "file_path", "filePath", "filename", "file")
_MAX_NAMED_FILES = 3


def _clean(value: object, limit: int = 80) -> str:
    text = value if isinstance(value, str) else ""
    # Bound before filtering, but filter the entire selected line so a secret
    # value cannot leak through truncation of the final title.
    line = next((part for part in text.split("\n") if part.strip()), "")[:4096]
    line = " ".join(filter_credentials(line).text.split())
    line = line.lstrip("#*->` ").rstrip(":")
    line = _SENTENCE_END.split(line, 1)[0]
    if len(line) > limit:
        line = line[: limit - 1].rsplit(" ", 1)[0] + "…"
    return line


def _family(tool_name: str, needles: tuple[str, ...]) -> bool:
    tokens = [token for token in re.split(r"[^a-z0-9]+", tool_name.lower()) if token]
    return any(token.startswith(needle) for token in tokens for needle in needles)


def _tool_action(tool_name: str) -> str:
    for needles, action in _TOOL_ACTIONS:
        if _family(tool_name, needles):
            return action
    return f"Using {tool_name}" if tool_name and tool_name not in _GENERIC_TOOL_NAMES else ""


def _arguments(arguments: object) -> dict[str, Any]:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, TypeError):
            return {}
    return arguments if isinstance(arguments, dict) else {}


def _basename(path: object) -> str:
    if not isinstance(path, str) or not path.strip():
        return ""
    # Only the file name: absolute worktree paths are noise in a heading.
    return _clean(re.split(r"[\\/]", path.strip().rstrip("\\/"))[-1], 48)


def _paths(arguments: dict[str, Any]) -> tuple[str, ...]:
    names: list[str] = []
    for key in _PATH_KEYS:
        name = _basename(arguments.get(key))
        if name and name not in names:
            names.append(name)
    listed = arguments.get("paths")
    if isinstance(listed, list):
        for item in listed:
            name = _basename(item)
            if name and name not in names:
                names.append(name)
    return tuple(names)


def _files_title(verb: str, names: list[str]) -> str:
    shown = ", ".join(names[:_MAX_NAMED_FILES])
    extra = len(names) - _MAX_NAMED_FILES
    return f"{verb} {shown}" + (f" and {extra} more" if extra > 0 else "")


@dataclass(frozen=True, slots=True)
class _Evidence:
    title: str
    strength: int
    verb: str = ""
    files: tuple[str, ...] = ()


def _tool_evidence(tool_name: str, arguments: dict[str, Any]) -> _Evidence | None:
    described = _clean(arguments.get("intent") or arguments.get("description"))
    if described:
        return _Evidence(described, _INTENT)
    files = _paths(arguments)
    if files and _family(tool_name, _EDIT):
        return _Evidence(_files_title("Edit", list(files)), _FILES, "Edit", files)
    if files and _family(tool_name, _READ):
        return _Evidence(_files_title("Read", list(files)), _TOOL, "Read", files)
    if _family(tool_name, _SEARCH):
        pattern = _clean(arguments.get("pattern") or arguments.get("query"), 48)
        if pattern:
            return _Evidence(f"Search for {pattern}", _TOOL)
    if _family(tool_name, _SHELL):
        command = arguments.get("command") or arguments.get("cmd")
        first = _COMMAND_SPLIT.split(command.strip(), 1)[0] if isinstance(command, str) else ""
        first = _clean(first, 60)
        if first:
            return _Evidence(f"Run {first}", _TOOL)
    action = _tool_action(tool_name)
    return _Evidence(action, _TOOL) if action else None


def _turn_evidence(event: SessionEvent) -> _Evidence | None:
    """What this event says the current turn is doing, with its strength."""
    if has_source_grouping(event):
        return _Evidence(observation_label(event), _INTENT)
    payload = event.payload
    tool_name = str(payload.get("tool_name") or "")
    if tool_name == "report_intent":
        intent = _clean(_arguments(payload.get("arguments")).get("intent"))
        return _Evidence(intent, _INTENT) if intent else None
    if event.kind == EventKind.message_assistant:
        prose = _clean(payload.get("content"))
        return _Evidence(prose, _PROSE) if len(prose.split()) >= 2 else None
    if event.kind in (EventKind.tool_call_started, EventKind.tool_call_completed) and tool_name:
        if tool_name in _INTERNAL_TOOLS:
            return None
        return _tool_evidence(tool_name, _arguments(payload.get("arguments")))
    return None


def tool_call_title(event: SessionEvent) -> str:
    """The most specific title a single tool call supports, or its tool name."""
    evidence = _turn_evidence(event)
    if evidence is not None:
        return evidence.title
    name = str(event.payload.get("tool_name") or "")
    return "" if name in _GENERIC_TOOL_NAMES else name


@dataclass
class _Activity:
    id: str
    label: str
    strength: int
    source: str  # plan | user | turn
    plan_step_id: str | None
    source_event: SessionEvent
    turns: dict[str, tuple[str, int]] = field(default_factory=dict)
    # Per turn: the verb, strength and file names a files title is built from.
    files: dict[str, tuple[str, int, list[str]]] = field(default_factory=dict)
    announced: bool = False

    def first_titled_turn(self) -> str:
        return next((turn for turn, (title, _) in self.turns.items() if title), "")


class ActivityProjection:
    version = "cp-segments-v4"

    def __init__(self, event_bus: EventBus) -> None:
        self._event_bus = event_bus
        self._active: dict[tuple[str, str, str], _Activity] = {}

    @staticmethod
    def _key(event: SessionEvent) -> tuple[str, str, str]:
        source = event.metadata.attempt_id or (
            f"binding:{event.metadata.integration_binding_id}" if event.metadata.integration_binding_id else ""
        )
        return (event.session_id, event.metadata.execution_epoch or "", source)

    def snapshot(self) -> list[dict[str, object]]:
        return [
            {
                "key": list(key),
                "id": value.id,
                "label": value.label,
                "strength": value.strength,
                "source": value.source,
                "plan_step_id": value.plan_step_id,
                "turns": {turn: list(entry) for turn, entry in value.turns.items()},
                "files": {turn: [verb, strength, list(names)] for turn, (verb, strength, names) in value.files.items()},
                "announced": value.announced,
                "source_event": value.source_event.model_dump(mode="json"),
            }
            for key, value in self._active.items()
        ]

    def restore(self, entries: list[dict[str, Any]]) -> None:
        restored: dict[tuple[str, str, str], _Activity] = {}
        for entry in entries:
            event = SessionEvent.model_validate(entry["source_event"])
            key = self._key(event)
            activity_id, label = entry.get("id"), entry.get("label")
            strength, source = entry.get("strength"), entry.get("source")
            if (
                entry.get("key") != list(key)
                or not isinstance(activity_id, str)
                or not isinstance(label, str)
                or not isinstance(strength, int)
                or source not in ("plan", "user", "turn")
            ):
                raise ValueError("Invalid activity projection checkpoint")
            plan = entry.get("plan_step_id")
            if plan is not None and not isinstance(plan, str):
                raise ValueError("Invalid activity plan identity")
            turns_raw = entry.get("turns")
            if not isinstance(turns_raw, dict):
                raise ValueError("Invalid activity turn checkpoint")
            turns: dict[str, tuple[str, int]] = {}
            for turn_id, value in turns_raw.items():
                if not (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)):
                    raise ValueError("Invalid activity turn checkpoint")
                turns[str(turn_id)] = (value[0], int(value[1]))
            # Checkpoints written before per-turn file titles existed have no file state.
            files_raw = entry.get("files", {})
            if not isinstance(files_raw, dict):
                raise ValueError("Invalid activity file checkpoint")
            files: dict[str, tuple[str, int, list[str]]] = {}
            for turn_id, value in files_raw.items():
                if not (
                    isinstance(value, list)
                    and len(value) == 3
                    and isinstance(value[0], str)
                    and isinstance(value[2], list)
                    and all(isinstance(name, str) for name in value[2])
                ):
                    raise ValueError("Invalid activity file checkpoint")
                files[str(turn_id)] = (value[0], int(value[1]), list(value[2]))
            restored[key] = _Activity(
                activity_id,
                label,
                strength,
                source,
                plan,
                event,
                turns,
                files,
                announced=bool(entry.get("announced")),
            )
        self._active = restored

    async def push(self, event: SessionEvent, *, replay: bool = False) -> None:
        if is_admission_receipt(event):
            return
        if is_observation_revision(event) or (event.kind not in TRANSCRIPT_KINDS and not has_source_grouping(event)):
            return
        key = self._key(event)
        current = self._active.get(key)
        payload = event.payload
        plan_id = payload.get("plan_step_id")
        plan_id = plan_id if isinstance(plan_id, str) and plan_id.strip() else None
        plan_label = _clean(payload.get("plan_label"))
        turn_id = str(payload.get("turn_id") or "")
        new_boundary = (
            current is None
            or event.kind == EventKind.message_user
            or (plan_id is not None and current.plan_step_id is not None and plan_id != current.plan_step_id)
            or (
                event.metadata.integration_binding_id is not None
                and bool(turn_id)
                and turn_id != str(current.source_event.payload.get("turn_id") or "")
            )
        )
        if new_boundary:
            await self._open(key, event, plan_id, plan_label, turn_id, replay=replay)
            return
        assert current is not None
        label_changed = False
        if plan_id is not None and current.plan_step_id is None:
            current.plan_step_id = plan_id
            # A plan step names the work better than anything but the operator.
            if plan_label and current.source != "user":
                current.label, current.strength, current.source = plan_label, _AUTHORED, "plan"
                label_changed = True
        if not turn_id:
            if label_changed:
                await self._publish_turn(current, current.first_titled_turn(), event, replay=replay)
            return
        evidence = self._accumulate(current, turn_id, _turn_evidence(event))
        known = current.turns.get(turn_id)
        if known is None:
            current.turns[turn_id] = (evidence.title, evidence.strength) if evidence else ("", -1)
        elif evidence is not None and evidence.title and self._improves(evidence, known):
            current.turns[turn_id] = (evidence.title, evidence.strength)
        elif not label_changed:
            return
        if current.turns[turn_id][0]:
            await self._publish_turn(current, turn_id, event, replay=replay)

    @staticmethod
    def _accumulate(activity: _Activity, turn_id: str, evidence: _Evidence | None) -> _Evidence | None:
        """Grow a files title as the turn touches more files with the same verb."""
        if evidence is None or not evidence.files or not turn_id:
            return evidence
        known = activity.files.get(turn_id)
        if known is not None and known[1] > evidence.strength:
            return evidence
        names = list(known[2]) if known is not None and known[0] == evidence.verb else []
        names.extend(name for name in evidence.files if name not in names)
        activity.files[turn_id] = (evidence.verb, evidence.strength, names)
        return _Evidence(_files_title(evidence.verb, names), evidence.strength, evidence.verb, tuple(names))

    @staticmethod
    def _improves(evidence: _Evidence, known: tuple[str, int]) -> bool:
        if evidence.strength != known[1]:
            return evidence.strength > known[1]
        # Same strength: only a growing files title replaces the first one.
        return bool(evidence.files) and evidence.title != known[0]

    async def _open(
        self,
        key: tuple[str, str, str],
        event: SessionEvent,
        plan_id: str | None,
        plan_label: str,
        turn_id: str,
        *,
        replay: bool,
    ) -> None:
        previous = self._active.get(key)
        evidence = _turn_evidence(event)
        identity = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.version}:{key}:{event.id}"))
        if has_source_grouping(event):
            label, strength, source = observation_label(event), _AUTHORED, "user"
        elif event.kind == EventKind.message_user:
            label, strength, source = _clean(event.payload.get("content")) or "Operator request", _AUTHORED, "user"
        elif plan_label:
            label, strength, source = plan_label, _AUTHORED, "plan"
        else:
            # No operator request or agent-authored plan names this work. Its turns
            # carry the titles; the heading stays empty until title refinement
            # names the whole span, so one turn never stands in for all of them.
            label, strength, source = "", -1, "turn"
        activity = _Activity(identity, label, strength, source, plan_id, event)
        if turn_id and event.kind != EventKind.message_user:
            evidence = self._accumulate(activity, turn_id, evidence)
            activity.turns[turn_id] = (evidence.title, evidence.strength) if evidence else ("", -1)
        if not replay:
            if previous is not None:
                await self._close_activity(previous, event.timestamp)
            await self._close_superseded_epochs(key, event.timestamp)
        self._active[key] = activity
        await self._publish_turn(activity, turn_id, event, replay=replay)

    async def _close_superseded_epochs(self, key: tuple[str, str, str], timestamp: datetime) -> None:
        """A resumed session starts a new epoch; activities of older epochs can never continue."""
        for other in tuple(self._active):
            if other[0] == key[0] and other[1] != key[1]:
                await self._close_activity(self._active.pop(other), timestamp)

    def _payload(self, activity: _Activity, turn_id: str, *, status: str, is_new: bool, version: int) -> dict[str, Any]:
        source = activity.source_event
        title = activity.turns.get(turn_id, ("", 0))[0] or activity.label
        return {
            "title": title,
            "activity_id": activity.id,
            "activity_label": activity.label,
            "activity_status": status,
            "label_source": activity.source,
            "is_new_activity": is_new,
            "plan_item_id": activity.plan_step_id,
            "grouping_version": self.version,
            "version": version,
            "step_id": source.payload.get("step_id"),
            "turn_id": turn_id,
            "grouping": source.payload.get("_codeplane_grouping"),
        }

    async def _publish_turn(
        self, activity: _Activity, turn_id: str, event: SessionEvent, *, replay: bool = False
    ) -> None:
        if not activity.label and not activity.turns.get(turn_id, ("", 0))[0]:
            # Nothing meaningful to show yet; the first real evidence publishes it.
            return
        turn_id = turn_id or str(activity.source_event.payload.get("turn_id") or activity.id)
        if replay:
            activity.announced = True
            return
        payload = self._payload(activity, turn_id, status="active", is_new=not activity.announced, version=1)
        activity.announced = True
        fingerprint = f"{activity.id}:turn:{turn_id}:{payload['title']}:{payload['activity_label']}"
        await self._event_bus.publish(
            new_event(
                event.session_id,
                EventKind.turn_summary,
                payload,
                metadata=event.metadata,
                event_id=str(uuid.uuid5(uuid.NAMESPACE_URL, fingerprint)),
                timestamp=event.timestamp,
            )
        )

    async def _close_activity(self, activity: _Activity, timestamp: datetime) -> None:
        if not activity.announced:
            return
        source = activity.source_event
        turn_id = activity.first_titled_turn() or str(source.payload.get("turn_id") or activity.id)
        await self._event_bus.publish(
            new_event(
                source.session_id,
                EventKind.turn_summary,
                self._payload(activity, turn_id, status="done", is_new=False, version=2),
                metadata=source.metadata,
                event_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{activity.id}:activity:2")),
                timestamp=timestamp,
            )
        )

    async def close(self, job_id: str, timestamp: datetime) -> None:
        for key in tuple(self._active):
            if key[0] == job_id:
                await self._close_activity(self._active.pop(key), timestamp)

    def cleanup(self, job_id: str, *, attempt_id: str | None = None, execution_epoch: str | None = None) -> None:
        for key in tuple(self._active):
            if key[0] == job_id and (attempt_id is None or key[1:] == (execution_epoch, attempt_id)):
                self._active.pop(key)
