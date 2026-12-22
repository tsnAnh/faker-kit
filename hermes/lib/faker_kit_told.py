from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

KIT_OWNED = True

LOOP_JOB = "faker-kit-loop"
CI_CAUSES, ASKS, STORY = "ci-causes", "asks", "story"
MAX_TOLD_KEYS = 64
NAME = r"[a-z0-9][a-z0-9_-]{0,63}"
KEY_SHAPES = {
    CI_CAUSES: re.compile(r"\A\d{4}-\d{2}-\d{2}\|[A-Za-z0-9-]{1,39}\|[a-z_]{1,40}\|[0-9a-f]{12}\Z"),
    ASKS: re.compile(rf"\Aask\|{NAME}\|question\|[A-Za-z0-9_.:/-]{{1,200}}\Z"),
    STORY: re.compile(
        rf"\A(?:{NAME}#\d{{1,9}}\|(?:red|stuck|green|owner-decides|merged|done|msg)\|[0-9a-f]{{0,12}}|main\|{NAME}\|[0-9a-f]{{12}}"
        rf"|writers\|{NAME}\|[^|\s]{{1,200}}\|[^|\s]{{1,200}}|stalled\|{NAME}\|[A-Za-z0-9_-]{{1,64}}|conflict\|{NAME}\|\d{{1,9}}\|[0-9a-f]{{12}}"
        rf"|silent\|{NAME}\|[a-z0-9][a-z0-9-]{{0,63}}\|\d{{1,12}}|unpicked\|{NAME}\|\d{{1,9}}\|\d{{1,12}}\|(?:30|120))\Z"
    ),
}


def bucket_of(key: str) -> str | None:
    return next((bucket for bucket, shape in KEY_SHAPES.items() if shape.match(key)), None)


def ci_key(day: str, org: str, kind: str, cause: str, pulls: list[str]) -> str:
    return f"{day}|{org}|{kind}|{hashlib.sha256(chr(10).join([cause, *sorted(pulls)]).encode()).hexdigest()[:12]}"


def path_of(home: Path, profile: str, job: str, kind: str) -> Path:
    return home / "gates" / profile / f"{job}-{kind}.json"


def read(home: Path, profile: str, job: str, kind: str) -> set[str]:
    try:
        data = json.loads(path_of(home, profile, job, kind).read_text())
    except (OSError, ValueError):
        return set()
    return {key for key in data if isinstance(key, str)} if isinstance(data, list) else set()


def add(home: Path, profile: str, job: str, kind: str, keys: set[str]) -> set[str]:
    fresh: set[str] = set()

    def change(held: set[str]) -> set[str]:
        fresh.update(keys - held)
        return held | keys

    update(home, profile, job, kind, change)
    return fresh


def update(home: Path, profile: str, job: str, kind: str, change: Callable[[set[str]], set[str]]) -> set[str]:
    path = path_of(home, profile, job, kind)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(path.with_name(f".{path.name}.lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        held = read(home, profile, job, kind)
        kept = change(set(held))
        if kept != held:
            with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
                out.write(json.dumps(sorted(kept)))
            temp.replace(path)
        return kept
    finally:
        with suppress(OSError):
            temp.unlink(missing_ok=True)
        os.close(lock)
