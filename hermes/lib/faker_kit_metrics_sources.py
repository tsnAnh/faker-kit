from __future__ import annotations

import base64
import json
import shlex
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from faker_kit_gh import Gh
from faker_kit_metrics_dump import SCHEMA as DUMP_SCHEMA
from faker_kit_metrics_gh import Pull, epoch, needs_files, needs_outcome, parse_check_run, parse_pull, parse_review, parse_status

if TYPE_CHECKING:
    from faker_kit_host import Tool

DUMP_SECONDS = 300
SSH_ARGV = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15")
LOADER = 'import base64,sys;src=base64.b64decode(sys.argv[1]);sys.argv=["dump"]+sys.argv[2:];exec(compile(src,"dump","exec"),{"__name__":"__main__"})'
DUMP_PATH = Path(__file__).with_name("faker_kit_metrics_dump.py")


def iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_pulls(gh: Gh, owner_login: str, since: float, until: float) -> list[Pull]:
    def reached_before_window(rows: list[dict]) -> bool:
        return (epoch(rows[-1].get("created_at")) or 0.0) < since if rows else True

    found: list[Pull] = []
    for row in gh.pulls_newest_first(reached_before_window):
        pull = parse_pull(gh.repo, row)
        if since <= pull.created_at < until:
            found.append(enrich(gh, pull, owner_login))
    return found


def enrich(gh: Gh, pull: Pull, owner_login: str) -> Pull:
    if needs_files(pull, owner_login):
        pull = replace(pull, files=tuple(str(row["filename"]) for row in gh.pull_file_rows(pull.number) if row.get("filename")))
    if needs_outcome(pull, owner_login):
        pull = replace(pull, reviews=tuple(parse_review(row) for row in gh.reviews(pull.number)),
                       checks=(*(parse_check_run(row) for row in gh.check_runs(pull.head_sha)), *(parse_status(row) for row in gh.statuses(pull.head_sha))),
                       suites=tuple(str(row.get("conclusion") or "").lower() for row in gh.check_suites(pull.head_sha)))
    return pull


class PiUnavailable(Exception):
    pass


def dump_command(target: str, since: float, until: float, local_home: Path | None) -> list[str]:
    window = ["--since", str(since), "--until", str(until)]
    if target == "local":
        home = ["--home", str(local_home)] if local_home else []
        return ["nice", "-n", "19", sys.executable, str(DUMP_PATH), *home, *window, "--host", "local"]
    encoded = base64.b64encode(DUMP_PATH.read_bytes()).decode("ascii")
    remote = shlex.join(["nice", "-n", "19", "python3", "-c", LOADER, encoded, *window, "--host", target])
    return [*SSH_ARGV, "--", target, remote]


def read_dump(tool: Tool, target: str, since: float, until: float, local_home: Path | None) -> dict:
    code, output = tool(dump_command(target, since, until, local_home), DUMP_SECONDS)
    start = output.find("{")
    if code != 0 or start < 0:
        raise PiUnavailable(f"the Pi reader exited {code}: {output.strip()[:200]}")
    try:
        dump, _ = json.JSONDecoder().raw_decode(output[start:])
    except json.JSONDecodeError as err:
        raise PiUnavailable(f"the Pi reader printed no JSON document: {err}") from err
    if dump.get("schema") != DUMP_SCHEMA:
        raise PiUnavailable(f"the Pi reader answered schema {dump.get('schema')!r}, not {DUMP_SCHEMA}")
    return dump

