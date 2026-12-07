from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

KIT_OWNED = True

ANSI = re.compile(r"\x1b\[[0-9;]*m")
JOB_HEAD = re.compile(r"^\s*(\S+)\s+\[(active|paused|enabled|disabled)\]")
JOB_NAME_ROW = re.compile(r"^\s*Name:\s*(.*?)\s*$")
JOB_ROW = re.compile(r"^\s*(Schedule|Script|Mode|Last run|Next run|Overdue):\s*(.*?)\s*$")
FINISHED_OUTCOMES = ("ok", "finished;", "ran, but the result was not delivered", "cancelled")
STORED_OUTCOMES = {"ok": "ok", "delivery_queued": "finished; delivery is still in progress", "delivery_failed": "ran, but the result was not delivered"}


class StoreUnreadable(Exception):
    pass


@dataclass(frozen=True)
class LastRun:
    at: str
    outcome: str

    @property
    def finished(self) -> bool:
        return self.outcome.startswith(FINISHED_OUTCOMES)


def cron_copies(text: str) -> dict[str, list[dict]]:
    jobs: dict[str, list[dict]] = {}
    current: dict[str, object] = {}
    named = False
    for line in ANSI.sub("", text).splitlines():
        head = JOB_HEAD.match(line)
        if head:
            current, named = {"id": head.group(1), "enabled": head.group(2) in ("active", "enabled")}, False
            continue
        name = JOB_NAME_ROW.match(line)
        if name and current and not named:
            jobs.setdefault(name.group(1), []).append(current)
            named = True
            continue
        row = JOB_ROW.match(line)
        if row and current:
            current[row.group(1).lower().replace(" ", "_")] = row.group(2)
    return jobs


def cron_jobs(text: str) -> dict[str, dict]:
    return {name: copies[-1] for name, copies in cron_copies(text).items()}


def last_run(job: dict) -> LastRun | None:
    parts = str(job.get("last_run") or "").split(None, 1)
    return LastRun(parts[0], parts[1] if len(parts) > 1 else "") if parts else None


def stored_last_run(jobs_file: Path, name: str) -> LastRun | None:
    try:
        data = json.loads(jobs_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise StoreUnreadable from None
    rows = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise StoreUnreadable
    copies = [row for row in rows if isinstance(row, dict) and row.get("name") == name]
    status = copies[-1].get("last_status") if copies else None
    if not isinstance(status, str) or not status:
        return None
    return LastRun(str(copies[-1].get("last_run_at") or "?"), STORED_OUTCOMES.get(status) or f"{status}: {copies[-1].get('last_error') or '?'}")
