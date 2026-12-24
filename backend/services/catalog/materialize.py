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
import threading
import uuid
from typing import TYPE_CHECKING, Any

import yaml

from backend.services.catalog.scanner import (
    MANIFEST_PATHS,
    component_markdown,
    content_sha,
    find_manifest,
    hash_tree,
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


def _filter_markdown_hooks(path: Path, approved: Collection[str]) -> None:
    """Drop unapproved hooks a skill or agent declares in its frontmatter."""
    text = path.read_text(encoding="utf-8-sig")
    if not text.startswith("---"):
        return
    end = text.find("\n---", 3)
    if end == -1:
        return
    try:
        data = yaml.safe_load(text[3:end])
    except yaml.YAMLError:
        return
    if not isinstance(data, dict) or "hooks" not in data:
        return
    declared = data["hooks"]
    kept = filter_hook_config({"hooks": declared}, approved) if isinstance(declared, dict) else {}
    if kept:
        data["hooks"] = kept
    else:
        del data["hooks"]
    head = yaml.safe_dump(data, sort_keys=False, allow_unicode=True) if data else ""
    path.write_text(f"---\n{head}{text[end + 1 :]}", encoding="utf-8")


def _rewrite_plugin(dest: Path, approved: Collection[str]) -> None:
    """Turn a verified plugin copy into the layout a session loads."""
    found = find_manifest(dest)
    if found is None:
        raise ValueError("The plugin has no manifest")
    _, manifest = found
    configs = plugin_hook_configs(dest, manifest)
    servers = mcp_servers(dest, manifest)
    for doc in component_markdown(dest, manifest):
        _filter_markdown_hooks(doc, approved)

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


class ContentMismatchError(ValueError):
    """The source no longer matches the content that was approved."""


def _verify(copy: Path, expected_sha: str) -> None:
    if content_sha(hash_tree(copy)) != expected_sha:
        raise ContentMismatchError("The content on disk differs from the approved content")


def _synthetic_manifest(name: str, description: str) -> dict[str, Any]:
    return {"name": name, "description": description, "version": "0.0.0"}


def materialized_dir(home: Path, item_id: str, sha: str, approved: Collection[str]) -> Path:
    hooks_digest = hashlib.sha256("\n".join(sorted(approved)).encode()).hexdigest()[:8]
    return home / "catalog" / "materialized" / f"{item_id}@{sha[:16]}-{hooks_digest}"


# Output digests of directories this process built. Sessions and their plugins can
# write to a materialized dir, so a dir is reused only while its files still match
# what was built, and never trusted on the strength of an on-disk record.
_built: dict[Path, str] = {}
_publish_lock = threading.Lock()


def _build(
    tmp: Path,
    *,
    kind: str,
    name: str,
    description: str,
    root: Path,
    sha: str,
    capabilities: dict[str, Any],
    approved_hooks: Collection[str],
) -> None:
    # The source is copied once and the private copy is what gets verified and
    # read, so a change to the source after verification cannot reach a session.
    if kind == "plugin":
        shutil.copytree(root, tmp, ignore=_IGNORE)
        _verify(tmp, sha)
        _rewrite_plugin(tmp, approved_hooks)
        return
    tmp.mkdir()
    if kind == "skill":
        shutil.copytree(root, tmp / "skills" / root.name, ignore=_IGNORE)
        _verify(tmp / "skills" / root.name, sha)
        _filter_markdown_hooks(tmp / "skills" / root.name / "SKILL.md", approved_hooks)
    elif kind == "agent":
        (tmp / "agents").mkdir()
        shutil.copy2(root, tmp / "agents" / root.name)
        _verify(tmp / "agents" / root.name, sha)
        _filter_markdown_hooks(tmp / "agents" / root.name, approved_hooks)
    elif kind == "mcp_server":
        spec = capabilities.get("spec")
        if not isinstance(spec, dict):
            raise ValueError(f"MCP server {name!r} has no stored definition")
        _write_json(tmp / ".mcp.json", {"mcpServers": {name: spec}})
    else:
        raise ValueError(f"Unknown catalog item kind {kind!r}")
    _write_json(tmp / ".claude-plugin" / "plugin.json", _synthetic_manifest(name, description))


def _publish(tmp: Path, dest: Path) -> Path:
    """Move a freshly built dir into place and return where it ended up.

    An existing dir is never moved or deleted, because a session that resolved it
    earlier may still be starting from it. A new build goes beside it instead.
    """
    with _publish_lock:
        if dest.exists():
            dest = dest.with_name(f"{dest.name}-{uuid.uuid4().hex[:8]}")
        tmp.rename(dest)
        return dest


def _still_built(path: Path, digest: str) -> bool:
    try:
        return path.is_dir() and content_sha(hash_tree(path, prune=False)) == digest
    except OSError:
        return False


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
    """Return a plugin directory for the item, building it when needed.

    ``sha`` is the approved content hash. Raises :class:`ContentMismatchError`
    when the source no longer matches it. Blocking, so call it off the event loop.
    """
    dest = materialized_dir(home, item_id, sha, approved_hooks)
    for built, digest in list(_built.items()):
        if built.parent == dest.parent and built.name.startswith(dest.name):
            if _still_built(built, digest):
                return built
            _built.pop(built, None)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".tmp-{uuid.uuid4().hex[:8]}"
    try:
        _build(
            tmp,
            kind=kind,
            name=name,
            description=description,
            root=root,
            sha=sha,
            capabilities=capabilities,
            approved_hooks=approved_hooks,
        )
        digest = content_sha(hash_tree(tmp, prune=False))
        published = _publish(tmp, dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    _built[published] = digest
    return published
