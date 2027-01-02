from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from faker_kit_acp import Job
from faker_kit_gh import Gh, Refused, scrub
from faker_kit_guard.t3code import SECRET_SHAPES
from faker_kit_reports import clean_note, clean_summary

KIT_OWNED = True

GIT_SECONDS = 600
REF = "refs/faker-kit/unit"
LABEL = "faker-kit"
TITLE = re.compile(r"^[ \t*#]*Title:[ \t*]*(\S.*?)[ \t*]*$", re.M)
SUMMARY = re.compile(r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*)?Closing summary\b", re.M | re.I)
TITLE_CHARS = 200


class PublishError(Exception):
    pass


@dataclass(frozen=True)
class Words:
    title: str
    body: str
    summary: str


def words_of(text: str) -> Words:
    said = clean_summary(text)
    split = SUMMARY.search(said)
    head, summary = (said[:split.start()], said[split.start():].strip()) if split else (said, "")
    titled = TITLE.search(head)
    body = head.replace(titled.group(0), "", 1) if titled else head
    return Words(titled.group(1)[:TITLE_CHARS] if titled else "", body.strip(), summary or f"Closing summary: the agent ended without one. Its last message:\n\n{said or '(none)'}")


def git(path: Path, args: list[str], text: str | None = None, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", "-C", str(path), *args], input=text, capture_output=True, text=True, errors="replace", timeout=GIT_SECONDS,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})})
    if done.returncode:
        raise PublishError(f"git {args[0]} failed: {scrub(' '.join(done.stderr.split()))[-200:]}")
    return done.stdout


def sandboxed(job: Job, args: list[str], out: Path) -> None:
    with out.open("wb") as held:
        done = subprocess.run([*job.sandbox, *args], cwd=job.tree, env=job.env, stdin=subprocess.DEVNULL, stdout=held, stderr=subprocess.PIPE, timeout=GIT_SECONDS)
    if done.returncode:
        raise PublishError(f"the unit's commits could not be read: {scrub(' '.join(done.stderr.decode(errors='replace').split()))[-200:]}")


def commits_of(job: Job) -> str | None:
    folder = Path(job.folder)
    sandboxed(job, ["git", "rev-parse", "HEAD"], folder / "head")
    if (folder / "head").read_text().strip() == job.base:
        return None
    sandboxed(job, ["git", "bundle", "create", "--quiet", "-", f"{job.base}..HEAD"], folder / "unit.bundle")
    git(job.trusted, ["-c", "fetch.fsckObjects=true", "fetch", "--quiet", str(folder / "unit.bundle"), f"+HEAD:{REF}"])
    head = git(job.trusted, ["rev-parse", REF]).strip()
    if git(job.trusted, ["merge-base", job.base, head]).strip() != job.base:
        raise PublishError("the unit's commits do not build on the commit it started from")
    if not git(job.trusted, ["diff", "--name-only", job.base, head]).strip():
        return None
    added = "\n".join(line for line in git(job.trusted, ["log", "--format=%B", "-p", "-m", f"{job.base}..{head}"]).splitlines() if not line.startswith("-"))
    if SECRET_SHAPES.search(added):
        raise PublishError("a commit of the unit seems to hold a secret, so nothing was pushed")
    return head


def with_trailers(job: Job, head: str) -> str:
    renamed: dict[str, str] = {}
    for sha in git(job.trusted, ["rev-list", "--reverse", "--topo-order", f"{job.base}..{head}"]).split():
        name, email, date, committer, committer_email, tree, parents, message = git(job.trusted, ["show", "-s", "--format=%an%x00%ae%x00%aI%x00%cn%x00%ce%x00%T%x00%P%x00%B", sha]).split("\0", 7)
        missing = [trailer for trailer in job.trailers if f"co-authored-by: {trailer}".lower() not in message.lower()]
        moved = [renamed.get(parent, parent) for parent in parents.split()]
        if not missing and moved == parents.split():
            continue
        flags = [flag for trailer in missing for flag in ("--trailer", f"Co-authored-by: {trailer}")]
        full = git(job.trusted, ["interpret-trailers", *flags], message.strip() + "\n") if flags else message
        held = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_NAME": committer, "GIT_COMMITTER_EMAIL": committer_email}
        renamed[sha] = git(job.trusted, ["commit-tree", tree, *(part for parent in moved for part in ("-p", parent))], full, held).strip()
    return renamed.get(head, head)


def publish(job: Job, said: str, gh: Gh, stop: Callable[[], str | None]) -> tuple[int, Words]:
    words = words_of(said)
    head = commits_of(job)
    if head is None:
        last = clean_note(said)[-200:]
        raise PublishError("the agent ended without a commit, so there is no pull request" + (f"; its last words: {last}" if last else ""))
    head = with_trailers(job, head)
    title = words.title or git(job.trusted, ["log", "-1", "--format=%s", head]).strip()[:TITLE_CHARS]
    if job.branch == job.default_branch:
        raise PublishError("the unit's branch is the default branch, so nothing was pushed")
    reason = stop()
    if reason:
        raise PublishError(f"{reason}; nothing was pushed")
    git(job.trusted, ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "push", "--quiet", "origin", f"{head}:refs/heads/{job.branch}"])
    footer = f"Opened by the faker-kit bot {job.bot} from a local {job.agent} session.\nLabel: {LABEL}"
    try:
        number = gh.create_draft(job.branch, job.default_branch, title, "\n\n".join(part for part in (f"Unit: {job.unit}", words.body, footer) if part))
    except Refused:
        opened = gh.branch_pulls(job.repo.split("/")[0], job.branch)
        if not opened:
            raise
        number = int(opened[0]["number"])
    gh.add_label(number, LABEL)
    gh.comment(number, words.summary)
    return number, words
