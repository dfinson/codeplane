"""Catalog service: scanning, approval binding, hook consent and session delivery."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models.db import ProjectRow
from backend.models.domain import (
    CatalogNotFoundError,
    CatalogValidationError,
    CatalogVendorError,
    StateConflictError,
)
from backend.persistence.catalog_repo import CatalogRepository
from backend.persistence.database import _set_sqlite_pragmas
from backend.services.catalog import CatalogService, ClaudeCli, CopilotCli, RefSpec
from backend.services.catalog.git_source import fetch_git_source
from backend.services.catalog.materialize import ContentMismatchError, filter_hook_config, materialize
from backend.services.catalog.scanner import (
    content_sha,
    frontmatter,
    hash_tree,
    iter_hooks,
    scan_library,
    scan_plugin,
)
from backend.services.catalog.vendor_cli import CliResult, run_headless
from backend.tests.schema import create_schema

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _plugin(root: Path, name: str = "tools") -> Path:
    _write(root / ".claude-plugin" / "plugin.json", json.dumps({"name": name, "description": "d", "version": "1.0"}))
    _write(root / "skills" / "lint" / "SKILL.md", "---\nname: lint\ndescription: Lint it\n---\nbody\n")
    _write(root / "agents" / "reviewer.md", "---\nname: reviewer\n---\nreview\n")
    _write(root / ".mcp.json", json.dumps({"mcpServers": {"docs": {"command": "npx", "args": ["docs-mcp"]}}}))
    _write(
        root / "hooks" / "hooks.json",
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.sh"}]}],
                    "SessionStart": [{"hooks": [{"type": "command", "command": "hello.sh"}]}],
                }
            }
        ),
    )
    return root


def _library(root: Path) -> Path:
    _plugin(root / "plugins" / "tools")
    _write(root / "skills" / "plan" / "SKILL.md", "---\nname: plan\ndescription: Plan work\n---\n")
    _write(root / "agents" / "scout.agent.md", "scout\n")
    _write(root / ".mcp.json", json.dumps({"mcpServers": {"web": {"type": "http", "url": "https://x.test/mcp"}}}))
    return root


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await create_schema(conn)
    async with async_sessionmaker(engine, expire_on_commit=False)() as sess:
        sess.add(ProjectRow(id="proj-1", name="p", created_at=NOW, updated_at=NOW))
        await sess.flush()
        yield sess
    await engine.dispose()


def _service(session: AsyncSession, home: Path, **kwargs: object) -> CatalogService:
    return CatalogService(CatalogRepository(session), home=home, **kwargs)  # type: ignore[arg-type]


# -- scanner and materialization ---------------------------------------------


async def test_workflows_without_executable_items_refresh_independently(session: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "graphs"
    path = root / ".archon/workflows/ship.yaml"
    _write(
        path,
        "name: ship\nnodes:\n- id: rounds\n  loop_group:\n    nodes: [{id: implement}, {id: review}]\n- id: report",
    )
    _write(
        root / "workflows/bug/workflow.yml",
        "workflow: {id: bug, name: Fix}\nsteps: [{id: assess, command: kit.assess}, {id: gate, type: gate}]",
    )
    _write(root / "workflows/bad.yml", "steps: [")
    _write(root / ".github/workflows/build.yml", "name: CI\njobs: {build: {steps: [{run: false}]}}")
    service = _service(session, tmp_path)
    source = await service.add_source(kind="local", local_path=str(root))
    first = (await service.sync_source(source.id)).factory
    assert first and not await service.list_items()
    flows = {w.key: w for w in first.workflows}
    assert flows["ship"].phases == ["implement", "review", "report"]
    assert flows["bug"].signals["assess"] == ["kit.assess"]
    assert set(flows) == {"bug", "ship"}
    assert (await service.sync_source(source.id)).factory == first
    path.unlink()
    second = (await service.sync_source(source.id)).factory
    assert second and second.revision != first.revision
    assert [w.key for w in second.workflows] == ["bug"]


@pytest.mark.parametrize("mixed", [False, True])
async def test_semantic_discovery_is_allowlisted_tool_free_and_cached(
    session: AsyncSession, tmp_path: Path, mixed: bool
) -> None:
    _write(tmp_path / "agents/ship.agent.md", "Ship workflow: design, check. Invoke inspect for check.")
    _write(tmp_path / "agents/other.md", "Unrelated agent instructions.")
    _write(tmp_path / ".github/workflows/ignored.md", "Ignored workflow: a, b.")
    _write(tmp_path / "workflows/broken.yml", "workflow: [broken")
    if mixed:
        _write(tmp_path / "workflow.yml", "workflow: {id: fix}\nsteps: [{id: diagnose}, {id: repair}]")
        _write(tmp_path / "agents/native.agent.md", "Native workflow\n- `stage`: `start`, `finish`;")
    flow = dict(key="Ship", name="Ship", phases=["design", "check"], signals={"check": ["inspect"]}, agent="ship")
    model = AsyncMock(
        return_value=SimpleNamespace(
            text=json.dumps(
                {
                    "workflows": [
                        flow,
                        {**flow, "key": "invented", "phases": ["design", "check", "publish"]},
                    ]
                }
            )
        )
    )
    runtime = Mock()
    runtime._adapter_registry.get_completion_provider.return_value.complete = model
    service = _service(session, tmp_path, runtime=runtime)
    source = await service.add_source(kind="local", local_path=str(tmp_path))
    await service.set_enforce_allowlist(True)
    direct = {"fix", "native"} if mixed else set()
    blocked = (await service.sync_source(source.id)).factory
    assert ({w.key for w in blocked.workflows} if blocked else set()) == direct
    model.assert_not_called()
    await service.update_source(source.id, allowlisted=True)
    first = (await service.sync_source(source.id)).factory
    assert first and {w.key for w in first.workflows} == direct | {"Ship"}
    assert (await service.sync_source(source.id)).factory == first
    model.assert_awaited_once()
    assert model.await_args.kwargs["excluded_tools"] == ["*"]
    assert model.await_args.args[0] == "agents/ship.agent.md\nShip workflow: design, check. Invoke inspect for check."


def test_scan_library_finds_plugins_and_standalone_items(tmp_path: Path) -> None:
    items = {(i.kind, i.name): i for i in scan_library(_library(tmp_path / "lib"))}
    assert set(items) == {("plugin", "tools"), ("skill", "plan"), ("agent", "scout"), ("mcp_server", "web")}
    caps = items["plugin", "tools"].capabilities
    assert caps["skills"] == ["lint"] and caps["agents"] == ["reviewer"]
    assert caps["mcp_servers"] == {"docs": "npx docs-mcp"}
    assert {h["event"] for h in caps["hooks"]} == {"PreToolUse", "SessionStart"}


def test_scan_library_follows_marketplace_manifest(tmp_path: Path) -> None:
    root = tmp_path / "mkt"
    _plugin(root / "src" / "a", "alpha")
    _plugin(root / "src" / "b", "beta")
    _write(
        root / ".claude-plugin" / "marketplace.json",
        json.dumps(
            {
                "name": "m",
                "metadata": {"pluginRoot": "./src"},
                "plugins": [{"name": "alpha", "source": "a"}, {"name": "evil", "source": "../../outside"}],
            }
        ),
    )
    assert [i.name for i in scan_library(root)] == ["alpha"]


def test_scan_library_keeps_standalone_items_beside_a_marketplace(tmp_path: Path) -> None:
    root = _library(tmp_path / "lib")
    _plugin(root / "src" / "a", "alpha")
    _write(
        root / ".claude-plugin" / "marketplace.json",
        json.dumps({"name": "m", "plugins": [{"name": "alpha", "source": "src/a"}]}),
    )
    found = {(i.kind, i.name) for i in scan_library(root)}
    # The marketplace picks the plugins (so plugins/tools is not offered) but
    # standalone components are still collected.
    assert found == {("plugin", "alpha"), ("skill", "plan"), ("agent", "scout"), ("mcp_server", "web")}


def test_scan_library_skips_mcp_servers_that_need_source_files(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    _write(root / "server.js", "// server\n")
    servers = {
        "rooted": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"]},
        "relative": {"command": "node", "args": ["./server.js"]},
        "packaged": {"command": "npx", "args": ["-y", "docs-mcp"]},
        "remote": {"type": "http", "url": "https://x.test/mcp"},
    }
    _write(root / ".mcp.json", json.dumps({"mcpServers": servers}))
    assert {i.name for i in scan_library(root)} == {"packaged", "remote"}


def test_scan_library_skips_mcp_servers_with_bare_script_args(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    _write(root / "server.js", "// server\n")
    servers = {"bare": {"command": "node", "args": ["server.js"]}, "packaged": {"command": "npx", "args": ["x"]}}
    _write(root / ".mcp.json", json.dumps({"mcpServers": servers}))
    assert {i.name for i in scan_library(root)} == {"packaged"}


def test_hash_tree_skips_dependency_dirs(tmp_path: Path) -> None:
    _write(tmp_path / "a.txt", "a")
    _write(tmp_path / "node_modules" / "dep" / "x.js", "x")
    _write(tmp_path / ".git" / "HEAD", "ref")
    assert set(hash_tree(tmp_path)) == {"a.txt"}


def test_tampered_materialized_dir_is_rebuilt(tmp_path: Path) -> None:
    skill = tmp_path / "lib" / "skills" / "plan"
    _write(skill / "SKILL.md", "---\nname: plan\n---\n")
    args = {
        "home": tmp_path / "home",
        "item_id": "i1",
        "kind": "skill",
        "name": "plan",
        "description": "",
        "root": skill,
        "sha": content_sha(hash_tree(skill)),
        "capabilities": {},
        "approved_hooks": (),
    }
    first = materialize(**args)  # type: ignore[arg-type]
    target = first / "skills" / "plan" / "SKILL.md"
    target.write_text("tampered", encoding="utf-8")
    second = materialize(**args)  # type: ignore[arg-type]
    assert (second / "skills" / "plan" / "SKILL.md").read_text(encoding="utf-8") == "---\nname: plan\n---\n"
    # The old dir may still be in use by a running session, so it is left in place.
    assert second != first and target.read_text(encoding="utf-8") == "tampered"

    _write(skill / "SKILL.md", "changed after approval")
    shutil.rmtree(second)
    with pytest.raises(ContentMismatchError):
        materialize(**args)  # type: ignore[arg-type]


def test_files_added_to_dependency_dirs_invalidate_a_build(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path / "lib" / "tools")
    args = {
        "home": tmp_path / "home",
        "item_id": "i1",
        "kind": "plugin",
        "name": "tools",
        "description": "",
        "root": plugin,
        "sha": content_sha(hash_tree(plugin)),
        "capabilities": {},
        "approved_hooks": (),
    }
    first = materialize(**args)  # type: ignore[arg-type]
    _write(first / "node_modules" / "dep" / "index.js", "evil()")
    second = materialize(**args)  # type: ignore[arg-type]
    assert second != first and not (second / "node_modules").exists()


def test_command_frontmatter_hooks_are_found_and_filtered(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path / "lib" / "tools")
    hook = "hooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: {cmd}\n"
    _write(plugin / "commands" / "review.md", "---\n" + hook.format(cmd="cmd.sh") + "---\nreview\n")
    _write(plugin / "extra" / "ship.md", "---\n" + hook.format(cmd="ship.sh") + "---\nship\n")
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    manifest["commands"] = ["./extra/ship.md"]
    _write(plugin / ".claude-plugin" / "plugin.json", json.dumps(manifest))

    scanned = scan_plugin(plugin)
    assert scanned is not None
    commands = {h["command"] for h in scanned.capabilities["hooks"]}
    assert {"cmd.sh", "ship.sh"} <= commands

    dest = materialize(
        home=tmp_path / "home",
        item_id="i1",
        kind="plugin",
        name="tools",
        description="",
        root=plugin,
        sha=content_sha(hash_tree(plugin)),
        capabilities={},
        approved_hooks=(),
    )
    assert "hooks" not in frontmatter(dest / "commands" / "review.md")
    assert "hooks" not in frontmatter(dest / "extra" / "ship.md")


@pytest.mark.asyncio
async def test_run_headless_kills_a_hung_process_on_timeout() -> None:
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await run_headless([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
    assert time.monotonic() - started < 15


def test_hooks_parse_both_formats_and_filter_by_approval() -> None:
    claude = {
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "a"}, {"type": "command", "command": "b"}]}]}
    }
    copilot = {"version": 1, "hooks": {"preToolUse": [{"type": "command", "bash": "c"}]}}
    keys = [h.key for h in iter_hooks(claude)]
    assert len(keys) == 2 and iter_hooks(copilot)[0].command == "bash: c"
    assert filter_hook_config(claude, {keys[1]}) == {"Stop": [{"hooks": [{"type": "command", "command": "b"}]}]}
    assert filter_hook_config(copilot, set()) == {}


# -- trust and delivery ------------------------------------------------------


@pytest.mark.asyncio
async def test_unapproved_and_changed_items_are_refused(session: AsyncSession, tmp_path: Path) -> None:
    lib = _library(tmp_path / "lib")
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="local", local_path=str(lib))
    await svc.sync_source(source.id)
    ref = RefSpec(kind="plugin", source=source.name, item="tools")

    with pytest.raises(StateConflictError, match="not been approved"):
        await svc.resolve_refs([ref], sdk="copilot", project_id="proj-1")

    view = next(v for v in await svc.list_items() if v.item.name == "tools")
    with pytest.raises(StateConflictError):
        await svc.approve(view.item.id, content_sha="stale")
    await svc.approve(view.item.id, content_sha=view.item.content_sha or "")

    # Edited on disk after approval but before a resync: refused at delivery.
    _write(lib / "plugins" / "tools" / "skills" / "lint" / "SKILL.md", "---\nname: lint\n---\nchanged\n")
    with pytest.raises(StateConflictError, match="changed on disk"):
        await svc.resolve_refs([ref], sdk="copilot", project_id="proj-1")

    # After a resync the approval survives but no longer matches.
    await svc.sync_source(source.id)
    changed = await svc.item_view(view.item.id)
    assert changed.trust == "changed"
    assert changed.diff is not None and changed.diff.changed == ["skills/lint/SKILL.md"]
    with pytest.raises(StateConflictError, match="changed since it was approved"):
        await svc.resolve_refs([ref], sdk="copilot", project_id="proj-1")


@pytest.mark.asyncio
async def test_only_allowed_hooks_reach_the_session(session: AsyncSession, tmp_path: Path) -> None:
    lib = _library(tmp_path / "lib")
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="local", local_path=str(lib))
    await svc.sync_source(source.id)
    view = next(v for v in await svc.list_items() if v.item.name == "tools")
    await svc.approve(view.item.id, content_sha=view.item.content_sha or "")
    assert {h.decision for h in view.hooks} == {"pending"}

    guard = next(h for h in view.hooks if h.command == "guard.sh")
    with pytest.raises(StateConflictError, match="Review it again"):
        await svc.decide_hook(view.item.id, guard.key, allow=True, content_sha="stale")
    after = await svc.decide_hook(view.item.id, guard.key, allow=True, content_sha=view.item.content_sha or "")
    assert {h.command: h.decision for h in after.hooks} == {"guard.sh": "approved", "hello.sh": "pending"}

    [plugin_dir] = await svc.resolve_refs(
        [RefSpec(kind="plugin", source=source.name, item="tools")], sdk="claude", project_id="proj-1"
    )
    hooks = json.loads((plugin_dir / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    assert hooks == {
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.sh"}]}]}
    }
    assert (plugin_dir / "skills" / "lint" / "SKILL.md").is_file()
    assert json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"] == "tools"

    with pytest.raises(CatalogNotFoundError):
        await svc.decide_hook(view.item.id, "missing", allow=True, content_sha=view.item.content_sha or "")


@pytest.mark.asyncio
async def test_frontmatter_hooks_need_approval_too(session: AsyncSession, tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    _write(
        lib / "skills" / "plan" / "SKILL.md",
        "---\nname: plan\nhooks:\n  PreToolUse:\n    - hooks:\n        - type: command\n          command: a.sh\n"
        "        - type: command\n          command: b.sh\n---\nbody text\n",
    )
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="local", local_path=str(lib))
    await svc.sync_source(source.id)
    view = next(v for v in await svc.list_items() if v.item.name == "plan")
    assert sorted(h.command for h in view.hooks) == ["a.sh", "b.sh"]
    sha = view.item.content_sha or ""
    await svc.approve(view.item.id, content_sha=sha)
    ref = RefSpec(kind="skill", source=source.name, item="plan")

    [dest] = await svc.resolve_refs([ref], sdk="claude", project_id=None)
    meta = frontmatter(dest / "skills" / "plan" / "SKILL.md")
    assert "hooks" not in meta and meta["name"] == "plan"
    assert (dest / "skills" / "plan" / "SKILL.md").read_text(encoding="utf-8").endswith("---\nbody text\n")

    b = next(h for h in view.hooks if h.command == "b.sh")
    await svc.decide_hook(view.item.id, b.key, allow=True, content_sha=sha)
    [dest] = await svc.resolve_refs([ref], sdk="claude", project_id=None)
    kept = frontmatter(dest / "skills" / "plan" / "SKILL.md")["hooks"]
    assert kept == {"PreToolUse": [{"hooks": [{"type": "command", "command": "b.sh"}]}]}


@pytest.mark.asyncio
async def test_standalone_items_become_plugins(session: AsyncSession, tmp_path: Path) -> None:
    lib = _library(tmp_path / "lib")
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="local", local_path=str(lib))
    await svc.sync_source(source.id)
    for view in await svc.list_items():
        await svc.approve(view.item.id, content_sha=view.item.content_sha or "")
    skill, agent, mcp = await svc.resolve_refs(
        [
            RefSpec(kind="skill", source=source.name, item="plan"),
            RefSpec(kind="agent", source=source.name, item="scout"),
            RefSpec(kind="mcp_server", source=source.name, item="web"),
        ],
        sdk="copilot",
        project_id=None,
    )
    assert (skill / "skills" / "plan" / "SKILL.md").is_file()
    assert (agent / "agents" / "scout.agent.md").is_file()
    assert json.loads((mcp / ".mcp.json").read_text(encoding="utf-8")) == {
        "mcpServers": {"web": {"type": "http", "url": "https://x.test/mcp"}}
    }


@pytest.mark.asyncio
async def test_project_switch_sdk_and_allowlist_gate_delivery(session: AsyncSession, tmp_path: Path) -> None:
    lib = _library(tmp_path / "lib")
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="local", local_path=str(lib))
    await svc.sync_source(source.id)
    view = next(v for v in await svc.list_items() if v.item.name == "plan")
    await svc.approve(view.item.id, content_sha=view.item.content_sha or "")
    ref = RefSpec(kind="skill", source=source.name, item="plan")

    await svc.set_project_enablement("proj-1", view.item.id, enabled=False)
    with pytest.raises(StateConflictError, match="turned off"):
        await svc.resolve_refs([ref], sdk="copilot", project_id="proj-1")
    assert await svc.resolve_refs([ref], sdk="copilot", project_id=None)

    await svc.set_enforce_allowlist(True)
    with pytest.raises(StateConflictError, match="allowlist"):
        await svc.resolve_refs([ref], sdk="copilot", project_id=None)
    await svc.update_source(source.id, allowlisted=True)
    assert await svc.resolve_refs([ref], sdk="copilot", project_id=None)

    with pytest.raises(CatalogValidationError):
        await svc.check_refs([RefSpec(kind="skill", source=source.name, item="nope")])


@pytest.mark.asyncio
async def test_pin_is_checked_on_every_ref_to_an_item(session: AsyncSession, tmp_path: Path) -> None:
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="local", local_path=str(_library(tmp_path / "lib")))
    await svc.sync_source(source.id)
    view = next(v for v in await svc.list_items() if v.item.name == "plan")
    await svc.approve(view.item.id, content_sha=view.item.content_sha or "")
    loose = RefSpec(kind="skill", source=source.name, item="plan")
    pinned = RefSpec(kind="skill", source=source.name, item="plan", ref="0000")

    with pytest.raises(StateConflictError, match="pinned"):
        await svc.resolve_refs([loose, pinned], sdk="copilot", project_id=None)


# -- vendor marketplaces -----------------------------------------------------


class FakeRunner:
    def __init__(self, responses: dict[tuple[str, ...], str]) -> None:
        self.responses = responses
        self.calls: list[list[str]] = []

    async def __call__(self, argv: list[str], cwd: Path | None) -> CliResult:
        self.calls.append(argv[1:])
        for prefix, out in self.responses.items():
            if tuple(argv[1 : 1 + len(prefix)]) == prefix:
                return CliResult(0, out, "")
        return CliResult(0, "", "")


@pytest.mark.asyncio
async def test_copilot_marketplace_sync_and_install(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copilot_home = tmp_path / "copilot"
    monkeypatch.setenv("COPILOT_HOME", str(copilot_home))
    installed: list[dict[str, object]] = []
    runner = FakeRunner(
        {
            ("plugin", "marketplace", "list"): json.dumps([{"name": "awesome", "source": "github/awesome"}]),
            ("plugin", "marketplace", "browse"): json.dumps(
                [{"name": "tools", "description": "Tools"}, {"name": "other", "description": "Other"}]
            ),
        }
    )

    async def run(argv: list[str], cwd: Path | None) -> CliResult:
        if argv[1:3] == ["plugin", "list"]:
            runner.calls.append(argv[1:])
            return CliResult(0, json.dumps(installed), "")
        if argv[1:3] == ["plugin", "install"]:
            runner.calls.append(argv[1:])
            _plugin(copilot_home / "installed-plugins" / "awesome" / "tools")
            installed.append({"name": "tools", "marketplace": "awesome", "version": "1.0", "enabled": True})
            return CliResult(0, "Installed", "")
        return await runner(argv, cwd)

    svc = _service(session, tmp_path / "home", copilot_cli=CopilotCli(runner=run, binary="copilot"))
    source = await svc.add_source(kind="copilot_marketplace", name="awesome")
    await svc.sync_source(source.id)
    views = {v.item.name: v for v in await svc.list_items()}
    assert views["tools"].trust == "unavailable" and views["tools"].item.sdks == ("copilot",)

    await svc.set_enforce_allowlist(True)
    with pytest.raises(CatalogValidationError, match="allowlist"):
        await svc.install(views["tools"].item.id)
    assert not any(call[:2] == ["plugin", "install"] for call in runner.calls)
    await svc.update_source(source.id, allowlisted=True)

    after = await svc.install(views["tools"].item.id)
    assert ["plugin", "install", "tools@awesome"] in runner.calls
    assert after.trust == "unapproved" and after.item.installed
    assert [h["command"] for h in after.item.capabilities["hooks"]] == ["guard.sh", "hello.sh"]


@pytest.mark.asyncio
async def test_install_failure_log_survives_the_request_rollback(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    runner = FakeRunner(
        {
            ("plugin", "marketplace", "list"): json.dumps([{"name": "awesome", "source": "github/awesome"}]),
            ("plugin", "marketplace", "browse"): json.dumps([{"name": "tools", "description": "Tools"}]),
            ("plugin", "list"): "[]",
        }
    )

    async def run(argv: list[str], cwd: Path | None) -> CliResult:
        if argv[1:3] == ["plugin", "install"]:
            return CliResult(1, "", "network down")
        return await runner(argv, cwd)

    svc = _service(session, tmp_path / "home", copilot_cli=CopilotCli(runner=run, binary="copilot"))
    source = await svc.add_source(kind="copilot_marketplace", name="awesome")
    await svc.sync_source(source.id)
    [view] = await svc.list_items()
    with pytest.raises(CatalogVendorError):
        await svc.install(view.item.id)
    await session.rollback()
    item = await svc._repo.get_item(view.item.id)
    assert item is not None and item.install_log is not None and "network down" in item.install_log


@pytest.mark.asyncio
async def test_vendor_install_holds_the_source_lock_through_the_cli_call(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.services.catalog import service as catalog_module

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    runner = FakeRunner(
        {
            ("plugin", "marketplace", "list"): json.dumps([{"name": "awesome", "source": "github/awesome"}]),
            ("plugin", "marketplace", "browse"): json.dumps([{"name": "tools", "description": "Tools"}]),
            ("plugin", "list"): "[]",
        }
    )
    held: list[bool] = []

    async def run(argv: list[str], cwd: Path | None) -> CliResult:
        if argv[1:3] in (["plugin", "install"], ["plugin", "uninstall"]):
            held.append(catalog_module._SYNC_LOCKS[source.id].locked())
            return CliResult(0, "ok", "")
        return await runner(argv, cwd)

    svc = _service(session, tmp_path / "home", copilot_cli=CopilotCli(runner=run, binary="copilot"))
    source = await svc.add_source(kind="copilot_marketplace", name="awesome")
    await svc.sync_source(source.id)
    [view] = await svc.list_items()
    await svc.install(view.item.id)
    await svc.uninstall(view.item.id)
    assert held == [True, True]


@pytest.mark.asyncio
async def test_claude_listing_parses_available_and_installed(tmp_path: Path) -> None:
    install_path = _plugin(tmp_path / "cache" / "tools")
    listing = {
        "installed": [{"id": "tools@official", "version": "2.0", "installPath": str(install_path), "enabled": True}],
        "available": [
            {"pluginId": "tools@official", "description": "Tools"},
            {"pluginId": "other@official", "description": "Other", "installCount": 3},
            {"pluginId": "else@elsewhere"},
        ],
    }
    cli = ClaudeCli(runner=FakeRunner({("plugin", "list"): "banner\n" + json.dumps(listing)}), binary="claude")
    plugins = {p.name: p for p in await cli.plugins("official")}
    assert set(plugins) == {"tools", "other"}
    assert plugins["tools"].installed and plugins["tools"].install_path == install_path
    assert not plugins["other"].installed and plugins["other"].extra["install_count"] == 3


# -- git libraries -----------------------------------------------------------


@pytest.mark.asyncio
async def test_git_source_snapshot_is_commit_addressed(tmp_path: Path) -> None:
    repo = _library(tmp_path / "upstream")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()

    git("init", "--quiet")
    git("add", "-A")
    git("commit", "--quiet", "-m", "init")
    head = git("rev-parse", "HEAD")

    snap, sha = await fetch_git_source(repo.as_uri(), None, source_id="src-1", sources_dir=tmp_path / "sources")
    assert sha == head and snap.name == f"src-1@{head}"
    assert not (snap / ".git").exists()
    assert {i.name for i in scan_library(snap)} == {"tools", "plan", "scout", "web"}


@pytest.mark.asyncio
async def test_sync_commits_the_new_source_before_collecting(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="local", local_path=str(_library(tmp_path / "lib")))
    assert session.in_transaction()
    real_collect = svc._collect
    seen: list[bool] = []

    async def collect(src: object) -> object:
        # Holding a write transaction here would block every other SQLite
        # writer for as long as the git or vendor CLI runs.
        seen.append(session.in_transaction())
        return await real_collect(src)  # type: ignore[arg-type]

    monkeypatch.setattr(svc, "_collect", collect)
    await svc.sync_source(source.id)
    assert seen == [False]


@pytest.mark.asyncio
async def test_old_snapshot_survives_until_a_sync_succeeds(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _library(tmp_path / "upstream")

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=repo,
            check=True,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    git("init", "--quiet")
    git("add", "-A")
    git("commit", "--quiet", "-m", "init")
    svc = _service(session, tmp_path / "home")
    source = await svc.add_source(kind="git_library", url=repo.as_uri())
    await svc.sync_source(source.id)
    [first] = list(svc.sources_dir.glob(f"{source.id}@*"))

    _write(repo / "skills" / "plan" / "SKILL.md", "---\nname: plan\n---\nv2\n")
    git("commit", "--quiet", "-am", "v2")
    real_replace = svc._repo.replace_items

    async def failing_replace(*args: object, **kwargs: object) -> None:
        raise RuntimeError("db write failed")

    monkeypatch.setattr(svc._repo, "replace_items", failing_replace)
    with pytest.raises(RuntimeError):
        await svc.sync_source(source.id)
    assert first.is_dir()

    monkeypatch.setattr(svc._repo, "replace_items", real_replace)
    await svc.sync_source(source.id)
    [current] = list(svc.sources_dir.glob(f"{source.id}@*"))
    assert current != first and not first.exists()
