from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from faker_kit_merge import glob_regex

KIT_OWNED = True

SIMPLE_LINES = 400
SIMPLE_FILES = 15
OWNER_LINES = 1500
OWNER_FILES = 50
VERIFICATION_LIMIT = 2
LOST_LIMIT = 3
RUNNING = "running"
APPROVED = "approved"
REJECTED = "rejected"
LOST = "lost"
LIMITED = "limited"
VERIFY_STATES = (RUNNING, APPROVED, REJECTED, LOST, LIMITED)
SHA = re.compile(r"\A[0-9a-f]{40}\Z")
NONCE = re.compile(r"\A[0-9a-f]{16}\Z")
DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")
SESSION = re.compile(r"\A[A-Za-z0-9_.:/-]{1,120}\Z")
SENSITIVE_WORDS = ("auth", "security", "crypto", "permission", "permissions", "secret", "secrets", "payment", "payments", "billing")
SENSITIVE_GLOBS = (
    "**/migrations/**", "**/migration/**", "**/*.sql",
    *(f"**/{word}{tail}" for word in SENSITIVE_WORDS for tail in ("/**", ".*", "")),
    "**/Dockerfile*", "**/docker-compose*", "**/*.tf", "infra/**", "deploy/**", "**/*.entitlements",
    "**/package.json", "**/pnpm-lock.yaml", "**/yarn.lock", "**/package-lock.json", "**/pyproject.toml", "**/uv.lock", "**/requirements*.txt",
    "**/Cargo.toml", "**/Cargo.lock", "**/go.mod", "**/go.sum", "**/pubspec.yaml", "**/pubspec.lock", "**/build.gradle*", "**/libs.versions.toml",
    "**/Podfile", "**/Podfile.lock", "**/Package.swift", "**/Package.resolved", "**/Gemfile", "**/Gemfile.lock",
    "**/*guard*", "**/*guard*/**", "**/*merge*", "**/*landing*", "**/hooks/**", "scripts/ci/**", "scripts/agent-checks/**", "upstream/**",
    ".agents/**", ".claude/**", "**/AGENTS.md", "**/CLAUDE.md", "**/.env*",
)
SENSITIVE = (*(re.compile(glob_regex(glob).pattern, re.IGNORECASE) for glob in SENSITIVE_GLOBS), re.compile(r"(?i:\.github/)(?!workflows/)"))


@dataclass(frozen=True)
class Verification:
    state: str
    head: str
    count: int
    at: float
    session: str
    nonce: str
    patch: str
    missed: tuple[str, ...] = ()

    @property
    def verdicts(self) -> int:
        return self.count - (self.state in (RUNNING, LOST, LIMITED))

    @property
    def lost(self) -> tuple[str, ...]:
        return (*self.missed, self.session) if self.state in (RUNNING, LOST) else self.missed

    def render(self) -> str:
        parts = (self.state, self.head, str(self.count), str(float(self.at)), self.session or "-", self.nonce, self.patch or "-")
        return " ".join((*parts, ",".join(session or "-" for session in self.missed)) if self.missed else parts)


@dataclass(frozen=True)
class ReviewFact:
    login: str
    state: str
    commit: str


@dataclass(frozen=True)
class Facts:
    head: str
    author: str
    machine: str
    additions: int | None
    deletions: int | None
    changed: int | None
    files: tuple[str, ...] | None
    patch: str | None
    reviews: tuple[ReviewFact, ...]
    review_patches: Mapping[str, str | None]
    open_items: int
    verification: Verification | None
    reporting: bool
    problem: str = ""
    busy: str = ""
    owner_merge: bool = False


@dataclass(frozen=True)
class Land:
    reason: str


@dataclass(frozen=True)
class Verify:
    reason: str


@dataclass(frozen=True)
class Hold:
    reason: str
    owner: bool = False
    unverified: bool = False
    recovery: str = ""


Landing = Land | Verify | Hold


def parse_verification(value: str) -> Verification:
    parts = value.split(" ")
    if len(parts) not in (7, 8):
        raise ValueError("the Verify field has the wrong number of parts")
    state, head, count, at, session, nonce, patch = parts[:7]
    missed = tuple(parts[7].split(",")) if len(parts) == 8 else ()
    if (not all(entry == "-" or SESSION.match(entry) for entry in missed) or state not in VERIFY_STATES or not SHA.match(head) or not count.isdecimal()
            or not NONCE.match(nonce) or (session != "-" and not SESSION.match(session))
            or (patch != "-" and not DIGEST.match(patch))):
        raise ValueError("the Verify field holds a value it never writes")
    try:
        moment = float(at)
    except ValueError:
        raise ValueError("the Verify field holds no time") from None
    return Verification(state, head, int(count), moment, "" if session == "-" else session, nonce, "" if patch == "-" else patch,
                        tuple("" if entry == "-" else entry for entry in missed))


def sensitive_paths(files: tuple[str, ...]) -> list[str]:
    return sorted({name for name in files if any(rule.match(name) for rule in SENSITIVE)})


def simple_problem(facts: Facts) -> str | None:
    if facts.additions is None or facts.deletions is None or facts.changed is None or facts.files is None:
        return "its size or its file list is not complete"
    lines = facts.additions + facts.deletions
    if lines > SIMPLE_LINES:
        return f"it changes {lines} lines, over the {SIMPLE_LINES} a simple pull request may change"
    if facts.changed > SIMPLE_FILES:
        return f"it changes {facts.changed} files, over the {SIMPLE_FILES} a simple pull request may change"
    touched = sensitive_paths(facts.files)
    if touched:
        shown = ", ".join(touched[:3]) + (f" and {len(touched) - 3} more" if len(touched) > 3 else "")
        return f"it touches a sensitive path ({shown})"
    return None


def owner_problem(facts: Facts) -> str | None:
    lines = (facts.additions or 0) + (facts.deletions or 0)
    if lines > OWNER_LINES:
        return f"it is big ({lines} changed lines, over {OWNER_LINES}), and the owner merges big pull requests"
    if (facts.changed or 0) > OWNER_FILES:
        return f"it is big ({facts.changed} files, over {OWNER_FILES}), and the owner merges big pull requests"
    return None


def standing_approvals(reviews: tuple[ReviewFact, ...], excluded: frozenset[str]) -> dict[str, str]:
    latest: dict[str, ReviewFact] = {}
    for review in reviews:
        if review.state == "DISMISSED":
            latest.pop(review.login, None)
        elif review.state in ("APPROVED", "CHANGES_REQUESTED"):
            latest[review.login] = review
    return {login: review.commit for login, review in latest.items() if review.state == "APPROVED" and login not in excluded}


def excluded_logins(facts: Facts) -> frozenset[str]:
    return frozenset({facts.author.lower(), facts.machine.lower()})


def same_change(facts: Facts, head: str, patch: str | None) -> bool:
    return head == facts.head or (bool(patch) and patch == facts.patch)


def approver(facts: Facts) -> str | None:
    for login, commit in sorted(standing_approvals(facts.reviews, excluded_logins(facts)).items()):
        if same_change(facts, commit, facts.review_patches.get(commit)):
            return login
    return None


def kit_approved(facts: Facts) -> bool:
    held = facts.verification
    return held is not None and held.state == APPROVED and same_change(facts, held.head, held.patch)


def session_links(sessions: tuple[str, ...]) -> str:
    return ", ".join(f"https://claude.ai/code/{found}" if found.startswith(("session_", "cse_")) else found or "one start that got no session" for found in sessions)


def pending_verdict(facts: Facts, why: str) -> Landing:
    held = facts.verification
    if held is not None and same_change(facts, held.head, held.patch):
        if held.state == RUNNING:
            return Hold("a verification session is checking this head")
        if held.state == REJECTED:
            if held.count >= VERIFICATION_LIMIT:
                return Hold(f"the verification found problems twice ({VERIFICATION_LIMIT} verifications used) and it is still not approved", True, True,
                        "the owning bot reads the recorded findings, fixes them on the same branch and pushes a new head; the verifications used stay counted")
            return Hold("the verification found problems and the owning session has to fix and push them")
    used = held.verdicts if held is not None else 0
    if used >= VERIFICATION_LIMIT:
        return Hold(f"{VERIFICATION_LIMIT} verifications were used and none approved it", True, True,
                    "the owning bot gets an approval on GitHub from someone other than the author, or pushes a fix to the findings; the verifications used stay counted")
    if held is not None and len(held.lost) >= LOST_LIMIT:
        return Hold(f"the verification never answered: {len(held.lost)} verification sessions gave no verdict, so nothing was refused and nothing approved ({session_links(held.lost)})", True, False,
                    "the owning bot opens those session links to find why none answered, then gets an approval on GitHub from someone other than the author, "
                    "or asks the owner to merge it with --owner-approved; the kit starts no further session for it")
    if not facts.reporting:
        return Hold("it needs a verification session and this machine takes no session reports (no webhook address), so none can run", True, False,
                    "the owning bot runs faker-kit refresh to restore the machine's report address and tells the chief once if that does not; the kit then verifies on its next tick")
    return Verify(why)


def landing_verdict(facts: Facts) -> Landing:
    if facts.problem:
        return Hold(f"the kit could not read everything it needs ({facts.problem}); it reads again on the next tick")
    if facts.busy:
        return Hold(facts.busy)
    if facts.open_items:
        return Hold(f"{facts.open_items} item(s) of the closing summary are still open on its unit card")
    if facts.owner_merge:
        return Hold("every item is closed and the checks are green, and the owner merges pull requests of this repository: it is ready to merge", True)
    why = simple_problem(facts)
    if why is None:
        return Land("simple: small, no sensitive path, complete file list")
    who = approver(facts)
    checked = f"approved on GitHub by {who}" if who is not None else "approved by the kit's verification" if kit_approved(facts) else None
    if checked is None:
        return pending_verdict(facts, why)
    big = owner_problem(facts)
    return Land(checked) if big is None else Hold(f"{big}; it is green and {checked}", True)


def refusal_text(verdict: Verify | Hold, pr: int) -> str:
    if isinstance(verdict, Verify):
        return (f"#{pr} needs an independent check before it merges ({verdict.reason}): the kit starts a verification session for it on its next tick and merges it by itself "
                "when that approves; nothing to do, and never merge it another way")
    if verdict.recovery:
        return (f"#{pr} cannot merge by itself: {verdict.reason}; technical recovery stays with the owning bot: {verdict.recovery}; "
                "it still lands only through the kit, or when the owner merges it with --owner-approved")
    if verdict.owner:
        return (f"#{pr} cannot merge by itself: {verdict.reason}; ask the owner, who either merges it with --owner-approved or tells the session what to change")
    return f"#{pr} waits: {verdict.reason}; the kit retries on its next tick and merges it by itself when it can; nothing to do"
