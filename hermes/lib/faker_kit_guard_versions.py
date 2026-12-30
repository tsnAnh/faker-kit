from __future__ import annotations

import json
import os
from pathlib import Path

from faker_kit_guard import holds, loaded

UNIDENTIFIED = 0


def gateway_pid(root: Path) -> int | None:
    try:
        pid = json.loads((root / "gateway.pid").read_text())["pid"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return UNIDENTIFIED
    return pid if type(pid) is int and pid > 1 else UNIDENTIFIED


def ancestors(table: dict[int, holds.Process], pid: int) -> set[int]:
    found: set[int] = set()
    while pid in table and pid not in found:
        found.add(pid)
        pid = table[pid].parent
    return found


def records(home: Path, table: dict[int, holds.Process]) -> dict[int, dict[str, object]]:
    found: dict[int, dict[str, object]] = {}
    for path in (home / loaded.LOADED_DIR).glob("*/*.json"):
        try:
            data = json.loads(path.read_text())
            pid, version, at = int(path.stem), data["version"], float(data["at"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if holds.alive(table, pid, at):
            found.setdefault(pid, {})[path.parent.name] = version
    return found


def older_bots(home: Path, root: Path, installed: Path, bots: list[str]) -> list[str]:
    gateway = gateway_pid(root)
    table = holds.process_table()
    wanted = loaded.digest(installed)
    if table is None or wanted is None:
        return sorted(bots) if gateway is not None or (home / loaded.LOADED_DIR).exists() else []
    running = records(home, table)
    hosts = set(running) & ancestors(table, os.getpid())
    if gateway == UNIDENTIFIED:
        return sorted(bots)
    if gateway is not None and gateway in table:
        hosts.add(gateway)
    return sorted(bot for bot in bots
                  if any(bot not in running.get(pid, {}) or any(version != wanted for version in running[pid].values()) for pid in hosts))


def notice(bot: str) -> str:
    return (f"{bot}: runs an older faker-kit guard than the installed one, or one the kit cannot read, so the loop offers no Merge # card for it "
            "until the gateway has restarted; `faker-kit gateway restart` restarts it once no turn is running")
