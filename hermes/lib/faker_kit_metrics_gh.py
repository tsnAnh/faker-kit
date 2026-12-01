from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher

from faker_kit_metrics_core import Measure, count_measure, number_measure, percentile, ratio_measure, variant

SECONDS_PER_DAY = 86400
FOLLOW_UP_DAYS = 7
DUPLICATE_HOURS = 48
DUPLICATE_TITLE_DAYS = 3
DUPLICATE_TITLE_RATIO = 0.75
DUPLICATE_JACCARD = 0.5
OVERLAP_SHARE = 0.5
CLOUD, HUMAN, RELEASE, T3, LOCAL = "cloud", "human", "release", "t3", "local"
FAILING = frozenset({"failure", "timed_out", "startup_failure", "action_required", "error"})
PASSING = frozenset({"success", "neutral", "skipped"})
SUBSTANTIVE_REVIEWS = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
KNOWN_REVIEW_BOTS = frozenset({"claude", "chatgpt-codex-connector", "copilot-pull-request-reviewer"})
FIX_WORDS = re.compile(r"\b(fix|regress|follow[- ]?up|broke|revert|correct|missed|restore)", re.IGNORECASE)
PR_REFERENCE = re.compile(r"(?:#|/pull/)(\d+)")
FIX_TITLE = re.compile(r"(fix|revert|hotfix)", re.IGNORECASE)
IGNORED_FILES = re.compile(r"(uv\.lock|package-lock|CHANGELOG|AGENTS\.md|CLAUDE\.md|\.json$|prompt_surface|pbxproj)")
TEST_FILES = re.compile(r"(test|Tests?/|spec)")
TITLE_PREFIX = re.compile(r"^\w+(\([^)]*\))?!?:\s*")
NOT_COMPILED = re.compile(r"(not (been )?compiled|nothing (here )?was compiled|no swift toolchain|no xcode|could not (build|compile)|without a (mac|swift))", re.IGNORECASE)
NOT_REPRODUCED = re.compile(r"(not reproduced|could not reproduce|inferred from|unverified|not verified|untested)", re.IGNORECASE)
OPEN_QUESTIONS = re.compile(r"open questions", re.IGNORECASE)
CLOUD_SESSION = "claude.ai/code/session"
LEGACY_BODY_CHARS = 1500


@dataclass(frozen=True)
class Review:
    author: str
    bot: bool
    state: str
    at: float


@dataclass(frozen=True)
class Check:
    name: str
    conclusion: str
    at: float | None


@dataclass(frozen=True)
class Pull:
    repo: str
    number: int
    title: str
    body: str
    status: str
    draft: bool
    author: str
    head_ref: str
    created_at: float
    merged_at: float | None
    files: tuple[str, ...]
    files_total: int
    reviews: tuple[Review, ...]
    checks: tuple[Check, ...]
    suites: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass(frozen=True)
class PlatformRule:
    platform: str
    paths: tuple[str, ...]
    build: re.Pattern[str]
    test: re.Pattern[str]


DEFAULT_PLATFORM_RULES: dict[str, tuple[PlatformRule, ...]] = {
    "tsnAnh/Pal": (PlatformRule("ios", ("apps/ios/",), re.compile(r"^swift(-build \((ios-simulator|macos|hermeskit)\))?$"), re.compile(r"^swift-test")),),
}


def epoch(stamp: str | None) -> float | None:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else None


def is_bot(login: str, typename: str) -> bool:
    return typename == "Bot" or login.endswith("[bot]") or login in KNOWN_REVIEW_BOTS


def parse_check(node: dict) -> Check | None:
    if node.get("__typename") == "CheckRun":
        done = node.get("status") == "COMPLETED"
        return Check(str(node.get("name")), str(node.get("conclusion") or "").lower() if done else "", epoch(node.get("completedAt")))
    if node.get("__typename") == "StatusContext":
        return Check(str(node.get("context")), str(node.get("state") or "").lower(), epoch(node.get("createdAt")))
    return None


def parse_pull(repo: str, node: dict) -> Pull:
    commit = ((node.get("commits") or {}).get("nodes") or [{}])[0].get("commit") or {}
    contexts = (((commit.get("statusCheckRollup") or {}).get("contexts")) or {}).get("nodes") or []
    reviews = tuple(Review((r.get("author") or {}).get("login") or "ghost", is_bot((r.get("author") or {}).get("login") or "", (r.get("author") or {}).get("__typename") or ""),
                           r["state"], epoch(r.get("submittedAt")) or 0.0) for r in (node.get("reviews") or {}).get("nodes") or [])
    status = "merged" if node.get("mergedAt") else ("closed" if node.get("state") == "CLOSED" else "open")
    files = node.get("files") or {}
    return Pull(
        repo=repo, number=node["number"], title=node.get("title") or "", body=node.get("body") or "", status=status, draft=bool(node.get("isDraft")),
        author=(node.get("author") or {}).get("login") or "ghost", head_ref=node.get("headRefName") or "", created_at=epoch(node["createdAt"]) or 0.0, merged_at=epoch(node.get("mergedAt")),
        files=tuple(f["path"] for f in files.get("nodes") or []), files_total=files.get("totalCount") or 0, reviews=reviews,
        checks=tuple(check for context in contexts if (check := parse_check(context))),
        suites=tuple(str(s.get("conclusion") or "").lower() for s in (commit.get("checkSuites") or {}).get("nodes") or []),
    )


def origin(pull: Pull, owner_login: str) -> str:
    if pull.head_ref.startswith("claude/") or CLOUD_SESSION in pull.body:
        return CLOUD
    if pull.author != owner_login:
        return HUMAN
    if pull.head_ref.startswith("release/"):
        return RELEASE
    return T3 if pull.head_ref.startswith("t3/") else LOCAL


def red_head_flags(pull: Pull) -> dict[str, bool]:
    before = [c for c in pull.checks if pull.merged_at is None or c.at is None or c.at <= pull.merged_at]
    return {
        "suite_failure": "failure" in pull.suites,
        "check_failure": any(c.conclusion in FAILING for c in before),
        "nonpassing": any(c.conclusion not in PASSING for c in before) or "failure" in pull.suites,
    }


def open_changes_requested(pull: Pull) -> list[Review]:
    latest: dict[str, Review] = {}
    for review in sorted(pull.reviews, key=lambda r: r.at):
        if review.state in SUBSTANTIVE_REVIEWS and (pull.merged_at is None or review.at <= pull.merged_at):
            latest[review.author] = review
    return [r for r in latest.values() if r.state == "CHANGES_REQUESTED"]


def platform_state(pull: Pull, rules: tuple[PlatformRule, ...]) -> list[dict[str, object]]:
    found = []
    for rule in rules:
        if any(path.startswith(rule.paths) for path in pull.files):
            passed = [c.name for c in pull.checks if c.conclusion == "success"]
            found.append({"platform": rule.platform, "built": any(rule.build.search(name) for name in passed), "tested": any(rule.test.search(name) for name in passed)})
    return found


def reference_texts(later: Pull, style: str) -> list[str]:
    whole = f"{later.title} {later.body}"
    if style == "loose":
        return [whole] if FIX_WORDS.search(whole) else []
    if style == "body_1500":
        clipped = f"{later.title} {later.body[:LEGACY_BODY_CHARS]}"
        return [clipped] if FIX_WORDS.search(clipped) else []
    return [line for line in [later.title, *later.body.splitlines()] if FIX_WORDS.search(line) and PR_REFERENCE.search(line)]


def explicit_followers(pulls: list[Pull], cloud_merged: list[Pull], style: str) -> set[str]:
    cloud_keys = {p.key: p for p in cloud_merged}
    fixed: set[str] = set()
    for later in pulls:
        for text in reference_texts(later, style):
            for number in set(PR_REFERENCE.findall(text)):
                earlier = cloud_keys.get(f"{later.repo}#{number}")
                if earlier and earlier.merged_at and earlier is not later and earlier.merged_at < later.created_at <= earlier.merged_at + FOLLOW_UP_DAYS * SECONDS_PER_DAY:
                    fixed.add(earlier.key)
    return fixed


def overlap_followers(pulls: list[Pull], cloud_merged: list[Pull]) -> set[str]:
    merged_by_repo: dict[str, list[Pull]] = defaultdict(list)
    for pull in pulls:
        if pull.merged_at:
            merged_by_repo[pull.repo].append(pull)
    fixed: set[str] = set()
    for earlier in cloud_merged:
        first = {f for f in earlier.files if not IGNORED_FILES.search(f)}
        if not first or earlier.merged_at is None:
            continue
        for later in merged_by_repo[earlier.repo]:
            if later is earlier or not earlier.merged_at < later.created_at <= earlier.merged_at + FOLLOW_UP_DAYS * SECONDS_PER_DAY or not FIX_TITLE.match(later.title):
                continue
            second = {f for f in later.files if not IGNORED_FILES.search(f)}
            shared = first & second
            if any(not TEST_FILES.search(f) for f in shared) and len(shared) / max(1, min(len(first), len(second))) >= OVERLAP_SHARE:
                fixed.add(earlier.key)
    return fixed


def fix_chain_measure(pulls: list[Pull], cloud_merged: list[Pull], until: float) -> Measure:
    explicit = explicit_followers(pulls, cloud_merged, "line")
    loose = explicit_followers(pulls, cloud_merged, "loose")
    legacy = explicit_followers(pulls, cloud_merged, "body_1500")
    overlap = overlap_followers(pulls, cloud_merged)
    mature = {p.key for p in cloud_merged if p.merged_at is not None and p.merged_at + FOLLOW_UP_DAYS * SECONDS_PER_DAY <= until}
    n = len(cloud_merged)
    return ratio_measure(
        "fix_chain_rate", "Merged cloud PRs followed within 7 days by a PR that fixes them", len(explicit), n, scope=CLOUD, source="github",
        definition="Explicit: a PR of any origin or state, opened within 7 days after the merge, with a title or body line that has fix vocabulary and names the merged PR by #number or URL. "
                   "explicit_loose accepts the fix word anywhere in the body, explicit_body_1500 does so within the first 1500 characters (the grounding audit read bodies cut there). "
                   "Overlap (upper bound): a later merged PR titled fix, revert or hotfix opened within 7 days that shares at least half of the smaller non-lockfile file set and one "
                   "non-test source file. "
                   "Mature variants drop PRs merged within 7 days of the window end, which have not had the full follow-up time.",
        variants={"explicit_loose": variant(len(loose), n), "explicit_body_1500": variant(len(legacy), n), "overlap": variant(len(overlap), n),
                  "explicit_mature": variant(len(explicit & mature), len(mature)), "overlap_mature": variant(len(overlap & mature), len(mature))},
        detail={"mature_n": len(mature)})


def jaccard(first: set[str], second: set[str]) -> float:
    return len(first & second) / len(first | second) if first | second else 0.0


def components(pairs: list[tuple[str, str]]) -> list[list[str]]:
    parent: dict[str, str] = {}

    def find(item: str) -> str:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for first, second in pairs:
        parent[find(first)] = find(second)
    groups: dict[str, list[str]] = defaultdict(list)
    for item in list(parent):
        groups[find(item)].append(item)
    return sorted(sorted(group) for group in groups.values())


def duplicate_measure(cloud: list[Pull]) -> Measure:
    by_repo: dict[str, list[Pull]] = defaultdict(list)
    for pull in cloud:
        by_repo[pull.repo].append(pull)
    by_files: list[tuple[str, str]] = []
    by_title: list[tuple[str, str]] = []
    for pulls in by_repo.values():
        ordered = sorted(pulls, key=lambda p: p.created_at)
        for index, first in enumerate(ordered):
            for second in ordered[index + 1:]:
                gap = second.created_at - first.created_at
                statuses = {first.status, second.status}
                landed = "merged" in statuses and "open" not in statuses
                names = [{f for f in pull.files if not IGNORED_FILES.search(f)} for pull in (first, second)]
                if gap <= DUPLICATE_HOURS * 3600 and landed and jaccard(names[0], names[1]) >= DUPLICATE_JACCARD:
                    by_files.append((first.key, second.key))
                titles = [TITLE_PREFIX.sub("", pull.title.lower()) for pull in (first, second)]
                if gap <= DUPLICATE_TITLE_DAYS * SECONDS_PER_DAY and SequenceMatcher(None, titles[0], titles[1]).ratio() >= DUPLICATE_TITLE_RATIO:
                    by_title.append((first.key, second.key))
    groups, title_groups = components(by_files), components(by_title)
    return count_measure(
        "duplicate_prs", "Groups of cloud PRs that build the same thing", len(groups), len(cloud), scope=CLOUD, source="github",
        definition="Cloud PRs in one repository opened within 48 hours of each other with a file-set Jaccard of at least 0.5 (lockfiles and generated json ignored), at least one merged "
                   "and none still open, "
                   "joined into groups. The title variant joins PRs within 3 days whose titles, minus the conventional prefix, match at 0.75 or more. Flagged groups need a human read: "
                   "sequential PRs on one module also overlap.",
        variants={"title_groups": {"value": float(len(title_groups)), "count": len(title_groups), "n": len(cloud)},
                  "file_pairs": {"value": float(len(by_files)), "count": len(by_files), "n": len(cloud)}},
        detail={"file_groups": groups[:50], "title_groups": title_groups[:50]})


def compute_pull_measures(pulls: list[Pull], owner_login: str, until: float, rules: dict[str, tuple[PlatformRule, ...]] | None = None) -> list[Measure]:
    rules = DEFAULT_PLATFORM_RULES if rules is None else rules
    origins = {p.key: origin(p, owner_login) for p in pulls}
    cloud = [p for p in pulls if origins[p.key] == CLOUD]
    merged = [p for p in cloud if p.merged_at]
    n = len(merged)
    red = [red_head_flags(p) for p in merged]
    changes = [open_changes_requested(p) for p in merged]
    platform = [(p, platform_state(p, rules.get(p.repo, ()))) for p in merged]
    touching = [(p, states) for p, states in platform if states]
    hours = [(p.merged_at - p.created_at) / 3600 for p in merged if p.merged_at]
    reviewed = [p for p in merged if any(r.state == "APPROVED" and not r.bot for r in p.reviews)]
    bot_reviewed = [p for p in merged if any(r.bot for r in p.reviews)]
    status = Counter(p.status for p in cloud)
    return [
        count_measure("cloud_prs", "Cloud-session PRs opened in the window", len(cloud), len(pulls), scope=CLOUD, source="github",
                      definition="PRs created in the window whose head branch starts with claude/ or whose body links a claude.ai/code/session.",
                      variants={"merged": variant(status["merged"], len(cloud)), "closed_unmerged": variant(status["closed"], len(cloud)), "open": variant(status["open"], len(cloud))},
                      detail={"origin_counts": dict(Counter(origins.values()))}),
        ratio_measure("merged_red_final_head", "Merged cloud PRs whose final head had a failing check", sum(f["suite_failure"] for f in red), n, scope=CLOUD, source="github",
                      definition="Any check suite on the head commit concluded failure (the grounding method). check_failure counts a failing check run or status that completed before the merge; "
                                 "nonpassing also counts cancelled, stale and unfinished checks.",
                      variants={"check_failure": variant(sum(f["check_failure"] for f in red), n), "nonpassing": variant(sum(f["nonpassing"] for f in red), n)}),
        ratio_measure("merged_open_changes_requested", "Merged cloud PRs with an unresolved CHANGES_REQUESTED review", sum(1 for c in changes if c), n, scope=CLOUD, source="github",
                      definition="The latest approving, requesting or dismissing review of some reviewer, human or bot, before the merge was CHANGES_REQUESTED.",
                      variants={"bot_reviewer": variant(sum(1 for c in changes if any(r.bot for r in c)), n), "human_reviewer": variant(sum(1 for c in changes if any(not r.bot for r in c)), n)}),
        ratio_measure("merged_platform_untested", "Merged cloud PRs touching a platform with no real test run on the head",
                      sum(1 for _, s in touching if any(not x["tested"] for x in s)), len(touching),
                      scope=CLOUD, source="github",
                      definition="The PR changes files under a platform's paths and no successful check on the head matches that platform's test job. The default rule is Pal apps/ios "
                                 "with the swift-test job; "
                                 "unbuilt requires a successful swift or swift-build job instead.",
                      variants={"unbuilt": variant(sum(1 for _, s in touching if any(not x["built"] for x in s)), len(touching)), "touching_share_of_merged": variant(len(touching), n)},
                      detail={"files_truncated": sum(1 for p, _ in touching if p.files_total > len(p.files))}),
        ratio_measure("merged_body_admits_unverified", "Merged cloud PRs whose body says nothing was compiled", sum(1 for p in merged if NOT_COMPILED.search(p.body)), n, scope=CLOUD, source="github",
                      definition="The PR body matches the frozen not-compiled phrases. Variants match not-reproduced phrases and an Open questions section.",
                      variants={"not_reproduced": variant(sum(1 for p in merged if NOT_REPRODUCED.search(p.body)), n),
                                "open_questions": variant(sum(1 for p in merged if OPEN_QUESTIONS.search(p.body)), n)}),
        fix_chain_measure(pulls, merged, until),
        duplicate_measure(cloud),
        number_measure("pr_open_to_merge_hours", "Hours from cloud PR open to merge", "hours", percentile(hours, 0.5), len(hours), scope=CLOUD, source="github",
                       definition="Median of mergedAt minus createdAt over merged cloud PRs; the p90 is a variant.",
                       variants={"p90": {"value": percentile(hours, 0.9), "count": None, "n": len(hours)}}),
        ratio_measure("merged_without_human_approval", "Merged cloud PRs with no human approval", n - len(reviewed), n, scope=CLOUD, source="github",
                      definition="No APPROVED review from a non-bot account. The variant counts PRs with no review at all from a bot.",
                      variants={"no_bot_review": variant(n - len(bot_reviewed), n)}),
    ]


def pulls_in_window(pulls: list[Pull], since: float, until: float) -> list[Pull]:
    return [p for p in pulls if since <= p.created_at < until]


def merged_lookup(pulls: list[Pull]) -> dict[tuple[str, int], float]:
    return {(p.repo, p.number): p.merged_at for p in pulls if p.merged_at}
