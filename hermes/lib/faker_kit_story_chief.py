from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import faker_kit_ci_log as ci_log
from faker_kit_gh import Refused
from faker_kit_story import (
    CONFLICT,
    CONFLICT_KEY_PREFIX,
    DONE,
    ITEM_STALLED,
    MAIN_KEY_PREFIX,
    MAIN_RED,
    OWNER_DECIDES,
    RED,
    STALLED_KEY_PREFIX,
    STUCK,
    TWO_WRITERS,
    WRITERS_KEY_PREFIX,
    Seen,
    decide,
    seen_of,
    without,
)

KIT_OWNED = True

SNAPSHOT_FRESH_SECONDS = 3 * 3600
MAX_TOLD_BYTES = 65_536
MAX_TOLD_READ = MAX_TOLD_BYTES + 1
MAX_ROWS_PER_BOT = 64
LogReader = Callable[[str, int], str]


def fresh_snapshot(home: Path, bot: str, now: float) -> dict | None:
    try:
        data = json.loads((home / "chief-news" / f"{bot}.json").read_text())
    except (OSError, ValueError):
        return None
    snapshot = data.get("story") if isinstance(data, dict) else None
    at = snapshot.get("at") if isinstance(snapshot, dict) else None
    if not isinstance(at, int | float) or isinstance(at, bool) or now - at > SNAPSHOT_FRESH_SECONDS:
        return None
    return snapshot


def snapshot_rows(home: Path, bot: str, project: str, now: float) -> list[Seen]:
    snapshot = fresh_snapshot(home, bot, now)
    rows = snapshot.get("rows") if snapshot is not None else None
    if not isinstance(rows, list):
        return []
    seen = (seen_of(row) for row in rows[:MAX_ROWS_PER_BOT])
    return [found for found in seen if found is not None and found.project == project]


def snapshot_main(home: Path, bot: str, project: str, now: float) -> list[dict] | None:
    snapshot = fresh_snapshot(home, bot, now)
    rows = snapshot.get("main") if snapshot is not None else None
    if not isinstance(rows, list):
        return None
    fields = ("key", "project", "repo", "branch", "head", "url", "fixing", "line")
    return [row for row in rows[:MAX_ROWS_PER_BOT] if isinstance(row, dict) and all(isinstance(row.get(name), str) for name in fields) and row["project"] == project
            and row["key"].startswith(f"{MAIN_KEY_PREFIX}{project}|") and isinstance(row.get("failed"), list) and all(isinstance(name, str) for name in row["failed"])]


def snapshot_writers(home: Path, bot: str, project: str, now: float) -> list[dict]:
    snapshot = fresh_snapshot(home, bot, now)
    rows = snapshot.get("writers") if snapshot is not None else None
    fields = ("key", "project", "branch", "kept", "second", "line")
    return [row for row in (rows[:MAX_ROWS_PER_BOT] if isinstance(rows, list) else []) if isinstance(row, dict) and all(isinstance(row.get(name), str) for name in fields)
            and row["project"] == project and row["key"].startswith(f"{WRITERS_KEY_PREFIX}{project}|")]


def snapshot_stalled(home: Path, bot: str, project: str, now: float) -> list[dict]:
    snapshot = fresh_snapshot(home, bot, now)
    rows = snapshot.get("stalled") if snapshot is not None else None
    fields = ("key", "project", "unit", "card", "route", "url", "line")
    return [row for row in (rows[:MAX_ROWS_PER_BOT] if isinstance(rows, list) else []) if isinstance(row, dict) and all(isinstance(row.get(name), str) for name in fields)
            and row["project"] == project and row["key"].startswith(f"{STALLED_KEY_PREFIX}{project}|")]


def snapshot_conflicts(home: Path, bot: str, project: str, now: float) -> list[dict]:
    snapshot = fresh_snapshot(home, bot, now)
    rows = snapshot.get("conflicts") if snapshot is not None else None
    fields = ("key", "project", "unit", "branch", "url", "line")
    return [row for row in (rows[:MAX_ROWS_PER_BOT] if isinstance(rows, list) else []) if isinstance(row, dict) and all(isinstance(row.get(name), str) for name in fields)
            and isinstance(row.get("pr"), int) and not isinstance(row.get("pr"), bool) and row["project"] == project and row["key"].startswith(f"{CONFLICT_KEY_PREFIX}{project}|")]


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


def main_story(home: Path, bots: list[tuple[str, str]], told: set[str], now: float) -> tuple[list[dict], list[str]]:
    rows, forget = [], []
    for bot, project in bots:
        current = snapshot_main(home, bot, project, now)
        if current is None:
            continue
        keys = {row["key"] for row in current}
        forget += sorted(key for key in told if key.startswith(f"{MAIN_KEY_PREFIX}{project}|") and key not in keys)
        rows += [{**{name: row[name] for name in ("project", "repo", "branch", "head", "url", "failed", "fixing", "line")}, "events": [MAIN_RED], "keys": [row["key"]]}
                 for row in current if row["key"] not in told]
    return rows, forget


def writers_story(home: Path, bots: list[tuple[str, str]], told: set[str], now: float) -> list[dict]:
    return [{**{name: row[name] for name in ("project", "branch", "kept", "second", "line")}, "events": [TWO_WRITERS], "keys": [row["key"]]}
            for bot, project in bots for row in snapshot_writers(home, bot, project, now) if row["key"] not in told]


def stalled_story(home: Path, bots: list[tuple[str, str]], told: set[str], now: float) -> list[dict]:
    return [{**{name: row[name] for name in ("project", "unit", "card", "route", "url", "line")}, "events": [ITEM_STALLED], "keys": [row["key"]]}
            for bot, project in bots for row in snapshot_stalled(home, bot, project, now) if row["key"] not in told]


def conflict_story(home: Path, bots: list[tuple[str, str]], told: set[str], now: float) -> list[dict]:
    return [{**{name: row[name] for name in ("project", "pr", "unit", "branch", "url", "line")}, "events": [CONFLICT], "keys": [row["key"]]}
            for bot, project in bots for row in snapshot_conflicts(home, bot, project, now) if row["key"] not in told]


def owner_story(home: Path, bots: list[tuple[str, str]], told: set[str], now: float, read: LogReader, held: set[str]) -> dict:
    rows, scopes = [], []
    for bot, project in bots:
        for seen in snapshot_rows(home, bot, project, now):
            scopes.append(f"{seen.project}#{seen.number}")
            story = decide(seen, f"{seen.project}#{seen.number}", told)
            if story is not None and seen.project in held:
                story = without(story, OWNER_DECIDES)
            if story is None:
                continue
            rows.append({"project": seen.project, "pr": seen.number, "unit": seen.unit, "url": seen.url, "events": list(story.events), "failed": list(seen.failed),
                         "fixing": seen.fixing, "owner_reason": seen.owner_reason if OWNER_DECIDES in story.events else "",
                         "log": log_excerpt(seen, read) if RED in story.events or STUCK in story.events else None, "keys": list(story.keys),
                         **({"title": seen.title, "ci_state": seen.ci_note, "asks": list(seen.asks)} if DONE in story.events else {})})
    default_rows, forget = main_story(home, bots, told, now)
    return {"story": [*rows, *default_rows, *writers_story(home, bots, told, now), *stalled_story(home, bots, told, now), *conflict_story(home, bots, told, now)], "scopes": scopes, "forget": forget}


def parse_told(raw: bytes) -> set[str]:
    try:
        data = json.loads(raw[:MAX_TOLD_BYTES].decode())
    except (ValueError, UnicodeDecodeError):
        raise Refused('loop story --told-stdin reads {"told": [...keys]} as JSON on stdin') from None
    told = data.get("told") if isinstance(data, dict) else None
    if len(raw) > MAX_TOLD_BYTES or not isinstance(told, list) or not all(isinstance(key, str) for key in told):
        raise Refused('loop story --told-stdin reads {"told": [...keys]} as JSON on stdin, at most 64 KiB')
    return set(told)
