from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF

if TYPE_CHECKING:
    from pathlib import Path

    from run_dispatch_e2e import Run

T0 = 1_800_000_000.0
REPO = "acme/shop"
DAY = 86400.0
HOUR = 3600.0
OWNER = "Codertocat"
UNIT_ISO = "%Y-%m-%dT%H:%M:%SZ"
BABYSIT_OPENING = '[IMPORTANT: The user has invoked the "dispatch" skill, indicating they want you to follow its instructions.'
CRON_OPENING = "[IMPORTANT: You are running as a scheduled cron job."
SCHEMA = """
create table sessions (id text primary key, source text, started_at real, input_tokens integer default 0, cache_read_tokens integer default 0, cache_write_tokens integer default 0);
create table messages (id integer primary key autoincrement, session_id text, role text, content text, tool_calls text, timestamp real, display_kind text, message_uid text);
create table session_model_usage (session_id text, task text, api_call_count integer, input_tokens integer, cache_read_tokens integer, cache_write_tokens integer, first_seen real, last_seen real);
"""


def stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, tz=UTC).strftime(UNIT_ISO)


def review(login: str, kind: str, state: str, at: float) -> dict:
    return {"user": {"login": login, "type": kind}, "state": state, "submitted_at": stamp(at)}


def check(name: str, conclusion: str, at: float) -> dict:
    return {"name": name, "conclusion": conclusion.lower(), "status": "completed", "completed_at": stamp(at)}


def node(number: int, title: str, created: float, merged: float | None, *, head: str = "claude/work", body: str = "", files: tuple[str, ...] = ("src/a.py",),
         reviews: tuple[dict, ...] = (), suites: tuple[str, ...] = ("SUCCESS",), checks: tuple[dict, ...] = (), closed: bool = False, author: str = OWNER) -> dict:
    return {
        "number": number, "title": title, "body": body, "state": "closed" if merged or closed else "open", "draft": False, "created_at": stamp(created),
        "merged_at": stamp(merged) if merged else None, "head": {"ref": head, "sha": f"sha{number}"}, "user": {"login": author},
        "files": [{"filename": f} for f in files], "reviews": list(reviews), "check_runs": list(checks), "suites": [{"conclusion": c.lower()} for c in suites],
    }


def pull_pages() -> list[dict]:
    first = [
        node(9, "feat: add beta panel", T0 - 2 * DAY, T0 - 2 * DAY + HOUR, files=("src/beta.py", "src/beta_view.py")),
        node(8, "feat: add beta panel view", T0 - 2 * DAY - 30 * 60, T0 - 2 * DAY + 2 * HOUR, files=("src/beta.py", "src/beta_view.py")),
        node(7, "chore: tidy", T0 - 3 * DAY, None, head="claude/abandoned", closed=True),
        node(6, "wip: local experiment", T0 - 4 * DAY, T0 - 4 * DAY + HOUR, head="feat/local"),
        node(5, "fix: alpha rounding", T0 - 7 * DAY, T0 - 7 * DAY + HOUR, body="Closes the gap.\nFixes #1 where the total was off.", files=("src/a.py",)),
        node(3, "feat: ios composer", T0 - 8 * DAY, T0 - 8 * DAY + HOUR, files=("apps/ios/Composer.swift",), reviews=(review("claude", "Bot", "CHANGES_REQUESTED", T0 - 8 * DAY + HOUR / 2),),
             checks=(check("swift", "SUCCESS", T0 - 8 * DAY + HOUR / 3), check("swift-test", "SUCCESS", T0 - 8 * DAY + HOUR / 3))),
        node(2, "feat: ios list", T0 - 9 * DAY, T0 - 9 * DAY + HOUR, body="Nothing was compiled here.", files=("apps/ios/List.swift",), suites=("FAILURE",),
             checks=(check("swift", "SUCCESS", T0 - 9 * DAY + HOUR / 3), check("python", "FAILURE", T0 - 9 * DAY + HOUR / 3))),
        node(1, "feat: add alpha", T0 - 10 * DAY, T0 - 10 * DAY + HOUR),
    ]
    older = [node(0, "feat: before the window", T0 - 40 * DAY, T0 - 40 * DAY + HOUR)]
    return [first, older]


class FakeGithub:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.pages = pull_pages()
        self.by_number = {row["number"]: row for page in self.pages for row in page}

    def __call__(self, args: list[str], _input: str | None = None) -> str:
        self.calls.append(args)
        if args[:2] == ["api", "user"]:
            return f"{OWNER}\n"
        assert args[:2] == ["api", "--include"], args
        url = urllib.parse.urlparse(args[-1])
        query = urllib.parse.parse_qs(url.query)
        parts = url.path.split("/")
        link = ""
        if parts[3:] == ["pulls"]:
            number = int(query["page"][0])
            rows = [{k: v for k, v in row.items() if k not in ("files", "reviews", "check_runs", "suites")} for row in self.pages[number - 1]] if number <= len(self.pages) else []
            link = 'link: <https://api.github.com/next>; rel="next"\n' if number < len(self.pages) else ""
            body: object = rows
        elif parts[3] == "pulls":
            row = self.by_number[int(parts[4])]
            body = row["files"] if parts[5] == "files" else row["reviews"]
        else:
            row = self.by_number[int(parts[4].removeprefix("sha"))]
            body = {"check-runs": {"check_runs": row["check_runs"]}, "statuses": [], "check-suites": {"check_suites": row["suites"]}}[parts[5]]
        return f"HTTP/2.0 200 OK\n{link}\n{json.dumps(body)}"


def call(name: str, arguments: dict, ident: str) -> dict:
    return {"id": ident, "call_id": ident, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


class Records:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path)
        self.con.executescript(SCHEMA)

    def session(self, ident: str, source: str, started: float, tokens: tuple[int, int, int] = (0, 0, 0)) -> None:
        self.con.execute("insert into sessions values (?, ?, ?, ?, ?, ?)", (ident, source, started, *tokens))

    def message(self, session: str, role: str, at: float, content: str = "", calls: list[dict] | None = None, kind: str | None = None, uid: str | None = None) -> None:
        self.con.execute("insert into messages (session_id, role, content, tool_calls, timestamp, display_kind, message_uid) values (?, ?, ?, ?, ?, ?, ?)",
                         (session, role, content, json.dumps(calls) if calls else None, at, kind, uid))

    def usage(self, session: str, task: str, calls: int, tokens: int, at: float) -> None:
        self.con.execute("insert into session_model_usage values (?, ?, ?, ?, 0, 0, ?, ?)", (session, task, calls, tokens, at, at))

    def close(self) -> None:
        self.con.commit()
        self.con.close()


def chief_records(path: Path) -> None:
    records = Records(path)
    base = T0 - 3 * DAY
    records.session("chat", "desktop", T0 - 20 * DAY)
    for index, (text, wait) in enumerate((("xong chưa?", 30.0), ("tao đã nói rồi sao mày không làm", 90.0), ("làm tính năng X giúp tao", 10.0))):
        at = base + index * 600
        records.message("chat", "user", at, text, uid=f"u{index}")
        records.message("chat", "assistant", at + 2, "", [call("terminal", {"command": "ls"}, f"quiet{index}")])
        records.message("chat", "assistant", at + wait, "On it.")
    records.message("chat", "user", base, "xong chưa?", uid="u0")
    records.message("chat", "user", base + 5, "[IMPORTANT: Background process proc_1 completed normally]", kind="process_complete")
    records.message("chat", "user", base + 7000, "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted.")
    work = "Work from the chief of staff: chief part7 do the thing."
    for _ in range(3):
        records.message("chat", "assistant", base + 100, "", [call("message_agent", {"target": BOT, "message": work}, "c1")])
    records.message("chat", "assistant", base + 200, "", [call("tool_call", {"calls": [{"name": "message_agent", "arguments": {"agent": BOT, "message": "part 7 again, any update?"}}]}, "c2")])
    third = call("message_agent", {"target": BOT, "message": "part 7 third time"}, "c3")
    records.message("chat", "assistant", base + 300, "", [third, call("message_agent", {"target": BOT, "message": "part 8 new"}, "c4")])
    records.message("chat", "assistant", base + 400, "", [call("terminal", {"command": f"hermes -p {BOT} chat -q do-it"}, "t2"), call("device", {"action": "shell.run"}, "d1")])
    records.usage("chat", "", 10, 3_000_000, base)
    records.usage("chat", "background_review", 5, 100, base)
    records.session("cron-chief", "cron", base)
    records.message("cron-chief", "user", base, "[IMPORTANT: You are running as a scheduled cron job.")
    records.message("cron-chief", "user", base + 1, "xong chưa?", uid="from-cron")
    records.close()


def bot_records(path: Path) -> None:
    records = Records(path)
    base = T0 - 5 * DAY

    def babysit(ident: str, start: float, commands: list[str], final: str) -> None:
        records.session(ident, "cron", start, (1000, 9000, 0))
        records.message(ident, "user", start, f'{BABYSIT_OPENING} The full skill content is loaded below. --- name: "dispatch" skill')
        records.message(ident, "assistant", start + 1, "", [call("terminal", {"command": c}, f"{ident}-{i}") for i, c in enumerate(commands)])
        records.message(ident, "assistant", start + 2, final)

    babysit("acts", base, ["faker-kit loop reconcile", "faker-kit merge --pr 5"], "Merged #5.")
    babysit("quiet", base + 600, ["faker-kit status"], "[SILENT]")
    babysit("waiting", base + 1200, ["faker-kit loop reconcile", "gh pr view 7"], "Waiting on the owner for #7.")
    records.session("other-cron", "cron", base + 1800)
    records.message("other-cron", "user", base + 1800, CRON_OPENING)
    launch = "cd ~/.hermes/faker-kit/briefs && faker-kit launch --brief-file ~/.hermes/faker-kit/briefs/{}.md | tail -1"
    records.session("work", "desktop", base)
    for index, brief in enumerate(("alpha", "alpha", "beta", "$u")):
        records.message("work", "assistant", base + 10 * index, "", [call("terminal", {"command": launch.format(brief)}, f"l{index}")])
    records.close()


def delivery_records(cron: Path) -> None:
    cron.mkdir(parents=True, exist_ok=True)
    (cron / "jobs.json").write_text(json.dumps({"jobs": [{"id": "job1", "name": "faker-kit-babysit"}, {"id": "job2", "name": "faker-kit-chief-news"}]}))
    with sqlite3.connect(cron / "executions.db") as con:
        con.execute("create table executions (id text, job_id text, claimed_at text, delivery_outcome text)")
        rows = [("job1", "delivered"), ("job1", "delivered"), ("job1", "delivered"), ("job1", "suppressed"), ("job1", "suppressed"), ("job1", None), ("job2", "delivered")]
        for index, (job, outcome) in enumerate(rows):
            moment = datetime.fromtimestamp(T0 - 6 * DAY + index * HOUR, tz=timezone(timedelta(hours=7)))
            con.execute("insert into executions values (?, ?, ?, ?)", (f"e{index}", job, moment.isoformat(), outcome))
        con.execute("insert into executions values ('old', 'job1', ?, 'delivered')", (datetime.fromtimestamp(T0 - 40 * DAY, tz=UTC).isoformat(),))
    con.close()


def webhook_log(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    moment = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(T0 - 5 * DAY + 12 * HOUR))
    info = f"{moment},000 INFO gateway.platforms.webhook: [webhook] cron-trigger event=push route=shop-pr job=faker-kit-babysit delivery=d"
    refire = "did not complete cleanly: Job is already being fired by the scheduler; not run again."
    warn = f"{moment},000 WARNING gateway.platforms.webhook: [webhook] cron-trigger job=faker-kit-babysit route=shop-pr {refire}"
    path.write_text("\n".join([*([info] * 4), *([warn] * 3)]) + "\n")


def part_card(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"parts": [
        {"id": 7, "project": "shop", "bot": BOT, "state": "merged", "prs": [1], "added": T0 - 10 * DAY - HOUR / 2},
        {"id": 8, "project": "shop", "bot": BOT, "state": "running", "prs": [], "added": T0 - 2 * DAY},
    ]}))


def ssh_tool(argv: list[str], seconds: int) -> tuple[int, str]:
    if argv[0] != "ssh" or argv[-3:-1] != ["--", "bot@pi.example"]:
        return 127, "not ssh with the target after --"
    remote = argv[-1].replace("python3", sys.executable, 1)
    done = subprocess.run(["sh", "-c", remote], capture_output=True, text=True, timeout=seconds, check=False)
    return done.returncode, done.stdout + done.stderr


def unreachable(_argv: list[str], _seconds: int) -> tuple[int, str]:
    return 255, "ssh: Could not resolve hostname metrics-e2e: Name or service not known"


def metrics_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    chief_records(run.hermes / "profiles" / CHIEF / "state.db")
    bot_records(run.profile / "state.db")
    webhook_log(run.hermes / "logs" / "agent.log")
    delivery_records(run.profile / "cron")
    assert run.clock == T0
    databases = [run.hermes / "profiles" / CHIEF / "state.db", run.profile / "state.db"]
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in databases}
    part_card(run.team / "loop" / f"{CHIEF}.json")

    def measure(report: dict, name: str) -> dict:
        return report["metrics"][name]

    def report_of(*argv: str, github: FakeGithub | None = None, tool: object = None, bot: str | None = None) -> tuple[tuple[int, str, str], dict, FakeGithub]:
        github = github or FakeGithub()
        wiring = {"run": github, **({"tool": tool} if tool else {})}
        result = run.kit("metrics", "--json", *argv, bot=bot, wiring=wiring)
        return result, (json.loads(result[1]) if result[0] == 0 and result[1].strip() else {}), github

    refused = run.kit("metrics", bot=BOT)
    run.step("metrics refuses a project bot: it runs only from the owner's own shell", refused[0] != 0 and "owner's own shell" in refused[2], refused[2].strip()[:200])

    rules = run.root / "platform-rules.json"
    rules.write_text(json.dumps({REPO: [{"platform": "ios", "paths": ["apps/ios/"], "build": "^swift$", "test": "^swift-test"}]}))
    result, only_github, github = report_of("--pi", "none", "--repos", REPO, "--only-repos", "--platform-rules", str(rules))
    pulls = [measure(only_github, name) for name in ("cloud_prs", "merged_red_final_head", "merged_open_changes_requested")] if only_github else []
    run.step("metrics reads GitHub pages until a page reaches before the window and prints one versioned document, with no Pi records asked for",
             only_github.get("schema") == "faker-kit-metrics/1" and only_github["sources"]["pi"]["status"] == "skipped" and only_github["sources"]["github"]["pulls"] == 8
             and sum(1 for c in github.calls if c[-1].split("?")[0].endswith("/pulls")) == 2 and not any("graphql" in c for c in github.calls)
             and "owner_messages" not in only_github["metrics"], f"{result[2][-160:]} {json.dumps(only_github.get('sources'))}")
    asked = [c[-1].split("?")[0] for c in github.calls]
    run.step("metrics reads reviews and checks only for merged cloud PRs and files only for cloud PRs and merged fix PRs, through the paved REST reader",
             f"repos/{REPO}/pulls/6/reviews" not in asked and f"repos/{REPO}/pulls/7/reviews" not in asked and f"repos/{REPO}/pulls/6/files" not in asked
             and f"repos/{REPO}/pulls/5/files" in asked and f"repos/{REPO}/pulls/3/reviews" in asked and f"repos/{REPO}/commits/sha3/check-runs" in asked and f"repos/{REPO}/pulls/7/files" in asked,
             json.dumps(asked))
    run.step("metrics counts cloud PRs by head branch or session link and keeps the local PR out of the cloud rates",
             pulls[0]["count"] == 7 and pulls[0]["variants"]["merged"]["count"] == 6
             and pulls[0]["variants"]["closed_unmerged"]["count"] == 1 and pulls[0]["detail"]["origin_counts"].get("local") == 1,
             json.dumps(pulls[0]["detail"]))
    run.step("metrics reports a merged PR whose head had a failing suite and one with an unresolved bot CHANGES_REQUESTED review, each over the merged cloud PRs",
             pulls[1]["count"] == 1 and pulls[1]["n"] == 6 and pulls[2]["count"] == 1 and pulls[2]["variants"]["bot_reviewer"]["count"] == 1 and pulls[2]["variants"]["human_reviewer"]["count"] == 0,
             json.dumps([pulls[1]["count"], pulls[2]["count"]]))
    platform = measure(only_github, "merged_platform_untested")
    run.step("metrics counts a platform PR with no real test run on its head and not one whose head ran the test job; a build job alone does not count as a test",
             platform["count"] == 1 and platform["n"] == 2 and platform["variants"]["unbuilt"]["count"] == 0
             and platform["variants"]["touching_share_of_merged"]["count"] == 2, json.dumps(platform["variants"]))
    chain = measure(only_github, "fix_chain_rate")
    run.step("metrics finds the merged PR that a later PR names on a line carrying a fix word, and the overlap variant finds the same PR through its shared file",
             chain["count"] == 1 and chain["variants"]["overlap"]["count"] == 1 and chain["variants"]["explicit_loose"]["count"] == 1 and chain["n"] == 6, json.dumps(chain["variants"]))
    duplicates = measure(only_github, "duplicate_prs")
    run.step("metrics groups two cloud PRs opened within hours of each other on the same files and lists them for a human to read",
             duplicates["count"] == 1 and duplicates["detail"]["file_groups"] == [["acme/shop#8", "acme/shop#9"]], json.dumps(duplicates["detail"]["file_groups"]))
    admits = measure(only_github, "merged_body_admits_unverified")
    run.step("metrics reports the share of merged cloud PRs whose body says nothing was compiled", admits["count"] == 1 and admits["n"] == 6, json.dumps([admits["count"], admits["n"]]))
    low = [m["id"] for m in only_github["metrics"].values() if m["low_sample"]]
    run.step("every rate on fewer than 20 samples is flagged, and the metrics the design cannot compute yet are listed with a reason",
             "merged_red_final_head" in low and all(item["reason"] for item in only_github["unavailable"])
             and {"tokens_per_delegated_item", "verifier_calibration"} <= {i["id"] for i in only_github["unavailable"]},
             json.dumps(low[:4]))

    local, local_report, _ = report_of("--pi", "local")
    chief_side = local_report.get("metrics", {})
    run.step("metrics reads the chief's records on this machine: owner turns deduplicated by uid, machine turns and cron turns left out, polls and complaints labelled, "
             "ack latency measured to the first text reply",
             local[0] == 0 and chief_side["owner_messages"]["count"] == 3 and chief_side["owner_status_polls"]["count"] == 1 and chief_side["owner_complaints"]["count"] == 1
             and chief_side["ack_latency_seconds"]["value"] == 30.0
             and chief_side["ack_latency_seconds"]["variants"]["p90"]["value"] == 90.0, local[2][-200:] or json.dumps(chief_side.get("owner_messages")))
    sent = chief_side["redelegated_parts_3plus"]
    five = chief_side["redelegated_parts_5plus"]
    run.step("metrics counts a part sent three times once per call id, so a call stored in three message rows is one send, and reports the stored-copy count beside it",
             sent["count"] == 1 and sent["variants"]["mentions_raw_rows"]["count"] == 1 and five["count"] == 0 and five["variants"]["mentions_raw_rows"]["count"] == 1
             and chief_side["chief_delegations"]["count"] == 5
             and chief_side["chief_delegations"]["variants"]["message_agent_raw_rows"]["count"] == 6, json.dumps({"3": sent["variants"], "5": five["variants"]}))
    run.step("metrics reports hands-on calls per delegation, the chief's tokens per call over its chat sessions only, and the compactions",
             chief_side["chief_hands_on_per_delegation"]["variants"]["terminal"]["count"] == 4
             and chief_side["chief_hands_on_per_delegation"]["value"] == 1.0 and chief_side["chief_prompt_tokens_per_call"]["value"] == 300000.0
             and chief_side["chief_compactions"]["count"] == 1, json.dumps(chief_side["chief_prompt_tokens_per_call"]))
    babysit = chief_side["babysit_runs_without_action"]
    launches = chief_side["duplicate_launches"]
    run.step("metrics counts babysit runs that made no state-changing call, deliveries per day from the delivery records (a pruned history shortens the days) beside the non-silent replies, "
             "tokens per run, a brief launched twice and a launch through a shell variable it cannot resolve",
             babysit["count"] == 2 and babysit["n"] == 3 and babysit["variants"][BOT]["count"] == 2 and chief_side["babysit_prompt_tokens_per_run"]["value"] == 10000.0
             and abs(chief_side["owner_facing_messages_per_day"]["value"] - 0.5) < 1e-9
             and abs(chief_side["owner_facing_messages_per_day"]["variants"][f"non_silent/{BOT}"]["value"] - 2 / 14) < 1e-9 and launches["count"] == 1
             and launches["n"] == 2 and launches["variants"]["raw_rows"]["count"] == 1, json.dumps(babysit["variants"]))
    webhooks = chief_side["webhook_duplicate_fires"]
    lead = chief_side["lead_time_ask_to_merged_hours"]
    run.step("metrics reports the share of webhook wakes dropped as already being fired and the hours from a chief part card to the merge of its pull request",
             webhooks["count"] == 3 and webhooks["n"] == 4 and webhooks["variants"]["shop-pr"]["value"] == 0.75
             and lead["n"] == 1 and lead["value"] == 1.5, json.dumps([webhooks["variants"], lead["value"]]))

    remote, remote_report, _ = report_of("--pi", "bot@pi.example", tool=ssh_tool)
    same = all(remote_report["metrics"][name]["value"] == chief_side[name]["value"] for name in chief_side)
    run.step("metrics reads the same records over ssh by sending the reader as an argument, with nothing copied to the host, and gets the same numbers as on the machine itself",
             remote[0] == 0 and remote_report["sources"]["pi"]["status"] == "ok"
             and remote_report["sources"]["pi"]["host"] == "bot@pi.example" and same, remote[2][-200:] or json.dumps(remote_report["sources"]["pi"]))

    down, down_report, _ = report_of("--pi", "bot@down.example", "--repos", REPO, "--only-repos", tool=unreachable)
    run.step("a Pi that cannot be reached leaves the GitHub numbers whole and says so in the report and the summary, without a stack trace",
             down[0] == 0 and down_report["sources"]["pi"]["status"] == "unavailable"
             and "Name or service not known" in down_report["sources"]["pi"]["reason"] and "cloud_prs" in down_report["metrics"]
             and "owner_messages" not in down_report["metrics"], down[2][-160:])

    reference = run.root / "reference.json"
    reference.write_text(json.dumps({"schema": "faker-kit-metrics-reference/1", "tolerance": 0.1, "values": [
        {"id": "cloud_prs", "field": "count", "value": 7}, {"id": "merged_red_final_head", "field": "count", "value": 5},
        {"id": "fix_chain_rate", "variant": "explicit_loose", "field": "count", "value": 1},
        {"id": "ack_latency_seconds", "min": 25, "max": 35}, {"id": "no_such_metric", "value": 3}]}))
    _, compared_report, _ = report_of("--pi", "local", "--reference", str(reference))
    rows = {(r["id"], r["variant"]): r for r in compared_report.get("reproduction", [])}
    run.step("a reference file turns each recorded value into a row that says whether the run is within tolerance, takes a range, and fails a metric the run does not have",
             rows[("cloud_prs", None)]["within_tolerance"] and not rows[("merged_red_final_head", None)]["within_tolerance"] and rows[("fix_chain_rate", "explicit_loose")]["within_tolerance"]
             and rows[("ack_latency_seconds", None)]["within_tolerance"] and not rows[("no_such_metric", None)]["within_tolerance"], json.dumps(list(rows.values())[:2]))

    out = run.root / "metrics.json"
    printed = run.kit("metrics", "--pi", "none", "--repos", REPO, "--only-repos", "--out", str(out), bot=None, wiring={"run": FakeGithub()})
    document = json.loads(out.read_text())
    run.step("without --json the command prints a short summary naming the sample size and what it could not compute, and --out writes the whole document with owner-only permissions",
             printed[0] == 0 and "cloud_prs: 7" in printed[1] and "(n<20)" in printed[1] and "not computed: tokens_per_delegated_item" in printed[1] and document["schema"] == "faker-kit-metrics/1"
             and (out.stat().st_mode & 0o777) == 0o600, printed[1][:200])

    for flag in (("--since", "2026-13-40"), ("--since", "2030-01-01")):
        bad = run.kit("metrics", "--pi", "none", "--repos", REPO, "--only-repos", *flag, bot=None, wiring={"run": FakeGithub()})
        run.step(f"metrics {flag[0]} refuses a date it cannot use with a message that names the problem", bad[0] != 0 and ("not an ISO" in bad[2] or "after --since" in bad[2]), bad[2].strip()[:200])
    after = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in databases}
    run.step("the Pi reader leaves every state.db byte for byte as the bots left it", after == before, json.dumps(sorted(p.name for p in after)))
