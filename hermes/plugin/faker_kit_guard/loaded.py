from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import suppress
from pathlib import Path

LOADED_DIR = "guard-loaded"


def digest(folder: Path) -> str | None:
    found = hashlib.sha256()
    try:
        for path in sorted([*folder.glob("*.py"), folder / "plugin.yaml"]):
            found.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    except OSError:
        return None
    return found.hexdigest()


def record(home: Path, profile: str, version: str) -> None:
    folder = home / LOADED_DIR / profile
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for other in folder.glob("*.json"):
        with suppress(ValueError, ProcessLookupError, PermissionError, OSError):
            os.kill(int(other.stem), 0)
            continue
        other.unlink(missing_ok=True)
    temp = folder / f".{os.getpid()}"
    temp.write_text(json.dumps({"version": version, "at": time.time()}))
    temp.replace(folder / f"{os.getpid()}.json")
