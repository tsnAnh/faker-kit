from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from faker_kit_gh import NAME, Gh, Refused, Runner
from faker_kit_metrics_core import Measure
from faker_kit_metrics_gh import DEFAULT_PLATFORM_RULES, PlatformRule, Pull, compute_pull_measures, merged_lookup, origin
from faker_kit_metrics_pi import compute_pi_measures, lead_time_measure
from faker_kit_metrics_sources import PiUnavailable, iso, read_dump, read_pulls

if TYPE_CHECKING:
    from faker_kit_host import Tool

SCHEMA = "faker-kit-metrics/1"
REFERENCE_SCHEMA = "faker-kit-metrics-reference/1"
SECONDS_PER_DAY = 86400
TOLERANCE = 0.10
METRICS_CACHE = "metrics"
PI_AUTO = "auto"
PI_NONE = "none"
PI_LOCAL = "local"
UNAVAILABLE = (
    ("tokens_per_delegated_item", "Needs every chief, bot and babysit turn attributed to a part id; the records carry the part id only in the chief's briefs."),
    ("pi_cpu_from_delegation", "Needs process accounting (atop) or the workd cgroup; neither can be read without installing on the Pi."),
    ("correlated_outage_blast", "Needs infrastructure events (DNS, weekly limit, restart) classified against owner messages; no record names them."),
    ("fix_chain_line_level", "Needs git blame in a local clone of each repository; the harness reads GitHub only."),
    ("escaped_defect_rate", "Needs task-path PRs (reopened, amended or named by regression_of); that path does not exist before the spec and verifier phases."),
    ("verified_merge_share", "Needs task-path PRs with a Pass gate; none exist before the cutover."),
    ("red_proof_validity", "Needs frozen specs from the spec step; none exist before the spec phase."),
    ("verifier_calibration", "Needs the weekly seeded canary PRs (REVERT_FIX, WEAKEN_TEST, PLAUSIBLE_WRONG, RED_CI, BLOCKING_REVIEW, SCOPE_CREEP, BANNED_TEST_SHAPE, KNOWN_GOOD); the "
                             "job does not exist yet."),
    ("api_cost_per_merged_task", "Needs prompt tokens per merged item priced at list rates; blocked on tokens_per_delegated_item."),
)


@dataclass(frozen=True)
class Options:
    since: float
    until: float
    repos: tuple[str, ...]
    only_repos: bool
    pi: str
    pi_days: float
    reference: Path | None
    platform_rules: Path | None


def parse_moment(text: str) -> float:
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as err:
        raise Refused(f"{text!r} is not an ISO date or time such as 2026-12-01 or 2026-12-01T16:00:00Z") from err
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def check_repos(values: tuple[str, ...]) -> tuple[str, ...]:
    for value in values:
        owner, _, name = value.partition("/")
        if not (NAME.match(owner.lower()) and name and "/" not in name):
            raise Refused(f"repository {value!r} must be OWNER/REPO")
    return values


def load_rules(path: Path | None) -> dict[str, tuple[PlatformRule, ...]]:
    if path is None:
        return DEFAULT_PLATFORM_RULES
    raw = json.loads(path.read_text())
    return {repo: tuple(PlatformRule(r["platform"], tuple(r["paths"]), re.compile(r["build"]), re.compile(r["test"])) for r in rules) for repo, rules in raw.items()}


def reference_bounds(item: dict) -> tuple[float, float]:
    return (float(item["min"]), float(item["max"])) if "min" in item else (float(item["value"]), float(item["value"]))


def reproduce(measures: dict[str, Measure], reference: dict) -> list[dict]:
    tolerance = float(reference.get("tolerance", TOLERANCE))
    rows = []
    for item in reference["values"]:
        measure = measures.get(item["id"])
        holder: Mapping[str, object] | None = (measure["variants"].get(item["variant"]) if item.get("variant") else measure) if measure else None
        field = item.get("field", "value")
        raw = holder.get(field) if holder else None
        observed = float(raw) if isinstance(raw, int | float) else None
        low, high = reference_bounds(item)
        centre = (low + high) / 2
        within = observed is not None and low * (1 - tolerance) <= observed <= high * (1 + tolerance)
        rows.append({"id": item["id"], "variant": item.get("variant"), "field": field, "reference": centre if low == high else [low, high], "observed": observed,
                     "relative_difference": None if observed is None or centre == 0 else (observed - centre) / centre, "within_tolerance": within, "note": item.get("note", "")})
    return rows


def shown(kind: str, value: float | None) -> str:
    if value is None:
        return "n/a"
    if kind == "ratio":
        return f"{100 * value:.1f}%"
    if kind == "seconds":
        return f"{value:.0f}s"
    if kind == "tokens":
        return f"{value / 1000:.0f}K"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def metrics_summary(report: dict) -> list[str]:
    window = report["window"]
    lines = [f"faker-kit metrics {report['schema']}: {window['since']} to {window['until']} ({window['days']:g} days), {len(report['population']['repos'])} repositories, "
             f"{report['sources']['github']['pulls']} PRs read"]
    for measure in report["metrics"].values():
        count = f" {measure['count']}/{measure['n']}" if measure["count"] is not None and measure["n"] is not None and measure["kind"] == "ratio" else ""
        flag = " (n<20)" if measure["low_sample"] else ""
        lines.append(f"  {measure['id']}: {shown(measure['kind'], measure['value'])}{count}{flag}  [{measure['scope']}]")
    if report["sources"]["pi"]["status"] != "ok":
        lines.append(f"  Pi records: {report['sources']['pi']['status']} ({report['sources']['pi']['reason']})")
    if "reproduction" in report:
        within = sum(1 for row in report["reproduction"] if row["within_tolerance"])
        lines.append(f"  reproduction: {within} of {len(report['reproduction'])} reference values within tolerance")
        lines.extend(f"    outside: {row['id']}{':' + row['variant'] if row['variant'] else ''} reference {row['reference']} observed {row['observed']}"
                     for row in report["reproduction"] if not row["within_tolerance"])
    lines.append(f"  not computed: {', '.join(item['id'] for item in report['unavailable'])}")
    return lines


def pi_dump(options: Options, tool: Tool, local_home: Path | None) -> tuple[dict | None, dict]:
    pi_since = options.until - options.pi_days * SECONDS_PER_DAY
    if options.pi == PI_NONE or (options.pi == PI_AUTO and (local_home is None or not (local_home / "faker-kit" / "bots.yaml").exists())):
        return None, {"status": "skipped", "reason": "no Pi records requested or no kit on this machine; pass --pi USER@HOST to read them over ssh", "host": None}
    target = PI_LOCAL if options.pi in (PI_AUTO, PI_LOCAL) else options.pi
    try:
        return read_dump(tool, target, pi_since, options.until, local_home), {"status": "ok", "reason": "", "host": target, "window": {"since": iso(pi_since), "until": iso(options.until)}}
    except PiUnavailable as err:
        return None, {"status": "unavailable", "reason": str(err), "host": target}


def collect_pulls(home: Path, run: Runner, owner_login: str, repos: list[str], options: Options, progress: Callable[[str], None]) -> list[Pull]:
    pulls: list[Pull] = []
    for repo in repos:
        found = read_pulls(Gh(home, METRICS_CACHE, repo, run), owner_login, options.since, options.until)
        progress(f"read {len(found)} pull requests of {repo}")
        pulls.extend(found)
    return pulls


def run_metrics(options: Options, *, home: Path, run: Runner, tool: Tool, now: Callable[[], float], policy_repos: Callable[[], list[str]], local_home: Path | None,
                progress: Callable[[str], None] = lambda _line: None) -> dict:
    if options.until <= options.since:
        raise Refused("--until must be after --since")
    dump, pi_state = pi_dump(options, tool, local_home)
    configured: list[str] = [] if options.only_repos else (policy_repos() if dump is None or not dump["bots"] else [b["repo"] for b in dump["bots"].values() if b.get("repo")])
    repos = sorted({*configured, *check_repos(options.repos)})
    if not repos:
        raise Refused("no repositories: this machine has no projects, so pass --repos OWNER/REPO[,OWNER/REPO] or --pi USER@HOST")
    owner_login = run(["api", "user", "--jq", ".login"]).strip()
    progress(f"Pi records: {pi_state['status']}")
    pulls = collect_pulls(home, run, owner_login, repos, options, progress)
    days = (options.until - options.since) / SECONDS_PER_DAY
    measures = compute_pull_measures(pulls, owner_login, options.until, load_rules(options.platform_rules))
    if dump:
        project_repos = {bot["project"]: bot["repo"] for bot in dump["bots"].values() if bot.get("project") and bot.get("repo")}
        pi_days = (dump["window"]["until"] - dump["window"]["since"]) / SECONDS_PER_DAY
        measures += compute_pi_measures(dump, pi_days)
        if dump["chief"]:
            measures.append(lead_time_measure(dump["chief"]["parts"], project_repos, merged_lookup(pulls), options.since, options.until))
    by_id = {m["id"]: m for m in measures}
    report: dict = {
        "schema": SCHEMA, "generated_at": iso(now()),
        "window": {"since": iso(options.since), "until": iso(options.until), "days": days},
        "population": {"rule": "Pull requests created in the window; cloud means a claude/ head branch or a claude.ai/code/session link in the body, and the headline rates use cloud PRs only.",
                       "repos": repos, "owner_login": owner_login, "origins": {r: sum(1 for p in pulls if p.repo == r and origin(p, owner_login) == "cloud") for r in repos}},
        "sources": {"github": {"pulls": len(pulls)}, "pi": pi_state},
        "metrics": by_id, "unavailable": [{"id": name, "reason": reason} for name, reason in UNAVAILABLE],
    }
    if options.reference:
        reference = json.loads(options.reference.read_text())
        if reference.get("schema") != REFERENCE_SCHEMA:
            raise Refused(f"{options.reference} is not a {REFERENCE_SCHEMA} file")
        report["reproduction"] = reproduce(by_id, reference)
    return report
