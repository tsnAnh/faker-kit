#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import NamedTuple

FIRST_PLUGIN = "trust-ladder"
LAST_PLUGIN = "team-workflows"
KINDS = ("skills", "agents")
REPORT_HOOK = Path("plugins") / FIRST_PLUGIN / "hooks" / "session-report-hook.mjs"
REPORT_EVENTS = {"UserPromptSubmit": ("user-prompt-submit", 5), "Stop": ("stop", 150)}
BEAT_EVENT, BEAT_ARGUMENT = "PostToolUse", "beat"
REFRESH_SCRIPT = Path("plugins") / FIRST_PLUGIN / "skills" / "setup-cloud-agents" / "scripts" / "kit-refresh.sh"
REFRESH_TIMEOUT_SECONDS = 60


class KitLinksError(Exception):
    pass


class Link(NamedTuple):
    path: str
    target: Path


def plugin_order(kit: Path) -> list[str]:
    plugins = kit / "plugins"
    names = sorted(p.name for p in plugins.iterdir() if p.is_dir()) if plugins.is_dir() else []
    if not names:
        raise KitLinksError(f"no plugins under {plugins}")
    middle = [name for name in names if name not in (FIRST_PLUGIN, LAST_PLUGIN)]
    return [name for name in (FIRST_PLUGIN,) if name in names] + middle + [name for name in (LAST_PLUGIN,) if name in names]


def provides(kind: str, entry: Path) -> bool:
    if kind == "skills":
        return (entry / "SKILL.md").is_file()
    return entry.suffix == ".md" and entry.is_file()


def plan(kit: Path) -> list[Link]:
    kit = kit.resolve()
    links: dict[str, Link] = {}
    for name in plugin_order(kit):
        for kind in KINDS:
            folder = kit / "plugins" / name / kind
            if not folder.is_dir():
                continue
            for entry in sorted(folder.iterdir()):
                if provides(kind, entry):
                    links.setdefault(f"{kind}/{entry.name}", Link(f"{kind}/{entry.name}", entry))
    return list(links.values())


def points_into(link: Path, kit: Path) -> bool:
    return link.readlink().is_relative_to(kit / "plugins")


def apply(kit: Path, config: Path) -> dict[str, int]:
    kit = kit.resolve()
    links = plan(kit)
    planned = {link.path for link in links}
    counts = {"skills": 0, "agents": 0, "kept": 0, "removed": 0}
    for kind in KINDS:
        folder = config / kind
        for stale in sorted(folder.iterdir()) if folder.is_dir() else []:
            if stale.is_symlink() and f"{kind}/{stale.name}" not in planned and points_into(stale, kit):
                stale.unlink()
                counts["removed"] += 1
    for link in links:
        dest = config / link.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink():
            dest.unlink()
        elif dest.exists():
            counts["kept"] += 1
            continue
        dest.symlink_to(link.target)
        counts[link.path.split("/", 1)[0]] += 1
    return counts


def report_command(script: Path, argument: str) -> str:
    return f'f={shlex.quote(str(script))}; [ -f "$f" ] && node "$f" {argument}; exit 0'


def kit_hooks(kit: Path, config: Path) -> list[tuple[str, dict[str, object]]]:
    report, refresh = kit.resolve() / REPORT_HOOK, kit.resolve() / REFRESH_SCRIPT
    found: list[tuple[str, dict[str, object]]] = []
    if report.is_file():
        found += [(event, {"command": report_command(report, argument), "timeout": seconds}) for event, (argument, seconds) in REPORT_EVENTS.items()]
        found.append((BEAT_EVENT, {"command": report_command(report, BEAT_ARGUMENT), "async": True}))
    if refresh.is_file():
        found.append(("SessionStart", {"command": f'f={shlex.quote(str(refresh))}; [ -f "$f" ] && bash "$f" {shlex.quote(str(config))}; exit 0', "timeout": REFRESH_TIMEOUT_SECONDS}))
    return found


def register_hooks(kit: Path, config: Path) -> None:
    path = config / "settings.json"
    settings = json.loads(path.read_text().strip() or "{}") if path.exists() else {}
    before = json.dumps(settings)
    for event, wanted in kit_hooks(kit, config):
        groups = settings.setdefault("hooks", {}).setdefault(event, [])
        held = [hook for group in groups for hook in group.get("hooks", []) if hook.get("command") == wanted["command"]]
        for hook in held:
            hook.update(wanted)
        if not held:
            groups.append({"hooks": [{"type": "command", **wanted}]})
    if json.dumps(settings) == before:
        return
    pending = path.with_name(path.name + ".pending")
    pending.write_text(json.dumps(settings, indent=2) + "\n")
    pending.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kit_links.py",
        description="Link a faker-kit checkout's skills and subagents into a Claude Code config folder and register its hooks there. Never replaces a skill or file that is not a link.",
    )
    parser.add_argument("--kit", type=Path, required=True, help="a checkout of the kit")
    parser.add_argument("--config", type=Path, required=True, help="the Claude Code config folder, usually ~/.claude")
    args = parser.parse_args(argv)
    try:
        counts = apply(args.kit, args.config)
        register_hooks(args.kit, args.config)
    except (KitLinksError, OSError, ValueError, AttributeError) as err:
        print(f"kit_links: {err}", file=sys.stderr)
        return 1
    print(f"kit_links: {counts['skills']} skills, {counts['agents']} agents linked into {args.config}; kept {counts['kept']} of your own, removed {counts['removed']} stale")
    return 0


if __name__ == "__main__":
    sys.exit(main())
