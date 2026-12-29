from __future__ import annotations

import contextlib
import fcntl
import json
from collections.abc import Callable, Collection, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from faker_kit_cron_list import last_run
from faker_kit_env import parse_env_file
from faker_kit_gh import PAGE_LIMIT, Refused, Runner, included_response, next_page_query, scrub, stamp_of
from faker_kit_github_events import EVERY_EVENT, PR_EVENTS
from faker_kit_guard.policy import Bot, Policy, PolicyError
from faker_kit_host import Tool, clean
from faker_kit_machine import ROUTE_JOBS, Machine, MachineError, github_events, route_url, routes, secret_env
from faker_kit_problem_loop import RESTART_NOTICE, Linker, read_state
from faker_kit_problem_loop import STEP_ERRORS as PROBLEM_ERRORS
from faker_kit_reports import SessionReports, crossings
from faker_kit_sign_ins import T3_KEY, SignIn
from faker_kit_subscriptions import SUBSCRIPTIONS_FILE, SubscriptionsError, sync_subscriptions
from faker_kit_told import LOOP_JOB

STATE_DIR = "webhooks"
STATE_FILE = "heal.json"
LOCK_FILE = "heal.lock"
BUDGET_SECONDS = 180.0
CALL_SECONDS = 20.0
MIN_CALL_SECONDS = 2.0
DAY_SECONDS = 86400.0
KEEP_SECONDS = 2 * DAY_SECONDS
NEWS_AGAIN_SECONDS = 3600.0
RENAME_EVERY_SECONDS = 6 * 3600.0
MAX_TRIES = 3
REFUSED_STATUSES = (401, 404)
RESENDS_PER_RUN = 30
RETRY_CAP = 3
PAGE = 100
WAKING_TYPES = (*PR_EVENTS, "issues")
GATEWAY_RESTART = "faker-kit gateway restart"
STEP_ERRORS = (Refused, OSError, ValueError, KeyError, TypeError)
SILENT_KINDS = ("local", "public")


class BudgetSpent(Exception):
    pass


class Ports(Protocol):
    run: Runner
    home: Path
    root: Path
    now: Callable[[], float]
    monotonic: Callable[[], float]
    tool: Tool

    def post(self, url: str, headers: dict[str, str], body: bytes) -> int | str: ...
    def gateway_answers(self) -> bool: ...
    def listener_base(self) -> str: ...
    def policy(self) -> Policy: ...
    def cord(self, bot: str | None) -> object | None: ...
    def kept_machine(self) -> Machine | None: ...
    def secrets_known(self) -> tuple[str, ...]: ...
    def adopt_renames(self) -> list[dict]: ...
    def github_hook(self, repo: str, url: str, events: list[str], secret: str, renew_secret: bool = False) -> str: ...
    def ping_routes(self, bot: str, hooks: list[dict], problem: str | None, public: bool = True, local: bool = True, attempts: int = ...) -> tuple[list[str], list[str]]: ...
    def job_state(self, bot: str, seconds: int = 60, names: Collection[str] | None = None) -> dict: ...
    def wake_state(self, bot: str, jobs: dict, expect_enabled: bool) -> tuple[str, str | None]: ...
    def spawn(self, argv: list[str]) -> None: ...
    def quiet_news(self) -> tuple[str, list[str]] | None: ...
    def launches_due(self) -> dict[str, list[str]]: ...
    def sign_ins(self) -> list[SignIn]: ...
    def write_private(self, path: Path, text: str) -> None: ...


@dataclass(frozen=True)
class Problem:
    key: str
    line: str
    confirm: int = 1
    silence: str | None = None


@dataclass
class Seen:
    since: float
    runs: int
    told: float | None = None


@dataclass
class Tries:
    count: int
    at: float
    attempt: int = 0


@dataclass
class Retried:
    at: str
    count: int


@dataclass
class PublicSeen:
    ok: bool
    at: float
    ok_at: float | None


@dataclass
class State:
    ran_at: float = 0.0
    renames_at: float = 0.0
    problems: dict[str, Seen] = field(default_factory=dict)
    redelivered: dict[str, Tries] = field(default_factory=dict)
    retried: dict[str, Retried] = field(default_factory=dict)
    public: dict[str, PublicSeen] = field(default_factory=dict)
    checked: dict[str, float] = field(default_factory=dict)
    sessions: dict[str, float] = field(default_factory=dict)
    news: dict[str, float] = field(default_factory=dict)

    @classmethod
    def read(cls, path: Path) -> State:
        try:
            data = json.loads(path.read_text())
            return cls(
                ran_at=float(data["ran_at"]),
                renames_at=float(data["renames_at"]),
                problems={str(k): Seen(float(v["since"]), int(v["runs"]), None if v["told"] is None else float(v["told"])) for k, v in data["problems"].items()},
                redelivered={str(k): Tries(int(v["count"]), float(v["at"]), int(v.get("attempt", 0))) for k, v in data["redelivered"].items()},
                retried={str(k): Retried(str(v["at"]), int(v["count"])) for k, v in data["retried"].items()},
                public={str(k): PublicSeen(bool(v["ok"]), float(v["at"]), None if v["ok_at"] is None else float(v["ok_at"])) for k, v in data["public"].items()},
                checked={str(k): float(v) for k, v in data.get("checked", {}).items()},
                sessions={str(k): float(v) for k, v in data.get("sessions", {}).items()},
                news={str(k): float(v) for k, v in data.get("news", {}).items()},
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return cls()


@dataclass
class BotReport:
    bot: str
    repo: str
    repaired: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    finished: bool = False
    local: str | None = None
    public: str | None = None
    public_before: PublicSeen | None = None


@dataclass(frozen=True)
class Attempt:
    id: int
    guid: str
    at: float
    status: int
    event: str
    action: str | None


@dataclass(frozen=True)
class Event:
    guid: str
    first_at: float
    last: Attempt

    @property
    def failed(self) -> bool:
        return failed_status(self.last.status)

    @property
    def accepted(self) -> bool:
        return 200 <= self.last.status < 300


@dataclass
class Report:
    bots: list[BotReport] = field(default_factory=list)
    machine: list[Problem] = field(default_factory=list)
    repaired: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    ran: bool = True
    partial: bool = False

    def as_json(self) -> dict:
        return {
            "ran": self.ran,
            "partial": self.partial,
            "told": self.lines,
            "repaired": self.repaired,
            "machine": [p.line for p in self.machine],
            "bots": [{"bot": b.bot, "repo": b.repo, "repaired": b.repaired, "problems": [p.line for p in b.problems], "local": b.local, "public": b.public} for b in self.bots],
        }


def failed_status(code: int) -> bool:
    return code in (0, *REFUSED_STATUSES, 408, 429) or code >= 500


def attempts_of(rows: list[dict]) -> list[Attempt]:
    found: list[Attempt] = []
    for row in rows:
        at, status, ident, guid, action = stamp_of(row.get("delivered_at")), row.get("status_code"), row.get("id"), row.get("guid"), row.get("action")
        if at is None or not isinstance(guid, str) or not all(isinstance(n, int) and not isinstance(n, bool) for n in (status, ident)):
            continue
        found.append(Attempt(int(str(ident)), guid, at, int(str(status)), str(row.get("event") or ""), action if isinstance(action, str) else None))
    return found


def events_of(attempts: list[Attempt]) -> list[Event]:
    grouped: dict[str, list[Attempt]] = {}
    for attempt in attempts:
        grouped.setdefault(attempt.guid, []).append(attempt)
    return [Event(guid, min(a.at for a in group), max(group, key=lambda a: (a.at, a.id))) for guid, group in grouped.items()]


def wanted_event(kind: str, event: Event) -> bool:
    made = ROUTE_JOBS[kind]
    named = next((f["equals"] for f in made.filters if f.get("field") == "action" and "equals" in f), None)
    listed = EVERY_EVENT in made.events or event.last.event in made.events
    return event.last.event != "ping" and listed and (named is None or event.last.action == named)


def lost_events(kind: str, events: list[Event], since: float, resent: dict[str, Tries]) -> list[Event]:
    failed = [e for e in events if e.first_at >= since and wanted_event(kind, e) and e.failed and (e.guid not in resent or resent[e.guid].attempt != e.last.id)]
    return sorted(failed, key=lambda e: (e.last.event not in WAKING_TYPES, e.first_at))


def recovered_events(kind: str, events: list[Event], since: float) -> list[Event]:
    recent = sorted((e for e in events if e.first_at >= since and wanted_event(kind, e)), key=lambda e: e.first_at)
    return recent[-1:] if EVERY_EVENT in ROUTE_JOBS[kind].events else recent


def hook_url(hook: dict) -> str:
    config = hook.get("config")
    return str(config.get("url") or "") if isinstance(config, dict) else ""


def hook_healthy(hook: dict, events: list[str]) -> bool:
    return hook.get("active") is True and set(hook.get("events") or ()) == set(events)


def listing(text: str) -> list[dict]:
    data = json.loads(text or "[]")
    if not isinstance(data, list):
        raise Refused("GitHub answered with something that is not a list")
    return [row for row in data if isinstance(row, dict)]


@contextlib.contextmanager
def bounded(kit: Ports, seconds: float) -> Iterator[Callable[[], float]]:
    inner = kit.run
    deadline = kit.monotonic() + seconds

    def left() -> float:
        return deadline - kit.monotonic()

    def run(args: list[str], input: str | None = None) -> str:
        remaining = left()
        if remaining < MIN_CALL_SECONDS:
            raise BudgetSpent
        return inner(args, input, timeout=min(remaining, CALL_SECONDS), wall=remaining)

    kit.run = run
    try:
        yield left
    finally:
        kit.run = inner


@contextlib.contextmanager
def exclusive(folder: Path) -> Iterator[bool]:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / LOCK_FILE).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


class WebhookHeal:
    def __init__(self, kit: Ports) -> None:
        self.kit = kit
        self.dir = kit.home / STATE_DIR
        self.now = kit.now()
        self.state = State()
        self.base = ""
        self.left: Callable[[], float] = lambda: BUDGET_SECONDS

    def run(self) -> Report:
        with exclusive(self.dir) as free:
            return self.locked() if free else Report(ran=False)

    def locked(self) -> Report:
        self.state = State.read(self.dir / STATE_FILE)
        try:
            machine = self.kit.kept_machine()
        except MachineError as err:
            line = f"Webhook checks are off: this machine's saved configuration cannot be read ({self.text(str(err))}). The owner fixes machine.yaml, then runs faker-kit refresh."
            return self.settle(Report(), [Problem("config:machine", line)], ["config:"])
        if machine is None or not machine.webhook_url:
            return Report(ran=False)
        self.base = machine.webhook_url
        report, judged = Report(), ["config:"]
        found: list[Problem] = []
        with bounded(self.kit, BUDGET_SECONDS) as left:
            self.left = left
            try:
                self.renames(report, found, judged)
                self.check_all(report)
                self.problem_step(report, found, judged)
            except BudgetSpent:
                report.partial = True
        self.session_step(report)
        self.news_step(report)
        self.sign_in_step(found, judged)
        judged += [f"bot:{b.bot}:" for b in report.bots if b.finished]
        if not report.partial:
            found += self.outage(report)
            judged.append("outage:")
        found += [p for b in report.bots if b.finished for p in b.problems]
        return self.settle(report, found, judged)

    def text(self, raw: str) -> str:
        return clean(scrub(raw), self.kit.secrets_known())

    def renames(self, report: Report, found: list[Problem], judged: list[str]) -> None:
        if self.now - self.state.renames_at < RENAME_EVERY_SECONDS:
            return
        try:
            rows = self.kit.adopt_renames()
        except (*STEP_ERRORS, PolicyError):
            return
        self.state.renames_at = self.now
        judged.append("rename:")
        for row in rows:
            if row.get("adopted"):
                report.repaired.append(f"project {row['project']} follows its repository rename {row['from']} -> {row['to']}")
            elif row.get("different_repository"):
                found.append(Problem(f"rename:{row['bot']}", f"Project {row['project']}: {self.text(str(row['reason']))}. The owner checks which repository the project follows."))

    def problem_step(self, report: Report, found: list[Problem], judged: list[str]) -> None:
        linker = None
        try:
            held = read_state(self.kit.home)
            if held is not None:
                bot = self.kit.policy().bot(held["bot"])
                linker = Linker(self.kit, bot, self.base, lambda: int(max(MIN_CALL_SECONDS, min(self.left(), CALL_SECONDS))))
                linker.ensure()
        except (*PROBLEM_ERRORS, PolicyError) as err:
            owner = f"faker-kit webhooks problem-loop --project {linker.project if linker else 'P'}"
            found.append(Problem("problem-loop", f"Pal's problem reports and release results may not reach the bot: {self.text(str(err))}. The owner runs: {owner}", confirm=2))
        finally:
            if linker is not None:
                report.repaired += [f"problem-loop: {line}" for line in linker.changed]
                if "plugin" in linker.changed:
                    found.append(Problem("problem-loop:restart", f"Pal's problem reports wait for a gateway restart: {RESTART_NOTICE}."))
        judged.append("problem-loop")

    def projects(self) -> list[Bot]:
        return sorted((b for b in self.kit.policy().bots.values() if b.role == "project" and b.repo), key=lambda b: (self.state.checked.get(b.name, 0.0), b.name))

    def check_all(self, report: Report) -> None:
        env = parse_env_file(self.kit.root / ".env")
        for bot in self.projects():
            mine = BotReport(bot.name, str(bot.repo))
            report.bots.append(mine)
            self.check_bot(mine, bot, env.get(secret_env(bot.name), ""))
            mine.finished = True
            self.state.checked[bot.name] = self.now

    def check_bot(self, mine: BotReport, bot: Bot, secret: str) -> None:
        if not secret:
            mine.problems.append(
                Problem(
                    f"bot:{bot.name}:secret",
                    f"{bot.project} has no webhook secret saved on this machine, so its GitHub hooks cannot be checked. "
                    f"The owner runs: faker-kit add-project {bot.repo} --bot {bot.name} --project {bot.project}",
                )
            )
            self.guarded(mine, bot, "job", self.job_step, mine, bot)
            return
        ids = self.guarded(mine, bot, "github", self.hooks_step, mine, bot, secret)
        self.guarded(mine, bot, "route", self.route_step, mine, bot, secret)
        self.ping_step(mine, bot)
        if isinstance(ids, dict) and mine.local == "ok" and mine.public == "ok":
            self.guarded(mine, bot, "github", self.deliveries_step, mine, bot, ids, secret)
        self.guarded(mine, bot, "job", self.job_step, mine, bot)

    def guarded(self, mine: BotReport, bot: Bot, what: str, step: Callable[..., object], *args: object) -> object:
        try:
            return step(*args)
        except SubscriptionsError as err:
            mine.problems.append(
                Problem(
                    f"bot:{bot.name}:route",
                    f"GitHub events for {bot.project} cannot reach its bot: the gateway's route file {SUBSCRIPTIONS_FILE} cannot be written "
                    f"({self.text(str(err))}). The owner checks that file's permissions.",
                )
            )
        except STEP_ERRORS as err:
            lines = {
                "github": f"The GitHub webhooks of {bot.project} ({bot.repo}) cannot be read or repaired ({self.text(str(err))}). "
                "The owner checks that this machine's GitHub login can manage webhooks there.",
                "route": f"The webhook routes of {bot.project} cannot be checked on this machine ({self.text(str(err))}). The owner runs: faker-kit refresh",
                "job": f"The babysit job of {bot.project} cannot be checked or restarted ({self.text(str(err))}). The owner runs: hermes -p {bot.name} cron list",
            }
            mine.problems.append(Problem(f"bot:{bot.name}:{what}", lines[what], confirm=2))
        return None

    def hooks_step(self, mine: BotReport, bot: Bot, secret: str) -> dict[str, int]:
        found = listing(self.kit.run(["api", f"repos/{mine.repo}/hooks?per_page={PAGE}"]))
        ids: dict[str, int] = {}
        for name, route in routes(bot.name).items():
            url, events = route_url(self.base, bot.name, name), github_events(route)
            same = [h for h in found if hook_url(h) == url]
            keep = next((h for h in same if hook_healthy(h, events)), same[0] if same else None)
            for extra in (h for h in same if h is not keep):
                self.kit.run(["api", "-X", "DELETE", f"repos/{mine.repo}/hooks/{int(extra['id'])}"])
                mine.repaired.append(f"removed a duplicate GitHub hook of {name}")
            if keep is None or not hook_healthy(keep, events):
                mine.repaired.append(f"GitHub hook of {name} {self.kit.github_hook(mine.repo, url, events, secret)}")
            if keep is not None:
                ids[name] = int(keep["id"])
        return ids

    def route_step(self, mine: BotReport, bot: Bot, secret: str) -> None:
        if sync_subscriptions(self.kit.root, bot.name, secret):
            mine.repaired.append("the gateway's stored webhook routes were rewritten")

    def ping_step(self, mine: BotReport, bot: Bot) -> None:
        url = route_url(self.base, bot.name, next(iter(routes(bot.name))))
        probe: list[dict] = [{"url": url}]
        self.kit.ping_routes(bot.name, probe, None, public=True, local=True, attempts=1)
        hook = probe[0]
        mine.local = str(hook.get("ping"))
        if mine.local != "ok":
            silent = mine.local.startswith("unreachable")
            mine.problems.append(
                Problem(
                    f"bot:{bot.name}:local",
                    f"The gateway does not serve the webhook routes of {bot.project} (it answered {mine.local}). The owner runs: {GATEWAY_RESTART}",
                    confirm=2 if silent else 1,
                    silence="local" if silent else None,
                )
            )
            return
        mine.public = str(hook.get("public_ping"))
        mine.public_before = self.state.public.get(bot.name)
        ok_at = self.now if mine.public == "ok" else (mine.public_before.ok_at if mine.public_before else None)
        self.state.public[bot.name] = PublicSeen(mine.public == "ok", self.now, ok_at)
        if mine.public != "ok":
            cause = str(hook.get("public_cause"))
            silent = cause == "no_answer"
            mine.problems.append(
                Problem(
                    f"bot:{bot.name}:public",
                    f"GitHub events for {bot.project} cannot reach this machine: {hook.get('public_why')}",
                    confirm=2 if silent or cause.startswith("answered_5") else 1,
                    silence="public" if silent else None,
                )
            )

    def deliveries_step(self, mine: BotReport, bot: Bot, ids: dict[str, int], secret: str) -> None:
        floor = self.now - DAY_SECONDS
        before = mine.public_before
        for name, route in routes(bot.name).items():
            if name not in ids:
                continue
            kind = name.removeprefix(f"{bot.name}-")
            events = events_of(self.attempts(f"repos/{mine.repo}/hooks/{ids[name]}/deliveries?per_page={PAGE}", floor))
            wanted = lost_events(kind, events, floor, self.state.redelivered)
            if before is not None and not before.ok:
                wanted += [e for e in recovered_events(kind, events, max(floor, before.ok_at or 0.0)) if e not in wanted]
            if self.signature_refused(kind, events, floor):
                self.kit.github_hook(mine.repo, route_url(self.base, bot.name, name), github_events(route), secret, renew_secret=True)
                mine.repaired.append(f"GitHub hook of {name} got this machine's secret again")
            self.redeliver(mine, bot, name, kind, ids[name], wanted)

    def attempts(self, path: str, floor: float) -> list[Attempt]:
        newest = attempts_of(listing(self.kit.run(["api", path])))
        if len(newest) < PAGE or min(a.at for a in newest) <= floor:
            return newest
        return list({a.id: a for a in [*self.failures(path, floor), *newest]}.values())

    def failures(self, path: str, floor: float) -> list[Attempt]:
        found: list[Attempt] = []
        endpoint, _, query = f"{path}&status=failure".partition("?")
        for _page in range(PAGE_LIMIT):
            _, headers, body = included_response(self.kit.run(["api", "--include", f"{endpoint}?{query}"]))
            page = attempts_of(listing(body))
            found += page
            following = next_page_query(headers.get("link"))
            if following is None or not page or min(a.at for a in page) <= floor:
                return found
            query = following
        raise Refused(f"more than {PAGE_LIMIT * PAGE} failed deliveries in a day")

    def signature_refused(self, kind: str, events: list[Event], since: float) -> bool:
        newest = max((e for e in events if e.last.at >= since and wanted_event(kind, e)), key=lambda e: (e.last.at, e.last.id), default=None)
        if newest is None or newest.last.status not in REFUSED_STATUSES:
            return False
        tries = self.state.redelivered.get(newest.guid)
        return tries is None or tries.count < MAX_TRIES

    def redeliver(self, mine: BotReport, bot: Bot, name: str, kind: str, hook: int, wanted: list[Event]) -> None:
        tries = {event.guid: self.state.redelivered.get(event.guid, Tries(0, self.now)) for event in wanted}
        stuck = [e for e in wanted if tries[e.guid].count >= MAX_TRIES and e.failed and e.last.event in WAKING_TYPES]
        if stuck:
            more = f" and {len(stuck) - 1} more" if len(stuck) > 1 else ""
            mine.problems.append(
                Problem(
                    f"bot:{bot.name}:stuck:{kind}:{stuck[0].guid}",
                    f"GitHub could not deliver the {stuck[0].last.event} event {stuck[0].guid[:8]}{more} of {bot.project} after {MAX_TRIES} tries, "
                    f"so its bot may have missed it. The owner opens Settings > Webhooks > Recent deliveries of {mine.repo} and redelivers it.",
                )
            )
        for event in [e for e in wanted if tries[e.guid].count < MAX_TRIES][:RESENDS_PER_RUN]:
            self.kit.run(["api", "-X", "POST", f"repos/{mine.repo}/hooks/{hook}/deliveries/{event.last.id}/attempts"])
            self.state.redelivered[event.guid] = Tries(tries[event.guid].count + 1, self.now, event.last.id)
            mine.repaired.append(f"asked GitHub to redeliver the {event.last.event} event {event.guid[:8]} of {name}")

    def session_step(self, report: Report) -> None:
        current: set[str] = set()
        try:
            bots = self.projects()
        except PolicyError:
            return
        try:
            launches = self.kit.launches_due()
        except (*STEP_ERRORS, PolicyError):
            launches = {}
        for bot in bots:
            crossed = [*crossings(SessionReports(self.kit.home, bot.name, lambda: self.now).all(), self.now), *launches.get(bot.name, [])]
            current |= {f"{bot.name}|{key}" for key in crossed}
            fresh = [f"{bot.name}|{key}" for key in crossed if f"{bot.name}|{key}" not in self.state.sessions]
            if not fresh or self.kit.cord(bot.name) is not None:
                continue
            try:
                jobs = self.kit.job_state(bot.name, int(CALL_SECONDS))
                state, _ = self.kit.wake_state(bot.name, jobs, True)
                if state != "ok":
                    continue
                self.kit.spawn(["hermes", "-p", bot.name, "cron", "run", str(next(iter(jobs["copies"].values()))[0]["id"])])
            except STEP_ERRORS:
                continue
            self.state.sessions.update(dict.fromkeys(fresh, self.now))
            report.repaired.append(f"{bot.name}: started the babysit job because a coding session went quiet, never reported or finished with its work still open, or a failed launch is due again")
        self.state.sessions = {key: at for key, at in self.state.sessions.items() if key in current}

    def sign_in_step(self, found: list[Problem], judged: list[str]) -> None:
        judged.append(T3_KEY)
        for sign_in in self.kit.sign_ins():
            judged.append(sign_in.key)
            line = sign_in.line(self.now)
            if line is not None:
                found.append(Problem(sign_in.key, line))

    def news_step(self, report: Report) -> None:
        try:
            found = self.kit.quiet_news()
        except (*STEP_ERRORS, PolicyError):
            return
        if found is None:
            return
        chief, keys = found
        self.state.news = {key: at for key, at in self.state.news.items() if key in keys}
        fresh = [key for key in keys if self.now - self.state.news.get(key, 0.0) >= NEWS_AGAIN_SECONDS]
        if not fresh or self.kit.cord(chief) is not None:
            return
        try:
            copies = self.kit.job_state(chief, int(CALL_SECONDS), (LOOP_JOB,)).get("copies", {}).get(LOOP_JOB, [])
            if len(copies) != 1 or not copies[0]["enabled"]:
                return
            self.kit.spawn(["hermes", "-p", chief, "cron", "run", str(copies[0]["id"]), "--if-needed"])
        except STEP_ERRORS:
            return
        self.state.news.update(dict.fromkeys(keys, self.now))
        report.repaired.append(f"{chief}: started the loop job because a coding session went silent or a part was not picked up")

    def job_step(self, mine: BotReport, bot: Bot) -> None:
        jobs = self.kit.job_state(bot.name, int(max(MIN_CALL_SECONDS, min(self.left(), CALL_SECONDS))))
        state, cause = self.kit.wake_state(bot.name, jobs, True)
        if state == "paused":
            job = next(found[0] for found in jobs["copies"].values() if found and not found[0]["enabled"])
            mine.problems.append(
                Problem(f"bot:{bot.name}:paused", f"GitHub events for {bot.project} arrive but do nothing while its babysit job is paused. To resume: hermes -p {bot.name} cron resume {job['id']}")
            )
        elif state == "failed":
            mine.problems.append(Problem(f"bot:{bot.name}:wake", f"GitHub events for {bot.project} do nothing: {self.text(str(cause))}", confirm=2))
        elif state == "ok":
            self.retry_run(mine, bot, next(iter(jobs["copies"].values()))[0])

    def retry_run(self, mine: BotReport, bot: Bot, job: dict) -> None:
        last = last_run(job)
        if last is None or last.finished:
            self.state.retried.pop(bot.name, None)
            return
        try:
            ran = datetime.fromisoformat(last.at).timestamp()
        except ValueError:
            return
        done = self.state.retried.get(bot.name)
        if ran < self.now - DAY_SECONDS or (done is not None and done.at == last.at):
            return
        if done is not None and done.count >= RETRY_CAP:
            mine.problems.append(Problem(f"bot:{bot.name}:failing", f"The babysit job of {bot.project} failed again after {RETRY_CAP} retries. The owner checks: hermes -p {bot.name} cron list"))
            return
        self.kit.spawn(["hermes", "-p", bot.name, "cron", "run", str(job["id"])])
        self.state.retried[bot.name] = Retried(last.at, done.count + 1 if done else 1)
        mine.repaired.append("started the babysit job again after its last run failed")

    def outage(self, report: Report) -> list[Problem]:
        pinged = [b for b in report.bots if b.finished and b.local is not None]
        kinds = {kind for kind in SILENT_KINDS if pinged and all(any(p.silence == kind for p in b.problems) for b in pinged)}
        if not kinds:
            return []
        for b in pinged:
            b.problems = [p for p in b.problems if p.silence is None]
        if "local" in kinds:
            return [
                Problem("outage:machine", f"The gateway on this machine is not answering, so GitHub events for every project are lost until it is back. The owner runs: {GATEWAY_RESTART}", confirm=2)
            ]
        return [
            Problem(
                "outage:machine",
                f"The public webhook address {urlsplit(self.base).hostname} gives no answer for any project, so GitHub events cannot reach this machine. "
                "The owner checks that the tunnel service runs and the network is up.",
                confirm=2,
            )
        ]

    def settle(self, report: Report, found: list[Problem], judged: list[str]) -> Report:
        report.machine = [p for p in found if not p.key.startswith("bot:")]
        tracked = {key: seen for key, seen in self.state.problems.items() if not any(key.startswith(prefix) for prefix in judged)}
        for problem in found:
            before = self.state.problems.get(problem.key)
            seen = Seen(before.since if before else self.now, before.runs + 1 if before else 1, before.told if before else None)
            if seen.runs >= problem.confirm and (seen.told is None or self.now - seen.told >= DAY_SECONDS):
                report.lines.append(problem.line)
                seen.told = self.now
            tracked[problem.key] = seen
        self.state.problems = tracked
        self.state.ran_at = self.now
        self.state.redelivered = {guid: tries for guid, tries in self.state.redelivered.items() if self.now - tries.at < KEEP_SECONDS}
        report.repaired += [f"{b.bot}: {line}" for b in report.bots for line in b.repaired]
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.kit.write_private(self.dir / STATE_FILE, json.dumps(asdict(self.state), sort_keys=True))
        return report


def heal(kit: Ports) -> Report:
    return WebhookHeal(kit).run()


def connect_problem_loop(kit: Ports, bot: Bot) -> dict:
    with exclusive(kit.home / STATE_DIR) as free:
        if not free:
            raise Refused("a webhook check is running; run this command again in a few minutes")
        machine = kit.kept_machine()
        if machine is None or not machine.webhook_url:
            raise Refused("this machine has no public webhook address, so nothing was changed")
        return Linker(kit, bot, machine.webhook_url).ensure()
