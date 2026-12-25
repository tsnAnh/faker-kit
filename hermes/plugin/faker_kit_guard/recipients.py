from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path

DEFAULT_PROFILE = "default"
DEFAULT_NAMES = frozenset({DEFAULT_PROFILE, "hermes"})
RESERVED_ALIASES = DEFAULT_NAMES | {"all", "everyone", "user"}
PEER_TARGET = re.compile(r"\A([a-z0-9][a-z0-9_-]{0,63})/([a-z0-9][a-z0-9_-]{0,63})\Z")

Read = Callable[[Path], object]


def mention(value: str) -> str:
    return re.sub(r"\A[\s@]+", "", value).strip().lower()


def alias_forms(value: object) -> set[str]:
    name = str(value or "").strip().lower()
    return {re.sub(r"[^a-z0-9_-]+", "-", name).strip("-"), re.sub(r"[^a-z0-9_-]+", "", name)} - {""}


def message_calls(tool_name: str, args: dict) -> list[dict]:
    if tool_name == "message_agent":
        return [args]
    if tool_name != "tool_call":
        return []
    calls = [args] if args.get("calls") is None else _decoded(args["calls"])
    found = []
    for call in [calls] if isinstance(calls, dict) else calls if isinstance(calls, list) else []:
        if isinstance(call, dict) and str(call.get("name") or "").strip() == "message_agent":
            arguments = _decoded(call.get("arguments"))
            if isinstance(arguments, dict):
                found.append(arguments)
    return found


def _decoded(value: object) -> object:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value, strict=False)
    except ValueError:
        return None


def names_default_agent(target: str, me: str, bots: Iterable[str], root: Path, read_yaml: Read) -> bool:
    whole = mention(target)
    names = [whole, *(mention(part) for part in whole.split(","))] if "," in whole else [whole]
    teammates = {bot for bot in bots if bot != me and (root / "profiles" / bot).is_dir()}
    return any(_is_default(name, teammates, root / "profiles" / me, root, read_yaml) for name in names if name)


def _is_default(name: str, teammates: set[str], home: Path, root: Path, read_yaml: Read) -> bool:
    handle, at, connection = (part.strip() for part in name.partition("@"))
    if handle in DEFAULT_NAMES:
        return True
    peer = PEER_TARGET.match(name)
    if peer:
        return peer.group(2) in DEFAULT_NAMES
    if name in teammates:
        return False
    return (name in _peers(read_yaml(root / "config.yaml"))
            or bool((alias_forms(name) | {name}) & _local_aliases(read_yaml(root / "profile.yaml")))
            or _relays_to_default(handle, connection if at else "", home / "bot_relay" / "roster.json"))


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _peers(config: object) -> set[str]:
    return {str(name).strip().lower() for name in _mapping(_mapping(config).get("bot_peers"))}


def _local_aliases(profile: object) -> set[str]:
    title = _mapping(_mapping(_mapping(profile).get("ui_meta")).get("hermes-bots")).get("title")
    return (alias_forms(title) | alias_forms(_mapping(profile).get("display_name"))) - RESERVED_ALIASES


def _relays_to_default(handle: str, connection: str, roster: Path) -> bool:
    try:
        agents = _mapping(json.loads(roster.read_text(encoding="utf-8-sig"))).get("agents")
    except (OSError, ValueError):
        return False
    rows = [row for row in (agents if isinstance(agents, list) else []) if isinstance(row, dict)
            and (not connection or str(row.get("connection_id") or "").strip().lower() == connection)]

    def ids(row: dict) -> set[str]:
        return {mention(str(row.get(key) or "")) for key in ("handle", "profile")} - {""}

    matches = ([row for row in rows if handle in ids(row)]
               or [row for row in rows if handle in alias_forms(row.get("title")) - RESERVED_ALIASES])
    return any(str(row.get("profile") or "").strip() == DEFAULT_PROFILE for row in matches)
