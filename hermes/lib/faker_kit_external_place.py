from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

KIT_OWNED = True

FOLDING_SYSTEMS = ("macos", "windows")


@dataclass(frozen=True)
class Place:
    path: str
    fold: bool
    dev: int | None = None
    ino: int | None = None

    def as_json(self) -> dict:
        return {"path": self.path, "fold": self.fold, "dev": self.dev, "ino": self.ino}

    @staticmethod
    def of_json(data: object) -> Place | None:
        if not isinstance(data, dict):
            return None
        dev, ino = data.get("dev"), data.get("ino")
        return Place(str(data["path"]), bool(data["fold"]), dev if isinstance(dev, int) else None, ino if isinstance(ino, int) else None)


def place_of(path: str, system: str, local: bool) -> Place:
    fold = system in FOLDING_SYSTEMS
    if not local:
        return Place(path.replace("\\", "/").rstrip("/") or "/", fold)
    real = Path(path).resolve()
    try:
        found = real.stat()
    except OSError:
        return Place(str(real), fold)
    return Place(str(real), fold, found.st_dev, found.st_ino)


def same_place(a: Place, b: Place) -> bool:
    if a.ino is not None and b.ino is not None:
        return (a.dev, a.ino) == (b.dev, b.ino)
    if a.fold or b.fold:
        return a.path.casefold() == b.path.casefold()
    return a.path == b.path


def inside(inner: Place, outer: Place) -> bool:
    if same_place(inner, outer):
        return True
    cut = outer.path.rstrip("/") + "/"
    left = inner.path
    if inner.fold or outer.fold:
        left, cut = left.casefold(), cut.casefold()
    return left.startswith(cut)
