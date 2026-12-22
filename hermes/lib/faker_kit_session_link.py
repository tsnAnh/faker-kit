from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from faker_kit_gh import Refused
from faker_kit_reports import Reporting

LINK_FILE = "session-link.json"
LINK_COMMAND = "faker-kit webhooks link"
NOT_LINKED = "off: read the thread to follow this unit (the owner turns reports on once from the Mac that runs T3 Code: ssh <this host> faker-kit webhooks link | sh)"
SCRIPT_HEAD = """set -eu
umask 077
dir="$HOME/.config/faker-kit"
mkdir -p "$dir"
chmod 700 "$dir"
rm -f "$dir"/session-*.curl
put() {
  printf 'url = "%s"\\nheader = "X-Gitlab-Token: %s"\\nsilent\\nshow-error\\nmax-time = 20\\nretry = 3\\n' "$2" "$3" > "$dir/.session-$1.$$"
  mv -f "$dir/.session-$1.$$" "$dir/session-$1.curl"
}
"""


def fingerprint(reporting: Reporting) -> str:
    return hashlib.sha256(f"{reporting.url}\n{reporting.token}".encode()).hexdigest()[:16]


def linked_bots(home: Path) -> dict[str, str]:
    try:
        data = json.loads((home / LINK_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return {str(bot): str(mark) for bot, mark in data.items()} if isinstance(data, dict) else {}


def is_linked(home: Path, bot: str, reporting: Reporting) -> bool:
    return linked_bots(home).get(bot) == fingerprint(reporting)


def link_script(home: Path, routes: dict[str, Reporting], to_a_person: bool, write: Callable[[Path, str], None]) -> str:
    if to_a_person:
        raise Refused(f"{LINK_COMMAND} prints secrets, so it only writes to a pipe: run `ssh <this host> {LINK_COMMAND} | sh` on the Mac that runs T3 Code")
    if not routes:
        raise Refused("no project bot of this machine has a public webhook address, so there is nothing to link")
    write(home / LINK_FILE, json.dumps({bot: fingerprint(reporting) for bot, reporting in routes.items()}, sort_keys=True))
    puts = "".join(f"put '{bot}' '{reporting.url}' '{reporting.token}'\n" for bot, reporting in sorted(routes.items()))
    return f"{SCRIPT_HEAD}{puts}echo 'faker-kit: T3 sessions on this Mac can report for {len(routes)} project bots'"
