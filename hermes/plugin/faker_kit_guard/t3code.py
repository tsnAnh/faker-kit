from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path

PREFIX = "mcp__t3code__"
LAUNCH_TOOL = f"{PREFIX}t3_thread_launch"
SEND_TOOL = f"{PREFIX}t3_thread_send"
LIST_TOOL = f"{PREFIX}t3_project_list"
CATALOG_TOOL = f"{PREFIX}orchestrator_capabilities"
CATALOGS = "t3-catalogs"
CATALOG_KEYS = ("result", "structuredContent", "data")
PROJECT_TOOL = f"{PREFIX}t3_project_read"
PROJECTS = "t3-projects"
LISTS = "t3-lists"
LISTS_KEPT = 5
LIST_TTL_SECONDS = 3600
LISTING_DEPTH = 3
LISTING_KEYS = ("projects", "items", "result", "data")
LAUNCHES = "launches"
THREAD_IN_RESULT = re.compile(r'threadId\\*"\s*:\s*\\*"([A-Za-z0-9][A-Za-z0-9._:-]{0,99})')
LAUNCH_TTL_SECONDS = 3600
RECORD_KEEP_SECONDS = 7 * 24 * 3600
# Old preparations were issued before repository-only launch admission.
RECORD_VERSION = 2
LOCK_NAME = ".lock"
READERS = frozenset({
    "t3_thread_read", "t3_thread_wait", "t3_thread_list", "t3_thread_search", "t3_pending_request", "t3_worktree_status", "t3_worktree_list",
})
SECRET_SHAPES = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,}"
    r"|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


def message_digest(message: str) -> str:
    return hashlib.sha256(message.encode()).hexdigest()


def launches_dir(home: Path, bot: str) -> Path:
    return home / LAUNCHES / bot


def record_path(home: Path, bot: str, digest: str) -> Path:
    return launches_dir(home, bot) / f"{digest}.json"


@contextlib.contextmanager
def locked(directory: Path) -> Iterator[None]:
    fd = os.open(directory / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write_private(path: Path, data: dict[str, object]) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as out:
            out.write(json.dumps(data, sort_keys=True))
            out.flush()
            os.fsync(out.fileno())
        temp.replace(path)
    except OSError:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise


def read_record(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def strings_of(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [t for v in value.values() for t in strings_of(v)]
    if isinstance(value, (list, tuple)):
        return [t for v in value for t in strings_of(v)]
    return []


def denied(tool_name: str, args: dict[str, object]) -> str | None:
    if not tool_name.startswith(PREFIX):
        return None
    if tool_name.removeprefix(PREFIX) == "request_secret":
        return "a bot never asks for or handles a secret"
    if tool_name == SEND_TOOL and any(SECRET_SHAPES.search(text) for text in strings_of(args)):
        return "the message looks like it holds a token or key; never send a secret to a thread"
    return None


def reader(tool_name: str) -> bool:
    return tool_name.startswith(PREFIX) and tool_name.removeprefix(PREFIX) in READERS


def launch_scan_args(args: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in args.items() if key != "message"}


def prepared_problem(record: dict[str, object] | None, digest: str, bot: str, args: dict[str, object], now: float) -> str | None:
    if record is None or record.get("version") != RECORD_VERSION or record.get("prompt_sha256") != digest or record.get("bot") != bot:
        return "no prepared launch matches this message: run faker-kit launch --brief-file on its brief and send the printed call unchanged"
    if record.get("used") is not False:
        return "this prepared launch was already used: a second thread needs its own faker-kit launch"
    created = record.get("created")
    if isinstance(created, bool) or not isinstance(created, (int, float)) or not 0 <= now - created <= LAUNCH_TTL_SECONDS:
        return f"this prepared launch is older than {LAUNCH_TTL_SECONDS // 60} minutes: run faker-kit launch again"
    wanted = record.get("call")
    if not isinstance(wanted, dict):
        return "the prepared launch holds no call"
    given = launch_scan_args(args)
    if record.get("project_is_path") is True:
        project = given.pop("projectId", None)
        if not isinstance(project, str) or not project:
            return "projectId is the id of the project that t3_project_list shows for the prepared workspace path"
    if given != wanted:
        names = sorted(key for key in {*given, *wanted} if given.get(key) != wanted.get(key))
        return f"the call differs from the prepared launch in {', '.join(names)}: send exactly what faker-kit launch printed"
    return None


def launched_thread(result: object) -> str | None:
    found = THREAD_IN_RESULT.search(result if isinstance(result, str) else json.dumps(result, default=str))
    return found.group(1) if found else None


def note_thread(home: Path, bot: str, args: dict[str, object], result: object) -> None:
    message, thread = args.get("message"), launched_thread(result)
    if not isinstance(message, str) or thread is None:
        return
    path = record_path(home, bot, message_digest(message))
    if not path.parent.is_dir():
        return
    with locked(path.parent):
        record = read_record(path)
        if record is not None and record.get("used") is True:
            write_private(path, {**record, "thread": thread})


def listing_digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def listing_digests(result: object, depth: int = 0) -> set[str]:
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return set()
    if not isinstance(result, (dict, list)):
        return set()
    found = {listing_digest(result)}
    if depth < LISTING_DEPTH and isinstance(result, dict):
        for key in LISTING_KEYS:
            if isinstance(result.get(key), (str, dict, list)):
                found |= listing_digests(result[key], depth + 1)
    return found


def list_entries(path: Path) -> list[dict[str, object]]:
    record = read_record(path) or {}
    entries = record.get("entries")
    return [entry for entry in entries if isinstance(entry, dict) and isinstance(entry.get("at"), (int, float))] if isinstance(entries, list) else []


def note_project_list(home: Path, bot: str, result: object, now: float) -> None:
    digests = sorted(listing_digests(result))
    if not digests:
        return
    folder = home / LISTS
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / f"{bot}.json"
    with locked(folder):
        kept = [entry for entry in list_entries(path) if now - float(str(entry["at"])) < LIST_TTL_SECONDS]
        write_private(path, {"entries": [*kept, {"at": now, "digests": digests}][-LISTS_KEPT:]})


def seen_project_list(home: Path, bot: str, digest: str, now: float) -> bool:
    entries = list_entries(home / LISTS / f"{bot}.json")
    return any(0 <= now - float(str(entry["at"])) < LIST_TTL_SECONDS and isinstance(digests := entry.get("digests"), list) and digest in digests for entry in entries)


def capability_providers(result: object, depth: int = 0) -> list[object] | None:
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
    if not isinstance(result, dict):
        return None
    providers = result.get("providers")
    if isinstance(providers, list):
        return providers
    if depth < LISTING_DEPTH:
        for key in CATALOG_KEYS:
            found = capability_providers(result.get(key), depth + 1)
            if found is not None:
                return found
    return None


def catalog_path(home: Path, bot: str) -> Path:
    return home / CATALOGS / f"{bot}.json"


def note_catalog(home: Path, bot: str, args: dict[str, object], result: object, now: float) -> None:
    # A search narrows the models and environmentId reads another machine: neither is this machine's catalog.
    if args.get("search") or args.get("environmentId"):
        return
    providers = capability_providers(result)
    if providers is None:
        return
    folder = home / CATALOGS
    folder.mkdir(mode=0o700, exist_ok=True)
    with locked(folder):
        write_private(catalog_path(home, bot), {"at": now, "providers": providers})


def project_record(result: object, depth: int = 0) -> dict[str, object] | None:
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
    if not isinstance(result, dict):
        return None
    if isinstance(result.get("id"), str) and isinstance(result.get("workspaceRoot"), str):
        return result
    if depth < LISTING_DEPTH:
        for key in CATALOG_KEYS:
            found = project_record(result.get(key), depth + 1)
            if found is not None:
                return found
    return None


def project_path(home: Path, bot: str) -> Path:
    return home / PROJECTS / f"{bot}.json"


def note_project(home: Path, bot: str, args: dict[str, object], result: object, now: float) -> None:
    project = None if args.get("environmentId") else project_record(result)
    if project is None:
        return
    folder = home / PROJECTS
    folder.mkdir(mode=0o700, exist_ok=True)
    with locked(folder):
        write_private(project_path(home, bot), {"at": now, "project": project})


def started_threads(home: Path, bot: str) -> dict[str, str]:
    folder = launches_dir(home, bot)
    records = [record for path in folder.glob("*.json") if (record := read_record(path)) is not None] if folder.is_dir() else []
    used = [(at, unit, thread) for record in records if isinstance(at := record.get("used_at"), (int, float))
            and isinstance(unit := record.get("unit"), str) and isinstance(thread := record.get("thread"), str)]
    return {unit: thread for _, unit, thread in sorted(used)}


def launch_problem(home: Path, bot: str, args: dict[str, object], now: float) -> str | None:
    message = args.get("message")
    if not isinstance(message, str) or not message:
        return "t3_thread_launch needs the message faker-kit launch printed"
    digest = message_digest(message)
    path = record_path(home, bot, digest)
    if not path.parent.is_dir():
        return prepared_problem(None, digest, bot, args, now)
    try:
        with locked(path.parent):
            record = read_record(path)
            problem = prepared_problem(record, digest, bot, args, now)
            if problem is None and record is not None:
                write_private(path, {**record, "used": True, "used_at": now})
    except OSError:
        return "the prepared launch could not be recorded as used; nothing starts"
    return problem
