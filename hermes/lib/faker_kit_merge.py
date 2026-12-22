from __future__ import annotations

import contextlib
import fcntl
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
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
CI_RUN_LIMIT_SECONDS = 360 * 60
CI_STUCK_KINDS = ("billing_blocked", "never_started", "queued_over_threshold", "running_over_limit")
NO_CHECKS_AT_ALL = "never_started"
STARTUP_FAILURE = re.compile(r"not started because|payments? (?:have )?failed|spending limit|billing", re.I)
QUOTE_CHARS = 160
REVIEW_STATES = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
OVERRIDE_COMMAND = "merge-override"
OVERRIDE_REASON_MIN = 8
OVERRIDE_HINT = "only the owner overrides it, by typing `merge-override {pr} <reason>` in their own message to the bot, and the override is recorded with that reason"
OVERRIDE_PATTERN = re.compile(rf"\A/?{OVERRIDE_COMMAND}[ \t]+#?([0-9]{{1,9}})[ \t]+(\S.{{{OVERRIDE_REASON_MIN - 1},}})\Z", re.S)
GITHUB_ACTIONS_APP_ID = 15368
GITHUB_ACTIONS_APP_SLUG = "github-actions"
PLATFORM_CONTEXT_CHARS = 100
PLATFORM_PATH_CHARS = 200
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
    files: list[str] | None = None


class Outcome(Enum):
    PASSED = "passed"
    FAILED = "failed"
    PENDING = "pending"


@dataclass(frozen=True)
class Check:
    kind: str
    name: str
    outcome: Outcome


@dataclass(frozen=True)
class Review:
    login: str
    state: str


@dataclass(frozen=True)
class PlatformRule:
    paths: tuple[str, ...]
    context: str


@dataclass(frozen=True)
class Override:
    pr: int
    reason: str
    source: str


@dataclass(frozen=True)
class Snapshot:
    pr: int
    head: str
    repo: str
    default: str
    evidence: Evidence
    platforms: tuple[PlatformRule, ...] = ()
    override: Override | None = None
    owner_approved: bool = False


@dataclass(frozen=True)
class Merge:
    bypassed: tuple[str, ...] = ()

    @property
    def message(self) -> str:
        return "every gate passed" if not self.bypassed else "owner-override over " + "; ".join(self.bypassed)


@dataclass(frozen=True)
class Wait:
    reason: str

    @property
    def message(self) -> str:
        return self.reason


@dataclass(frozen=True)
class Block:
    reason: str

    @property
    def message(self) -> str:
        return self.reason


Verdict = Merge | Wait | Block


def base_repo_name(pull: dict) -> str:
    return str(((pull.get("base") or {}).get("repo") or {}).get("full_name") or "")


def from_fork(pull: dict) -> bool:
    head, base = (pull.get("head") or {}).get("repo"), (pull.get("base") or {}).get("repo")
    if not isinstance(head, dict) or not isinstance(base, dict):
        return True
    if head.get("id") is not None and base.get("id") is not None:
        return bool(head["id"] != base["id"])
    name = str(head.get("full_name") or "").lower()
    return not name or name != base_repo_name(pull).lower()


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


def printable(text: str) -> str:
    return re.sub(r"[^ -~]", "?", text)[:PLATFORM_CONTEXT_CHARS]


def token(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_./\[\]-]", "?", text)[:TOKEN_CHARS]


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
            "the repository needs GitHub Actions CI that builds and tests every pull request; "
            + OVERRIDE_HINT.format(pr=pr) + hint)


def parse_checks(check_runs: list[dict], statuses: list[dict]) -> tuple[Check, ...]:
    parsed = []
    for run in check_runs:
        passed = str(run.get("conclusion") or "").lower() in PASSING_CONCLUSIONS
        outcome = Outcome.PENDING if run.get("status") != "completed" else Outcome.PASSED if passed else Outcome.FAILED
        parsed.append(Check("check", str(run.get("name") or "?"), outcome))
    for status in statuses:
        state = str(status.get("state") or "").lower()
        parsed.append(Check("status", str(status.get("context") or "?"), Outcome.PENDING if state == "pending" else Outcome.PASSED if state == "success" else Outcome.FAILED))
    return tuple(parsed)


def check_findings(check_runs: list[dict], statuses: list[dict], head_runs: list[dict], head: str, repo: str, pr: int, default: str, ref: str, opened: str,
                   workflows_match: bool) -> tuple[list[str], int, int]:
    checks = parse_checks(check_runs, statuses)
    names = [f"{check.outcome.value} {check.kind} {token(check.name)}" for check in checks if check.outcome is not Outcome.PASSED]
    failed = sum(check.outcome is Outcome.FAILED for check in checks)
    pending = sum(check.outcome is Outcome.PENDING for check in checks)
    if not checks:
        names.append("no CI: GitHub reports no checks on the head")
    elif ci_missing(check_runs, head_runs, head, repo, pr, default, ref, opened, workflows_match):
        names.append("no CI: no passing check run of a push or pull_request run of a CI workflow on the head")
    return names, failed, pending


def checks_problem(check_runs: list[dict], statuses: list[dict], head_runs: list[dict] | None, head: str, repo: str, pr: int, default: str, ref: str, opened: str, workflows_match: bool) -> str | None:
    if head_runs is None:
        return "the workflow runs on this head could not be read"
    _, failed, pending = check_findings(check_runs, statuses, head_runs, head, repo, pr, default, ref, opened, workflows_match)
    if not check_runs and not statuses:
        return ("GitHub reports no checks on the head; the repository needs GitHub Actions CI that builds and tests every pull request; "
                f"{OVERRIDE_HINT.format(pr=pr)}")
    if failed or pending:
        return f"checks have not all passed ({failed} failed, {pending} pending)"
    return ci_missing(check_runs, head_runs, head, repo, pr, default, ref, opened, workflows_match)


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


def stuck_holds(runs: list[dict], statuses: list[dict], now: float) -> list[tuple[float, str, bool]]:
    held = [(r.get("started_at") or r.get("created_at"), f"check {token(str(r.get('name') or '?'))}", r.get("status") == "in_progress") for r in runs]
    held += [(s.get("created_at") or s.get("updated_at"), f"status {token(str(s.get('context') or '?'))}", False) for s in statuses]
    over = []
    for stamp, label, running in held:
        age = age_seconds(stamp, now)
        if age is not None and age > (CI_RUN_LIMIT_SECONDS if running else CI_UNSTARTED_SECONDS):
            over.append((age, label, running))
    return sorted(over, reverse=True)


def duration(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600} h" if whole >= 3600 else f"{whole // 60} min"


def classify_ci(runs: list[dict], statuses: list[dict], quotes: dict[int, str], pushed_at: object, now: float) -> CiState:
    failed = [r for r in runs if r.get("status") == "completed" and str(r.get("conclusion") or "").lower() not in PASSING_CONCLUSIONS]
    failed_statuses = [s for s in statuses if str(s.get("state") or "").lower() not in ("success", "pending")]
    real = [r for r in failed if r.get("id") not in quotes]
    if real or failed_statuses:
        return CiState("failed")
    if failed:
        return CiState("billing_blocked", quotes[failed[0]["id"]])
    unfinished = [r for r in runs if r.get("status") != "completed"]
    pending = [s for s in statuses if str(s.get("state") or "").lower() == "pending"]
    over = stuck_holds(unfinished, pending, now)
    if over:
        age, label, running = over[0]
        if running:
            return CiState("running_over_limit", f"{label} has been running for {duration(age)}, past its time limit")
        return CiState("queued_over_threshold", f"queued {duration(age)}: runner offline or billing; oldest pending is {label}")
    if unfinished or pending:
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


def parse_reviews(reviews: list[dict]) -> tuple[Review, ...]:
    return tuple(Review(str((review.get("user") or {}).get("login") or "ghost").lower(), str(review["state"]))
                 for review in reviews if review.get("state") in REVIEW_STATES)


def blocking_reviews(reviews: tuple[Review, ...]) -> tuple[Review, ...]:
    standing: dict[str, Review] = {}
    for review in reviews:
        if review.state == "CHANGES_REQUESTED":
            standing[review.login] = review
        else:
            standing.pop(review.login, None)
    return tuple(standing.values())


def glob_regex(pattern: str) -> re.Pattern[str]:
    out, at = [], 0
    while at < len(pattern):
        if pattern.startswith("**/", at):
            out.append("(?:.*/)?")
            at += 3
        elif pattern.startswith("**", at):
            out.append(".*")
            at += 2
        elif pattern[at] == "*":
            out.append("[^/]*")
            at += 1
        elif pattern[at] == "?":
            out.append("[^/]")
            at += 1
        else:
            out.append(re.escape(pattern[at]))
            at += 1
    return re.compile("".join(out) + r"\Z")


def platform_rules(raw: object, where: str) -> tuple[PlatformRule, ...]:
    if raw is None:
        return ()
    entries = raw if isinstance(raw, (list, tuple)) else None
    if entries is None:
        raise ValueError(f"{where} must list rules of the form {{paths: [repository path globs], context: <check name>}}")
    rules = []
    for entry in entries:
        paths, context = (entry.get("paths"), entry.get("context")) if isinstance(entry, dict) and set(entry) == {"paths", "context"} else (None, None)
        if (not isinstance(paths, (list, tuple)) or not paths or not isinstance(context, str) or not context.strip() or len(context) > PLATFORM_CONTEXT_CHARS
                or not all(isinstance(p, str) and 0 < len(p) <= PLATFORM_PATH_CHARS and not p.startswith("/") and ".." not in p.split("/") for p in paths)):
            raise ValueError(f"{where} must list rules of the form {{paths: [repository path globs], context: <check name>}}")
        rules.append(PlatformRule(tuple(paths), context.strip()))
    return tuple(rules)


def touched_platforms(rules: tuple[PlatformRule, ...], files: list[str]) -> tuple[PlatformRule, ...]:
    return tuple(rule for rule in rules if any(glob_regex(path).match(name) for path in rule.paths for name in files))


def override_in(words: str, pr: int, source: str) -> Override | None:
    found = OVERRIDE_PATTERN.match(" ".join(words.split()))
    return Override(pr, found.group(2).strip(), source) if found and int(found.group(1)) == pr else None


def from_github_actions(run: dict) -> bool:
    app = run.get("app")
    return isinstance(app, dict) and app.get("id") == GITHUB_ACTIONS_APP_ID and app.get("slug") == GITHUB_ACTIONS_APP_SLUG


def platform_findings(snapshot: Snapshot, billing_blocked: bool) -> tuple[list[str], list[str], list[str]]:
    evidence = snapshot.evidence
    if not snapshot.platforms:
        return [], [], []
    if evidence.files is None:
        return [f"the files of #{snapshot.pr} could not be read, so the platforms it touches are unknown"], [], []
    checks = parse_checks([run for run in evidence.check_runs if from_github_actions(run)], [])
    failing: list[str] = []
    unstarted: list[str] = []
    waiting: list[str] = []
    for rule in touched_platforms(snapshot.platforms, evidence.files):
        context = printable(rule.context)
        outcomes = {check.outcome for check in checks if check.name == rule.context}
        if not outcomes:
            failing.append(f"#{snapshot.pr} touches {', '.join(rule.paths)}, which needs the check {context} green on the head, and no GitHub Actions job reports it on this head")
        elif Outcome.FAILED in outcomes and billing_blocked:
            unstarted.append(f"the platform check {context} never started on the head")
        elif Outcome.FAILED in outcomes:
            failing.append(f"the platform check {context} failed on the head")
        elif Outcome.PENDING in outcomes:
            waiting.append(f"the platform check {context} is still pending on the head")
    return failing, unstarted, waiting


def merge_verdict(snapshot: Snapshot) -> Verdict:
    evidence, pr, head, repo, default = snapshot.evidence, snapshot.pr, snapshot.head, snapshot.repo, snapshot.default
    head_runs = evidence.head_runs
    unreadable = base_problem(evidence.branch_pulls, evidence.timeline, pr, default)
    if not unreadable and head_runs is None:
        unreadable = "the workflow runs on this head could not be read"
    unreadable = unreadable or head_problem(evidence.head_pulls, pr, head)
    if unreadable or head_runs is None:
        return Block(unreadable or "the workflow runs on this head could not be read")
    standing = blocking_reviews(parse_reviews(evidence.reviews))
    if standing:
        who = ", ".join(sorted(token(review.login) for review in standing))
        return Block(f"a reviewer requested changes ({who}); a pull request merges only after that reviewer approves or dismisses the review on GitHub, "
                     "and no owner override lifts it")
    findings, failed, pending = check_findings(evidence.check_runs, evidence.statuses, head_runs, head, repo, pr, default, evidence.head_ref, evidence.opened, evidence.workflows_match)
    stuck = evidence.ci if evidence.ci is not None and evidence.ci.stuck else None
    billing_blocked = stuck is not None and stuck.kind == "billing_blocked"
    platform_failing, platform_unstarted, platform_waiting = platform_findings(snapshot, billing_blocked)
    lifts_stuck = bool(snapshot.owner_approved and stuck and stuck.kind != NO_CHECKS_AT_ALL)
    if lifts_stuck and snapshot.override is None:
        if platform_failing or (failed and not billing_blocked):
            return Block(platform_failing[0] if platform_failing else
                         f"checks have not all passed ({failed} failed); the owner's request lifts only checks stuck queued or billing-blocked, never a failed one")
        if billing_blocked and pending:
            return Wait(f"checks have not all passed ({pending} pending); the owner's request lifts billing-blocked checks only once every other check has finished")
    if snapshot.override is not None or lifts_stuck:
        return Merge((*([stuck.text] if stuck else []), *findings, *platform_failing, *platform_unstarted, *platform_waiting))
    if stuck:
        return Block(stuck.text)
    if platform_failing:
        return Block(platform_failing[0])
    problem = checks_problem(evidence.check_runs, evidence.statuses, head_runs, head, repo, pr, default, evidence.head_ref, evidence.opened, evidence.workflows_match)
    if problem:
        return Wait(problem) if pending and not failed else Block(problem)
    return Wait(platform_waiting[0]) if platform_waiting else Merge()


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
