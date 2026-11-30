from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, TypeVar

from faker_kit_claude_cli import resolve_claude
from faker_kit_cloud import PERMISSION_MODE, Cloud, CloudError, session_effort, session_model
from faker_kit_gh import Refused, Runner, fix_git_protocol

DEFAULT_BACKEND = "claude"
DISPATCH_FILE = ".agents/dispatch.json"
IGNORED_KEYS = ("backend", "max_in_flight")
BACKEND_NAME = re.compile(r"[^A-Za-z0-9_-]")
CLAUDE_READY = "ready"
CLAUDE_MISSING = "missing"
CLAUDE_SIGNED_OUT = "signed_out"
CLAUDE_PROBE_SECONDS = 30


T = TypeVar("T")


@dataclass
class Checks:
    collect: bool
    problems: list[str] = field(default_factory=list)
    notice: str | None = None

    def run(self, step: Callable[[], T]) -> T | None:
        try:
            return step()
        except Refused as err:
            if not self.collect:
                raise
            self.problems.append(str(err))
            return None

    def report(self) -> dict[str, object]:
        report: dict[str, object] = {"check": True, "ok": not self.problems, "problems": self.problems, "started": False}
        if self.notice:
            report["notice"] = self.notice
        return report


@dataclass(frozen=True)
class LaunchResult:
    fields: dict[str, object]


@dataclass(frozen=True)
class Dispatch:
    backend: str
    default_branch: str
    t3code: object
    notices: tuple[str, ...] = ()


class Launcher(Protocol):
    def start(self, repo: str, prompt: str, workdir: Path, model: str | None, effort: str | None, /) -> LaunchResult: ...


class ClaudeLauncher:
    def __init__(self, cloud: Cloud, run: Runner) -> None:
        self.cloud = cloud
        self.run = run

    def start(self, repo: str, prompt: str, workdir: Path, model: str | None, effort: str | None, /) -> LaunchResult:
        fixed = fix_git_protocol(self.run)
        try:
            session = self.cloud.start(repo, prompt, workdir, model, effort)
        except CloudError as err:
            raise Refused(f"launch failed: {err}") from err
        used_effort, effort_note = session_effort(effort)
        used_model, model_note = session_model(model)
        fields: dict[str, object] = {"session": session, "model": used_model, "effort": used_effort, "permission_mode": PERMISSION_MODE, **model_note, **effort_note}
        if fixed:
            fields["git_protocol_fixed"] = fixed
        return LaunchResult(fields)


def read_dispatch(text: str | None, default_branch: str) -> Dispatch:
    try:
        config = json.loads(text) if text is not None else None
    except ValueError:
        config = None
    if not isinstance(config, dict):
        return Dispatch(DEFAULT_BACKEND, default_branch, None)
    section = config.get("t3code")
    ignored = [key for key in IGNORED_KEYS if key in config]
    if isinstance(section, dict) and "max_in_flight" in section:
        ignored.append("t3code.max_in_flight")
    notices = (f"{DISPATCH_FILE} carries {', '.join(ignored)}, which launch ignores: the brief's NEEDS-MAC-TEST line picks the backend and the kit's limits cap sessions",) if ignored else ()
    return Dispatch(DEFAULT_BACKEND, default_branch, section, notices)


Factory = Callable[[Dispatch], Launcher]
ClaudeState = Callable[[], str]
BackendCheck = Callable[[Dispatch], None]


def unknown_backend(dispatch: Dispatch, known: Iterable[str]) -> Refused:
    shown = BACKEND_NAME.sub("?", dispatch.backend)[:32]
    return Refused(f"launch knows no backend named {shown!r}; it knows {', '.join(sorted(known))}")


def pick_factory(dispatch: Dispatch, registry: Mapping[str, Factory]) -> Factory:
    found = registry.get(dispatch.backend)
    if found is None:
        raise unknown_backend(dispatch, registry)
    return found


def claude_cli_state() -> str:
    claude = resolve_claude().path
    if not claude:
        return CLAUDE_MISSING
    try:
        status = subprocess.run([claude, "auth", "status"], capture_output=True, text=True, timeout=CLAUDE_PROBE_SECONDS).stdout
        return CLAUDE_READY if json.loads(status).get("loggedIn") is True else CLAUDE_SIGNED_OUT
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return CLAUDE_SIGNED_OUT


def check_claude_backend(claude_state: ClaudeState) -> BackendCheck:
    def check(_dispatch: Dispatch) -> None:
        state = claude_state()
        if state == CLAUDE_MISSING:
            raise Refused("launch is blocked: the claude CLI is not installed on this machine; install it (npm install -g @anthropic-ai/claude-code), "
                          "run claude auth login, then launch again")
        if state != CLAUDE_READY:
            raise Refused("launch is blocked: the claude CLI is not signed in on this machine; run claude auth login, then launch again")

    return check


def preflight(dispatch: Dispatch, checks: Mapping[str, BackendCheck]) -> None:
    check = checks.get(dispatch.backend)
    if check is None:
        raise unknown_backend(dispatch, checks)
    check(dispatch)
