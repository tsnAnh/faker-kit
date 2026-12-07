from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import subprocess
from collections.abc import Callable
from pathlib import Path

STATE_FILE = "gateway-restart.json"
LOCK_FILE = "gateway-restart.lock"
DRAIN_DEFAULT = 120
DRAIN_MAX = 900
DRAIN_STEP = 5
HEALTH_WAIT = 60
HEALTH_STEP = 2
FOLLOW_MARGIN = 30
QUIET_COMMANDS = frozenset({"status", "gateway", "andon", "pickup"})
KIT_COMMAND = re.compile(r"(?:^|[\s/])(?:faker-kit|faker_kit\.py)\s+(?:-\S+\s+)*([a-z][a-z-]*)")
PROCESS_ROW = re.compile(r"\s*(\d+)\s+(\d+)\s+(.*)")


def process_listing() -> str:
    try:
        return subprocess.run(["ps", "-axo", "pid=,ppid=,args="], capture_output=True, text=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def busy_kit_commands(listing: str, own_pid: int) -> list[str]:
    rows = {int(m[1]): (int(m[2]), m[3]) for line in listing.splitlines() if (m := PROCESS_ROW.fullmatch(line))}
    mine, pid = set(), own_pid
    while pid in rows and pid not in mine:
        mine.add(pid)
        pid = rows[pid][0]
    mine.add(own_pid)
    busy = []
    for pid, (_parent, args) in sorted(rows.items()):
        found = KIT_COMMAND.search(args)
        if pid not in mine and found and found.group(1) not in QUIET_COMMANDS:
            busy.append(f"{found.group(1)} (pid {pid})")
    return busy


def lock_held(home: Path) -> bool:
    with (home / LOCK_FILE).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(lock, fcntl.LOCK_UN)
    return False


def read_state(home: Path) -> dict:
    try:
        data = json.loads((home / STATE_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def last_line(home: Path) -> str:
    state = read_state(home)
    if state.get("state") in ("running", "requested") and not lock_held(home):
        return "the last restart ended before it recorded a result"
    return str(state.get("line") or "none recorded")


def write_state(home: Path, state: dict) -> None:
    temp = home / f".{STATE_FILE}.{os.getpid()}"
    temp.write_text(json.dumps(state, sort_keys=True))
    temp.replace(home / STATE_FILE)


class GatewayRestart:
    def __init__(self, home: Path, restart: Callable[[], str | None], healthy: Callable[[], bool], now: Callable[[], float], sleep: Callable[[float], None],
                 monotonic: Callable[[], float], listing: Callable[[], str] = process_listing, pid: int | None = None) -> None:
        self.home, self.restart, self.healthy, self.now, self.sleep, self.monotonic = home, restart, healthy, now, sleep, monotonic
        self.listing, self.pid = listing, os.getpid() if pid is None else pid

    def waited(self, started: float) -> int:
        return int(self.monotonic() - started)

    def work(self, run_id: str, drain: int) -> dict:
        with (self.home / LOCK_FILE).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return {"id": run_id, "state": "joined", "line": "another gateway restart is already running; follow it with faker-kit gateway status"}
            started = self.monotonic()
            write_state(self.home, {"id": run_id, "state": "running", "at": self.now(), "line": "a gateway restart is running"})
            result = self.finish(run_id, drain, started)
            write_state(self.home, result)
            return result

    def finish(self, run_id: str, drain: int, started: float) -> dict:
        busy = busy_kit_commands(self.listing(), self.pid)
        while busy and self.waited(started) < drain:
            self.sleep(DRAIN_STEP)
            busy = busy_kit_commands(self.listing(), self.pid)
        drained = f"waited {self.waited(started)}s for running kit commands" if self.waited(started) else "no kit command was running"
        if busy:
            drained = f"restarted after the {drain}s drain with {', '.join(busy)} still running"
        write_state(self.home, {"id": run_id, "state": "requested", "at": self.now(), "line": self.requested(drained)})
        problem = self.restart()
        if problem:
            return self.report(run_id, False, problem)
        restarted = self.monotonic()
        while not self.healthy():
            if self.waited(restarted) >= HEALTH_WAIT:
                return self.report(run_id, False, f"the gateway did not answer its health check within {HEALTH_WAIT}s of the restart ({drained})")
            self.sleep(HEALTH_STEP)
        return self.report(run_id, True, f"gateway restart ok: answering {self.waited(restarted)}s after the restart ({drained})")

    @staticmethod
    def requested(drained: str) -> str:
        return (f"gateway restart requested ({drained}): Hermes restarts the gateway once no turn is in flight, this one included, "
                "so the result comes after this turn; faker-kit gateway status shows when the gateway answers again")

    def report(self, run_id: str, ok: bool, text: str) -> dict:
        line = text if ok else f"gateway restart failed: {text}"
        return {"id": run_id, "state": "ok" if ok else "failed", "at": self.now(), "line": line}

    def follow(self, drain: int, spawn: Callable[[str, int], None]) -> dict:
        run_id = secrets.token_hex(8)
        own = not lock_held(self.home)
        if own:
            spawn(run_id, drain)
        started = self.monotonic()
        while self.waited(started) < drain + HEALTH_WAIT + FOLLOW_MARGIN:
            state = read_state(self.home)
            if own and state.get("id") == run_id and state.get("state") in ("ok", "failed", "joined", "requested"):
                return state
            if not own and state.get("state") in ("running", "requested") and lock_held(self.home):
                return state
            if not own and not lock_held(self.home) and state.get("state") in ("ok", "failed"):
                return state
            self.sleep(1)
        return {"id": run_id, "state": "failed", "line": f"gateway restart failed: no result within {drain + HEALTH_WAIT + FOLLOW_MARGIN}s; run faker-kit gateway status"}
