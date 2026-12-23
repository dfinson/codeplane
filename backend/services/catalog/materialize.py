"""Build the plugin directory a session actually loads for one catalog item.

Both vendor SDKs load a Claude-layout plugin directory natively (Copilot
through ``plugin_directories``, Claude through ``plugins``). Every catalog item
becomes one such directory under ``<home>/catalog/materialized``. Hooks are
filtered to the ones the user approved; everything else is copied verbatim so
relative scripts and ``${CLAUDE_PLUGIN_ROOT}`` references keep resolving.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from typing import TYPE_CHECKING, Any

from backend.services.catalog.scanner import (
    MANIFEST_PATHS,
    find_manifest,
    hook_command,
    hook_key,
    mcp_servers,
    plugin_hook_configs,
)

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

_IGNORE = shutil.ignore_patterns(".git", "node_modules", "__pycache__", ".venv")


def filter_hook_config(config: dict[str, Any], approved: Collection[str]) -> dict[str, list[Any]]:
    """Keep only approved hooks, preserving each config's own structure."""
    events = config.get("hooks", config)
    out: dict[str, list[Any]] = {}
    if not isinstance(events, dict):
        return out
    for event, groups in events.items():
        if not isinstance(groups, list):
            continue
        kept_groups: list[Any] = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            matcher = str(group.get("matcher") or "")
            if isinstance(group.get("hooks"), list):
                hooks = [
                    h
                    for h in group["hooks"]
                    if isinstance(h, dict) and hook_key(event, matcher, hook_command(h)) in approved
                ]
                if hooks:
                    kept_groups.append({**group, "hooks": hooks})
            elif hook_key(event, matcher, hook_command(group)) in approved:
                kept_groups.append(group)
        if kept_groups:
            out[event] = kept_groups
    return out


def _merged_hooks(configs: list[dict[str, Any]], approved: Collection[str]) -> dict[str, Any] | None:
    merged: dict[str, list[Any]] = {}
    version: Any = None
    for config in configs:
        if version is None and "version" in config and "hooks" in config:
            version = config["version"]
        for event, groups in filter_hook_config(config, approved).items():
            merged.setdefault(event, []).extend(groups)
    if not merged:
        return None
    doc: dict[str, Any] = {"hooks": merged}
    if version is not None:
        doc = {"version": version, **doc}
    return doc


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def _materialize_plugin(src: Path, dest: Path, approved: Collection[str]) -> None:
    found = find_manifest(src)
    if found is None:
        raise ValueError(f"{src} has no plugin manifest")
    _, manifest = found
    configs = plugin_hook_configs(src, manifest)
    servers = mcp_servers(src, manifest)
    shutil.copytree(src, dest, ignore=_IGNORE)

    clean_manifest = {k: v for k, v in manifest.items() if k not in ("hooks", "mcpServers")}
    for rel in MANIFEST_PATHS:
        if (dest / rel).exists():
            (dest / rel).unlink()
    _write_json(dest / ".claude-plugin" / "plugin.json", clean_manifest)

    for rel in ("hooks/hooks.json", "hooks.json"):
        if (dest / rel).is_file():
            (dest / rel).unlink()
    hooks = _merged_hooks(configs, approved)
    if hooks is not None:
        _write_json(dest / "hooks" / "hooks.json", hooks)

    if (dest / ".mcp.json").exists():
        (dest / ".mcp.json").unlink()
    if servers:
        _write_json(dest / ".mcp.json", {"mcpServers": servers})


def _synthetic_manifest(name: str, description: str) -> dict[str, Any]:
    return {"name": name, "description": description, "version": "0.0.0"}


def materialized_dir(home: Path, item_id: str, sha: str, approved: Collection[str]) -> Path:
    hooks_digest = hashlib.sha256("\n".join(sorted(approved)).encode()).hexdigest()[:8]
    return home / "catalog" / "materialized" / f"{item_id}@{sha[:16]}-{hooks_digest}"


def materialize(
    *,
    home: Path,
    item_id: str,
    kind: str,
    name: str,
    description: str,
    root: Path,
    sha: str,
    capabilities: dict[str, Any],
    approved_hooks: Collection[str],
) -> Path:
    """Return a plugin directory for the item, creating it on first use."""
    dest = materialized_dir(home, item_id, sha, approved_hooks)
    if dest.is_dir():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".tmp-{uuid.uuid4().hex[:8]}"
    try:
        if kind == "plugin":
            _materialize_plugin(root, tmp, approved_hooks)
        else:
            tmp.mkdir()
            _write_json(tmp / ".claude-plugin" / "plugin.json", _synthetic_manifest(name, description))
            if kind == "skill":
                shutil.copytree(root, tmp / "skills" / root.name, ignore=_IGNORE)
            elif kind == "agent":
                (tmp / "agents").mkdir()
                shutil.copy2(root, tmp / "agents" / root.name)
            elif kind == "mcp_server":
                spec = capabilities.get("spec")
                if not isinstance(spec, dict):
                    raise ValueError(f"MCP server {name!r} has no stored definition")
                _write_json(tmp / ".mcp.json", {"mcpServers": {name: spec}})
            else:
                raise ValueError(f"Unknown catalog item kind {kind!r}")
        try:
            tmp.rename(dest)
        except OSError:
            if not dest.is_dir():
                raise
            shutil.rmtree(tmp, ignore_errors=True)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest
