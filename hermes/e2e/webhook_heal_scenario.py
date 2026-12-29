from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import yaml
from faker_kit import spawn_detached
from faker_kit_machine import github_events, route_url, routes, secret_env, session_route_name
from faker_kit_public_path import Redirected
from faker_kit_reports import SessionReports
from gate_scenario import QUIET
from kanban_scenario import Board
from pickup_scenario import card_body
from wake_gate_scenario import Gates
from webhook_hot_load_scenario import PalReader, delivery

if TYPE_CHECKING:
    from run_dispatch_e2e import Ctx, Run

OWNER = "Codertocat"
BOOTSTRAP = "ong-xay"
CHIEF = "ba-truong"
BASE = "https://hermes.example.com"
PEOPLE = {"aa-bot": ("aa", "acme/aa"), "bb-bot": ("bb", "acme/bb"), "cc-bot": ("cc", "acme/cc")}
PR_HOOK, ISSUES_HOOK = 11, 12
DAY = 86400
DOWN = "unreachable (ConnectionRefusedError)"
SILENT_PUBLIC = "unreachable (TimeoutError)"
LOGIN = Redirected(302, "https://team.cloudflareaccess.com/cdn-cgi/access/login")
SIGN_PREFIX = "heal-e2e-secret-"


def iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def delivery_time(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.885069284Z", time.gmtime(epoch))


def stamped(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat()


def machine_yaml(url: bool = True, bots: dict[str, tuple[str, str]] | None = None) -> str:
    projects = "".join(f"  - bot: {bot}\n    project: {project}\n    repo: {repo}\n" for bot, (project, repo) in (bots or PEOPLE).items())
    hooks = f"webhooks:\n  url: {BASE}\n  tunnel: hermes\n" if url else ""
    return (
        f"version: 1\nbootstrap_bot: {BOOTSTRAP}\nclaude_subscription: false\nguard:\n  trusted_authors:\n    - {OWNER}\n  ask_owner: false\n  max_in_flight_total: 500\n"
        f"projects:\n{projects}{hooks}chief:\n  bot: {CHIEF}\n"
    )


def route_of(call: list[str]) -> str:
    return next(token for index, token in enumerate(call[1:], 1) if token.startswith("repos/") or token in ("user", "graphql"))


class Net:
    def __init__(self, reader: PalReader) -> None:
        self.reader = reader
        self.local: dict[str, object] = {}
        self.public: dict[str, object] = {}
        self.sent: list[tuple[str | None, str]] = []

    def __call__(self, url: str, headers: dict[str, str], body: bytes) -> int | str:
        parts = urlsplit(url)
        if not parts.path.startswith("/p/"):
            return self.reader(url, headers, body)  # type: ignore[no-any-return]
        bot = parts.path.split("/")[2]
        self.sent.append((parts.hostname, parts.path))
        table = self.local if parts.hostname == "127.0.0.1" else self.public
        forced = table.get(bot, table.get("*"))
        return forced if forced is not None else self.reader(url, headers, body)  # type: ignore[return-value]

    def reset(self) -> None:
        self.local.clear()
        self.public.clear()


class Bed:
    def __init__(self, run: Run, bots: dict[str, tuple[str, str]] | None = None, url: bool = True) -> None:
        self.run = run
        self.bots = bots or PEOPLE
        self.spawned: list[list[str]] = []
        run.team.joinpath("machine.yaml").write_text(machine_yaml(url, self.bots))
        entries = {BOOTSTRAP: {"role": "bootstrap"}, CHIEF: {"role": "chief"}, **{bot: {"role": "project", "project": project, "repo": repo} for bot, (project, repo) in self.bots.items()}}
        run.team.joinpath("bots.yaml").write_text(yaml.safe_dump({"version": 1, "bots": entries}))
        run.hermes.joinpath(".env").write_text("".join(f"{secret_env(bot)}={SIGN_PREFIX}{project}\n" for bot, (project, _) in self.bots.items()))
        for bot, (project, _) in self.bots.items():
            folder = run.hermes / "profiles" / bot
            folder.mkdir(parents=True, exist_ok=True)
            folder.joinpath("jobs.json").write_text(
                json.dumps([{"id": f"job-{project}", "name": "faker-kit-babysit", "schedule": "every 6h", "enabled": True, "last_run": f"{stamped(run.clock - 3600)}  ok"}])
            )
        first = next(iter(self.bots.values()))[1]
        run.update_gh(lambda state: self.seed(state, first))
        self.reader = PalReader(run.hermes)
        self.net = Net(self.reader)
        self.mark = 0

    def seed(self, state: dict, first: str) -> None:
        state["repo"] = first
        state["alt"] = {}
        for bot, (_, repo) in self.bots.items():
            target = state if repo == first else state["alt"].setdefault(repo, {"repo": repo})
            target["hooks"] = [
                {"id": hook, "active": True, "events": github_events(route), "config": {"url": route_url(BASE, bot, name), "secret": "x", "content_type": "json"}}
                for hook, (name, route) in zip((PR_HOOK, ISSUES_HOOK), routes(bot).items(), strict=True)
            ]
            target["deliveries"] = {}

    def secret(self, bot: str) -> str:
        return SIGN_PREFIX + self.bots[bot][0]

    def gh(self, repo: str, change: Callable[[dict], None]) -> None:
        def apply(state: dict) -> None:
            change(state if state["repo"] == repo else state["alt"][repo])

        self.run.update_gh(apply)

    def repo_state(self, repo: str) -> dict:
        state = self.run.gh_now()
        return state if state["repo"] == repo else state["alt"][repo]

    def deliveries(self, repo: str, hook: int, rows: list[dict]) -> None:
        self.gh(repo, lambda state: state.setdefault("deliveries", {}).__setitem__(str(hook), rows))

    def row(self, ident: int, guid: str, event: str, status: int, age: float, action: str | None = None) -> dict:
        return {"id": ident, "guid": guid, "delivered_at": delivery_time(self.run.clock - age), "redelivery": False, "duration": 0.3,
                "status": "x", "status_code": status, "event": event, "action": action}

    def job(self, bot: str, change: Callable[[dict], None]) -> None:
        path = self.run.hermes / "profiles" / bot / "jobs.json"
        jobs = json.loads(path.read_text())
        change(jobs[0])
        path.write_text(json.dumps(jobs))

    def advance(self, seconds: float) -> None:
        self.run.clock += seconds

    def heal(self, *flags: str, bot: str | None = CHIEF, wiring: dict | None = None, advance: float = 0.0) -> tuple[int, str, str]:
        self.advance(advance)
        self.mark = len(self.calls())
        return self.run.kit("webhooks", "heal", *flags, bot=bot, post=self.net, wiring={"spawn": self.spawned.append, **(wiring or {})})

    def told(self, advance: float = 600.0, **kw: object) -> list[str]:
        code, out, err = self.heal("--json", advance=advance, **kw)  # type: ignore[arg-type]
        assert code == 0 and not err, (code, err)
        return json.loads(out)["told"]

    def report(self, advance: float = 600.0, **kw: object) -> dict:
        code, out, err = self.heal("--json", advance=advance, **kw)  # type: ignore[arg-type]
        assert code == 0 and not err, (code, err)
        return json.loads(out)

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.run.gh_log.read_text().splitlines()]

    def since(self) -> list[list[str]]:
        return self.calls()[self.mark :]

    def writes(self) -> list[tuple[str, str]]:
        return [(call[call.index("-X") + 1], route_of(call)) for call in self.since() if "-X" in call]

    def posts(self) -> list[str]:
        return [path for method, path in self.writes() if method == "POST" and path.endswith("/attempts")]

    def hermes_calls(self) -> list[list[str]]:
        log = self.run.hermes / "hermes-calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def state(self) -> dict:
        return json.loads((self.run.team / "webhooks" / "heal.json").read_text())

    def listings(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for call in self.since():
            match = re.match(r"repos/([^/]+/[^/]+)/hooks", route_of(call)) if call[:1] == ["api"] else None
            if match:
                found[match[1]] = found.get(match[1], 0) + 1
        return found


def webhook_heal_scenario(c: Ctx) -> None:
    hooks_scenario(c.run("heal-hooks"))
    deliveries_scenario(c.run("heal-deliveries"))
    redirect_scenario(c.run("heal-redirect"))
    jobs_scenario(c.run("heal-jobs"))
    outage_scenario(c.run("heal-outage"))
    state_scenario(c.run("heal-state"))
    slow_machine_scenario(c.run("heal-slow"))
    rename_scenario(c.run("heal-rename"))
    rate_limit_scenario(c.run("heal-rate"))
    watchdog_scenario(c.run("heal-watchdog"))
    sign_in_scenario(c.run("heal-sign-ins"))


def hooks_scenario(run: Run) -> None:
    bed = Bed(run)
    code, out, err = bed.heal()
    state_file = run.team / "webhooks" / "heal.json"
    run.step(
        "a healthy first run prints nothing, exits 0, writes nothing to GitHub, and keeps its state in a private 0600 file in a 0700 folder",
        (code, out, err) == (0, "", "")
        and bed.writes() == []
        and stat.S_IMODE(state_file.stat().st_mode) == 0o600
        and stat.S_IMODE(state_file.parent.stat().st_mode) == 0o700
        and json.loads(state_file.read_text())["problems"] == {},
        json.dumps([code, out, err, bed.writes()]),
    )
    store = json.loads((run.hermes / "webhook_subscriptions.json").read_text())
    run.step(
        "the first run stores the pr, issues and session routes of every bot for the gateway and its signed pings reach each route through the local listener and the public address",
        sorted(store) == sorted(name for bot in PEOPLE for name in (*routes(bot), session_route_name(bot)))
        and sorted({(h, p.split("/")[2]) for h, p in bed.net.sent}) == sorted((h, bot) for bot in PEOPLE for h in ("127.0.0.1", "hermes.example.com")),
        json.dumps(sorted(store)),
    )
    code, out, err = bed.heal(advance=600)
    run.step(
        "a second healthy run costs three GitHub calls per repository, one hooks listing and one deliveries page per hook, and makes no other GitHub call",
        (code, out, err) == (0, "", "") and bed.listings() == {repo: 3 for _, repo in PEOPLE.values()} and len([c for c in bed.since() if c[:1] == ["api"]]) == 9 and bed.writes() == [],
        json.dumps([bed.listings(), len(bed.since())]),
    )

    aa, bb, cc = (PEOPLE[b][1] for b in PEOPLE)
    bed.gh(aa, lambda s: s.update(hooks=[h for h in s["hooks"] if h["id"] != PR_HOOK]))
    bed.gh(bb, lambda s: s["hooks"][1].update(active=False))
    bed.gh(cc, lambda s: (s["hooks"][0].update(events=["push", "issues", "check_run", "status"]), s["hooks"].append({**s["hooks"][1], "id": 13})))
    report = bed.report()
    kinds = sorted((method, path) for method, path in bed.writes())
    hooks_now = {repo: bed.repo_state(repo)["hooks"] for repo in (aa, bb, cc)}
    run.step(
        "a missing hook is created, an inactive one and one with four events are patched to the kit's, and a duplicate of a route is deleted; nothing is printed and a healthy hook is not rewritten",
        report["told"] == []
        and kinds == [("DELETE", f"repos/{cc}/hooks/13"), ("PATCH", f"repos/{bb}/hooks/{ISSUES_HOOK}"), ("PATCH", f"repos/{cc}/hooks/{PR_HOOK}"), ("POST", f"repos/{aa}/hooks")]
        and all(
            h["active"] and set(h["events"]) == set(github_events(routes(bot)[name]))
            for bot, repo in ((b, v[1]) for b, v in PEOPLE.items())
            for h in hooks_now[repo]
            for name in routes(bot)
            if h["config"]["url"] == route_url(BASE, bot, name)
        )
        and len(hooks_now[cc]) == 2
        and any("created" in line for line in report["repaired"])
        and any("duplicate" in line for line in report["repaired"]),
        json.dumps([kinds, report["repaired"]]),
    )
    code, out, err = bed.heal(advance=600)
    run.step("the next run finds every hook healthy and writes nothing", (code, out, err) == (0, "", "") and bed.writes() == [], json.dumps(bed.writes()))

    bed.gh(bb, lambda s: s.update(fail_reads=["hooks"]))
    bed.gh(aa, lambda s: s["hooks"][0].update(active=False))
    first = bed.report()
    run.step(
        "one repository's GitHub error does not stop the others: the other bots are checked and repaired in the same run, and the failing one is not told after one run",
        first["told"] == []
        and any(m == "PATCH" and p.startswith(f"repos/{aa}/hooks/") for m, p in bed.writes())
        and bed.listings().get(cc) == 3
        and any("aa-bot" in line for line in first["repaired"]),
        json.dumps(first)[:300],
    )
    second = bed.report()
    run.step(
        "the same error on the second run is told once, in one line naming the project and repository with what the owner checks",
        len(second["told"]) == 1 and "bb" in second["told"][0] and bb in second["told"][0] and "cannot be read or repaired" in second["told"][0] and "GitHub login" in second["told"][0],
        json.dumps(second["told"]),
    )
    run.step("a problem that stays is not told again on the next run", bed.told() == [], "silent")
    bed.advance(DAY)
    again = bed.told()
    run.step("a problem that stays is told again after a day", len(again) == 1 and "bb" in again[0], json.dumps(again))
    bed.gh(bb, lambda s: s.update(fail_reads=[]))
    cleared = bed.told()
    bed.gh(bb, lambda s: s.update(fail_reads=["hooks"]))
    first_again = bed.told()
    run.step(
        "once GitHub answers again the problem is forgotten, so a new failure needs two runs again",
        cleared == [] and first_again == [] and "bot:bb-bot:github" in bed.state()["problems"],
        json.dumps(bed.state()["problems"])[:200],
    )
    bed.gh(bb, lambda s: s.update(fail_reads=[]))

    project_code, project_out, project_err = bed.heal(bot="aa-bot")
    run.step("a project bot may not run it", project_code == 1 and "not one of its commands" in project_err and project_out == "", project_err.strip()[:200])
    bootstrap = bed.heal(bot=BOOTSTRAP)
    owner = bed.heal(bot=None)
    run.step(
        "the chief's, the bootstrap bot's and the owner's shell run it and print nothing when nothing needs the owner",
        bootstrap == (0, "", "") and owner == (0, "", ""),
        json.dumps([bootstrap, owner]),
    )
    guarded_text = "".join(
        [out, err, run.gh_log.read_text(), (run.team / "webhooks" / "heal.json").read_text(), " ".join(" ".join(c) for c in bed.spawned), *(" ".join(c) for c in bed.hermes_calls())]
    )
    run.step("no webhook secret appears in any output, state file, GitHub call or Hermes call of the run", SIGN_PREFIX not in guarded_text, "checked")


def deliveries_scenario(run: Run) -> None:
    bed = Bed(run, {"aa-bot": PEOPLE["aa-bot"], "bb-bot": PEOPLE["bb-bot"]})
    aa, bb = PEOPLE["aa-bot"][1], PEOPLE["bb-bot"][1]
    assert bed.heal() == (0, "", "")
    pr = "pull_request"
    bed.deliveries(
        aa,
        PR_HOOK,
        [
            bed.row(5, "g-new", pr, 502, 300, "synchronize"),
            bed.row(4, "g-mid", "push", 200, 900),
            bed.row(3, "g-old", "check_run", 429, 1500, "completed"),
            bed.row(2, "g-star", "star", 502, 2000, "created"),
            bed.row(1, "g-ping", "ping", 502, 2100),
        ],
    )
    report = bed.report()
    resent = [r["guid"] for r in bed.repo_state(aa)["redeliveries"]]
    run.step(
        "every failed delivery is redelivered once, an older one before a success too, the types that can wake the bot first and oldest first, and a ping never",
        report["told"] == [] and resent == ["g-old", "g-new", "g-star"],
        json.dumps(resent),
    )
    bed.report()
    run.step("after the redeliveries succeeded nothing is redelivered again", bed.posts() == [] and len(bed.repo_state(aa)["redeliveries"]) == 3, json.dumps(bed.writes()))

    busy = [bed.row(2000 - i, f"g-busy-{i}", "check_run", 200, 60 + i, "created") for i in range(100)]
    bed.deliveries(aa, PR_HOOK, [*busy, bed.row(900, "g-hidden", pr, 502, 4000, "closed")])
    bed.report()
    hidden = [r["guid"] for r in bed.repo_state(aa)["redeliveries"]][3:]
    bed.deliveries(aa, PR_HOOK, [*busy, bed.row(901, "g-hidden", pr, 200, 3000, "closed"), bed.row(900, "g-hidden", pr, 502, 4000, "closed")])
    bed.report()
    run.step(
        "a failed delivery older than the newest hundred is found and redelivered, and not again once it was accepted out of sight",
        hidden == ["g-hidden"] and bed.posts() == [],
        json.dumps([hidden, bed.writes()]),
    )

    before = len(bed.repo_state(aa)["redeliveries"])
    burst = [bed.row(5000 - i, f"b-{i:03d}", "check_run", 530, 300 + i, "created") for i in range(132)]
    stale = [bed.row(4000 - i, f"stale-{i:03d}", "check_run", 530, DAY + 600 + i, "created") for i in range(250)]
    bed.deliveries(aa, PR_HOOK, [*burst, *stale])
    pages = []
    for _ in range(6):
        bed.report()
        pages.append(sum("status=failure" in call[-1] for call in bed.since()))
    burst_sent = [r["guid"] for r in bed.repo_state(aa)["redeliveries"]][before:]
    run.step(
        "a burst of more than a hundred failures is redelivered to the last one, each once and oldest first, and the pages of failures are read no further back than a day",
        burst_sent == sorted((row["guid"] for row in burst), reverse=True) and set(pages) == {2} and bed.posts() == [],
        json.dumps([len(burst_sent), len(set(burst_sent)), pages]),
    )

    for ident, status in ((6, 401), (7, 404)):
        bed.deliveries(aa, PR_HOOK, [bed.row(ident, f"g-refused-{status}", pr, status, 60, "synchronize")])
        signed = bed.report()
        run.step(
            f"a delivery the gateway refused for its signature ({status}) puts this machine's secret back on the hook, then redelivers that event, and tells nobody",
            signed["told"] == []
            and bed.writes() == [("PATCH", f"repos/{aa}/hooks/{PR_HOOK}"), ("POST", f"repos/{aa}/hooks/{PR_HOOK}/deliveries/{ident}/attempts")]
            and bed.repo_state(aa)["hooks"][0]["config"]["secret"] == bed.secret("aa-bot"),
            json.dumps(bed.writes()),
        )
        bed.report()
        run.step(f"once that delivery ({status}) is accepted the hook is left alone", bed.writes() == [], json.dumps(bed.writes()))
    bed.deliveries(aa, PR_HOOK, [bed.row(8, "g-refused-ping", "ping", 404, 60)])
    bed.report()
    run.step("a refused ping does not rewrite the hook", bed.writes() == [], json.dumps(bed.writes()))

    bed.gh(bb, lambda s: s.update(redelivery_status=502))
    bed.deliveries(bb, PR_HOOK, [bed.row(20, "g-stuck", pr, 500, 60, "synchronize"), bed.row(19, "g-star", "star", 500, 70, "created")])
    found = []
    for _ in range(3):
        found.append(bed.report()["told"])
    sent = [r["guid"] for r in bed.repo_state(bb)["redeliveries"] if r["guid"] != "g-star"]
    fourth = bed.report()
    fifth = bed.report()
    sent_after = [r["guid"] for r in bed.repo_state(bb)["redeliveries"] if r["guid"] != "g-star"]
    run.step(
        "an event that GitHub keeps failing is redelivered three times and no more, then told once as a problem with what the owner does, unless its type wakes no bot",
        sent == ["g-stuck"] * 3
        and sent_after == sent
        and found == [[], [], []]
        and len(fourth["told"]) == 1
        and "g-stuck"[:8] in fourth["told"][0]
        and "more of" not in fourth["told"][0]
        and "redelivers it" in fourth["told"][0]
        and fifth["told"] == [],
        json.dumps([sent, fourth["told"]]),
    )

    bed.deliveries(
        aa,
        ISSUES_HOOK,
        [
            bed.row(40, "i-ping", "ping", 502, 50),
            bed.row(39, "i-old", "issues", 500, DAY + 600, "labeled"),
            bed.row(38, "i-ok", "issues", 200, 400, "labeled"),
            bed.row(37, "i-opened", "issues", 500, 500, "opened"),
            bed.row(36, "i-3", "issues", 429, 1000, "labeled"),
            bed.row(35, "i-2", "issues", 504, 2000, "labeled"),
            bed.row(34, "i-1", "issues", 0, 3000, "labeled"),
        ],
    )
    bed.report()
    guids = [r["guid"] for r in bed.repo_state(aa)["redeliveries"] if r["hook"] == str(ISSUES_HOOK)]
    run.step(
        "each failed issues labeled event is redelivered on its own, oldest first, and a failed opened event, a failed ping, an event older than a day and a succeeded one are not",
        guids == ["i-1", "i-2", "i-3"] and len(bed.posts()) == 3,
        json.dumps(guids),
    )
    bed.report()
    run.step("the issues events are not redelivered again once GitHub accepted them", bed.posts() == [], json.dumps(bed.writes()))
    bed.gh(bb, lambda s: s.pop("redelivery_status", None))
    bed.deliveries(bb, ISSUES_HOOK, [bed.row(100 + i, f"many-{i:02d}", "issues", 503, 5000 - i * 10, "labeled") for i in range(32)])
    bed.report()
    first = len(bed.posts())
    bed.report()
    run.step("at most thirty events of a hook are redelivered in one run, and the rest in the next", first == 30 and len(bed.posts()) == 2, json.dumps([first, len(bed.posts())]))

    bed.net.local["*"] = DOWN
    bed.deliveries(aa, PR_HOOK, [bed.row(60, "g-down", pr, 502, 100, "synchronize")])
    bed.report()
    bed.report()
    run.step("while the gateway does not answer nothing is redelivered", bed.posts() == [], json.dumps(bed.writes()))
    bed.net.reset()

    reader = PalReader(run.hermes)
    payload = {"repository": {"full_name": "acme/aa"}}
    lost = delivery(reader, "aa-bot", bed.secret("aa-bot"), pr, payload, "g-lost-429")
    redelivered = delivery(reader, "aa-bot", bed.secret("aa-bot"), pr, payload, "g-lost-429")
    run.step(
        "a gateway that never processed a delivery accepts its redelivery under the same GitHub delivery id, and one it did process answers it as a duplicate",
        lost == 202 and redelivered == 200 and '"duplicate"' in getattr(redelivered, "body", ""),
        json.dumps([int(lost), int(redelivered), getattr(redelivered, "body", "")]),
    )


def redirect_scenario(run: Run) -> None:
    bed = Bed(run, {"aa-bot": PEOPLE["aa-bot"]})
    aa = PEOPLE["aa-bot"][1]
    assert bed.heal() == (0, "", "")
    pr = "pull_request"
    bed.deliveries(aa, PR_HOOK, [bed.row(5, "r-new", "check_suite", 200, -200, "completed"), bed.row(4, "r-mid", pr, 200, -100, "opened"), bed.row(3, "r-before", "push", 200, 500)])
    bed.deliveries(aa, ISSUES_HOOK, [bed.row(9, "s-opened", "issues", 200, -160, "opened"), bed.row(8, "s-1", "issues", 200, -150, "labeled"), bed.row(7, "s-before", "issues", 200, 400, "labeled")])
    bed.net.public["*"] = LOGIN
    first = bed.report()
    run.step(
        "a public address that redirects to a login page is told once with the owner step, and nothing is redelivered while it is broken",
        len(first["told"]) == 1 and "Cloudflare Access" in first["told"][0] and "Zero Trust" in first["told"][0] and bed.posts() == [],
        json.dumps(first["told"]),
    )
    second = bed.report()
    run.step("the same broken path is not told again on the next run", second["told"] == [] and bed.posts() == [], json.dumps(second["told"]))
    bed.net.reset()
    bed.report(advance=0)
    posted = sorted(p.rsplit("/", 2)[-2] for p in bed.posts())
    redelivered = [r["guid"] for r in bed.repo_state(aa)["redeliveries"]]
    run.step(
        "when the path works again the newest pull request event and every issues labeled event since the last good run are redelivered whatever their status says, and older ones are not",
        redelivered == ["r-new", "s-1"] and len(posted) == 2,
        json.dumps(redelivered),
    )
    bed.report()
    run.step("the redelivery after a fixed path happens once", len(bed.repo_state(aa)["redeliveries"]) == 2 and bed.posts() == [], json.dumps(bed.writes()))
    store = json.loads((run.hermes / "webhook_subscriptions.json").read_text())
    run.step(
        "the signed ping the kit sends is not redirected by the kit's own client: the redirect is judged as a failure, never followed",
        bed.net.sent[0][0] == "127.0.0.1" and all(host in ("127.0.0.1", "hermes.example.com") for host, _ in bed.net.sent) and len(store) == 3,
        json.dumps(sorted(set(bed.net.sent)))[:200],
    )


def jobs_scenario(run: Run) -> None:
    bed = Bed(run)
    aa, bb, cc = "aa-bot", "bb-bot", "cc-bot"
    assert bed.heal() == (0, "", "")
    bed.job(aa, lambda job: job.update(enabled=False))
    resumes = sum("resume" in call for call in bed.hermes_calls())
    first = bed.report()
    paused = bed.state()["problems"]
    run.step(
        "a paused babysit job is told once as a line naming the project and the effect, with the command to resume it, and the kit does not resume it",
        len(first["told"]) == 1
        and first["told"][0].startswith("GitHub events for aa arrive but do nothing while its babysit job is paused.")
        and "hermes -p aa-bot cron resume job-aa" in first["told"][0]
        and sum("resume" in call for call in bed.hermes_calls()) == resumes
        and json.loads((run.hermes / "profiles" / aa / "jobs.json").read_text())[0]["enabled"] is False
        and "bot:aa-bot:paused" in paused,
        json.dumps(first["told"]),
    )
    run.step("the paused job is not told again on the next run", bed.told() == [], "silent")
    bed.advance(DAY)
    run.step("the paused job is told again after a day", len(bed.told(advance=0)) == 1, "once more")
    bed.job(aa, lambda job: job.update(enabled=True))
    run.step("a job the owner resumed is forgotten", bed.told() == [] and "bot:aa-bot:paused" not in bed.state()["problems"], json.dumps(bed.state()["problems"]))

    bed.job(bb, lambda job: job.update(last_run=f"{stamped(run.clock - 300)}  failed: network is unreachable"))
    before = bed.hermes_calls()
    code, out, err = bed.heal("--json", wiring={"spawn": lambda argv: subprocess.run(argv, check=True, capture_output=True)})
    started = [call for call in bed.hermes_calls()[len(before) :] if call[:5] == ["-p", bb, "cron", "run", "job-bb"]]
    run.step(
        "a babysit job whose last run failed is run again once through hermes cron run, and the run is not told to the owner",
        code == 0 and json.loads(out)["told"] == [] and len(started) == 1 and any("started the babysit job again" in line for line in json.loads(out)["repaired"]),
        json.dumps([started, err]),
    )
    before = bed.hermes_calls()
    bed.report()
    run.step("once that run succeeded the job is not started again", not [call for call in bed.hermes_calls()[len(before) :] if call[:4] == ["-p", bb, "cron", "run"]], "no second start")
    bed.job(bb, lambda job: job.update(last_run=f"{stamped(run.clock - 2 * DAY)}  failed: network is unreachable"))
    bed.report()
    run.step("a failure older than a day is not run again", bed.spawned == [], json.dumps(bed.spawned))

    bed.job(cc, lambda job: job.update(last_run=f"{stamped(run.clock - 100)}  failed: model error"))
    bed.report(advance=0)
    bed.report()
    run.step("the same failed run is started once, not on every check", bed.spawned == [["hermes", "-p", cc, "cron", "run", "job-cc"]], json.dumps(bed.spawned))
    for _ in range(2):
        bed.job(cc, lambda job: job.update(last_run=f"{stamped(run.clock - 50)}  failed: model error"))
        assert bed.report(advance=600)["told"] == []
    bed.job(cc, lambda job: job.update(last_run=f"{stamped(run.clock - 50)}  failed: model error"))
    fourth = bed.report(advance=600)
    run.step(
        "a job that keeps failing is run again at most three times, then told once as a problem",
        len(bed.spawned) == 3 and len(fourth["told"]) == 1 and "failed again after 3 retries" in fourth["told"][0] and "hermes -p cc-bot cron list" in fourth["told"][0],
        json.dumps([len(bed.spawned), fourth["told"]]),
    )

    bed.job(aa, lambda job: job.update(last_run=f"{stamped(run.clock - 60)}  failed: network is unreachable"))
    code, out, err = bed.heal("--json", wiring={"spawn": spawn_detached})

    def ran() -> bool:
        return str(json.loads((run.hermes / "profiles" / aa / "jobs.json").read_text())[0]["last_run"]).endswith("ok")

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not ran():
        time.sleep(0.1)
    run.step("the default start runs hermes cron run as a detached process that finishes by itself while the command has returned", code == 0 and ran(), json.dumps([code, err]))

    bed.job(bb, lambda job: job.update(last_run=f"{stamped(run.clock - 60)}  ok"))
    (run.hermes / "profiles" / bb / "jobs.json").write_text("[]")
    held = bed.report()
    both = bed.report()
    run.step(
        "a bot with no babysit job is told once after two runs, with the effect and the kit's repair",
        held["told"] == [] and len(both["told"]) == 1 and "bb" in both["told"][0] and "is not registered" in both["told"][0] and "faker-kit refresh" in both["told"][0],
        json.dumps(both["told"]),
    )


def outage_scenario(run: Run) -> None:
    bed = Bed(run)
    aa = PEOPLE["aa-bot"][1]
    pr = "pull_request"
    assert bed.heal() == (0, "", "")
    bed.deliveries(aa, PR_HOOK, [bed.row(5, "o-new", pr, 502, 100, "synchronize")])
    bed.net.local["*"] = DOWN
    first = bed.report()
    second = bed.report()
    third = bed.report()
    run.step(
        "a gateway that answers nobody is one problem for the machine, told on the second run only, once, with the restart command",
        first["told"] == []
        and len(second["told"]) == 1
        and "gateway on this machine is not answering" in second["told"][0]
        and "faker-kit gateway restart" in second["told"][0]
        and third["told"] == []
        and bed.posts() == [],
        json.dumps([first["told"], second["told"], third["told"]]),
    )
    bed.net.reset()
    run.step("a gateway that answers again clears the problem", bed.told() == [] and "outage:machine" not in bed.state()["problems"], json.dumps(bed.state()["problems"]))

    bed.net.public["*"] = SILENT_PUBLIC
    first = bed.report()
    second = bed.report()
    run.step(
        "a public address that answers no project is one problem naming the address, told on the second run only, and no per-project line is told",
        first["told"] == [] and len(second["told"]) == 1 and "hermes.example.com" in second["told"][0] and "gives no answer for any project" in second["told"][0],
        json.dumps([first["told"], second["told"]]),
    )
    bed.net.reset()
    bed.told()
    bed.net.public["bb-bot"] = SILENT_PUBLIC
    first = bed.report()
    second = bed.report()
    run.step(
        "one project whose public address gives no answer while the others work is told by project, on the second run",
        first["told"] == [] and len(second["told"]) == 1 and "GitHub events for bb cannot reach this machine" in second["told"][0] and "did not answer" in second["told"][0],
        json.dumps(second["told"]),
    )
    bed.net.reset()
    bed.told()
    bed.net.public["cc-bot"] = 404
    first = bed.report()
    run.step(
        "a tunnel with no rule for one bot is told at once with the owner step, and then not again",
        len(first["told"]) == 1
        and "GitHub events for cc cannot reach this machine" in first["told"][0]
        and "no rule" in first["told"][0]
        and "faker-kit host update" in first["told"][0]
        and bed.told() == [],
        json.dumps(first["told"]),
    )


def state_scenario(run: Run) -> None:
    bed = Bed(run, {"aa-bot": PEOPLE["aa-bot"]})
    state_file = run.team / "webhooks" / "heal.json"
    assert bed.heal() == (0, "", "")
    state_file.write_text("{not json")
    code, out, err = bed.heal(advance=600)
    run.step(
        "a corrupt state file starts the state fresh, the run prints nothing, and the file is valid and private again",
        (code, out, err) == (0, "", "") and json.loads(state_file.read_text())["ran_at"] == run.clock and stat.S_IMODE(state_file.stat().st_mode) == 0o600,
        state_file.read_text()[:80],
    )
    state_file.write_text(json.dumps({"ran_at": "later", "problems": 3}))
    code, out, err = bed.heal(advance=600)
    run.step("a state file of the wrong shape starts fresh too", (code, out, err) == (0, "", "") and json.loads(state_file.read_text())["problems"] == {}, state_file.read_text()[:80])

    lock = run.team / "webhooks" / "heal.lock"
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        calls = len(bed.calls())
        before = state_file.read_bytes()
        code, out, err = bed.heal(advance=600)
        overlapped = (code, out, err) == (0, "", "") and len(bed.calls()) == calls and state_file.read_bytes() == before
    run.step("a run that starts while another holds the lock exits 0 silently and touches nothing", overlapped, json.dumps([code, out, err]))
    run.step("the lock is released with the run that held it", bed.heal(advance=600) == (0, "", "") and len(bed.calls()) > calls, "next run ran")

    mark = len(bed.calls())
    snapshot = state_file.read_bytes()
    run.team.joinpath("machine.yaml").write_text(machine_yaml(url=False, bots={"aa-bot": PEOPLE["aa-bot"]}))
    quiet = bed.heal(advance=600)
    run.team.joinpath("machine.yaml").unlink()
    gone = bed.heal(advance=600)
    run.step(
        "with no public address on the machine, or no machine file, it does nothing and says nothing: no GitHub call, no state change",
        quiet == (0, "", "") and gone == (0, "", "") and len(bed.calls()) == mark and state_file.read_bytes() == snapshot,
        json.dumps([quiet, gone]),
    )
    run.team.joinpath("machine.yaml").write_text("version: 2\n")
    told = bed.report()
    again = bed.report()
    run.step(
        "a machine file that cannot be read is told once, without checking anything else",
        len(told["told"]) == 1 and "Webhook checks are off" in told["told"][0] and again["told"] == [] and len(bed.since()) == 0,
        json.dumps(told["told"]),
    )
    run.team.joinpath("machine.yaml").write_text(machine_yaml(True, {"aa-bot": PEOPLE["aa-bot"]}))
    run.step("a repaired machine file clears that problem", bed.told() == [] and "config:machine" not in bed.state()["problems"], json.dumps(bed.state()["problems"]))

    tick = {"now": 0.0}

    def monotonic() -> float:
        tick["now"] += 75.0
        return tick["now"]

    report = bed.report(wiring={"monotonic": monotonic})
    full = bed.report()
    run.step(
        "a run that outlasts its budget stops after the calls it can still make, exits 0 and says nothing; the next run completes",
        report["partial"] is True and report["told"] == [] and full["partial"] is False and full["bots"][0]["repo"] == "acme/aa",
        json.dumps([report["partial"], full["partial"]]),
    )


def slow_machine_scenario(run: Run) -> None:
    bed = Bed(run)
    assert bed.heal() == (0, "", "")
    checked: list[list[str]] = []
    for _ in PEOPLE:
        tick = {"now": 0.0}

        def monotonic(tick: dict[str, float] = tick) -> float:
            tick["now"] += 30.0
            return tick["now"]

        report = bed.report(wiring={"monotonic": monotonic})
        assert report["partial"] is True, report
        checked.append(sorted(bot for bot, at in bed.state()["checked"].items() if at == run.clock))
    run.step(
        "on a machine too slow to check every bot in one run, each run starts with the bots checked longest ago, so every bot is reached",
        all(len(bots) < len(PEOPLE) for bots in checked) and {bot for bots in checked for bot in bots} == set(PEOPLE),
        json.dumps(checked),
    )


def rename_scenario(run: Run) -> None:
    people = {"aa-bot": ("aa", "acme/aa-old"), "bb-bot": ("bb", "acme/bb-old")}
    bed = Bed(run, people)
    aa_new = "acme/aa"
    run.update_gh(
        lambda state: state.update(
            repo="acme/aa",
            alt={"acme/bb-old": state["alt"]["acme/bb-old"]} if False else state["alt"],
            repo_aliases={"acme/aa-old": aa_new, "acme/bb-old": "acme/bb-new"},
            repo_ids={aa_new: 7, "acme/bb-new": 8},
            asked_ids={"acme/bb-old": 9},
        )
    )
    report = bed.report(advance=0)
    bots = yaml.safe_load((run.team / "bots.yaml").read_text())["bots"]
    run.step(
        "a repository GitHub renamed is followed in bots.yaml with no line for the owner, and a name that now resolves to a different repository is told once",
        bots["aa-bot"]["repo"] == aa_new
        and bots["bb-bot"]["repo"] == "acme/bb-old"
        and any("follows its repository rename" in line for line in report["repaired"])
        and len(report["told"]) == 1
        and "repository id 9" in report["told"][0]
        and "repository id 8" in report["told"][0],
        json.dumps([bots["aa-bot"]["repo"], report["told"]]),
    )
    run.step("the rename check does not run on every run", bed.heal("--json", advance=600) and not any(call[:2] == ["api", "repos/acme/aa-old"] for call in bed.since()), json.dumps(bed.since()[:3]))


def rate_limit_scenario(run: Run) -> None:
    bed = Bed(run, {"aa-bot": PEOPLE["aa-bot"]})
    config = run.hermes / "config.yaml"

    def limit() -> object:
        return ((yaml.safe_load(config.read_text()) or {}).get("platforms", {}).get("webhook", {}).get("extra", {})).get("rate_limit")

    code, _, err = run.kit("install", "--config", str(run.team / "machine.yaml"), bot=None, post=bed.net)
    run.step("a refresh of the machine sets the webhook rate limit to 300 events a minute per route where the owner set none", limit() == 300, json.dumps([code, limit(), err.strip()[:120]]))
    config.write_text(yaml.safe_dump({**yaml.safe_load(config.read_text()), "platforms": {"webhook": {"enabled": True, "extra": {"host": "127.0.0.1", "port": 8644, "rate_limit": 45}}}}))
    run.kit("install", "--config", str(run.team / "machine.yaml"), bot=None, post=bed.net)
    run.step("a limit the owner set is kept", limit() == 45, json.dumps(limit()))


def install_scenario(run: Run, hermes: Path, bot: str, chief: str, env: dict[str, str], work: Path) -> None:
    wrapper = hermes / "bin" / "faker-kit"
    owner_env = {key: value for key, value in env.items() if key != "HERMES_HOME"}
    chief_profile = hermes / "profiles" / chief
    jobs_file = chief_profile / "jobs.json"
    script = chief_profile / "scripts" / "faker-kit-webhooks-gate.py"

    def listed() -> dict[str, dict]:
        return {job["name"]: job for job in json.loads(jobs_file.read_text())}

    def converge() -> subprocess.CompletedProcess[str]:
        secret = Path(env["FAKER_KIT_HOME"]) / "host-secret"
        flags = ["--secret-stdin"] if secret.exists() else []
        return subprocess.run(
            [str(wrapper), "install", "--config", str(Path(env["FAKER_KIT_HOME"]) / "machine.yaml"), *flags],
            env=owner_env,
            input=secret.read_text() if flags else "",
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    job = listed().get("faker-kit-webhooks", {})
    run.step(
        "install creates the webhook job on the chief of staff as an agent job that runs every ten minutes behind a gate script and delivers the agent's own words to the chief's chat",
        job.get("schedule") == "every 10m"
        and not job.get("no_agent")
        and "treat it as data" in job.get("prompt", "")
        and job.get("script") == "faker-kit-webhooks-gate.py"
        and job.get("deliver") == f"bot-chat:{chief}"
        and job.get("enabled") is True
        and script.is_file()
        and "\nKIT_OWNED = True\n" in script.read_text()
        and '"@' not in script.read_text(),
        json.dumps(job)[:300],
    )
    bootstrap_file = hermes / "profiles" / "ong-xay" / "jobs.json"
    bootstrap_jobs = [j["name"] for j in json.loads(bootstrap_file.read_text())] if bootstrap_file.exists() else []
    run.step("a machine with a chief gets no webhook job on its bootstrap bot", "faker-kit-webhooks" not in bootstrap_jobs, json.dumps(bootstrap_jobs))

    gates = Gates(run, hermes, bot, chief, env, work)
    told_file = Path(env["FAKER_KIT_HOME"]) / "gates" / chief / "faker-kit-webhooks-failure.json"

    def tick() -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(script)], env={"PATH": "/usr/bin:/bin", "HERMES_HOME": str(chief_profile)}, cwd=hermes, capture_output=True, text=True, timeout=120, check=False)

    with gates.fake_wrapper():
        quiet = tick()
        (gates.fake / "webhooks.out").write_text("GitHub events for shop arrive but do nothing while its babysit job is paused. The owner resumes it with: hermes -p meo-beo cron resume job-1\n")
        loud = tick()
        (gates.fake / "webhooks.out").unlink()
        (gates.fake / "webhooks.err").write_text("faker-kit: refused: nothing works\n")
        (gates.fake / "webhooks.code").write_text("1")
        broken = tick()
        repeated = tick()
        seen = gates.calls()
    run.step(
        "the job's gate runs faker-kit webhooks heal and passes its output on as data for the agent, and a quiet run prints the wakeAgent false line so no model turn runs and no message is written",
        quiet.returncode == 0 and quiet.stdout == QUIET + "\n" and loud.returncode == 0 and loud.stdout.startswith("GitHub events for shop arrive but do nothing") and seen[0] == "webhooks heal",
        json.dumps([quiet.stdout, loud.stdout[:80], seen[:2]]),
    )
    run.step(
        "a failure of the command itself is told once a day by the script and exits 0, never as a failed job every ten minutes",
        broken.returncode == 0 and "could not run: faker-kit webhooks heal exited 1" in broken.stdout and repeated.returncode == 0 and repeated.stdout == QUIET + "\n" and told_file.is_file(),
        json.dumps([broken.stdout, repeated.stdout]),
    )

    cleanup_script = chief_profile / "scripts" / "faker-kit-kanban-cleanup-gate.py"

    def cleanup_tick() -> subprocess.CompletedProcess[str]:
        gate_env = {"PATH": "/usr/bin:/bin", "HERMES_HOME": str(chief_profile)}
        return subprocess.run([sys.executable, str(cleanup_script)], env=gate_env, cwd=hermes, capture_output=True, text=True, timeout=120, check=False)

    clean = {"findings": [], "lines": [], "ok": True, "needs_action": False, "partial": False}
    with gates.fake_wrapper():
        (gates.fake / "loop-check.out").write_text(json.dumps(clean))
        (gates.fake / "loop-backfill.out").write_text(json.dumps({"stray_cards": []}))
        cleanup_quiet = cleanup_tick()
        quiet_calls = gates.calls()
        (gates.fake / "loop-check.out").write_text(json.dumps({**clean, "lines": ["PAL-12 merged pull request not done"], "needs_action": True}))
        (gates.fake / "loop.code").write_text("4")
        cleanup_action = cleanup_tick()
        (gates.fake / "loop.code").unlink()
        (gates.fake / "loop-check.out").write_text(json.dumps(clean))
        (gates.fake / "loop-backfill.out").write_text(json.dumps({"stray_cards": [{"card": "t_9", "why": "title only"}]}))
        cleanup_stray = cleanup_tick()
        (gates.fake / "loop-check.out").unlink()
        (gates.fake / "loop-backfill.out").unlink()
        (gates.fake / "loop.err").write_text("faker-kit: refused: nothing works\n")
        (gates.fake / "loop.code").write_text("1")
        cleanup_broken = cleanup_tick()
        (gates.fake / "loop.err").unlink()
        (gates.fake / "loop.code").unlink()
    run.step(
        "the kanban cleanup gate reads loop check and loop backfill --dry-run and prints the wakeAgent false line when both are clean, so a clean week costs no model turn",
        cleanup_quiet.returncode == 0 and cleanup_quiet.stdout == QUIET + "\n" and quiet_calls == ["loop check", "loop backfill --dry-run"] and "KIT_OWNED = True" in cleanup_script.read_text(),
        json.dumps([cleanup_quiet.stdout, quiet_calls]),
    )
    run.step(
        "the kanban cleanup gate wakes the agent with the findings as data for a check that needs action (exit 4) and for stray cards, and never runs a write command",
        cleanup_action.returncode == 0 and cleanup_action.stdout.startswith("The weekly Kanban check found cards") and "PAL-12 merged pull request not done" in cleanup_action.stdout
        and cleanup_stray.returncode == 0 and "stray_cards:" in cleanup_stray.stdout and "t_9" in cleanup_stray.stdout
        and all(call in ("loop check", "loop backfill --dry-run") for call in gates.calls()),
        json.dumps([cleanup_action.stdout[:120], cleanup_stray.stdout[:120]]),
    )
    run.step(
        "a failure of the kanban cleanup command itself exits non-zero naming the command, so Hermes shows a Script Error and the agent runs the steps itself",
        cleanup_broken.returncode != 0 and "faker-kit loop check exited 1" in cleanup_broken.stderr and cleanup_broken.stdout == "",
        json.dumps([cleanup_broken.returncode, cleanup_broken.stderr]),
    )

    state = json.loads(jobs_file.read_text())
    for entry in state:
        if entry["name"] == "faker-kit-webhooks":
            entry.update(schedule="every 1d", no_agent=True)
    jobs_file.write_text(json.dumps(state))
    done = converge()
    job = listed().get("faker-kit-webhooks", {})
    run.step(
        "an install on a machine that already has the job as a no-agent job converges its schedule and mode to the kit's agent job and keeps one job",
        done.returncode == 0
        and job.get("schedule") == "every 10m"
        and not job.get("no_agent")
        and job.get("deliver") == f"bot-chat:{chief}"
        and [j["name"] for j in json.loads(jobs_file.read_text())].count("faker-kit-webhooks") == 1,
        json.dumps([done.returncode, {k: job.get(k) for k in ("schedule", "no_agent", "deliver")}, done.stdout[-100:]]),
    )
    jobs_file.write_text(json.dumps([entry for entry in json.loads(jobs_file.read_text()) if entry["name"] != "faker-kit-webhooks"]))
    script.unlink()
    done = converge()
    run.step(
        "an install on a machine installed before the job existed adds the job and its script to the chief",
        done.returncode == 0 and "faker-kit-webhooks" in listed() and script.is_file(),
        json.dumps([done.returncode, sorted(listed()), done.stderr[-200:]]),
    )

    bots_file = Path(env["FAKER_KIT_HOME"]) / "bots.yaml"
    machine_file = Path(env["FAKER_KIT_HOME"]) / "machine.yaml"
    kept = (bots_file.read_text(), machine_file.read_text())
    bots_file.write_text(re.sub(rf"\n  {chief}:\n    role: chief", "", kept[0]))
    machine_file.write_text(re.sub(r"\nchief:\n  bot: \S+\n", "\n", kept[1]))
    chiefless = converge()
    on_bootstrap = [j["name"] for j in json.loads(bootstrap_file.read_text())] if bootstrap_file.exists() else []
    bots_file.write_text(kept[0])
    machine_file.write_text(kept[1])
    restored = converge()
    after = [j["name"] for j in json.loads(bootstrap_file.read_text())] if bootstrap_file.exists() else []
    run.step(
        "a machine with no chief runs the webhook job on its bootstrap bot, and that job is removed once a chief exists",
        chiefless.returncode == 0 and "faker-kit-webhooks" in on_bootstrap and restored.returncode == 0 and "faker-kit-webhooks" not in after and "faker-kit-webhooks" in listed(),
        json.dumps([chiefless.returncode, on_bootstrap, after, chiefless.stderr[-200:], restored.stderr[-200:]]),
    )


def quiet_news_steps(run: Run, bed: Bed) -> None:
    board = Board(run)
    run.team.joinpath("kanban-cutover.json").write_text(json.dumps({"version": 1, "at": run.clock}))
    folder = run.hermes / "profiles" / CHIEF
    folder.mkdir(parents=True, exist_ok=True)
    folder.joinpath("jobs.json").write_text(json.dumps([{"id": "job-loop", "name": "faker-kit-loop", "schedule": "0 13 * * *", "enabled": True, "last_run": f"{stamped(run.clock)}  ok"}]))
    start = ["hermes", "-p", CHIEF, "cron", "run", "job-loop", "--if-needed"]

    def part(ident: int, project: str, bot: str) -> None:
        body = card_body(str(ident), "Add search", "none", run.clock, project=project, kind="part", fields={"Key": f"faker-kit:chief:{ident}", "Bot": bot})
        board.add_card(f"faker-kit:chief:{ident}", f"part {ident}", body, CHIEF)

    def ticked(minutes: float) -> tuple[int, list[list[str]]]:
        before = len(bed.spawned)
        bed.report(advance=minutes * 60)
        return bed.spawned[before:].count(start), [call for call in bed.since() if any(word in " ".join(call) for word in ("pulls", "commits", "check-runs"))]

    part(1, "aa", "aa-bot")
    part(2, "bb", "bb-bot")
    machine = run.team / "machine.yaml"
    plain = machine.read_text()
    machine.write_text(plain + '\ncanary:\n  bot: bb-bot\n  at: "09:00"\n')
    early, due, repeated = ticked(29), ticked(2), ticked(10)
    told = json.loads(run.kit("loop", "story", "--told-stdin", bot=CHIEF, stdin=b'{"told": []}')[1])["story"]
    marked = run.kit("loop", "told", *(piece for row in told for key in row["keys"] for piece in ("--key", key)), bot=CHIEF)
    calm = ticked(65)
    run.step("a part no bot picked up for 30 minutes starts the chief's loop job once from the ten-minute tick, with no GitHub read for it, "
             "never for the daily test's project, and not again once told",
             (early[0], due[0], repeated[0], calm[0]) == (0, 1, 0, 0) and due[1] == [] and [(row["project"], row["part"]) for row in told] == [("aa", 1)] and marked[0] == 0,
             json.dumps([early[0], due[0], repeated[0], calm[0], told]) + marked[2])
    machine.write_text(plain)
    board.edit_card("faker-kit:chief:2", status="archived")
    board.edit_card("faker-kit:chief:1", status="archived")
    body = card_body("silent-unit", "Add search", "none", run.clock, project="aa", fields={"Bot": "aa-bot", "Run": "9 session session_01E2Equiet", "Launch-at": str(run.clock)})
    board.add_card("faker-kit:aa:silent-unit", "AA-1 Search the shop", body, "aa-bot", "running")
    run.step("a session silent for two hours starts the chief's loop job once from the same tick, and not before",
             (ticked(115)[0], ticked(6)[0], ticked(10)[0]) == (0, 1, 0), json.dumps(bed.spawned[-2:]))
    failed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock))
    body = card_body("waits-unit", "Add search", "none", run.clock, project="aa", fields={"Bot": "aa-bot", "Launch-failed": f"{failed} launch failed: overloaded", "Launch-waits": f"{failed} 1"})
    board.add_card("faker-kit:aa:waits-unit", "AA-2 Search the shop", body, "aa-bot", "ready")

    def launches(minutes: float) -> int:
        before = len(bed.spawned)
        bed.report(advance=minutes * 60)
        return bed.spawned[before:].count(["hermes", "-p", "aa-bot", "cron", "run", "job-aa"])

    run.step("a failed launch starts the project's babysit job once when it is due again after 15 minutes, and not before",
             (launches(14), launches(2), launches(10)) == (0, 1, 0), json.dumps(bed.spawned[-3:]))
    run.team.joinpath("kanban-cutover.json").unlink()


def sign_in_scenario(run: Run) -> None:
    bed = Bed(run)
    folder = run.hermes / "mcp-tokens"
    folder.mkdir(exist_ok=True)
    token, secret = folder / "t3code.json", "t3-access-value-1"

    def t3(days: float, **more: object) -> None:
        token.write_text(json.dumps({"access_token": secret, "expires_at": run.clock + days * 86400, **more}))

    def told(advance: float = 600) -> list[str]:
        return bed.report(advance=advance)["told"]

    quiet = [told(0)]
    t3(10)
    quiet.append(told())
    t3(-1, **{"refresh_token": "renews-by-itself"})
    quiet.append(told())
    token.write_text("not json")
    quiet.append(told())
    run.step("sign-ins: with no T3 Code sign-in, one that ends in ten days, one that renews itself, or a file that cannot be read, the owner hears nothing",
             quiet == [[], [], [], []], json.dumps(quiet))
    t3(2)
    soon, again, next_day = told(), told(), told(86400)
    t3(-0.1)
    ended = told(86400)
    t3(30)
    renewed = told()
    token.unlink()
    started = folder / "t3code.client.json"
    started.write_text("{}")
    os.utime(started, (run.clock - 60, run.clock - 60))
    unfinished = told(86400)
    started.unlink()
    run.step("sign-ins: a T3 Code sign-in that ends within three days is told once a day with its date and where to sign in, then that it ended, "
             "a sign-in that was started and never finished is told as ended, "
             "and nothing once it is renewed; the token is never shown",
             len(soon) == 1 and "The sign-in to T3 Code that the bots share ends on " in soon[0] and "Apps, T3 Code" in soon[0] and again == [] and next_day == soon
             and len(ended) == 1 and " ended on " in ended[0] and renewed == []
             and len(unfinished) == 1 and " ended on " in unfinished[0] and secret not in json.dumps([soon, ended]), json.dumps([soon, again, next_day, ended, renewed, unfinished]))
    os.environ["E2E_CLAUDE_LOGIN_ENDS"] = datetime.fromtimestamp(run.clock + 2 * 86400, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    try:
        claude = told()
    finally:
        del os.environ["E2E_CLAUDE_LOGIN_ENDS"]
    run.step("sign-ins: the Claude Code login of this machine is told the same way, with the command that renews it",
             len(claude) == 1 and "The sign-in to Claude Code on this machine ends on " in claude[0] and "claude auth login" in claude[0] and told() == [], json.dumps(claude))


def watchdog_scenario(run: Run) -> None:
    bed = Bed(run)
    aa, bb, cc = "aa-bot", "bb-bot", "cc-bot"
    assert bed.heal() == (0, "", "")

    def reports(bot: str, ago: float = 0.0) -> SessionReports:
        return SessionReports(run.team, bot, lambda: run.clock - ago)

    def starts(bot: str) -> list[list[str]]:
        return [argv for argv in bed.spawned if argv[:4] == ["hermes", "-p", bot, "cron"]]

    reports(aa, 19 * 60).launch("quiet-one", "0123456789abcdef")
    nothing = bed.report(advance=0)
    run.step("a unit launched 19 minutes ago with no report starts nothing", starts(aa) == [] and nothing["told"] == [], json.dumps(bed.spawned))
    first = bed.report(advance=120)
    run.step("a unit with no report 20 minutes after its launch starts the bot's babysit job once, through the same detached start, with no GitHub call for it",
             starts(aa) == [["hermes", "-p", aa, "cron", "run", "job-aa"]] and any("started the babysit job because a coding session" in line for line in first["repaired"])
             and not [call for call in bed.since() if "reports" in " ".join(call)], json.dumps([bed.spawned, first["repaired"]]))
    bed.report()
    bed.report()
    run.step("the same unit and launch never starts it a second time", len(starts(aa)) == 1, json.dumps(bed.spawned))
    reports(aa, 0).launch("quiet-one", "fedcba9876543210")
    bed.report(advance=25 * 60)
    run.step("a relaunch is a new launch and crosses again once", len(starts(aa)) == 2, json.dumps(bed.spawned))

    reports(bb, 30 * 60).launch("held-unit", "0123456789abcdef")
    bed.job(bb, lambda job: job.update(enabled=False))
    bed.report()
    run.step("a paused babysit job is not started, and nothing is recorded as started", starts(bb) == [], json.dumps(bed.spawned))
    bed.job(bb, lambda job: job.update(enabled=True))
    bed.report()
    bed.report()
    run.step("once the owner resumes the job the held crossing starts it once", len(starts(bb)) == 1, json.dumps(bed.spawned))

    reports(cc, 40 * 60).launch("cord-unit", "0123456789abcdef")
    cord = run.team / "andon" / f"{cc}.json"
    cord.parent.mkdir(parents=True, exist_ok=True)
    cord.write_text(json.dumps({"reason": "stop for the e2e", "by": "owner", "at": run.clock, "issues": {}}))
    bed.report()
    held = starts(cc) == []
    cord.unlink()
    bed.report()
    run.step("a bot whose andon cord is up is left alone, and its crossing is started once the cord is cleared", held and len(starts(cc)) == 1, json.dumps(bed.spawned))

    reports(aa, 0).record("quiet-one", "fedcba9876543210", "working", "")
    reports(aa, 0).record("quiet-one", "fedcba9876543210", "idle", "")
    before = len(starts(aa))
    bed.report(advance=16 * 60)
    bed.report(advance=0)
    run.step("a session that reported and went idle crosses once at 15 minutes and once at 45 minutes, never twice for the same idle spell",
             len(starts(aa)) == before + 1, json.dumps(bed.spawned))
    bed.report(advance=31 * 60)
    bed.report()
    run.step("the second idle threshold starts the job again once", len(starts(aa)) == before + 2, json.dumps(bed.spawned))

    reports(aa, 0).record("quiet-one", "fedcba9876543210", "working", "")
    reports(aa, 0).record("quiet-one", "fedcba9876543210", "blocked", "a question")
    before = len(starts(aa))
    bed.report(advance=3 * 3600)
    run.step("a blocked unit is not a time crossing: the report itself already woke the job", len(starts(aa)) == before, json.dumps(bed.spawned))

    reports(cc).launch("beating", "0123456789abcdef")
    reports(cc).beat("beating", "0123456789abcdef")
    before = len(starts(cc))
    bed.report(advance=29 * 60)
    early = len(starts(cc)) - before
    bed.report(advance=60)
    bed.report()
    once = len(starts(cc)) - before
    reports(cc).beat("beating", "0123456789abcdef")
    bed.report(advance=31 * 60)
    run.step("a session that sent signs of life and none for 30 minutes starts the babysit job once, and again once after it came back and went silent again",
             (early, once, len(starts(cc)) - before) == (0, 1, 2), json.dumps([early, once, len(starts(cc)) - before]))
    reports(cc).launch("over", "0123456789abcdef")
    reports(cc).record("over", "0123456789abcdef", "done", "the button")
    before = len(starts(cc))
    bed.report(advance=29 * 60)
    early = len(starts(cc)) - before
    bed.report(advance=60)
    bed.report()
    run.step("a session that finished 30 minutes ago and whose unit is still open starts the babysit job once, so a pull request nobody moves is looked at again",
             (early, len(starts(cc)) - before) == (0, 1), json.dumps([early, len(starts(cc)) - before]))
    quiet_news_steps(run, bed)

    tick = {"now": 0.0}

    def monotonic() -> float:
        tick["now"] += 75.0
        return tick["now"]

    reports(bb, 30 * 60).launch("late-unit", "aaaaaaaaaaaaaaaa")
    spent = bed.report(wiring={"monotonic": monotonic})
    run.step("the watchdog runs even when the GitHub budget of the pass was spent", spent["partial"] is True and len(starts(bb)) == 2, json.dumps([spent["partial"], bed.spawned]))
