"""Read plugins, skills, agents and MCP servers from a directory tree.

The scanner understands the plugin layout both vendor SDKs load natively
(``.claude-plugin/plugin.json``, ``skills/<name>/SKILL.md``, ``agents/*.md``,
``hooks/hooks.json`` and ``.mcp.json``) plus Copilot's alternate manifest
locations. It never executes anything it reads.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

MANIFEST_PATHS = (".claude-plugin/plugin.json", ".github/plugin/plugin.json", "plugin.json")
MARKETPLACE_PATHS = (".claude-plugin/marketplace.json", ".github/plugin/marketplace.json")
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}

_HOOK_IMPACT = {
    "pretooluse": "Runs before matching tool calls and can block, allow or rewrite them.",
    "permissionrequest": "Can approve or deny permission prompts on your behalf.",
    "userpromptsubmit": "Runs on every prompt and can add context to it or block it.",
    "sessionstart": "Runs when a session starts and can inject context into it.",
    "posttooluse": "Runs after matching tool calls and receives their inputs and results.",
    "posttoolusefailure": "Runs after failed tool calls and receives their inputs and errors.",
    "precompact": "Runs before context compaction and sees the conversation.",
    "subagentstart": "Runs when a subagent starts.",
    "subagentstop": "Runs when a subagent finishes and can make it continue.",
    "stop": "Runs when the agent finishes a turn and can make it continue.",
    "sessionend": "Runs when the session ends.",
    "notification": "Receives the agent's notifications.",
}


@dataclass
class HookEntry:
    key: str
    event: str
    matcher: str
    command: str
    impact: str
    raw: dict[str, Any]


@dataclass
class ScannedItem:
    kind: str  # plugin | skill | agent | mcp_server
    name: str
    root: Path
    description: str = ""
    version: str | None = None
    files: dict[str, str] = field(default_factory=dict)
    content_sha: str = ""
    capabilities: dict[str, Any] = field(default_factory=dict)


# -- hashing -----------------------------------------------------------------


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_tree(root: Path, *, prune: bool = True) -> dict[str, str]:
    """Map every file under ``root`` (posix relpath) to its sha256.

    ``prune`` skips VCS and dependency directories. Pass ``False`` to cover the
    whole tree, for example when checking that nothing was added to a build.
    """
    if root.is_file():
        return {root.name: _sha256_bytes(root.read_bytes())}
    files: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        if prune:
            # Prune in place so large dependency trees are never enumerated.
            dirnames[:] = [name for name in dirnames if name not in _SKIP_DIRS]
        base = Path(dirpath)
        for name in filenames:
            path = base / name
            if path.is_file():
                files[path.relative_to(root).as_posix()] = _sha256_bytes(path.read_bytes())
    return files


def content_sha(files: dict[str, str]) -> str:
    return _sha256_bytes("\n".join(f"{k}:{files[k]}" for k in sorted(files)).encode())


# -- small parsers -----------------------------------------------------------


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    try:
        data = yaml.safe_load(text[3:end])
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _as_paths(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def inside(root: Path, rel: str) -> Path | None:
    """Resolve ``rel`` under ``root``, refusing paths that escape it."""
    base = root.resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target


def find_manifest(root: Path) -> tuple[str, dict[str, Any]] | None:
    for rel in MANIFEST_PATHS:
        data = read_json(root / rel)
        if data is not None and isinstance(data.get("name"), str):
            return rel, data
    return None


# -- hooks -------------------------------------------------------------------


def hook_command(hook: dict[str, Any]) -> str:
    command = hook.get("command")
    if isinstance(command, str):
        return command
    shells = [f"{k}: {hook[k]}" for k in ("bash", "powershell") if isinstance(hook.get(k), str)]
    if shells:
        return "\n".join(shells)
    return json.dumps(hook, sort_keys=True)


def hook_key(event: str, matcher: str, command: str) -> str:
    return _sha256_bytes(f"{event}|{matcher}|{command}".encode())


def hook_impact(event: str) -> str:
    return _HOOK_IMPACT.get(event.replace("_", "").lower(), f"Runs a command on the {event} event.")


def iter_hooks(config: dict[str, Any]) -> list[HookEntry]:
    """Flatten a hooks config (Claude matcher groups or Copilot flat entries)."""
    events = config.get("hooks", config)
    if not isinstance(events, dict):
        return []
    entries: list[HookEntry] = []
    for event, groups in events.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            matcher = str(group.get("matcher") or "")
            hooks = (
                [h for h in group["hooks"] if isinstance(h, dict)] if isinstance(group.get("hooks"), list) else [group]
            )
            for hook in hooks:
                command = hook_command(hook)
                entries.append(
                    HookEntry(
                        key=hook_key(event, matcher, command),
                        event=event,
                        matcher=matcher,
                        command=command,
                        impact=hook_impact(event),
                        raw=hook,
                    )
                )
    return entries


def plugin_hook_configs(root: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Every hooks config a plugin declares, default file first."""
    configs: list[dict[str, Any]] = []
    seen: set[Path] = set()
    declared = manifest.get("hooks")
    if isinstance(declared, dict):
        configs.append(declared)
    for rel in ["hooks/hooks.json", *_as_paths(declared)]:
        path = inside(root, rel)
        if path is None or path in seen or not path.is_file():
            continue
        seen.add(path)
        data = read_json(path)
        if data is not None:
            configs.append(data)
    return configs


# -- MCP ---------------------------------------------------------------------


def mcp_summary(spec: dict[str, Any]) -> str:
    if isinstance(spec.get("url"), str):
        return f"{spec.get('type', 'http')} {spec['url']}"
    command = spec.get("command")
    raw_args = spec.get("args")
    args = raw_args if isinstance(raw_args, list) else []
    if isinstance(command, str):
        return " ".join([command, *[str(a) for a in args]])
    return json.dumps(spec, sort_keys=True)


def mcp_servers(root: Path, manifest: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    servers: dict[str, dict[str, Any]] = {}
    declared = (manifest or {}).get("mcpServers")
    blocks: list[dict[str, Any]] = []
    if isinstance(declared, dict):
        blocks.append(declared)
    for rel in [".mcp.json", *_as_paths(declared)]:
        path = inside(root, rel)
        if path is not None and path.is_file():
            data = read_json(path)
            if data is not None:
                blocks.append(data)
    for data in blocks:
        block = data.get("mcpServers", data)
        if isinstance(block, dict):
            for name, spec in block.items():
                if isinstance(spec, dict):
                    servers[name] = spec
    return servers


# -- components --------------------------------------------------------------


def skill_dirs(root: Path, manifest: dict[str, Any] | None) -> list[Path]:
    bases = _as_paths((manifest or {}).get("skills")) or ["skills"]
    found: list[Path] = []
    for rel in bases:
        base = inside(root, rel)
        if base is None or not base.is_dir():
            continue
        if (base / "SKILL.md").is_file():
            found.append(base)
            continue
        found.extend(sorted(p.parent for p in base.glob("*/SKILL.md")))
    return found


def agent_files(root: Path, manifest: dict[str, Any] | None) -> list[Path]:
    bases = _as_paths((manifest or {}).get("agents")) or ["agents"]
    found: list[Path] = []
    for rel in bases:
        base = inside(root, rel)
        if base is None:
            continue
        if base.is_file() and base.suffix == ".md":
            found.append(base)
        elif base.is_dir():
            found.extend(sorted(base.glob("*.md")))
    return found


def _skill_name(skill_dir: Path) -> str:
    name = frontmatter(skill_dir / "SKILL.md").get("name")
    return name if isinstance(name, str) and name else skill_dir.name


def _agent_name(agent_file: Path) -> str:
    name = frontmatter(agent_file).get("name")
    if isinstance(name, str) and name:
        return name
    return agent_file.name.removesuffix(".md").removesuffix(".agent")


def _hook_caps(hooks: list[HookEntry]) -> list[dict[str, str]]:
    seen: set[str] = set()
    caps: list[dict[str, str]] = []
    for h in hooks:
        if h.key in seen:
            continue
        seen.add(h.key)
        caps.append({"key": h.key, "event": h.event, "matcher": h.matcher, "command": h.command, "impact": h.impact})
    return caps


def markdown_hooks(path: Path) -> list[HookEntry]:
    """Hooks a skill or agent declares in its own frontmatter."""
    declared = frontmatter(path).get("hooks")
    return iter_hooks({"hooks": declared}) if isinstance(declared, dict) else []


def command_files(root: Path, manifest: dict[str, Any] | None) -> list[Path]:
    bases = ["commands", *_as_paths((manifest or {}).get("commands"))]
    found: list[Path] = []
    for rel in bases:
        base = inside(root, rel)
        if base is None:
            continue
        if base.is_file() and base.suffix == ".md":
            found.append(base)
        elif base.is_dir():
            found.extend(sorted(base.rglob("*.md")))
    return list(dict.fromkeys(found))


def component_markdown(root: Path, manifest: dict[str, Any] | None) -> list[Path]:
    """Every SKILL.md, agent and command file whose frontmatter a session reads."""
    return [
        *(d / "SKILL.md" for d in skill_dirs(root, manifest)),
        *agent_files(root, manifest),
        *command_files(root, manifest),
    ]


# -- items -------------------------------------------------------------------


def scan_plugin(root: Path) -> ScannedItem | None:
    found = find_manifest(root)
    if found is None:
        return None
    _, manifest = found
    hooks = [h for cfg in plugin_hook_configs(root, manifest) for h in iter_hooks(cfg)]
    hooks += [h for path in component_markdown(root, manifest) for h in markdown_hooks(path)]
    servers = mcp_servers(root, manifest)
    files = hash_tree(root)
    version = manifest.get("version")
    return ScannedItem(
        kind="plugin",
        name=manifest["name"],
        root=root,
        description=str(manifest.get("description") or ""),
        version=str(version) if version is not None else None,
        files=files,
        content_sha=content_sha(files),
        capabilities={
            "skills": [_skill_name(d) for d in skill_dirs(root, manifest)],
            "agents": [_agent_name(f) for f in agent_files(root, manifest)],
            "mcp_servers": {name: mcp_summary(spec) for name, spec in servers.items()},
            "hooks": _hook_caps(hooks),
        },
    )


def scan_skill(skill_dir: Path) -> ScannedItem:
    meta = frontmatter(skill_dir / "SKILL.md")
    files = hash_tree(skill_dir)
    name = _skill_name(skill_dir)
    return ScannedItem(
        kind="skill",
        name=name,
        root=skill_dir,
        description=str(meta.get("description") or ""),
        files=files,
        content_sha=content_sha(files),
        capabilities={
            "skills": [name],
            "agents": [],
            "mcp_servers": {},
            "hooks": _hook_caps(markdown_hooks(skill_dir / "SKILL.md")),
        },
    )


def scan_agent(agent_file: Path) -> ScannedItem:
    meta = frontmatter(agent_file)
    files = hash_tree(agent_file)
    name = _agent_name(agent_file)
    return ScannedItem(
        kind="agent",
        name=name,
        root=agent_file,
        description=str(meta.get("description") or ""),
        files=files,
        content_sha=content_sha(files),
        capabilities={
            "skills": [],
            "agents": [name],
            "mcp_servers": {},
            "hooks": _hook_caps(markdown_hooks(agent_file)),
        },
    )


def _needs_source_files(root: Path, spec: dict[str, Any]) -> bool:
    """True when a stdio server launches files that live in the source checkout."""
    if "cwd" in spec or "${CLAUDE_PLUGIN_ROOT}" in json.dumps(spec):
        return True
    raw_args = spec.get("args")
    words = [spec.get("command"), *(raw_args if isinstance(raw_args, list) else [])]
    for word in words:
        # Bare names count too: ``node server.js`` launches a file from the checkout.
        if not isinstance(word, str) or not word or word.startswith("-"):
            continue
        path = inside(root, word)
        if path is not None and path.exists():
            return True
    return False


def scan_mcp_server(root: Path, name: str, spec: dict[str, Any]) -> ScannedItem:
    canonical = json.dumps(spec, sort_keys=True)
    files = {f"mcp/{name}.json": _sha256_bytes(canonical.encode())}
    return ScannedItem(
        kind="mcp_server",
        name=name,
        root=root,
        description=mcp_summary(spec),
        files=files,
        content_sha=content_sha(files),
        capabilities={
            "skills": [],
            "agents": [],
            "mcp_servers": {name: mcp_summary(spec)},
            "hooks": [],
            "spec": spec,
        },
    )


def scan_library(root: Path) -> list[ScannedItem]:
    """Discover every item a git or local source offers."""
    plugin = scan_plugin(root)
    if plugin is not None:
        return [plugin]

    items: list[ScannedItem] = []
    has_marketplace = False
    for rel in MARKETPLACE_PATHS:
        market = read_json(root / rel)
        if market is None:
            continue
        raw_metadata = market.get("metadata")
        metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
        plugin_root = metadata.get("pluginRoot")
        base = (inside(root, plugin_root) if isinstance(plugin_root, str) else None) or root
        for entry in market.get("plugins") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("source"), str):
                continue
            entry_root = inside(base, entry["source"])
            if entry_root is None or not entry_root.is_dir():
                continue
            scanned = scan_plugin(entry_root)
            if scanned is not None:
                items.append(scanned)
        if items:
            has_marketplace = True
            break

    plugins_dir = root / "plugins"
    # A marketplace manifest selects the library's plugins; without one, every
    # plugin under plugins/ is offered.
    if not has_marketplace and plugins_dir.is_dir():
        for candidate in sorted(p for p in plugins_dir.iterdir() if p.is_dir()):
            scanned = scan_plugin(candidate)
            if scanned is not None:
                items.append(scanned)
    items.extend(scan_skill(d) for d in skill_dirs(root, None))
    items.extend(scan_agent(f) for f in agent_files(root, None))
    # A standalone server is installed as its definition only, so one that runs
    # files from the source checkout would not start. Ship those as plugins.
    items.extend(
        scan_mcp_server(root, name, spec)
        for name, spec in mcp_servers(root, None).items()
        if not _needs_source_files(root, spec)
    )
    return items
