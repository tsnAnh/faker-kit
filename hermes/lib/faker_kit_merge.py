from __future__ import annotations

import contextlib
import fcntl
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from faker_kit_gh import scrub
from faker_kit_kanban import Card

MERGE_METHOD = "squash"
REVIEW_WORKFLOW = ".github/workflows/claude-review.yml"
KIT_CHECKS_WORKFLOW = ".github/workflows/faker-kit-checks.yml"
NOT_CI_WORKFLOWS = (REVIEW_WORKFLOW, KIT_CHECKS_WORKFLOW)
WORKFLOW_FOLDER = ".github/workflows/"
BASE_CHANGE_EVENTS = ("base_ref_changed", "automatic_base_change_succeeded", "automatic_base_change_failed")
PASSING_CONCLUSIONS = ("success", "neutral", "skipped")
CI_UNSTARTED_SECONDS = 30 * 60
CI_STARTUP_SECONDS = 15
CI_STUCK_KINDS = ("billing_blocked", "never_started", "queued_over_threshold")
STARTUP_FAILURE = re.compile(r"not started because|payments? (?:have )?failed|spending limit|billing", re.I)
QUOTE_CHARS = 160
FORMAL_REVIEWS = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
IGNORED_STATUS = "security-review"
TOKEN_CHARS = 40
UNIT_LINE = re.compile(r"\AUnit: ([a-z0-9][a-z0-9-]{0,63})[ \t]*\r?(?:\n|\Z)")
PR_LABEL = "faker-kit"
PR_LABEL_COLOR = "0e8a16"
PR_LABEL_DESCRIPTION = "Opened by a faker-kit bot session; autonomous bots act only on pull requests with this label"


@dataclass(frozen=True)
class CiState:
    kind: str
    detail: str = ""

    @property
    def stuck(self) -> bool:
        return self.kind in CI_STUCK_KINDS

    @property
    def text(self) -> str:
        return f"CI {self.kind.replace('_', ' ')}" + (f": {self.detail}" if self.detail else "")


@dataclass(frozen=True)
class Evidence:
    check_runs: list[dict]
    statuses: list[dict]
    reviews: list[dict]
    head_pulls: list[dict] | None = field(default=None)
    head_runs: list[dict] | None = field(default=None)
    head_ref: str = ""
    branch_pulls: list[dict] | None = field(default=None)
    timeline: list[dict] | None = field(default=None)
    opened: str = ""
    workflows_match: bool = False
    ci: CiState | None = None


@dataclass(frozen=True)
class Verdict:
    action: str
    message: str
    bypassed: tuple[str, ...] = ()
    pending: bool = False


def from_fork(pull: dict, repo: str) -> bool:
    return str(((pull.get("head") or {}).get("repo") or {}).get("full_name") or "").lower() != repo.lower()


def label_state(pull: dict) -> str:
    labels = pull.get("labels")
    if not isinstance(labels, list) or not all(isinstance(label, dict) and isinstance(label.get("name"), str) for label in labels):
        return "unreadable"
    return "labeled" if any(label["name"].lower() == PR_LABEL for label in labels) else "unlabeled"


def unlabeled_text(state: str) -> str:
    base = f"not labeled {PR_LABEL}; autonomous bots leave it alone, only the owner merges it"
    return base + ("; its labels were unreadable" if state == "unreadable" else "")


def label_refusal(pull: dict, owner_approved: bool) -> str | None:
    state = label_state(pull)
    if owner_approved or state == "labeled":
        return None
    return f"{unlabeled_text(state)}; it is not a bot session's pull request (an owner-requested merge uses --owner-approved)"


def unit_of(pull: dict) -> str | None:
    found = UNIT_LINE.match(str(pull.get("body") or ""))
    return found.group(1) if found else None


def card_refusal(pull: dict, unit: str | None, ambiguous: str | None, card: Card | None, bot: str, owner_approved: bool, cutover: bool, board_external: bool, read_error: str | None,
                 bound_pr: str | None) -> str | None:
    if owner_approved or not cutover:
        return None
    number = pull.get("number")
    if read_error:
        return f"#{number} cannot be checked against its Kanban card: {read_error.removesuffix('; nothing was changed')}; nothing was merged"
    if not board_external:
        return f"#{number}: Kanban board default is not an external board, so no unit card can own it; nothing was merged, and the owner merges it with --owner-approved"
    if ambiguous:
        return f"#{number} has no `Unit: <id>` first line in its body and {ambiguous}, so no one unit card owns it; the owner merges it with --owner-approved"
    if unit is None:
        return (f"#{number} has no `Unit: <id>` first line in its body, and no unit card records it; add the line and run `faker-kit loop unit <id> --pr {number}`, "
                "or the owner merges it with --owner-approved")
    if card is None:
        return f"#{number} has no unit card for {unit}; create it with `faker-kit loop unit {unit} --pr {number}`, or the owner merges it with --owner-approved"
    if card.status == "done" or card.archived:
        return f"#{number}: unit card {card.id} for {unit} is already {'archived' if card.archived else 'done'}, so it does not own this pull request; the owner merges it with --owner-approved"
    if card.assignee != bot:
        return f"#{number}: unit card {card.id} for {unit} belongs to {token(card.assignee or 'nobody')}, not {bot}; the card's owner merges it, or the owner with --owner-approved"
    url = str(pull.get("html_url") or "")
    if bound_pr is not None and bound_pr != url:
        return f"#{number}: unit card {card.id} for {unit} is bound to another pull request ({scrub(bound_pr)}); a card holds one pull request, so create a new unit with `faker-kit loop unit`"
    return None


def token(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_./\[\]-]", "?", text)[:TOKEN_CHARS]


def login(review: dict) -> str:
    return str((review.get("user") or {}).get("login") or "").lower()


def is_bot(review: dict) -> bool:
    return (review.get("user") or {}).get("type") == "Bot"


def workflow_path(run: dict) -> str:
    return str(run.get("path") or "").split("@")[0]


def instant(text: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def from_repo(run: dict, repo: str) -> bool:
    return str((run.get("head_repository") or {}).get("full_name") or "").lower() == repo.lower()


def run_for_pull(run: dict, pr: int, default: str, ref: str, repo: str, opened: str) -> bool:
    attached = run.get("pull_requests")
    pulls = attached if isinstance(attached, list) else []
    pinned = any(isinstance(p, dict) and p.get("number") == pr and (p.get("base") or {}).get("ref") == default for p in pulls)
    started, created = instant(run.get("created_at")), instant(opened)
    return (bool(ref) and run.get("head_branch") == ref and pinned and from_repo(run, repo)
            and started is not None and created is not None and started >= created)


def ci_run_counts(run: dict, head: str, repo: str, pr: int, default: str, ref: str, opened: str, workflows_match: bool) -> bool:
    event = run.get("event")
    return (isinstance(run.get("check_suite_id"), int) and run.get("head_sha") == head
            and str((run.get("repository") or {}).get("full_name") or "").lower() == repo.lower()
            and workflow_path(run).startswith(WORKFLOW_FOLDER) and workflow_path(run) not in NOT_CI_WORKFLOWS
            and from_repo(run, repo)
            and ((event == "push" and workflows_match) or (event == "pull_request" and run_for_pull(run, pr, default, ref, repo, opened))))


def ci_suites(head_runs: list[dict], head: str, repo: str, pr: int, default: str, ref: str, opened: str, workflows_match: bool) -> set[int]:
    return {run["check_suite_id"] for run in head_runs if ci_run_counts(run, head, repo, pr, default, ref, opened, workflows_match)}


def ci_missing(check_runs: list[dict], head_runs: list[dict] | None, head: str, repo: str, pr: int, default: str, ref: str, opened: str, workflows_match: bool) -> str | None:
    if head_runs is None:
        return "the workflow runs on this head could not be read"
    suites = ci_suites(head_runs, head, repo, pr, default, ref, opened, workflows_match)
    if any((run.get("check_suite") or {}).get("id") in suites and run.get("status") == "completed"
           and str(run.get("conclusion") or "").lower() == "success" for run in check_runs):
        return None
    hint = "" if workflows_match else f"; the branch's workflows differ from {default}; rebase onto {default}"
    return (f"no check run of a push or pull_request run of a CI workflow from this branch of {repo}, started after #{pr} opened against {default}, succeeded on the head "
            f"({REVIEW_WORKFLOW} and {KIT_CHECKS_WORKFLOW} do not count); "
            "the repository needs GitHub Actions CI that builds and tests every pull request; when the owner asks for this merge anyway: faker-kit merge --pr "
            + str(pr) + " --owner-approved, only on the owner's own request" + hint)


def review_suites(head_runs: list[dict]) -> set[int]:
    return {run["check_suite_id"] for run in head_runs if isinstance(run.get("check_suite_id"), int) and workflow_path(run) == REVIEW_WORKFLOW}


def review_run_ids(head_runs: list[dict]) -> set[int]:
    return {run["id"] for run in head_runs if isinstance(run.get("id"), int) and workflow_path(run) == REVIEW_WORKFLOW}


def status_run_id(status: dict, repo: str) -> int | None:
    found = run_url(repo).match(str(status.get("target_url") or ""))
    return int(found.group(1)) if found else None


def run_url(repo: str) -> re.Pattern[str]:
    return re.compile(rf"\Ahttps://github\.com/{re.escape(repo)}/actions/runs/([0-9]+)(?:[/?#].*)?\Z", re.I)


def gated_checks(check_runs: list[dict], statuses: list[dict], head_runs: list[dict], repo: str) -> tuple[list[dict], list[dict]]:
    suites, run_ids = review_suites(head_runs), review_run_ids(head_runs)
    kept_runs = [run for run in check_runs if (run.get("check_suite") or {}).get("id") not in suites]
    kept_statuses = [s for s in statuses if s.get("context") != IGNORED_STATUS and status_run_id(s, repo) not in run_ids]
    return kept_runs, kept_statuses


def check_findings(check_runs: list[dict], statuses: list[dict], head_runs: list[dict], head: str, repo: str, pr: int, default: str, ref: str, opened: str,
                   workflows_match: bool) -> tuple[list[str], int, int]:
    counted_runs, counted_statuses = gated_checks(check_runs, statuses, head_runs, repo)
    names: list[str] = []
    failed = pending = 0
    for run in counted_runs:
        if run.get("status") != "completed":
            pending += 1
            names.append(f"pending check {token(str(run.get('name') or '?'))}")
        elif str(run.get("conclusion") or "").lower() not in PASSING_CONCLUSIONS:
            failed += 1
            names.append(f"failed check {token(str(run.get('name') or '?'))}")
    for status in counted_statuses:
        state = str(status.get("state") or "").lower()
        if state == "pending":
            pending += 1
            names.append(f"pending status {token(str(status.get('context') or '?'))}")
        elif state != "success":
            failed += 1
            names.append(f"failed status {token(str(status.get('context') or '?'))}")
    if not counted_runs and not counted_statuses:
        names.append("no CI: GitHub reports no checks on the head")
    elif ci_missing(counted_runs, head_runs, head, repo, pr, default, ref, opened, workflows_match):
        names.append("no CI: no passing check run of a push or pull_request run of a CI workflow on the head")
    return names, failed, pending


def checks_problem(check_runs: list[dict], statuses: list[dict], head_runs: list[dict] | None, head: str, repo: str, pr: int, default: str, ref: str, opened: str, workflows_match: bool) -> str | None:
    if head_runs is None:
        return "the workflow runs on this head could not be read"
    counted_runs, counted_statuses = gated_checks(check_runs, statuses, head_runs, repo)
    _, failed, pending = check_findings(check_runs, statuses, head_runs, head, repo, pr, default, ref, opened, workflows_match)
    if not counted_runs and not counted_statuses:
        return ("GitHub reports no checks on the head; the repository needs GitHub Actions CI that builds and tests every pull request; "
                f"when the owner asks for this merge anyway: faker-kit merge --pr {pr} --owner-approved, only on the owner's own request")
    if failed or pending:
        return f"checks have not all passed ({failed} failed, {pending} pending)"
    return ci_missing(counted_runs, head_runs, head, repo, pr, default, ref, opened, workflows_match)


def age_seconds(stamp: object, now: float) -> float | None:
    moment = instant(stamp)
    return None if moment is None else now - moment.timestamp()


def startup_candidates(runs: list[dict]) -> list[dict]:
    found = []
    for run in runs:
        started, ended = instant(run.get("started_at")), instant(run.get("completed_at"))
        fast = started is not None and ended is not None and (ended - started).total_seconds() <= CI_STARTUP_SECONDS
        failed = run.get("status") == "completed" and str(run.get("conclusion") or "").lower() not in PASSING_CONCLUSIONS
        if fast and failed and (run.get("output") or {}).get("annotations_count") and isinstance(run.get("id"), int):
            found.append(run)
    return found


def startup_quote(notes: list[dict]) -> str | None:
    for note in notes:
        text = " ".join(str(note.get("message") or "").split())
        if STARTUP_FAILURE.search(text):
            return f'"{re.sub(r"[^ -~]", "?", text)[:QUOTE_CHARS]}"'
    return None


def classify_ci(runs: list[dict], statuses: list[dict], quotes: dict[int, str], pushed_at: object, now: float) -> CiState:
    failed = [r for r in runs if r.get("status") == "completed" and str(r.get("conclusion") or "").lower() not in PASSING_CONCLUSIONS]
    failed_statuses = [s for s in statuses if str(s.get("state") or "").lower() not in ("success", "pending")]
    real = [r for r in failed if r.get("id") not in quotes]
    if real or failed_statuses:
        return CiState("failed")
    if failed:
        return CiState("billing_blocked", quotes[failed[0]["id"]])
    unfinished = [r for r in runs if r.get("status") != "completed"]
    ages = [a for a in (age_seconds(r.get("started_at") or r.get("created_at"), now) for r in unfinished) if a is not None]
    if ages and max(ages) > CI_UNSTARTED_SECONDS:
        oldest = int(max(ages))
        waited = f"{oldest // 3600} h" if oldest >= 3600 else f"{oldest // 60} min"
        return CiState("queued_over_threshold", f"queued {waited}: runner offline or billing")
    if unfinished or any(str(s.get("state") or "").lower() == "pending" for s in statuses):
        return CiState("pending")
    if not runs and not statuses:
        silent = age_seconds(pushed_at, now)
        if silent is not None and silent > CI_UNSTARTED_SECONDS:
            return CiState("never_started", f"no check run {int(silent // 60)} min after the push")
        return CiState("pending")
    return CiState("passed")


def head_problem(pulls: list[dict] | None, pr: int, head: str) -> str | None:
    if pulls is None:
        return "the pull requests on this head could not be read"
    others = sorted(int(p["number"]) for p in pulls
                    if isinstance(p.get("number"), int) and p["number"] != pr and p.get("state") == "open" and (p.get("head") or {}).get("sha") == head)
    if others:
        return f"another open pull request (#{others[0]}) has the same head, so its runs could stand in for #{pr}'s; close it or push a new commit"
    return None


def base_problem(pulls: list[dict] | None, timeline: list[dict] | None, pr: int, default: str) -> str | None:
    if pulls is None or timeline is None:
        return "the pull requests from this branch and this pull request's timeline could not be read"
    if not any(p.get("number") == pr and (p.get("base") or {}).get("ref") == default for p in pulls):
        return f"the pull requests from this branch do not include #{pr} against {default}, so the branch query did not match"
    for pull in sorted(pulls, key=lambda p: int(p["number"]) if isinstance(p.get("number"), int) else 0):
        base = str((pull.get("base") or {}).get("ref") or "")
        if base != default:
            return f"pull request #{pull.get('number')} from this branch targets {token(base)}, not {default}; a run from it could carry another base's workflows; the owner merges it"
    if any(event.get("event") in BASE_CHANGE_EVENTS for event in timeline):
        return f"the base of #{pr} was changed after it was opened, so earlier runs may have used another base's workflows; open a fresh pull request"
    return None


def requested_changes(reviews: list[dict]) -> int:
    latest: dict[str, str] = {}
    for review in reviews:
        if not is_bot(review) and review.get("state") in FORMAL_REVIEWS:
            latest[login(review)] = str(review.get("state"))
    return sum(state == "CHANGES_REQUESTED" for state in latest.values())


def decide(pr: int, head: str, evidence: Evidence, repo: str, default: str, owner_approved: bool = False) -> Verdict:
    ref = evidence.head_ref
    bypassed: tuple[str, ...] = ()
    only_pending = False
    problem = base_problem(evidence.branch_pulls, evidence.timeline, pr, default)
    if not problem and evidence.head_runs is None:
        problem = "the workflow runs on this head could not be read"
    stuck = evidence.ci if evidence.ci is not None and evidence.ci.stuck else None
    if not problem and owner_approved and evidence.head_runs is not None:
        bypassed = (stuck.text,) if stuck else ()
        bypassed += tuple(check_findings(evidence.check_runs, evidence.statuses, evidence.head_runs, head, repo, pr, default, ref, evidence.opened, evidence.workflows_match)[0])
    elif not problem and stuck:
        problem = stuck.text
    elif not problem:
        problem = checks_problem(evidence.check_runs, evidence.statuses, evidence.head_runs, head, repo, pr, default, ref, evidence.opened, evidence.workflows_match)
        if problem and evidence.head_runs is not None:
            _, failed, pending = check_findings(evidence.check_runs, evidence.statuses, evidence.head_runs, head, repo, pr, default, ref, evidence.opened, evidence.workflows_match)
            only_pending = bool(pending) and not failed
    problem = problem or head_problem(evidence.head_pulls, pr, head)
    if problem:
        return Verdict("refuse", problem, pending=only_pending)
    if requested_changes(evidence.reviews):
        return Verdict("refuse", "a reviewer requested changes; the author or the reviewer must resolve it: the reviewer approves or dismisses the review on GitHub, "
                                "then run the merge again (--owner-approved does not override a person's requested changes)")
    return Verdict("merge", "every gate passed" if not bypassed else "owner-approved over " + "; ".join(bypassed), bypassed)


class MergeLock:
    def __init__(self, home: Path, bot: str) -> None:
        self.path = home / "merge" / f"{bot}.lock"

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for obsolete in (self.path.with_name(f"{self.path.stem}.json"), self.path.with_name(f"{self.path.stem}.json.lock")):
            obsolete.unlink(missing_ok=True)
        with self.path.open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
