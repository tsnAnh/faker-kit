from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from faker_kit_gh import Refused
from faker_kit_kanban import REF

STORE = "attachments"
REFS_FOLDER = ".faker-kit-refs"
MAX_BYTES = 10 * 1024 * 1024
MAX_FILES = 20
NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
SIGNATURES = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".pdf": (b"%PDF-",),
    ".webp": (b"RIFF",),
}
ALLOWED = ", ".join(sorted(ext.lstrip(".") for ext in SIGNATURES))
STAGING = ".staging-"


@dataclass(frozen=True)
class Attachment:
    name: str
    bytes: int
    path: Path

    def row(self) -> dict[str, object]:
        return {"name": self.name, "bytes": self.bytes, "path": str(self.path)}


def store_root(home: Path) -> Path:
    return home / STORE


def clean_name(name: str) -> str:
    cleaned = NAME_CHARS.sub("-", name).strip(".-_")
    return cleaned or "image"


def is_image(head: bytes, ext: str) -> bool:
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return any(head.startswith(sig) for sig in SIGNATURES[ext])


def read_source(raw: str) -> tuple[str, bytes]:
    path = Path(raw).expanduser()
    shown = clean_name(path.name)
    ext = path.suffix.lower()
    if ext not in SIGNATURES:
        raise Refused(f"--attach takes only {ALLOWED} files, and {shown} is not one of them; the file was not attached and nothing was handed out")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise Refused(f"cannot read {shown}; --attach needs the path of a regular file, not a link, and nothing was handed out") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise Refused(f"{shown} is not a regular file; --attach takes a file, and nothing was handed out")
        if info.st_size > MAX_BYTES:
            raise Refused(f"{shown} is {info.st_size} bytes, over the {MAX_BYTES // (1024 * 1024)} MB limit for one attachment; nothing was handed out")
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Refused(f"{shown} is over the {MAX_BYTES // (1024 * 1024)} MB limit for one attachment; nothing was handed out")
    if not is_image(data[:16], ext):
        raise Refused(f"{shown} is not a real {ext.lstrip('.')} file; --attach takes {ALLOWED} files, and nothing was handed out")
    return clean_name(path.name), data


def unique(names: set[str], name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    base, ext = (stem, f".{ext}") if dot else (name, "")
    found, count = name, 1
    while found in names:
        count += 1
        found = f"{base}-{count}{ext}"
    names.add(found)
    return found


class Staged:
    def __init__(self, home: Path, files: list[tuple[str, bytes]]) -> None:
        self.home, self.files = home, files
        self.folder = store_root(home) / f"{STAGING}{os.getpid()}"

    def write(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(mode=0o755, parents=True)
        for name, data in self.files:
            target = self.folder / name
            with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())

    def commit(self, ref: str) -> list[Attachment]:
        final = store_root(self.home) / ref
        if final.exists():
            raise Refused(f"{final} already holds attachments for {ref}; nothing was overwritten")
        self.folder.replace(final)
        return stored(self.home, ref)

    def discard(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def stage(home: Path, paths: Sequence[str]) -> Staged | None:
    if not paths:
        return None
    if len(paths) > MAX_FILES:
        raise Refused(f"--attach was given {len(paths)} files; at most {MAX_FILES} go with one handoff, and nothing was handed out")
    names: set[str] = set()
    files = [(unique(names, name), data) for name, data in (read_source(raw) for raw in paths)]
    staged = Staged(home, files)
    try:
        staged.write()
    except OSError as err:
        staged.discard()
        raise Refused(f"could not copy the attachments into {store_root(home)} ({err.__class__.__name__}); nothing was handed out") from None
    return staged


def stored(home: Path, ref: str) -> list[Attachment]:
    if not REF.fullmatch(ref):
        return []
    folder = store_root(home) / ref
    found: list[Attachment] = []
    with contextlib.suppress(OSError):
        for entry in sorted(folder.iterdir()):
            info = entry.lstat()
            if stat.S_ISREG(info.st_mode) and entry.suffix.lower() in SIGNATURES:
                found.append(Attachment(entry.name, info.st_size, entry))
    return found


def listing(files: Sequence[Attachment], where: Callable[[Attachment], str]) -> str:
    return "\n".join(f"- {where(item)} ({item.bytes} bytes)" for item in files)


def cloud_paths(unit: str, files: Sequence[Attachment]) -> list[str]:
    return [f"{REFS_FOLDER}/{unit}/{item.name}" for item in files]


def cloud_text(unit: str, files: Sequence[Attachment]) -> str:
    shown = "\n".join(f"- {path} ({item.bytes} bytes)" for path, item in zip(cloud_paths(unit, files), files, strict=True))
    return (f"\nReference images: the owner attached these to the request. View these reference images before starting; they are in your checkout:\n{shown}\n"
            f"Delete `{REFS_FOLDER}/` in your last commit so the pull request never carries them.\n")


def thread_text(files: Sequence[Attachment]) -> str:
    shown = listing(files, lambda item: str(item.path))
    return f"\nReference images: the owner attached these to the request and they are attached to this thread. View these reference images before starting:\n{shown}\n"
