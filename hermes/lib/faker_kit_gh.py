from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import random
import re
import subprocess
import time
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

PAGE_SIZE = 100
PAGE_LIMIT = 50
NAME = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,63}\Z")
STATUS_LINE = re.compile(r"HTTP/\S+\s+([0-9]{3})")

Runner = Callable[..., str]

THREADS_QUERY = ("query($owner: String!, $name: String!, $number: Int!, $after: String) { repository(owner: $owner, name: $name) { pullRequest(number: $number) { "
                 "reviewThreads(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes { id isResolved isOutdated path line "
                 "comments(first: 1) { nodes { databaseId url body createdAt author { login __typename } } } } } } } }")
READY_MUTATION = "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"
REVERT_MUTATION = "mutation($id: ID!) { revertPullRequest(input: {pullRequestId: $id}) { revertPullRequest { number } } }"
BRANCH_TIPS_QUERY = ("query($owner: String!, $name: String!, $prefix: String!, $after: String) { repository(owner: $owner, name: $name) { "
                     "refs(refPrefix: $prefix, first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes { name target { oid ... on Commit { committedDate } } } } } }")


class Refused(Exception):
    pass


class Coded(Refused):
    def __init__(self, message: str, code: str, action: str | None = None, data: dict | None = None) -> None:
        super().__init__(message)
        self.code, self.action, self.data = code, action, data or {}


RETRY_ATTEMPTS = 4
RETRY_BASE_SECONDS = 2.0
RETRY_FACTOR = 2
RETRY_JITTER = 0.25
RETRY_WALL_SECONDS = 90.0
RETRY_SCALE_ENV = "FAKER_KIT_GH_RETRY_SCALE"
HEAD_CHARS = 4000
ERROR_STATUS = re.compile(r"\(HTTP ([0-9]{3})\)")
RATE_LIMIT_TEXT = re.compile(r"rate limit|abuse detection|too many requests|x-ratelimit-remaining:\s*0\b", re.IGNORECASE)
RETRY_AFTER = re.compile(r"^retry-after:\s*([0-9]+)\s*$", re.IGNORECASE | re.MULTILINE)


def rate_limit_hint(stdout: str, stderr: str) -> float | None:
    status = STATUS_LINE.match(stdout)
    code = int(status.group(1)) if status else (int(found.group(1)) if (found := ERROR_STATUS.search(stderr)) else 0)
    text = f"{stdout[:HEAD_CHARS]}\n{stderr[:HEAD_CHARS]}"
    after = RETRY_AFTER.search(text)
    if code == 429 or (code == 403 and (RATE_LIMIT_TEXT.search(text) or after)):
        return float(after.group(1)) if after else 0.0
    return None


def retry_scale() -> float:
    try:
        scale = float(os.environ.get(RETRY_SCALE_ENV, "1"))
    except ValueError:
        return 1.0
    return scale if 0 < scale <= 1 else 1.0


def run_gh(args: list[str], input: str | None = None, *, sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic,
           jitter: Callable[[], float] = random.random, timeout: float | None = None, wall: float | None = None) -> str:
    scale, started = retry_scale(), monotonic()
    limit = RETRY_WALL_SECONDS * scale if wall is None else min(RETRY_WALL_SECONDS * scale, wall)
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            done = subprocess.run(["gh", *args], capture_output=True, text=True, input=input, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Refused(f"gh {' '.join(args[:2])} did not answer within {timeout:.0f} seconds") from None
        if done.returncode == 0:
            return done.stdout
        if args[:1] == ["api"] and "--include" in args:
            status = STATUS_LINE.match(done.stdout)
            if status and status.group(1) == "304":
                return done.stdout
        hint = rate_limit_hint(done.stdout, done.stderr) if args[:1] == ["api"] else None
        message = f"gh {' '.join(args[:2])} failed: {done.stderr.strip()[:300]}"
        if hint is None:
            raise Refused(message)
        delay = max(RETRY_BASE_SECONDS * RETRY_FACTOR ** (attempt - 1), hint) * scale
        delay += delay * RETRY_JITTER * jitter()
        waited = monotonic() - started
        if attempt == RETRY_ATTEMPTS or waited + delay > limit:
            raise Refused(f"{message} (GitHub is rate limiting this login; gave up after {attempt} attempts over {waited:.0f} seconds, so wait for the limit to reset and run it again)")
        sleep(delay)
    raise AssertionError("unreachable")


SHARED_PATH = re.compile(r"\Arepos/[^/?]+/[^/?]+(?:/(?:pulls|issues)\?[^/]*)?\Z")
WRITE_FLAGS = ("-X", "--method", "--input")


def writes(args: list[str]) -> bool:
    return args[:1] != ["api"] or any(flag in args for flag in WRITE_FLAGS) or any("mutation" in part for part in args)


def shared_key(args: list[str]) -> tuple[str, ...] | None:
    if args[:2] == ["api", "--include"] and SHARED_PATH.match(args[-1]):
        return ("include", args[-1])
    return tuple(args) if args[:2] == ["api", "user"] and not writes(args) else None


class SharedReads:
    """Within one batch of commands the signed-in login and a repository's list endpoints are asked of GitHub once, and any write clears what was read."""

    def __init__(self, run: Runner) -> None:
        self.run = run
        self.held: dict[tuple[str, ...], str] = {}

    def __call__(self, args: list[str], input: str | None = None, **options: object) -> str:
        if writes(args):
            self.held.clear()
        key = shared_key(args) if input is None and not options else None
        if key is None:
            return self.run(args, input, **options)
        if key not in self.held:
            self.held[key] = self.run(args, input, **options)
        return self.held[key]


TOKEN_SHAPES = re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|(?:bearer|token)\s+\S+", re.IGNORECASE)
INVALID_MARKERS = ("bad credentials", "401", "invalid", "expired")
MISSING_MARKERS = ("gh auth login", "not logged in", "no token", "not authenticated", "authentication required")
CREDENTIAL_FIX = "sign in to GitHub for this machine in the Pal app"
GIT_HOST = "github.com"


def scrub(text: str) -> str:
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return TOKEN_SHAPES.sub("[removed]", first)[:200]


def credential_state(run: Runner) -> tuple[str, str | None]:
    try:
        run(["api", "user", "--jq", ".login"])
    except Refused as err:
        raw = str(err).lower()
        if any(marker in raw for marker in INVALID_MARKERS):
            return "sign_in_expired", f"GitHub sign-in expired or revoked: {CREDENTIAL_FIX}."
        if any(marker in raw for marker in MISSING_MARKERS):
            return "not_signed_in", f"GitHub is not signed in for this machine: {CREDENTIAL_FIX}."
        return "unreachable", f"cannot reach GitHub: {scrub(str(err).partition('failed:')[2] or str(err)) or 'no answer'}"
    return "signed_in", None


def credential_problem(run: Runner) -> str | None:
    return credential_state(run)[1]


def fix_git_protocol(run: Runner) -> str | None:
    try:
        current = run(["config", "get", "git_protocol", "-h", GIT_HOST]).strip()
    except Refused:
        return None
    if current in ("", "https"):
        return None
    try:
        run(["config", "set", "-h", GIT_HOST, "git_protocol", "https"])
    except Refused as err:
        raise Refused(f"gh git protocol for {GIT_HOST} is {scrub(current)} and could not be set to https: {scrub(str(err).partition('failed:')[2])}; "
                      f"run gh config set -h {GIT_HOST} git_protocol https") from None
    return f"{scrub(current)} -> https"


def included_response(text: str) -> tuple[int, dict[str, str], str]:
    normal = text.replace("\r\n", "\n")
    if not normal.startswith("HTTP/"):
        return 200, {}, text
    header_text, _, body = normal.partition("\n\n")
    lines = header_text.splitlines()
    match = STATUS_LINE.match(lines[0] if lines else "")
    if match is None:
        return 200, {}, body
    headers = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().lower()] = value.strip()
    return int(match.group(1)), headers, body


def has_next_page(link: str | None) -> bool:
    return bool(link) and any(re.search(r'rel="?next"?', part) for part in str(link).split(","))


def next_page_query(link: str | None) -> str | None:
    following = next((part for part in str(link or "").split(",") if has_next_page(part)), "")
    target = re.search(r"<([^>]*)>", following)
    return urllib.parse.urlsplit(target.group(1)).query if target else None


class EtagCache:
    def __init__(self, home: Path, bot: str) -> None:
        if not NAME.match(bot):
            raise Refused(f"bot {bot!r} is not a profile name")
        self.directory = home / "etag" / bot

    def path(self, endpoint: str) -> Path:
        return self.directory / f"{hashlib.sha256(endpoint.encode()).hexdigest()}.json"

    def read(self, endpoint: str) -> dict | None:
        try:
            data = json.loads(self.path(endpoint).read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("endpoint") == endpoint else None

    def write(self, endpoint: str, etag: str, body: str, more: bool) -> None:
        self.directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.directory.chmod(0o700)
        path = self.path(endpoint)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps({"endpoint": endpoint, "etag": etag, "body": body, "more": more}))
        tmp.replace(path)


class Gh:
    def __init__(self, home: Path, bot: str, repo: str, run: Runner) -> None:
        self.repo, self.run = repo, run
        self.etags = EtagCache(home, bot)

    def page(self, path: str) -> tuple[str, bool]:
        endpoint = f"GET {path}"
        cached = self.etags.read(endpoint)
        args = ["api", "--include"]
        if cached and cached.get("etag"):
            args += ["-H", f"If-None-Match: {cached['etag']}"]
        status, headers, body = included_response(self.run([*args, path]))
        if status == 304:
            if cached and isinstance(cached.get("body"), str):
                return cached["body"], bool(cached.get("more"))
            raise Refused(f"gh api failed: HTTP 304 without a cached body for {path}")
        if not 200 <= status < 300:
            raise Refused(f"gh api failed: HTTP {status}")
        more = has_next_page(headers.get("link"))
        if headers.get("etag"):
            self.etags.write(endpoint, headers["etag"], body, more)
        return body, more

    def json(self, path: str) -> dict:
        data = json.loads(self.page(path)[0])
        if not isinstance(data, dict):
            raise Refused(f"gh api returned no object for {path}")
        return data

    def pages(self, path: str, params: dict[str, str] | None = None, key: str | None = None, done: Callable[[list[dict]], bool] | None = None, newest: int | None = None) -> list[dict]:
        items: list[dict] = []
        for number in range(1, (newest or PAGE_LIMIT) + 1):
            query = urllib.parse.urlencode({**(params or {}), "per_page": str(PAGE_SIZE), "page": str(number)})
            body, more = self.page(f"{path}?{query}")
            data = json.loads(body)
            rows = data.get(key) if key and isinstance(data, dict) else data
            if not isinstance(rows, list):
                raise Refused(f"gh api returned no list for {path}")
            items.extend(row for row in rows if isinstance(row, dict))
            if not more or not rows or (done and done(items)):
                return items
        if newest:
            return items
        raise Refused(f"more than {PAGE_LIMIT * PAGE_SIZE} items at {path}")

    def pull(self, number: int) -> dict:
        return self.json(f"repos/{self.repo}/pulls/{int(number)}")

    def pull_files(self, number: int) -> list[str]:
        rows = self.pages(f"repos/{self.repo}/pulls/{int(number)}/files")
        return [str(row[key]) for row in rows for key in ("filename", "previous_filename") if row.get(key)]

    def pull_file_rows(self, number: int) -> list[dict]:
        return self.pages(f"repos/{self.repo}/pulls/{int(number)}/files")

    def commit(self, sha: str) -> dict:
        return self.json(f"repos/{self.repo}/commits/{sha}")

    def branch_tips(self, prefix: str) -> list[tuple[str, str, str]]:
        owner, _, name = self.repo.partition("/")
        found: list[tuple[str, str, str]] = []
        after: str | None = None
        for _page in range(PAGE_LIMIT):
            args = ["api", "graphql", "-f", f"query={BRANCH_TIPS_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}", "-f", f"prefix=refs/heads/{prefix}"]
            try:
                refs = json.loads(self.run([*args, *(["-f", f"after={after}"] if after else [])]))["data"]["repository"]["refs"]
                for node in refs["nodes"]:
                    target = node.get("target") or {}
                    found.append((f"{prefix}{node['name']}", str(target.get("oid") or ""), str(target.get("committedDate") or "")))
                more, after = bool(refs["pageInfo"]["hasNextPage"]), refs["pageInfo"]["endCursor"]
            except (ValueError, KeyError, TypeError, AttributeError):
                raise Refused(f"GitHub listed no readable branches under {prefix}") from None
            if not more:
                return found
        raise Refused(f"more than {PAGE_LIMIT * PAGE_SIZE} branches under {prefix}")

    def merge_base(self, base: str, head: str) -> str:
        return str((self.json(f"repos/{self.repo}/compare/{base}...{head}").get("merge_base_commit") or {}).get("sha") or "")

    def compare_status(self, base: str, head: str) -> str:
        return str(self.json(f"repos/{self.repo}/compare/{base}...{head}?per_page=1").get("status") or "")

    def update_branch(self, number: int, head: str) -> None:
        self.run(["api", "-X", "PUT", f"repos/{self.repo}/pulls/{int(number)}/update-branch", "-f", f"expected_head_sha={head}"])

    def mark_ready(self, node_id: str) -> None:
        text = self.run(["api", "graphql", "-f", f"query={READY_MUTATION}", "-f", f"id={node_id}"])
        try:
            draft = json.loads(text)["data"]["markPullRequestReadyForReview"]["pullRequest"]["isDraft"]
        except (ValueError, KeyError, TypeError):
            raise Refused("GitHub did not confirm the pull request was marked ready for review") from None
        if draft is not False:
            raise Refused("GitHub still reports the pull request as a draft after the ready request")

    def revert_pull(self, node_id: str) -> int:
        text = self.run(["api", "graphql", "-f", f"query={REVERT_MUTATION}", "-f", f"id={node_id}"])
        try:
            number = json.loads(text)["data"]["revertPullRequest"]["revertPullRequest"]["number"]
        except (ValueError, KeyError, TypeError):
            raise Refused("GitHub did not confirm the revert pull request") from None
        if not isinstance(number, int) or number < 1:
            raise Refused("GitHub did not confirm the revert pull request")
        return number

    def set_pull_body(self, number: int, body: str) -> None:
        self.run(["api", "-X", "PATCH", f"repos/{self.repo}/pulls/{int(number)}", "-f", f"body={body}"])

    def comment(self, number: int, body: str) -> None:
        self.run(["api", "-X", "POST", f"repos/{self.repo}/issues/{int(number)}/comments", "--input", "-"], input=json.dumps({"body": body}))

    def create_draft(self, branch: str, base: str, title: str, body: str) -> int:
        answer = self.run(["api", "-X", "POST", f"repos/{self.repo}/pulls", "--input", "-"],
                          input=json.dumps({"head": branch, "base": base, "title": title, "body": body, "draft": True}))
        try:
            return int(json.loads(answer)["number"])
        except (ValueError, TypeError, KeyError):
            raise Refused("GitHub did not confirm the pull request") from None

    def add_label(self, number: int, label: str) -> None:
        self.run(["api", "-X", "POST", f"repos/{self.repo}/issues/{int(number)}/labels", "-f", f"labels[]={label}"])

    def rerun_failed_jobs(self, run_id: int) -> None:
        self.run(["api", "-X", "POST", f"repos/{self.repo}/actions/runs/{int(run_id)}/rerun-failed-jobs"])

    def compare_files(self, base: str, head: str) -> list[dict]:
        rows = self.json(f"repos/{self.repo}/compare/{base}...{head}").get("files")
        if not isinstance(rows, list):
            raise Refused(f"GitHub listed no files between {base[:12]} and {head[:12]}")
        return [row for row in rows if isinstance(row, dict)]

    def open_pulls(self) -> list[dict]:
        return sorted(self.pages(f"repos/{self.repo}/pulls", {"state": "open"}), key=lambda p: int(p["number"]))

    def reviews(self, number: int) -> list[dict]:
        return self.pages(f"repos/{self.repo}/pulls/{int(number)}/reviews")

    def review_comments(self, number: int) -> list[dict]:
        return self.pages(f"repos/{self.repo}/pulls/{int(number)}/comments")

    def review_threads(self, number: int) -> list[dict]:
        owner, _, name = self.repo.partition("/")
        threads: list[dict] = []
        after = ""
        for _ in range(PAGE_LIMIT):
            args = ["api", "graphql", "-f", f"query={THREADS_QUERY}", "-F", f"owner={owner}", "-F", f"name={name}", "-F", f"number={int(number)}", *(["-F", f"after={after}"] if after else [])]
            try:
                page = json.loads(self.run(args))["data"]["repository"]["pullRequest"]["reviewThreads"]
                nodes, more, after = page["nodes"], bool(page["pageInfo"]["hasNextPage"]), str(page["pageInfo"].get("endCursor") or "")
            except (ValueError, KeyError, TypeError):
                raise Refused(f"GitHub did not answer the review threads of #{int(number)} in the expected shape") from None
            threads.extend(node for node in nodes if isinstance(node, dict))
            if not more or not after:
                return threads
        raise Refused(f"more than {PAGE_LIMIT * PAGE_SIZE} review threads on #{int(number)}")

    def check_runs(self, head: str) -> list[dict]:
        return self.pages(f"repos/{self.repo}/commits/{head}/check-runs", key="check_runs")

    def annotations(self, run_id: int) -> list[dict]:
        return self.pages(f"repos/{self.repo}/check-runs/{int(run_id)}/annotations")

    def job_log(self, job_id: int, limit: int, seconds: float) -> str:
        return self.run(["api", f"repos/{self.repo}/actions/jobs/{int(job_id)}/logs"], timeout=seconds, wall=seconds)[-limit:]

    def statuses(self, head: str) -> list[dict]:
        newest_first = self.pages(f"repos/{self.repo}/commits/{head}/statuses")
        latest: dict[str, dict] = {}
        for status in newest_first:
            latest.setdefault(str(status.get("context") or ""), status)
        return list(latest.values())

    def head_pulls(self, head: str) -> list[dict]:
        return self.pages(f"repos/{self.repo}/commits/{head}/pulls")

    def branch_pulls(self, owner: str, branch: str) -> list[dict]:
        return self.pages(f"repos/{self.repo}/pulls", {"state": "all", "head": f"{owner}:{branch}"})

    def timeline(self, number: int) -> list[dict]:
        return self.pages(f"repos/{self.repo}/issues/{int(number)}/timeline")

    def check_suites(self, head: str) -> list[dict]:
        return self.pages(f"repos/{self.repo}/commits/{head}/check-suites", key="check_suites")

    def pulls_newest_first(self, done: Callable[[list[dict]], bool]) -> list[dict]:
        return self.pages(f"repos/{self.repo}/pulls", {"state": "all", "sort": "created", "direction": "desc"}, done=done)

    def head_runs(self, head: str) -> list[dict]:
        return self.pages(f"repos/{self.repo}/actions/runs", {"head_sha": head}, key="workflow_runs")

    def file_text(self, path: str, ref: str) -> str | None:
        query = urllib.parse.urlencode({"ref": ref})
        try:
            data = self.json(f"repos/{self.repo}/contents/{urllib.parse.quote(path)}?{query}")
        except Refused as err:
            if "HTTP 404" in str(err):
                return None
            raise
        try:
            return base64.b64decode(str(data.get("content") or "")).decode()
        except (binascii.Error, UnicodeDecodeError):
            raise Refused(f"{path} on {ref} is not text") from None

    def workflows_tree(self, ref: str) -> str | None:
        query = urllib.parse.urlencode({"ref": ref})
        try:
            data = json.loads(self.page(f"repos/{self.repo}/contents/.github?{query}")[0])
        except Refused as err:
            if "HTTP 404" in str(err):
                return None
            raise
        if not isinstance(data, list):
            raise Refused(f"gh api returned no list for .github on {ref}")
        for entry in data:
            if isinstance(entry, dict) and entry.get("name") == "workflows" and entry.get("type") == "dir" and entry.get("sha"):
                return str(entry["sha"])
        return None

    def default_branch(self) -> str:
        return str(self.json(f"repos/{self.repo}").get("default_branch") or "")


def stamp_of(text: object) -> float | None:
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=moment.tzinfo or UTC).timestamp()
