from __future__ import annotations

import base64
import json
import re
import shlex
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from faker_kit_gh import Refused, Runner
from faker_kit_metrics_dump import SCHEMA as DUMP_SCHEMA
from faker_kit_metrics_gh import Pull, epoch, parse_pull

if TYPE_CHECKING:
    from faker_kit_host import Tool

PAGE_SIZES = (20, 10, 5)
TRANSIENT = re.compile(r"\b(502|503|504|timed? ?out|something went wrong|RESOURCE_LIMITS_EXCEEDED|MAX_NODE_LIMIT)\b", re.IGNORECASE)
RATE_RESET_WALL_SECONDS = 3700
DUMP_SECONDS = 300
SSH_ARGV = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15")
LOADER = 'import base64,sys;src=base64.b64decode(sys.argv[1]);sys.argv=["dump"]+sys.argv[2:];exec(compile(src,"dump","exec"),{"__name__":"__main__"})'
DUMP_PATH = Path(__file__).with_name("faker_kit_metrics_dump.py")

PULLS_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  rateLimit { cost remaining resetAt }
  repository(owner: $owner, name: $name) {
    pullRequests(first: %d, after: $after, orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title body state isDraft createdAt mergedAt headRefName author { login }
        files(first: 100) { totalCount nodes { path } }
        reviews(first: 50) { nodes { author { login __typename } state submittedAt } }
        commits(last: 1) { nodes { commit {
          checkSuites(first: 20) { nodes { conclusion } }
          statusCheckRollup { contexts(first: 80) { nodes { __typename ... on CheckRun { name conclusion status completedAt } ... on StatusContext { context state createdAt } } } }
        } } }
      }
    }
  }
}
"""

def iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Github:
    def __init__(self, run: Runner, sleep: Callable[[float], None], now: Callable[[], float]) -> None:
        self.run, self.sleep, self.now = run, sleep, now
        self.points = 0

    def login(self) -> str:
        return self.run(["api", "user", "--jq", ".login"]).strip()

    def graphql(self, query: str, **variables: str | int) -> dict:
        args = ["api", "graphql", "-f", f"query={query}"]
        for name, value in variables.items():
            args += ["-F" if isinstance(value, int) else "-f", f"{name}={value}"]
        data = json.loads(self.run(args))["data"]
        self.spend(data.get("rateLimit"))
        return data

    def spend(self, limit: dict | None) -> None:
        if not limit:
            return
        self.points += int(limit["cost"])
        if limit["remaining"] < 2 * limit["cost"]:
            wait = (epoch(limit["resetAt"]) or 0.0) - self.now() + 1
            if wait > RATE_RESET_WALL_SECONDS:
                raise Refused(f"GitHub's GraphQL budget is spent and resets in {wait:.0f} seconds; run the command again then")
            self.sleep(max(wait, 0.0))

    def page(self, repo: str, after: str | None, size: int) -> dict:
        owner, name = repo.split("/", 1)
        variables: dict[str, str | int] = {"owner": owner, "name": name}
        if after:
            variables["after"] = after
        return self.graphql(PULLS_QUERY % size, **variables)["repository"]["pullRequests"]

    def page_with_retries(self, repo: str, after: str | None) -> dict:
        for size in PAGE_SIZES:
            try:
                return self.page(repo, after, size)
            except Refused as err:
                if not TRANSIENT.search(str(err)):
                    raise
                self.sleep(2.0)
        raise Refused(f"GitHub kept failing on the pull request list of {repo}")

    def pulls(self, repo: str, since: float, until: float) -> list[Pull]:
        found: list[Pull] = []
        after: str | None = None
        while True:
            page = self.page_with_retries(repo, after)
            for node in page["nodes"]:
                created = epoch(node["createdAt"]) or 0.0
                if since <= created < until:
                    found.append(parse_pull(repo, node))
            oldest = epoch(page["nodes"][-1]["createdAt"]) if page["nodes"] else None
            if not page["pageInfo"]["hasNextPage"] or oldest is None or oldest < since:
                return found
            after = page["pageInfo"]["endCursor"]


class PiUnavailable(Exception):
    pass


def dump_command(target: str, since: float, until: float, local_home: Path | None) -> list[str]:
    window = ["--since", str(since), "--until", str(until)]
    if target == "local":
        home = ["--home", str(local_home)] if local_home else []
        return ["nice", "-n", "19", sys.executable, str(DUMP_PATH), *home, *window, "--host", "local"]
    encoded = base64.b64encode(DUMP_PATH.read_bytes()).decode("ascii")
    remote = shlex.join(["nice", "-n", "19", "python3", "-c", LOADER, encoded, *window, "--host", target])
    return [*SSH_ARGV, target, remote]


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

