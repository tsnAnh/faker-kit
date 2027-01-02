from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

KIT_OWNED = True

T3_TOKEN_FILE = Path("mcp-tokens", "t3code.json")
STARTED_SUFFIX = ".client.json"
T3_KEY, CLAUDE_KEY = "signin:t3code", "signin:claude"
WARN_SECONDS = 3 * 86400.0
CLAUDE_SIGN_IN = "claude auth login"
T3_SIGN_IN = "in the Pal app under Apps, T3 Code"
FIRST_RUN_SETUP = "Claude Code's first-run setup"


@dataclass(frozen=True)
class SignIn:
    key: str
    name: str
    ends: float
    stops: str
    again: str

    def line(self, now: float) -> str | None:
        if self.ends - now > WARN_SECONDS:
            return None
        when = f"ended on {day(self.ends)}, so" if self.ends <= now else f"ends on {day(self.ends)}; after that"
        return f"The sign-in to {self.name} {when} {self.stops}. The owner signs in again {self.again}."


def day(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


def token_ends(file: Path) -> float | None:
    try:
        held = json.loads(file.read_text())
    except FileNotFoundError:
        return never_finished(file.with_suffix(STARTED_SUFFIX))
    except (OSError, ValueError):
        return None
    if not isinstance(held, dict) or held.get("refresh_token"):
        return None
    ends = held.get("expires_at")
    return float(ends) if isinstance(ends, (int, float)) and not isinstance(ends, bool) else None


def never_finished(started: Path) -> float | None:
    try:
        return started.stat().st_mtime
    except OSError:
        return None


def t3_ends(root: Path, bot: str | None = None) -> float | None:
    files = [root / T3_TOKEN_FILE, *([root / "profiles" / bot / T3_TOKEN_FILE] if bot else [])]
    return max((ends for file in files if (ends := token_ends(file)) is not None), default=None)


def claude_ends(status: dict[str, object] | None) -> float | None:
    if status is None or status.get("loggedIn") is not True:
        return None
    try:
        return datetime.fromisoformat(str(status.get("loginExpiresAt") or "")).timestamp()
    except ValueError:
        return None


def sign_ins(root: Path, status: dict[str, object] | None) -> list[SignIn]:
    t3, claude = t3_ends(root), claude_ends(status)
    found = [SignIn(T3_KEY, "T3 Code that the bots share", t3, "no task that needs the owner's Mac can start", T3_SIGN_IN)] if t3 is not None else []
    if claude is not None:
        found.append(SignIn(CLAUDE_KEY, "Claude Code on this machine", claude, "no coding session can start", f"by running {CLAUDE_SIGN_IN} on this machine"))
    return found


def needs_sign_in(reason: str) -> bool:
    return CLAUDE_SIGN_IN in reason or T3_SIGN_IN in reason


def needs_first_run_setup(reason: str) -> bool:
    return FIRST_RUN_SETUP in reason
