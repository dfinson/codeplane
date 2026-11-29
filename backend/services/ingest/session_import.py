"""Offline import of a finished Copilot session transcript into an ordinary job.

The import replays ``events.jsonl`` through a private event bus with the same
canonical pipeline that native observation uses, so imported jobs carry the same
events, steps and activities as jobs CodePlane ran itself. Unlike live tailing,
records are never bounded or skipped: oversized records are decoded whole, and
malformed or torn lines are retained as log events at their position.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from backend.models.db import StepRow
from backend.models.events import EventKind, new_event
from backend.models.session_event import EventMetadata, SessionEvent, ToolMotivation
from backend.persistence.database import serialized_write
from backend.persistence.event_repo import EventRepository
from backend.persistence.step_repo import StepRepository
from backend.services.events.activity_projection import ActivityProjection
from backend.services.events.event_bus import EventBus
from backend.services.events.event_processor import EventProcessor
from backend.services.events.tool_pairing import ToolPairing
from backend.services.ingest._base import _advance_prefix, _canonical_record, _NativeIdentity
from backend.services.ingest.mapping import _path, _timestamp, canonical_record
from backend.services.steps.persistence import StepPersistenceSubscriber
from backend.services.steps.tracker import StepTracker

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.services.ingest.mapping import NativeMappingDecoder

_RUN_START_TYPES = frozenset({"session.start", "session.resume"})
_WRITE_BATCH = 500


@dataclass(frozen=True)
class SourceLine:
    """One physical line: a JSON object, a blank line, or a malformed line."""

    index: int
    raw: dict[str, Any] | None
    text: bytes
    terminated: bool

    @property
    def blank(self) -> bool:
        return not self.text.strip()


@dataclass(frozen=True)
class TranscriptResult:
    records: int
    prefix_sha256: str
    events: int
    session_count: int
    malformed_lines: int
    unterminated_tail: bool


def read_source_lines(path: Path) -> Iterator[SourceLine]:
    """Yield every physical line without a size bound."""
    with path.open("rb") as source:
        for index, line in enumerate(source):
            terminated = line.endswith(b"\n")
            text = line.rstrip(b"\r\n")
            raw: dict[str, Any] | None = None
            if text.strip():
                try:
                    value = json.loads(text.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    value = None
                raw = value if isinstance(value, dict) else None
            yield SourceLine(index, raw, text, terminated)


def decode_record(decoder: NativeMappingDecoder, raw: dict[str, Any], record_index: int) -> tuple[SessionEvent, ...]:
    """Decode one record exactly like ``NativeMappingDecoder._decode`` without its size bounds.

    Mirrors the non-span branch of the decoder so ``mapping.py`` stays unchanged
    and live checkpoints keep their parser digest.
    """
    if decoder.mapping.spans and "name" in raw:
        return decoder.decode(raw, record_index)
    canonical = canonical_record(raw)
    digest = hashlib.sha256(canonical).hexdigest()
    preprocessor = decoder._preprocessor
    normalized = preprocessor(json.loads(canonical)) if preprocessor is not None else [raw]
    output: list[SessionEvent] = []
    for obj in normalized:
        if not isinstance(obj, dict):
            raise ValueError("Preprocessor must return object records")
        raw_type = _path(obj, decoder.mapping.type_field)
        raw_kind = str(raw_type if raw_type is not None else "unknown")
        mapping = decoder.mapping.events.get(raw_kind)
        kind = mapping.kind if mapping is not None else decoder.mapping.default_kind
        if not kind and mapping is None:
            continue
        payload: dict[str, Any] = {}
        if mapping is not None:
            for field, path in mapping.payload.items():
                value = path[8:] if path.startswith("literal:") else _path(obj, path)
                if value is not None:
                    payload[field] = value
        if kind == "raw" or mapping is None:
            payload["original_type"] = raw_kind
        index = len(output)
        stable_id = decoder._event_id(record_index, index, digest)
        for field, role in decoder._sources.get(raw_kind, ()):
            value = payload.get(field)
            text = (
                "\n".join(str(item) for item in value if item)
                if isinstance(value, list)
                else (str(value) if value is not None else "")
            )
            if role == "intent":
                decoder._intent = text if text.strip() else None
            else:
                decoder._reasoning = text if text.strip() else None
        if raw_kind in decoder._sources:
            decoder._references.append(stable_id)
        motivation = (
            ToolMotivation(
                intent=decoder._intent,
                reasoning=decoder._reasoning,
                source_event_ids=tuple(decoder._references),
            )
            if kind in decoder._config.targets and (decoder._intent or decoder._reasoning)
            else None
        )
        repo = _path(obj, decoder.mapping.repo_field) if decoder.mapping.repo_field else None
        raw_timestamp = _path(obj, decoder.mapping.timestamp_field) if decoder.mapping.timestamp_field else None
        timestamp = _timestamp(raw_timestamp, decoder.anchor + timedelta(microseconds=record_index))
        payload["_codeplane_source"] = decoder._source(
            raw, record_index, index, digest, timestamp_fallback=raw_timestamp is None
        )
        decoder._group_payload(payload, kind, obj)
        output.append(
            SessionEvent(
                id=stable_id,
                session_id=decoder.job_id,
                timestamp=timestamp,
                kind=kind,
                payload=payload,
                metadata=EventMetadata(
                    source_framework=decoder.mapping.framework,
                    ingestion_mode=decoder.mapping.ingestion_mode,
                    raw_kind=raw_kind,
                    run_id=decoder.external_id,
                    motivation=motivation,
                    integration_binding_id=decoder.binding_id,
                    repo=str(repo) if repo is not None else None,
                ),
            )
        )
    return tuple(output)


def next_session_number(current: int, ended: bool, record_type: object) -> int:
    """Number runs from 1: a resume, or a start after a shutdown, opens the next run.

    Records after the final shutdown (such as trailing metrics) stay in the last run.
    """
    if current == 0:
        return 1
    if record_type == "session.resume" or (record_type == "session.start" and ended):
        return current + 1
    return current


def _unparsed_line_event(job_id: str, source_id: str, line: SourceLine, timestamp: datetime) -> SessionEvent:
    text = line.text.decode("utf-8", errors="replace")
    reason = "unterminated final line" if not line.terminated else "line is not a JSON object"
    return new_event(
        job_id,
        EventKind.log_line_emitted,
        {
            "level": "warning",
            "message": f"Transcript line {line.index + 1} could not be read ({reason}): {text}",
            "context": {"record_index": line.index, "source_session_id": source_id},
        },
        event_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"codeplane-import-unparsed:{source_id}:{line.index}")),
        timestamp=timestamp,
    )


class _EventWriter:
    """Buffers events and appends them in short transactions.

    Step rows are written by their own repository in separate transactions, so
    this writer never holds a write transaction open between publishes.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._pending: list[SessionEvent] = []
        self.count = 0

    async def __call__(self, event: SessionEvent) -> None:
        if event.kind == EventKind.message_delta or not event.session_id:
            return
        self._pending.append(event)
        if len(self._pending) >= _WRITE_BATCH:
            await self.flush()

    async def flush(self) -> None:
        if not self._pending:
            return
        async with serialized_write(self._session_factory) as session:
            repo = EventRepository(session)
            for event in self._pending:
                await repo.append(event)
        self.count += len(self._pending)
        self._pending.clear()


class TranscriptDivergedError(RuntimeError):
    """The transcript no longer starts with the records a previous import consumed."""


async def _step_counter(session_factory: async_sessionmaker[AsyncSession], job_id: str) -> int:
    async with session_factory() as session:
        value = await session.scalar(select(func.max(StepRow.step_number)).where(StepRow.job_id == job_id))
    return int(value or 0)


async def import_transcript(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    job_id: str,
    source_id: str,
    path: Path,
    anchor: datetime,
    skip_records: int = 0,
    expected_prefix: str | None = None,
) -> TranscriptResult:
    """Replay one finished transcript into events and steps for an existing job.

    With ``skip_records`` the first lines were consumed by an earlier import. They
    are replayed through the decoder without publishing so decoder and run state
    continue exactly, and their hash must equal ``expected_prefix``. An unterminated
    final line is deferred to a later import rather than consumed.
    """
    return await _replay(
        session_factory,
        lines=read_source_lines(path),
        job_id=job_id,
        source_id=source_id,
        anchor=anchor,
        skip_records=skip_records,
        expected_prefix=expected_prefix,
    )


def turn_lines(turns: Iterable[tuple[str | None, str | None, datetime | None]]) -> list[SourceLine]:
    """Build transcript records from saved user and assistant text only.

    Used when a session has no event log. Tools, timings and usage are not
    synthesized, because the saved turns do not contain them.
    """
    lines: list[SourceLine] = []
    for user, assistant, timestamp in turns:
        stamp = timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z") if timestamp else None
        for kind, content in (("user.message", user), ("assistant.message", assistant)):
            if not content or not content.strip():
                continue
            raw: dict[str, Any] = {"type": kind, "data": {"content": content}}
            if stamp:
                raw["timestamp"] = stamp
            lines.append(SourceLine(len(lines), raw, _canonical_record(raw), True))
    return lines


async def import_turns(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    job_id: str,
    source_id: str,
    turns: Iterable[tuple[str | None, str | None, datetime | None]],
    anchor: datetime,
    skip_records: int = 0,
    expected_prefix: str | None = None,
) -> TranscriptResult:
    """Replay saved turns into a job through the same pipeline as a transcript."""
    return await _replay(
        session_factory,
        lines=turn_lines(turns),
        job_id=job_id,
        source_id=source_id,
        anchor=anchor,
        skip_records=skip_records,
        expected_prefix=expected_prefix,
    )


async def _replay(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    lines: Iterable[SourceLine],
    job_id: str,
    source_id: str,
    anchor: datetime,
    skip_records: int,
    expected_prefix: str | None,
) -> TranscriptResult:
    bus = EventBus()
    writer = _EventWriter(session_factory)
    bus.subscribe(writer, required=True)
    bus.subscribe(StepPersistenceSubscriber(StepRepository(session_factory)), required=True)
    tracker = StepTracker(bus, source_timestamps=True)
    activities = ActivityProjection(bus)
    processor = EventProcessor(
        bus,
        step_tracker=tracker,
        activity_projection=activities,
        enricher=ToolPairing(),
        retain_source_events=True,
        fail_on_enrichment_error=True,
    )
    decoder = _NativeIdentity("copilot", source_id, job_id, anchor).decoder
    if skip_records:
        tracker.restore_snapshot(
            job_id,
            {
                "version": 1,
                "counter": await _step_counter(session_factory, job_id),
                "current": None,
                "buffer": [],
                "source_timestamps": True,
                "source_clock": None,
            },
        )
    prefix = bytes(32)
    records = malformed = 0
    session_number = 0
    ended = False
    unterminated = False
    last_timestamp = decoder.anchor
    try:
        for line in lines:
            if not line.terminated:
                unterminated = True
                break
            replay = records < skip_records
            records += 1
            if line.blank:
                prefix = _advance_prefix(prefix, b"")
            elif line.raw is None:
                malformed += 1
                prefix = _advance_prefix(prefix, line.text)
                if not replay:
                    event = _unparsed_line_event(job_id, source_id, line, last_timestamp)
                    event.payload["session_number"] = max(session_number, 1)
                    await processor.process_event(job_id, event)
            else:
                record_type = line.raw.get("type")
                session_number = next_session_number(session_number, ended, record_type)
                ended = record_type == "session.shutdown" or (ended and record_type not in _RUN_START_TYPES)
                for event in decode_record(decoder, line.raw, line.index):
                    last_timestamp = max(last_timestamp, event.timestamp)
                    if replay:
                        continue
                    event = event.model_copy(update={"raw_event": line.raw})
                    event.payload.setdefault("session_number", session_number)
                    tracker.observe_source_time(job_id, event)
                    await processor.process_event(job_id, event)
                prefix = _advance_prefix(prefix, _canonical_record(line.raw))
            if records == skip_records and expected_prefix is not None and prefix.hex() != expected_prefix:
                raise TranscriptDivergedError(f"{source_id}: the first {skip_records} records changed")
        if records < skip_records:
            raise TranscriptDivergedError(f"{source_id}: shorter than the {skip_records} imported records")
        if records == skip_records:
            return TranscriptResult(records, prefix.hex(), 0, max(session_number, 1), malformed, unterminated)
        await processor.on_job_terminal(job_id, "source_ended")
        await activities.close(job_id, tracker.source_end_timestamp(job_id) or decoder.anchor)
        await writer.flush()
    finally:
        processor.cleanup(job_id)
    return TranscriptResult(
        records=records,
        prefix_sha256=prefix.hex(),
        events=writer.count,
        session_count=max(session_number, 1),
        malformed_lines=malformed,
        unterminated_tail=unterminated,
    )


@dataclass(frozen=True)
class TranscriptMessage:
    role: str
    content: str
    timestamp: datetime


def transcript_messages(path: Path, source_id: str, anchor: datetime) -> list[TranscriptMessage]:
    """Return the user and assistant text of a transcript, in order."""
    decoder = _NativeIdentity("copilot", source_id, f"chat-{source_id}", anchor).decoder
    messages: list[TranscriptMessage] = []
    roles: dict[str, str] = {EventKind.message_user: "user", EventKind.message_assistant: "assistant"}
    for line in read_source_lines(path):
        if line.raw is None or not line.terminated:
            continue
        for event in decode_record(decoder, line.raw, line.index):
            role = roles.get(event.kind)
            content = event.payload.get("content")
            if role is not None and isinstance(content, str) and content.strip():
                messages.append(TranscriptMessage(role, content, event.timestamp.astimezone(UTC)))
    return messages
