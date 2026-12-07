from __future__ import annotations

import contextlib
import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO

from faker_kit_gh import Refused

BATCHED = frozenset({
    ("issues",), ("status",), ("news",), ("merge", "--pending"), ("item", "summaries"), ("item", "scan"), ("loop", "reconcile"), ("loop", "ready"), ("loop", "land"),
    ("loop", "check"), ("session", "conflicts"), ("session", "ci"), ("pickup", "status", "--no-job"),
})
MAX_BYTES = 4096
USAGE = 'batch reads a JSON list of {"argv": [...], "required": true|false} steps on stdin; each argv is one of the babysit gate\'s own commands'


@dataclass(frozen=True)
class Step:
    argv: tuple[str, ...]
    required: bool


KanbanRun = Callable[[list[str], str | None], str]
READS = (("list",), ("show",), ("boards", "list"), ("evidence", "list"))


class SharedKanban:
    """Within one batch the board is read once for each question, and any other call clears what was read."""

    def __init__(self, run: KanbanRun) -> None:
        self.run = run
        self.held: dict[tuple[str, ...], str] = {}

    def __call__(self, args: list[str], stdin: str | None) -> str:
        if stdin is not None or not any(tuple(args[: len(verb)]) == verb for verb in READS):
            self.held.clear()
            try:
                return self.run(args, stdin)
            finally:
                self.held.clear()
        key = tuple(args)
        if key not in self.held:
            self.held[key] = self.run(args, stdin)
        return self.held[key]


class HeldRunners:
    """One Kanban runner per bot for every step of a batch, so the Hermes child that serves Kanban starts once instead of once per command."""

    def __init__(self, make: Callable[[str], KanbanRun]) -> None:
        self.make = make
        self.runners: dict[str, KanbanRun] = {}
        self.shared: dict[str, SharedKanban] = {}

    def __call__(self, bot: str) -> SharedKanban:
        if bot not in self.runners:
            self.runners[bot] = self.make(bot)
            self.shared[bot] = SharedKanban(self.runners[bot])
        return self.shared[bot]

    def warm(self, bot: str) -> None:
        self(bot)
        getattr(self.runners[bot], "warm", lambda: None)()

    def close(self) -> None:
        for runner in self.runners.values():
            getattr(runner, "close", lambda: None)()


def read_steps(stdin: IO[bytes]) -> list[Step]:
    raw = stdin.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise Refused(USAGE)
    try:
        rows = json.loads(raw)
    except ValueError:
        raise Refused(USAGE) from None
    if not isinstance(rows, list) or not rows:
        raise Refused(USAGE)
    steps = []
    for row in rows:
        argv = row.get("argv") if isinstance(row, dict) else None
        required = row.get("required", False) if isinstance(row, dict) else None
        if not isinstance(argv, list) or not all(isinstance(part, str) for part in argv) or not isinstance(required, bool):
            raise Refused(USAGE)
        if tuple(argv) not in BATCHED:
            raise Refused(f"batch runs only the babysit gate's own commands, not faker-kit {' '.join(argv)}")
        steps.append(Step(tuple(argv), required))
    return steps


def invoke(run_one: Callable[[list[str]], int], argv: tuple[str, ...]) -> int:
    try:
        return run_one(list(argv))
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)


def run_steps(steps: list[Step], run_one: Callable[[list[str]], int], emit: Callable[[str], None]) -> None:
    for step in steps:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = invoke(run_one, step.argv)
        emit(json.dumps({"argv": list(step.argv), "code": code, "stdout": out.getvalue(), "stderr": err.getvalue()}))
        if code != 0 and step.required:
            return
