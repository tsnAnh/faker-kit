from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, TypeVar

from faker_kit_attachments import Attachment
from faker_kit_claude_cli import resolve_claude
from faker_kit_cloud import PERMISSION_MODE, Cloud, CloudError, NotStarted, Refs, session_effort, session_model
from faker_kit_gh import Refused, Runner, fix_git_protocol

DEFAULT_BACKEND = "claude"
IGNORED_LIMIT_NOTICE = ("this repository's .agents/dispatch.json still sets {keys}; it is ignored and needs no edit: "
                        "the brief's NEEDS-MAC-TEST line picks the backend, and only the machine's guard.yaml caps "
                        "(max_in_flight_per_project, max_in_flight_total, max_in_flight_t3code) count")
DISPATCH_FILE = ".agents/dispatch.json"
BACKEND_NAME = re.compile(r"[^A-Za-z0-9_-]")
CLAUDE_READY = "ready"
CLAUDE_MISSING = "missing"
CLAUDE_SIGNED_OUT = "signed_out"
CLAUDE_SILENT = "silent"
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

    def note(self, text: str) -> None:
        self.notice = f"{self.notice}; {text}" if self.notice else text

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
    ignored_limits: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()


class LaunchNotStarted(Refused):
    pass


class Launcher(Protocol):
    def start(self, repo: str, prompt: str, workdir: Path, model: str | None, effort: str | None, /, attachments: tuple[Attachment, ...] = ()) -> LaunchResult: ...


class ClaudeLauncher:
    def __init__(self, cloud: Cloud, run: Runner, unit: str = "") -> None:
        self.cloud = cloud
        self.run = run
        self.unit = unit

    def start(self, repo: str, prompt: str, workdir: Path, model: str | None, effort: str | None, /, attachments: tuple[Attachment, ...] = ()) -> LaunchResult:
        fixed = fix_git_protocol(self.run)
        try:
            session = self.cloud.start(repo, prompt, workdir, model, effort, Refs(self.unit, tuple(item.path for item in attachments)) if attachments else None)
        except NotStarted as err:
            raise LaunchNotStarted(f"launch failed: {err}") from err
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
    ignored = tuple(name for name, found in (("backend", config), ("max_in_flight", config), ("t3code max_in_flight", section)) if isinstance(found, dict) and name.split()[-1] in found)
    return Dispatch(DEFAULT_BACKEND, default_branch, section, ignored)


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


def claude_status() -> dict[str, object] | None:
    claude = resolve_claude().path
    if not claude:
        return None
    try:
        status = json.loads(subprocess.run([claude, "auth", "status"], capture_output=True, text=True, timeout=CLAUDE_PROBE_SECONDS, cwd=Path.home()).stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return status if isinstance(status, dict) else None


def claude_cli_state() -> str:
    if not resolve_claude().path:
        return CLAUDE_MISSING
    status = claude_status()
    if status is None:
        return CLAUDE_SILENT
    return CLAUDE_READY if status.get("loggedIn") is True else CLAUDE_SIGNED_OUT


def check_claude_backend(claude_state: ClaudeState) -> BackendCheck:
    def check(_dispatch: Dispatch) -> None:
        state = claude_state()
        if state == CLAUDE_MISSING:
            raise Refused("launch is blocked: the claude CLI is not installed on this machine; install it (npm install -g @anthropic-ai/claude-code), "
                          "run claude auth login, then launch again")
        if state == CLAUDE_SILENT:
            raise Refused("launch is blocked: the claude CLI did not answer whether it is signed in; launch again in a minute")
        if state != CLAUDE_READY:
            raise Refused("launch is blocked: the claude CLI is not signed in on this machine; run claude auth login, then launch again")

    return check


def preflight(dispatch: Dispatch, checks: Mapping[str, BackendCheck]) -> None:
    check = checks.get(dispatch.backend)
    if check is None:
        raise unknown_backend(dispatch, checks)
    check(dispatch)
