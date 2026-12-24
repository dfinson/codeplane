"""Catalog of agent marketplaces, libraries and the content they offer.

Sources are vendor plugin marketplaces (installed through the vendor's own
CLI), git libraries (fetched to an immutable snapshot) or local folders.
Nothing reaches a session until the user approves the item's exact content.
Hooks are off until the user allows each one, and every approval is bound to
the content hash it was given for, so any change sends the item back for review.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from backend.config import get_codeplane_dir
from backend.models.domain import (
    CatalogNotFoundError,
    CatalogValidationError,
    CatalogVendorError,
    StateConflictError,
)
from backend.persistence.catalog_repo import (
    CatalogRepository,
    ItemUpsert,
    StoredApproval,
    StoredHookDecision,
    StoredItem,
    StoredSource,
)
from backend.services.catalog import git_source
from backend.services.catalog.factories import discover
from backend.services.catalog.materialize import ContentMismatchError, materialize
from backend.services.catalog.scanner import ScannedItem, scan_library, scan_plugin
from backend.services.catalog.vendor_cli import ClaudeCli, CopilotCli, Runner, VendorCliError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable

    from backend.services.runtime.service import RuntimeService

log = structlog.get_logger()

SOURCE_KINDS = ("copilot_marketplace", "claude_marketplace", "git_library", "local")
ITEM_KINDS = ("plugin", "skill", "agent", "mcp_server")
SDKS = ("copilot", "claude")
_MARKETPLACE_SDK = {"copilot_marketplace": "copilot", "claude_marketplace": "claude"}

# Services are built per request, so per-source locks live at module level.
_SYNC_LOCKS: dict[str, asyncio.Lock] = {}


@asynccontextmanager
async def _sync_lock(source_id: str) -> AsyncIterator[None]:
    lock = _SYNC_LOCKS.setdefault(source_id, asyncio.Lock())
    async with lock:
        yield


def item_id_for(source_id: str, kind: str, name: str) -> str:
    return "cat-" + hashlib.sha256(f"{source_id}|{kind}|{name}".encode()).hexdigest()[:16]


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class FileDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)

    @staticmethod
    def between(before: dict[str, str], after: dict[str, str]) -> FileDiff:
        return FileDiff(
            added=sorted(set(after) - set(before)),
            removed=sorted(set(before) - set(after)),
            changed=sorted(k for k in set(before) & set(after) if before[k] != after[k]),
        )


@dataclass(frozen=True)
class HookView:
    key: str
    event: str
    matcher: str
    command: str
    impact: str
    # pending | approved | denied. A decision made for older content is
    # pending again and keeps the old answer in ``previous_decision``.
    decision: str
    previous_decision: str | None = None


@dataclass(frozen=True)
class ItemView:
    item: StoredItem
    source: StoredSource
    # unavailable (not installed, nothing to review) | unapproved | approved | changed
    trust: str
    approval: StoredApproval | None
    hooks: list[HookView]
    diff: FileDiff | None = None


@dataclass(frozen=True)
class RefSpec:
    """A reference from a profile to catalog content."""

    kind: str
    source: str
    item: str
    ref: str | None = None


class CatalogService:
    def __init__(
        self,
        repo: CatalogRepository,
        *,
        copilot_cli: CopilotCli | None = None,
        claude_cli: ClaudeCli | None = None,
        git_runner: Runner | None = None,
        home: Path | None = None,
        runtime: RuntimeService | None = None,
    ) -> None:
        self._runtime = runtime
        self._repo = repo
        self._copilot = copilot_cli or CopilotCli()
        self._claude = claude_cli or ClaudeCli()
        self._git_runner = git_runner
        self._home = home or get_codeplane_dir()

    @property
    def sources_dir(self) -> Path:
        return self._home / "sources"

    def _cli(self, kind: str) -> CopilotCli | ClaudeCli:
        return self._copilot if kind == "copilot_marketplace" else self._claude

    # -- settings ---------------------------------------------------------

    async def enforce_allowlist(self) -> bool:
        return await self._repo.enforce_allowlist()

    async def set_enforce_allowlist(self, value: bool) -> None:
        await self._repo.set_enforce_allowlist(value)

    # -- sources ----------------------------------------------------------

    async def list_sources(self) -> list[StoredSource]:
        return await self._repo.list_sources()

    async def get_source(self, source_id: str) -> StoredSource:
        source = await self._repo.get_source(source_id)
        if source is None:
            raise CatalogNotFoundError(f"Catalog source {source_id} not found")
        return source

    async def add_source(
        self,
        *,
        kind: str,
        name: str | None = None,
        url: str | None = None,
        ref: str | None = None,
        local_path: str | None = None,
        allowlisted: bool = False,
    ) -> StoredSource:
        if kind not in SOURCE_KINDS:
            raise CatalogValidationError(f"Unknown source kind {kind!r}")
        if kind in _MARKETPLACE_SDK:
            name = await self._register_marketplace(kind, name, url)
        elif kind == "git_library":
            if not url:
                raise CatalogValidationError("A git library needs a repository URL")
            name = name or url.rstrip("/").removesuffix(".git").rsplit("/", 1)[-1]
        else:
            if not local_path:
                raise CatalogValidationError("A local source needs a folder path")
            path = Path(local_path).expanduser()
            if not path.is_dir():
                raise CatalogValidationError(f"{local_path} is not a folder")
            local_path = str(path.resolve())
            name = name or path.name
        if not name:
            raise CatalogValidationError("The source needs a name")
        source_id = f"src-{uuid.uuid4().hex[:12]}"
        await self._repo.create_source(
            source_id=source_id,
            name=name,
            kind=kind,
            url=url,
            pinned_ref=ref,
            local_path=local_path,
            allowlisted=allowlisted,
            now=_now(),
        )
        return await self.get_source(source_id)

    async def _register_marketplace(self, kind: str, name: str | None, url: str | None) -> str:
        cli = self._cli(kind)
        try:
            known = await cli.marketplaces()
            if url:
                if name and any(m.name == name for m in known):
                    return name
                before = {m.name for m in known}
                await cli.add_marketplace(url)
                after = await cli.marketplaces()
                added = [m.name for m in after if m.name not in before]
                if added:
                    return added[0]
                matched = [m.name for m in after if m.source and (m.source in url or url in m.source)]
                if name or matched:
                    return name or matched[0]
                raise CatalogVendorError(f"Added {url} but could not tell which marketplace it created")
            if not name:
                raise CatalogValidationError("Give a marketplace name or a source to add")
            if not any(m.name == name for m in known):
                raise CatalogValidationError(f"The vendor CLI has no marketplace named {name!r}")
            return name
        except VendorCliError as exc:
            raise CatalogVendorError(str(exc)) from exc

    async def available_marketplaces(self, kind: str) -> list[dict[str, Any]]:
        """Marketplaces the vendor CLI already knows, for one-click tracking."""
        if kind not in _MARKETPLACE_SDK:
            raise CatalogValidationError(f"{kind!r} is not a marketplace kind")
        try:
            found = await self._cli(kind).marketplaces()
        except VendorCliError as exc:
            raise CatalogVendorError(str(exc)) from exc
        tracked = {s.name for s in await self._repo.list_sources() if s.kind == kind}
        return [
            {"name": m.name, "source": m.source, "is_default": m.is_default, "tracked": m.name in tracked}
            for m in found
        ]

    async def update_source(self, source_id: str, *, allowlisted: bool | None = None, ref: str | None = None) -> None:
        await self.get_source(source_id)
        changes: dict[str, Any] = {}
        if allowlisted is not None:
            changes["allowlisted"] = allowlisted
        if ref is not None:
            changes["pinned_ref"] = ref or None
        if changes:
            await self._repo.update_source(source_id, _now(), **changes)

    async def remove_source(self, source_id: str) -> None:
        async with _sync_lock(source_id):
            source = await self.get_source(source_id)
            await self._repo.delete_source(source_id)
            if source.kind == "git_library":
                # Delete files only once the rows that point at them are gone for good.
                await self._repo.commit()
                git_source.prune_snapshots(self.sources_dir, source_id, keep=None)

    async def sync_source(self, source_id: str) -> StoredSource:
        # Two syncs of one source would race on the snapshot dir and on pruning.
        async with _sync_lock(source_id):
            return await self._sync_source(source_id)

    async def _sync_source(self, source_id: str) -> StoredSource:
        source = await self.get_source(source_id)
        # Collecting runs git and vendor CLIs for minutes at a time. Commit any
        # pending write first (such as the row add_source just flushed) so the
        # request does not hold SQLite's only writer lock while they run.
        await self._repo.commit()
        try:
            items, resolved, snapshot = await self._collect(source)
        except (VendorCliError, OSError, ValueError) as exc:
            log.warning("catalog_sync_failed", source_id=source_id, error=str(exc))
            await self._repo.update_source(source_id, _now(), status="error", last_error=str(exc))
            return await self.get_source(source_id)
        root = snapshot or (Path(source.local_path) if source.local_path else None)
        factory = None
        if root:
            allowed = source.allowlisted or not await self.enforce_allowlist()
            factory = await discover(root, source.factory, self._runtime if allowed else None)
        now = _now()
        await self._repo.replace_items(source_id, items, now)
        changes: dict[str, Any] = {"status": "ready", "last_error": None, "synced_at": now}
        changes["factory_json"] = factory.model_dump_json() if factory else None
        if resolved is not None:
            changes["resolved_ref"] = resolved
        await self._repo.update_source(source_id, now, **changes)
        # Items now point at the new snapshot, so older ones can go, but only
        # after the commit. A rollback would otherwise leave rows pointing at
        # deleted files.
        if snapshot is not None:
            await self._repo.commit()
            git_source.prune_snapshots(self.sources_dir, source_id, keep=snapshot)
        log.info("catalog_synced", source_id=source_id, items=len(items))
        return await self.get_source(source_id)

    async def _collect(self, source: StoredSource) -> tuple[list[ItemUpsert], str | None, Path | None]:
        if source.kind in _MARKETPLACE_SDK:
            return await self._collect_marketplace(source), None, None
        if source.kind == "git_library":
            root, sha = await git_source.fetch_git_source(
                source.url or "",
                source.pinned_ref,
                source_id=source.id,
                sources_dir=self.sources_dir,
                runner=self._git_runner,
            )
            return self._upserts(source, await asyncio.to_thread(scan_library, root), list(SDKS)), sha, root
        root = Path(source.local_path or "")
        if not root.is_dir():
            raise ValueError(f"{root} no longer exists")
        return self._upserts(source, await asyncio.to_thread(scan_library, root), list(SDKS)), None, None

    async def _collect_marketplace(self, source: StoredSource) -> list[ItemUpsert]:
        sdks = [_MARKETPLACE_SDK[source.kind]]
        out: list[ItemUpsert] = []
        for plugin in await self._cli(source.kind).plugins(source.name):
            scanned = scan_plugin(plugin.install_path) if plugin.install_path else None
            if scanned is not None:
                upsert = self._upsert(source, scanned, sdks)
                upsert.name = plugin.name
                upsert.id = item_id_for(source.id, "plugin", plugin.name)
                upsert.description = upsert.description or plugin.description
                upsert.installed = True
                out.append(upsert)
            else:
                out.append(
                    ItemUpsert(
                        id=item_id_for(source.id, "plugin", plugin.name),
                        source_id=source.id,
                        kind="plugin",
                        name=plugin.name,
                        description=plugin.description,
                        version=plugin.version,
                        sdks=sdks,
                        installed=plugin.installed,
                    )
                )
        return out

    def _upserts(self, source: StoredSource, scanned: list[ScannedItem], sdks: list[str]) -> list[ItemUpsert]:
        seen: dict[tuple[str, str], ItemUpsert] = {}
        for item in scanned:
            seen.setdefault((item.kind, item.name), self._upsert(source, item, sdks))
        return list(seen.values())

    @staticmethod
    def _upsert(source: StoredSource, item: ScannedItem, sdks: list[str]) -> ItemUpsert:
        return ItemUpsert(
            id=item_id_for(source.id, item.kind, item.name),
            source_id=source.id,
            kind=item.kind,
            name=item.name,
            description=item.description,
            version=item.version,
            sdks=sdks,
            path=str(item.root),
            content_sha=item.content_sha,
            capabilities=item.capabilities,
            files=item.files,
            installed=True,
        )

    # -- vendor install ---------------------------------------------------

    async def install(self, item_id: str) -> ItemView:
        return await self._vendor_install(item_id, install=True)

    async def uninstall(self, item_id: str) -> ItemView:
        return await self._vendor_install(item_id, install=False)

    async def _vendor_install(self, item_id: str, *, install: bool) -> ItemView:
        item = await self._get_item(item_id)
        source = await self.get_source(item.source_id)
        if source.kind not in _MARKETPLACE_SDK:
            raise CatalogValidationError("Only marketplace plugins are installed through a vendor CLI")
        if install and await self._repo.enforce_allowlist() and not source.allowlisted:
            raise CatalogValidationError(f"Source {source.name!r} is not on the allowlist")
        cli = self._cli(source.kind)
        # One lock spans the CLI call, the rescan and the status writes, so a
        # concurrent install and uninstall of the same source cannot interleave
        # and record a state the vendor CLI no longer has.
        async with _sync_lock(source.id):
            # Nothing is written yet, so no SQLite write lock is held while the CLI runs.
            await self._repo.commit()
            try:
                result = await (cli.install if install else cli.uninstall)(item.name, source.name)
            except VendorCliError as exc:
                await self._repo.set_installed(item_id, installed=item.installed, log=str(exc), now=_now())
                # Keep the failure log: the error below makes the request roll back.
                await self._repo.commit()
                raise CatalogVendorError(str(exc)) from exc
            await self._sync_source(source.id)
            if not install:
                await self._repo.revoke_approval(item_id)
            if await self._repo.get_item(item_id) is not None:
                await self._repo.set_installed(item_id, installed=install, log=result.output or None, now=_now())
            await self._repo.commit()
        return await self.item_view(item_id)

    # -- items and trust --------------------------------------------------

    async def _get_item(self, item_id: str) -> StoredItem:
        item = await self._repo.get_item(item_id)
        if item is None:
            raise CatalogNotFoundError(f"Catalog item {item_id} not found")
        return item

    @staticmethod
    def _trust(item: StoredItem, approval: StoredApproval | None) -> str:
        if not item.content_sha:
            return "unavailable"
        if approval is None:
            return "unapproved"
        return "approved" if approval.content_sha == item.content_sha else "changed"

    @staticmethod
    def _hook_views(item: StoredItem, decisions: Iterable[StoredHookDecision]) -> list[HookView]:
        by_key = {d.hook_key: d for d in decisions}
        out: list[HookView] = []
        for hook in item.capabilities.get("hooks") or []:
            decision = by_key.get(hook["key"])
            current = decision is not None and decision.content_sha == item.content_sha
            out.append(
                HookView(
                    key=hook["key"],
                    event=hook["event"],
                    matcher=hook.get("matcher", ""),
                    command=hook.get("command", ""),
                    impact=hook.get("impact", ""),
                    decision=decision.decision if current and decision else "pending",
                    previous_decision=decision.decision if decision and not current else None,
                )
            )
        return out

    async def list_items(self, source_id: str | None = None) -> list[ItemView]:
        sources = {s.id: s for s in await self._repo.list_sources()}
        approvals = await self._repo.approvals()
        decisions: dict[str, list[StoredHookDecision]] = {}
        for d in await self._repo.hook_decisions():
            decisions.setdefault(d.item_id, []).append(d)
        out: list[ItemView] = []
        for item in await self._repo.list_items(source_id):
            approval = approvals.get(item.id)
            out.append(
                ItemView(
                    item=item,
                    source=sources[item.source_id],
                    trust=self._trust(item, approval),
                    approval=approval,
                    hooks=self._hook_views(item, decisions.get(item.id, [])),
                )
            )
        return out

    async def item_view(self, item_id: str) -> ItemView:
        item = await self._get_item(item_id)
        source = await self.get_source(item.source_id)
        approval = await self._repo.get_approval(item_id)
        trust = self._trust(item, approval)
        diff = FileDiff.between(approval.files, item.files) if approval and trust == "changed" else None
        return ItemView(
            item=item,
            source=source,
            trust=trust,
            approval=approval,
            hooks=self._hook_views(item, await self._repo.hook_decisions(item_id)),
            diff=diff,
        )

    async def approve(self, item_id: str, *, content_sha: str) -> ItemView:
        """Approve the content the user reviewed. ``content_sha`` must still match."""
        item = await self._get_item(item_id)
        if not item.content_sha:
            raise CatalogValidationError("Install the plugin before approving it")
        if content_sha != item.content_sha:
            raise StateConflictError("The content changed since you reviewed it. Review it again.")
        source = await self.get_source(item.source_id)
        if await self._repo.enforce_allowlist() and not source.allowlisted:
            raise CatalogValidationError(f"Source {source.name!r} is not on the allowlist")
        await self._repo.set_approval(
            item_id, content_sha=item.content_sha, capabilities=item.capabilities, files=item.files, now=_now()
        )
        log.info("catalog_item_approved", item_id=item_id, content_sha=item.content_sha)
        return await self.item_view(item_id)

    async def revoke(self, item_id: str) -> ItemView:
        await self._get_item(item_id)
        await self._repo.revoke_approval(item_id)
        return await self.item_view(item_id)

    async def decide_hook(self, item_id: str, hook_key: str, *, allow: bool, content_sha: str) -> ItemView:
        """Record a decision on the hook the user reviewed. ``content_sha`` must still match."""
        item = await self._get_item(item_id)
        if not item.content_sha:
            raise CatalogValidationError("Install the plugin before deciding on its hooks")
        if content_sha != item.content_sha:
            raise StateConflictError("The content changed since you reviewed it. Review it again.")
        hook = next((h for h in item.capabilities.get("hooks") or [] if h["key"] == hook_key), None)
        if hook is None:
            raise CatalogNotFoundError(f"Hook {hook_key} not found on {item.name}")
        await self._repo.set_hook_decision(
            item_id,
            hook_key=hook_key,
            event=hook["event"],
            matcher=hook.get("matcher", ""),
            command=hook.get("command", ""),
            content_sha=item.content_sha,
            decision="approved" if allow else "denied",
            now=_now(),
        )
        log.info("catalog_hook_decided", item_id=item_id, hook_key=hook_key, allow=allow)
        return await self.item_view(item_id)

    # -- projects ---------------------------------------------------------

    async def project_enablement(self, project_id: str) -> dict[str, bool]:
        return await self._repo.project_enablement(project_id)

    async def set_project_enablement(self, project_id: str, item_id: str, *, enabled: bool) -> None:
        await self._get_item(item_id)
        await self._repo.set_project_enablement(project_id, item_id, enabled=enabled, now=_now())

    # -- session delivery -------------------------------------------------

    async def _find(self, ref: RefSpec, sources: dict[str, StoredSource]) -> StoredItem:
        source = sources.get(ref.source)
        if source is None:
            raise StateConflictError(f"Catalog source {ref.source!r} is not configured")
        item = await self._repo.get_item(item_id_for(source.id, ref.kind, ref.item))
        if item is None:
            raise StateConflictError(f"{ref.source} has no {ref.kind.replace('_', ' ')} named {ref.item!r}")
        return item

    async def check_refs(self, refs: Iterable[RefSpec]) -> None:
        """Validate that refs name existing items (used when saving a profile)."""
        sources = {s.name: s for s in await self._repo.list_sources()}
        for ref in refs:
            if ref.kind not in ITEM_KINDS:
                raise CatalogValidationError(f"Unknown catalog item kind {ref.kind!r}")
            try:
                await self._find(ref, sources)
            except StateConflictError as exc:
                raise CatalogValidationError(str(exc)) from exc

    async def resolve_refs(self, refs: Iterable[RefSpec], *, sdk: str, project_id: str | None) -> list[Path]:
        """Return plugin directories for the referenced items, or refuse.

        Every item must be approved for its current content, work with the
        session's SDK and be enabled for the project. The files on disk are
        hashed again here, so content changed after the last sync is refused.
        """
        refs = list(refs)
        if not refs:
            return []
        sources = {s.name: s for s in await self._repo.list_sources()}
        enforce = await self._repo.enforce_allowlist()
        enablement = await self._repo.project_enablement(project_id) if project_id else {}
        out: list[Path] = []
        seen: set[str] = set()
        for ref in refs:
            item = await self._find(ref, sources)
            label = f"{ref.source}/{ref.item}"
            if ref.ref:
                pinned = await self._repo.get_approval(item.id)
                if pinned is None or not pinned.content_sha.startswith(ref.ref):
                    raise StateConflictError(f"{label} is pinned to {ref.ref} but the approved content is different")
            if item.id in seen:
                continue
            seen.add(item.id)
            source = sources[ref.source]
            if enforce and not source.allowlisted:
                raise StateConflictError(f"{label} comes from a source that is not on the allowlist")
            if sdk not in item.sdks:
                raise StateConflictError(f"{label} does not support the {sdk} SDK")
            if enablement.get(item.id) is False:
                raise StateConflictError(f"{label} is turned off for this project")
            approval = await self._repo.get_approval(item.id)
            if approval is None or not item.content_sha:
                raise StateConflictError(f"{label} has not been approved")
            if approval.content_sha != item.content_sha:
                raise StateConflictError(f"{label} changed since it was approved. Review it again.")
            root = Path(item.path) if item.path else None
            if item.kind != "mcp_server" and (root is None or not root.exists()):
                raise StateConflictError(f"{label} is no longer on disk. Sync its source.")
            approved_hooks = sorted(
                d.hook_key
                for d in await self._repo.hook_decisions(item.id)
                if d.decision == "approved" and d.content_sha == approval.content_sha
            )
            try:
                # materialize copies the source once and verifies that copy
                # against the approval, so later edits to the source cannot leak in.
                path = await asyncio.to_thread(
                    materialize,
                    home=self._home,
                    item_id=item.id,
                    kind=item.kind,
                    name=item.name,
                    description=item.description,
                    root=root or Path(),
                    sha=approval.content_sha,
                    capabilities=approval.capabilities,
                    approved_hooks=approved_hooks,
                )
            except ContentMismatchError as exc:
                raise StateConflictError(f"{label} changed on disk since it was approved. Sync and review it.") from exc
            out.append(path)
        return out

    def clear_materialized(self) -> None:
        shutil.rmtree(self._home / "catalog" / "materialized", ignore_errors=True)
