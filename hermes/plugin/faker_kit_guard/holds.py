from __future__ import annotations

import os
import subprocess
import time
import weakref
from collections.abc import Callable
from enum import Enum
from typing import NamedTuple

LOCAL_COMMAND_TOOLS = ("terminal", "execute_code")
START_SLACK_SECONDS = 2.0


class State(Enum):
    RUNNING = "running"
    UNKNOWN = "unknown"
    ENDED = "ended"


class Process(NamedTuple):
    parent: int
    group: int
    stat: str
    started: float


def local_backend() -> bool:
    return os.environ.get("TERMINAL_ENV", "") in ("", "local")


def process_table() -> dict[int, Process] | None:
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat=,etime="], capture_output=True, text=True, timeout=10, check=True).stdout
        now = time.time()
        table = {}
        for line in out.splitlines():
            pid, parent, group, stat, elapsed = line.split()
            days, _, clock = elapsed.rpartition("-")
            seconds = int(days or 0) * 86400
            for place, part in enumerate(reversed(clock.split(":"))):
                seconds += int(part) * 60**place
            table[int(pid)] = Process(int(parent), int(group), stat, now - seconds)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return table or None


def alive(table: dict[int, Process], pid: int, recorded: float) -> bool:
    row = table.get(pid)
    if row is not None:
        if row.started > recorded + START_SLACK_SECONDS:
            return False
        if not row.stat.startswith("Z"):
            return True
    return any(member.group == pid and not member.stat.startswith("Z") for member in table.values())


# A detached process loses its ancestry, so no hold can track it; it can still be told from the gateway's own calls.
def descends(table: dict[int, Process], pid: int, ancestor: int, recorded: float) -> bool:
    seen: set[int] = set()
    while pid in table and pid not in seen:
        if pid == ancestor:
            return alive(table, ancestor, recorded)
        seen.add(pid)
        pid = table[pid].parent
    return False


def state(hold: dict, table: dict[int, Process] | None) -> State:
    gateway, since, procs = hold.get("gateway"), hold.get("since"), hold.get("procs", [])
    if table is None or gateway is None or since is None:
        return State.UNKNOWN
    if any(alive(table, pid, at) for pid, at in procs):
        return State.RUNNING
    if hold.get("unknown"):
        return State.UNKNOWN
    if not alive(table, gateway, since):
        return State.ENDED if hold.get("local") else State.UNKNOWN
    if not (hold.get("posted") or hold.get("over")):
        return State.RUNNING
    if not hold.get("local") or (hold.get("posted") and not procs):
        return State.UNKNOWN
    return State.ENDED


def watch_spawns(observer: object) -> None:
    observers = getattr(subprocess.Popen.__init__, "faker_kit_observers", None)
    if observers is None:
        original: Callable[..., None] = subprocess.Popen.__init__
        observers = weakref.WeakSet()

        # Every child of the gateway, the guard's own included, counts for every open hold: more can only refuse longer.
        def spawning(self: subprocess.Popen, *args: object, **kwargs: object) -> None:
            original(self, *args, **kwargs)
            for watcher in list(observers):
                watcher.spawned(self.pid)

        spawning.faker_kit_observers = observers  # type: ignore[attr-defined]
        subprocess.Popen.__init__ = spawning  # type: ignore[method-assign]
    observers.add(observer)
