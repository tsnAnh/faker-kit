from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import faker_kit_ci_log as ci_log
from faker_kit_gh import Refused
from faker_kit_story import RED, STUCK, Seen, decide, seen_of

KIT_OWNED = True

SNAPSHOT_FRESH_SECONDS = 3 * 3600
MAX_TOLD_BYTES = 65_536
MAX_TOLD_READ = MAX_TOLD_BYTES + 1
MAX_ROWS_PER_BOT = 64
LogReader = Callable[[str, int], str]


def snapshot_rows(home: Path, bot: str, project: str, now: float) -> list[Seen]:
    """The pull requests a project bot's last gate run saw, or nothing when that run is old or unreadable."""
    try:
        data = json.loads((home / "chief-news" / f"{bot}.json").read_text())
    except (OSError, ValueError):
        return []
    snapshot = data.get("story") if isinstance(data, dict) else None
    at, rows = (snapshot.get("at"), snapshot.get("rows")) if isinstance(snapshot, dict) else (None, None)
    if not isinstance(at, int | float) or isinstance(at, bool) or now - at > SNAPSHOT_FRESH_SECONDS or not isinstance(rows, list):
        return []
    seen = (seen_of(row) for row in rows[:MAX_ROWS_PER_BOT])
    return [found for found in seen if found is not None and found.project == project]


def log_excerpt(seen: Seen, read: LogReader) -> str | None:
    for job in seen.jobs:
        try:
            found = ci_log.excerpt(read(seen.project, job))
        except Refused:
            continue
        fenced = ci_log.fenced(f"ci log of {seen.project} pull request {seen.number}", found)
        if fenced:
            return fenced
    return None


def owner_story(home: Path, bots: list[tuple[str, str]], told: set[str], now: float, read: LogReader) -> dict:
    """What the owner has not heard yet about the pull requests of the work they asked for, one row per pull request, with the keys to record once it is handed on."""
    rows, scopes = [], []
    for bot, project in bots:
        for seen in snapshot_rows(home, bot, project, now):
            scopes.append(f"{seen.project}#{seen.number}")
            story = decide(seen, f"{seen.project}#{seen.number}", told)
            if story is None:
                continue
            rows.append({"project": seen.project, "pr": seen.number, "unit": seen.unit, "url": seen.url, "events": list(story.events), "failed": list(seen.failed),
                         "fixing": seen.fixing, "log": log_excerpt(seen, read) if RED in story.events or STUCK in story.events else None, "keys": list(story.keys)})
    return {"story": rows, "scopes": scopes}


def parse_told(raw: bytes) -> set[str]:
    try:
        data = json.loads(raw[:MAX_TOLD_BYTES].decode())
    except (ValueError, UnicodeDecodeError):
        raise Refused('loop story --told-stdin reads {"told": [...keys]} as JSON on stdin') from None
    told = data.get("told") if isinstance(data, dict) else None
    if len(raw) > MAX_TOLD_BYTES or not isinstance(told, list) or not all(isinstance(key, str) for key in told):
        raise Refused('loop story --told-stdin reads {"told": [...keys]} as JSON on stdin, at most 64 KiB')
    return set(told)
