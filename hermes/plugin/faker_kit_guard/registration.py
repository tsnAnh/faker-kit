from __future__ import annotations

import collections
import hashlib
import hmac
import itertools
import json
import os
import re
import secrets
import threading
from collections.abc import Callable
from pathlib import Path

from .policy import FAKER_KIT_LAUNCHER

RECORD_DIR = "registrations"
USED_DIR = "used"
INSTANCE_MARKER = ".faker-kit-instance"
EXPIRY_SECONDS = 24 * 3600
REMEMBERED_TURNS = 256
REQUESTED, REGISTERED = "requested", "registered"
NAME = r"[a-z0-9][a-z0-9_-]*"
REPO = r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+"
CHECK = re.compile(rf"{FAKER_KIT_LAUNCHER} +add-project +(?P<repo>{REPO})(?P<flags>(?: +--(?:bot|project) +{NAME}| +--json| +--check)+)")
CREATE = re.compile(rf"hermes +profile +create +(?P<bot>{NAME})")


def _signature(key: bytes, bot: str, body: dict) -> str:
    return hmac.new(key, f"registration\x1f{bot}\x1f{json.dumps(body, sort_keys=True)}".encode(), hashlib.sha256).hexdigest()


def record_path(home: Path, bot: str) -> Path:
    return home / RECORD_DIR / f"{bot}.json"


def read(home: Path, key: bytes, bot: str) -> dict | None:
    if not re.fullmatch(NAME, bot):
        return None
    try:
        data = json.loads(record_path(home, bot).read_text())
        body = {name: value for name, value in data.items() if name != "sig"}
    except (OSError, ValueError, AttributeError):
        return None
    return body if hmac.compare_digest(str(data.get("sig") or ""), _signature(key, bot, body)) else None


def write(home: Path, key: bytes, body: dict) -> None:
    path = record_path(home, body["bot"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        out.write(json.dumps({**body, "sig": _signature(key, body["bot"], body)}, sort_keys=True))
    temp.replace(path)


def instance(profile: Path, nonce: str) -> dict | None:
    try:
        found = profile.lstat()
        marked = (profile / INSTANCE_MARKER).read_text()
    except (OSError, ValueError):
        return None
    return {"device": found.st_dev, "inode": found.st_ino} if marked == nonce else None


def consume(home: Path, nonce: str) -> bool:
    path = home / RECORD_DIR / USED_DIR / hashlib.sha256(nonce.encode()).hexdigest()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return False
    return True


def consumed(home: Path, nonce: str) -> bool:
    return (home / RECORD_DIR / USED_DIR / hashlib.sha256(nonce.encode()).hexdigest()).exists()


def names_repository(words: str, repo: str) -> bool:
    return re.search(rf"(?<![\w.-]){re.escape(repo.casefold())}(?:\.git)?(?![\w-]|\.\w)", words.casefold()) is not None


# Kept in memory only: an origin is an owner's turn this gateway saw, followed by that turn's own tool calls.
class Origins:
    def __init__(self, now: Callable[[], float]) -> None:
        self._now = now
        self._turns: collections.OrderedDict[tuple[str, str], dict] = collections.OrderedDict()
        self._creating: dict[tuple[str, str, str], dict] = {}
        self._lock = threading.Lock()

    def owner_turn(self, profile: str, turn: str, words: str, source: str) -> None:
        with self._lock:
            self._turns.setdefault((profile, turn), {"words": words, "source": source, "checks": {}})
            while len(self._turns) > REMEMBERED_TURNS:
                self._turns.popitem(last=False)

    def watching(self, profile: str, turn: str) -> bool:
        with self._lock:
            return (profile, turn) in self._turns

    def creating(self, profile: str, turn: str, call: str) -> bool:
        with self._lock:
            return (profile, turn, call) in self._creating

    def call(self, home: Path, profile: str, turn: str, call: str, command: str) -> None:
        command = command.strip()
        with self._lock:
            found = self._turns.get((profile, turn))
            if found is None:
                return
            checks: dict[str, tuple[str, str] | None] = found["checks"]
            check = CHECK.fullmatch(command)
            if check:
                words = check["flags"].split()
                flags = {flag: value for flag, value in itertools.pairwise(words) if flag in ("--bot", "--project")}
                if "--check" in words and len(flags) == 2:
                    asked = (check["repo"], flags["--project"])
                    if checks.setdefault(flags["--bot"], asked) != asked:
                        checks[flags["--bot"]] = None
                return
            create = CREATE.fullmatch(command)
            wanted = checks.get(create["bot"]) if create else None
            if create and wanted and names_repository(found["words"], wanted[0]) and not os.path.lexists(home.parent / "profiles" / create["bot"]):
                self._creating[(profile, turn, call)] = {"bot": create["bot"], "repo": wanted[0], "project": wanted[1], "source": found["source"], "at": self._now()}

    def done(self, home: Path, key: Callable[[Path], bytes], profile: str, turn: str, call: str, succeeded: bool) -> None:
        with self._lock:
            request = self._creating.pop((profile, turn, call), None)
        if request is None or not succeeded:
            return
        created = home.parent / "profiles" / request["bot"]
        if created.is_symlink() or not created.is_dir():
            return
        nonce = secrets.token_hex(24)
        with os.fdopen(os.open(created / INSTANCE_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(nonce)
        write(home, key(home), {**request, "state": REQUESTED, "id": nonce, "instance": instance(created, nonce)})
