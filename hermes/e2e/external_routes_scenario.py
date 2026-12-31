from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from external_job_scenario import Lab
from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of, ledger
from pickup_scenario import card_body, cron
from session_summary_scenario import claude_calls
from webhook_heal_scenario import CHIEF as HEAL_CHIEF
from webhook_heal_scenario import Bed

if TYPE_CHECKING:
    from collections.abc import Callable

    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
GOAL = "Add a keyboard shortcut for the search box and cover it in the shop tests"
DECISIONS = "shortcut is slash; no settings page"
HOOK_KEY = "kit-webhook-secret-for-the-external-checks"
MACHINE = "kit-machine"
THREAD = "slack:C0CN11X9UBT:1733830000.000100"
FOOTER = "---- faker-kit machine fields (read by the kit, do not edit) ----"
BIG = {"additions": 300, "deletions": 101}
REFUSAL = "runs only on the requester's machine and resources"


def sha(number: int, version: int = 0) -> str:
    return f"{number:030x}{version:010x}"


def owner_routes(run: Run, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    lab = Lab(run)

    def project(*argv: str, stdin: bytes | None = None, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, tool=cron, stdin=stdin, env=env)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def status_of(unit: str) -> str:
        return board.by_key()[key(unit)]["status"]

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in board.body(key(unit)).splitlines() if line.startswith(f"{name}: ")), "")

    def add(unit: str, status: str = "ready", **fields: str) -> None:
        board.add_card(key(unit), unit, card_body(unit, GOAL, DECISIONS, run.clock - 100, fields=fields or None), BOT, status)

    def running(unit: str, session: str, **fields: str) -> None:
        add(unit, "running", Run=f"90 session {session}", **{"Launch-at": str(run.clock - 3600), **fields})

    def brief(unit: str, *lines: str) -> str:
        return str(run.brief(f"{unit}.md", "/faker-mode\n" + "".join(f"{line}\n" for line in lines) + f"build {unit}\n"))

    def launch(unit: str, *lines: str, flags: tuple[str, ...] = ()) -> tuple[int, str, str]:
        return project("launch", "--brief-file", brief(unit, *lines), *flags)

    def claimed(done: tuple[int, str, str]) -> bool:
        return done[0] == 0 and json_of(done).get("card", {}).get("claim") == "claimed"

    def checked(done: tuple[int, str, str]) -> dict:
        return json.loads(done[1]) if done[1].strip() else {}

    def refused_launch(done: tuple[int, str, str], unit: str, before: int) -> bool:
        return done[0] != 0 and REFUSAL in done[2] and status_of(unit) == "ready" and claude_calls(run) == before and not field(unit, "Run")

    def steers() -> list[dict]:
        log = [json.loads(line) for line in run.claude_log.read_text().splitlines()] if run.claude_log.exists() else []
        return [entry for entry in log if entry.get("steer")]

    def text_file(unit: str, text: str) -> str:
        folder = run.team / "briefs" / BOT
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"answer-{unit}.md"
        path.write_text(text)
        return str(path)

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    assert run.kit("pickup", "on", bot=None, tool=cron)[0] == 0

    add("plain-before")
    add("pick-before")
    first = launch("plain-before")
    listed = [row["unit"] for row in json_of(project("pickup", "status")).get("pickup", [])]
    run.step(
        "external routes with no policy file: an ordinary unit launches and claims its card as before, and pickup still offers an ordinary ready card",
        claimed(first) and "pick-before" in listed and not (run.team / "external").exists(),
        first[2] + json.dumps(listed),
    )

    lab.policy()
    live = lab.running("RouteRunning")
    ready = lab.ready("q-routes")
    thread_job = lab.submitted("RouteThread", thread=THREAD)
    for unit in ("plain-after", "via-card", "via-line", "via-origin", "via-takeover", "other-origin", "ghost-card", "review-plain"):
        add(unit, **({"External": live.id} if unit == "via-card" else {"External": "ext-0000000000000000dead"} if unit == "ghost-card" else {}))
    second = launch("plain-after")
    other = launch("other-origin", flags=("--origin", "slack:C0CN11X9UBT:1733830099.000900"))
    run.step(
        "external routes with a policy: an ordinary unit, and one whose origin is another thread, launch and claim as before",
        claimed(second) and claimed(other) and field("other-origin", "Origin") == "slack:C0CN11X9UBT:1733830099.000900",
        second[2] + other[2],
    )

    before = claude_calls(run)
    by_card = launch("via-card")
    by_card_check = checked(launch("via-card", flags=("--check",)))
    run.step(
        "external launch: a unit card with an External field is refused naming the job, claims nothing and starts no session, and --check shows the same refusal and starts nothing",
        refused_launch(by_card, "via-card", before)
        and live.id in by_card[2]
        and by_card_check.get("ok") is False
        and by_card_check.get("started") is False
        and any(REFUSAL in p for p in by_card_check.get("problems", []))
        and claude_calls(run) == before,
        by_card[2] + json.dumps(by_card_check)[:300],
    )
    by_line = launch("via-line", f"EXTERNAL-JOB: {live.id}")
    by_line_check = checked(launch("via-line", f"EXTERNAL-JOB: {live.id}", flags=("--check",)))
    run.step(
        "external launch: a brief with an EXTERNAL-JOB line is refused although its card is an ordinary one, and --check shows the refusal",
        refused_launch(by_line, "via-line", before) and by_line_check.get("ok") is False and any(REFUSAL in p for p in by_line_check.get("problems", [])),
        by_line[2] + json.dumps(by_line_check)[:300],
    )
    by_origin = launch("via-origin", flags=("--origin", f"{THREAD}:1733830001.000200"))
    by_origin_check = checked(launch("via-origin", flags=("--origin", THREAD, "--check")))
    run.step(
        "external launch: an ordinary brief on an ordinary card whose --origin is inside an external job's chat thread is refused, with and without --check",
        refused_launch(by_origin, "via-origin", before) and by_origin_check.get("ok") is False and any(REFUSAL in p for p in by_origin_check.get("problems", [])),
        by_origin[2] + json.dumps(by_origin_check)[:300],
    )
    ghost = launch("ghost-card")
    run.step(
        "external launch: a card that names a job the store does not hold is refused and never falls back to owner execution",
        ghost[0] != 0 and "no external job ext-0000000000000000dead" in ghost[2] and "never falls back to owner execution" in ghost[2] and status_of("ghost-card") == "ready",
        ghost[2],
    )
    through = checked(launch("via-takeover", f"EXTERNAL-JOB: {ready.id}", flags=("--check",)))
    barred = checked(launch("via-takeover", f"EXTERNAL-JOB: {live.id}", flags=("--check",)))
    run.step(
        "external launch: a job in takeover_ready passes the external gate in --check while the same brief for a running job does not, and nothing starts",
        through.get("ok") is True and through.get("problems") == [] and barred.get("ok") is False and claude_calls(run) == before and status_of("via-takeover") == "ready",
        json.dumps([through, barred])[:400],
    )
    lab.policy(cap=100)
    solo = lab.ready("q-solo")
    add("real-solo", External=solo.id)
    add("real-solo-again")
    calls = claude_calls(run)
    once = launch("real-solo")
    again = launch("real-solo-again", f"EXTERNAL-JOB: {solo.id}")
    run.step(
        "external launch: a real launch of a funded takeover_ready job starts exactly one session and marks the takeover launched, and the same takeover cannot launch a second one",
        claimed(once) and claude_calls(run) == calls + 1 and (lab.call("show", {"id": solo.id}).out or {}).get("launched") is True
        and again[0] != 0 and "already launched once" in again[2] and claude_calls(run) == calls + 1 and not field("real-solo-again", "Run"),
        once[2] + again[2],
    )
    unmetered = {
        "no cap": ("q-nocap", lambda: lab.policy(cap=0)),
        "revoked access": ("q-revoked", lambda: lab.policy(allow=False)),
        "ineligible provider": ("q-provider", lambda: lab.policy(providers=("other",))),
    }
    for label, (evidence, spoil) in unmetered.items():
        job = lab.ready(evidence)
        unit = "real-" + evidence
        add(unit, External=job.id)
        spoil()
        calls = claude_calls(run)
        done = launch(unit)
        lab.policy(cap=100)
        run.step(
            f"external launch: a real launch of a takeover_ready job is refused when {label}, starts no session and claims nothing, and the job stays unlaunched",
            done[0] != 0 and "unmetered owner execution" in done[2] and claude_calls(run) == calls and status_of(unit) == "ready" and not field(unit, "Run")
            and (lab.call("show", {"id": job.id}).out or {}).get("launched") is False,
            done[2],
        )
    stripped = lab.ready("q-noledger")
    add("real-q-noledger", External=stripped.id)
    ledger_file = run.team / "external" / "ledger.json"
    held = json.loads(ledger_file.read_text())
    ledger_file.write_text(json.dumps({k: v for k, v in held.items() if k != stripped.id}))
    calls = claude_calls(run)
    done = launch("real-q-noledger")
    ledger_file.write_text(json.dumps(held))
    run.step(
        "external launch: a real launch of a takeover_ready job with no reservation in the owner ledger is refused as unmetered and starts no session",
        done[0] != 0 and "no reservation" in done[2] and claude_calls(run) == calls and not field("real-q-noledger", "Run"),
        done[2],
    )
    running_job = lab.running("RouteRunning2")
    add("real-running", External=running_job.id)
    calls = claude_calls(run)
    done = launch("real-running")
    run.step(
        "external launch: a real launch of a job that is still running on the requester's machine is refused and starts no session",
        done[0] != 0 and REFUSAL in done[2] and "takeover_ready one" in done[2] and claude_calls(run) == calls and not field("real-running", "Run"),
        done[2],
    )
    def launched(job_id: str) -> object:
        return (lab.call("show", {"id": job_id}).out or {}).get("launched")

    racer = lab.ready("q-race")
    for unit in ("race-a", "race-b", "race-c"):
        add(unit, External=racer.id)
    calls = claude_calls(run)
    wanted = {**run.env(), "HERMES_HOME": str(run.hermes / "profiles" / BOT), "PYTHONPATH": str(HERMES / "lib"), "E2E_CLAUDE_SLEEP": "2.5", "E2E_CLAUDE_UNIQUE": "1"}
    procs = [subprocess.Popen([sys.executable, str(HERMES / "bin" / "faker_kit.py"), "launch", "--brief-file", brief(unit)],
                              env=wanted, cwd=str(run.home), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for unit in ("race-a", "race-b")]
    pair = [(proc.returncode, out, err.strip()) for proc in procs for out, err in [proc.communicate(timeout=120)]]
    third = launch("race-c")
    run.step(
        "external launch: two real launches of one takeover race and exactly one starts a session; the loser does not clear the winner's claim, so a third attempt after it is refused too",
        sorted(done[0] == 0 for done in pair) == [False, True] and claude_calls(run) == calls + 1
        and third[0] != 0 and "already launched once" in third[2] and claude_calls(run) == calls + 1 and launched(racer.id) is True,
        json.dumps([pair, third])[:500],
    )

    failing = lab.ready("q-nostart")
    add("nostart", External=failing.id)
    checkout = run.team / "checkouts" / "acme__shop" / "repo"
    origin = subprocess.run(["git", "-C", str(checkout), "remote", "get-url", "origin"], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(["git", "-C", str(checkout), "remote", "set-url", "origin", str(run.team / "no-such-origin")], check=True)
    calls = claude_calls(run)
    lost = launch("nostart")
    freed = launched(failing.id) is False and claude_calls(run) == calls
    subprocess.run(["git", "-C", str(checkout), "remote", "set-url", "origin", origin], check=True)
    retry = launch("nostart")
    run.step(
        "external launch: a start that failed before the request could reach the provider (checkout not fetched) releases only this launch's own claim, and the retry launches exactly once",
        lost[0] != 0 and freed and retry[0] == 0 and json_of(retry).get("session") and claude_calls(run) == calls + 1 and launched(failing.id) is True,
        lost[2] + retry[2],
    )

    for label, code in (("exited nonzero", "1"), ("exited zero", "0")):
        silent = lab.ready(f"q-silent-{code}")
        add(f"silent-{code}", External=silent.id)
        calls = claude_calls(run)
        unsure = project("launch", "--brief-file", brief(f"silent-{code}"), env={"E2E_CLAUDE_ACCEPT_SILENT": code})
        kept = launched(silent.id) is True
        again_silent = launch(f"silent-{code}")
        run.step(
            f"external launch: a start the provider accepted but whose output was lost and which {label} keeps the claim, so a repeat launch of that takeover is refused and no second session starts",
            unsure[0] != 0 and claude_calls(run) == calls + 1 and kept and again_silent[0] != 0 and "already launched once" in again_silent[2] and claude_calls(run) == calls + 1,
            unsure[2] + again_silent[2],
        )

    before_review = claude_calls(run)
    review = "\n".join(["Review the change.", "DELIVERABLE: review", "REVIEW-REF: claude/duet-x1"])
    review_check = checked(project("launch", "--brief-file", str(run.brief("review-plain.md", review + f"\nEXTERNAL-JOB: {ready.id}\n", decided=False, routed=False)), "--check"))
    plain_review = checked(project("launch", "--brief-file", str(run.brief("review-plain.md", review + "\n", decided=False, routed=False)), "--check"))
    run.step(
        "external review: a review brief of an external job is refused even for a job in takeover_ready, and the same review brief without the line raises no external refusal",
        any("review is an owner route" in p for p in review_check.get("problems", [])) and not any("external job" in p for p in plain_review.get("problems", []))
        and claude_calls(run) == before_review,
        json.dumps([review_check, plain_review])[:500],
    )

    add("pick-plain")
    add("pick-ext", External=live.id)
    add("pick-origin", Origin=f"{THREAD}:1733830005.000500")
    add("pick-thread-only", Origin=THREAD)
    status = json_of(project("pickup", "status"))
    offered = [row["unit"] for row in status.get("pickup", [])]
    run.step(
        "external pickup: a ready card with an External field, or one whose origin is in a job's thread, is not a candidate or offered, and an ordinary ready card is",
        "pick-plain" in offered and not {"pick-ext", "pick-origin", "pick-thread-only", "via-card", "ghost-card"} & set(offered) and status["candidates"][PROJECT] == len(offered),
        json.dumps(status.get("candidates")) + json.dumps(offered),
    )

    running("fu-plain", "session_01E2Efplain")
    running("fu-ext", "session_01E2Efollowex", External=live.id)
    sent = len(steers())
    followed = project("session", "followup", "fu-plain", "--text-file", text_file("fu-plain", "Also cover the drag case."))
    after_plain = len(steers())
    refused_follow = project("session", "followup", "fu-ext", "--text-file", text_file("fu-ext", "Also cover the drag case."))
    run.step(
        "external followup: an ordinary running unit gets its follow-up, an external one is refused and nothing reaches its session",
        followed[0] == 0 and after_plain == sent + 1 and refused_follow[0] != 0 and REFUSAL in refused_follow[2] and len(steers()) == after_plain,
        followed[2] + refused_follow[2],
    )
    running("st-plain", "session_01E2Esplain")
    running("st-ext", "session_01E2Esteerex", External=live.id)
    sent = len(steers())
    steered = project("session", "steer", "st-plain", "--session", "session_01E2Easked1")
    external_steer = project("session", "steer", "st-ext", "--session", "session_01E2Easked2")
    run.step(
        "external steer: an ordinary quiet unit's session is asked once, an external one is refused before the card changes and nothing is sent",
        steered[0] == 0
        and json_of(steered).get("steered") is True
        and len(steers()) == sent + 1
        and external_steer[0] != 0
        and REFUSAL in external_steer[2]
        and len(steers()) == sent + 1
        and "Steer" not in board.body(key("st-ext")),
        steered[2] + external_steer[2],
    )

    def pass_over(*argv: str) -> dict[int, dict]:
        done = project("session", *argv)
        return {row["pr"]: row for row in json.loads(done[1]).get("ci" if argv[0] == "ci" else "conflicts", [])} if done[0] == 0 else {}

    def footer(unit: str, line: str) -> None:
        board.edit_card(key(unit), body=board.body(key(unit)).rstrip("\n") + f"\n{line}")

    cases = (("ci-plain", 81, ""), ("ci-ext", 82, live.id), ("cf-plain", 83, ""), ("cf-ext", 84, live.id))
    run.update_gh(
        lambda gh: gh["pulls"].extend({**run.pull(n, sha(n)), "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"claude/{unit}", "mergeable": unit.startswith("ci-")} for unit, n, _ in cases)
    )

    def seed(gh: dict) -> None:
        for unit, number, _ in cases:
            head = sha(number)
            if unit.startswith("ci-"):
                gh["check_runs"][head] = [{**check_run("build", (200 + number) * 100, "failure"), "id": number}]
                branch = next(p["branch"] for p in gh["pulls"] if p["number"] == number)
                gh["runs"][f"{200 + number}"] = workflow_run(head, path=ci_path, pulls=((number, "main"),), run_id=200 + number, branch=branch)
            else:
                gh["check_runs"][head] = [{"name": "ci", "conclusion": "success"}]

    run.update_gh(seed)
    run.update_gh(lambda gh: gh.setdefault("pr_comments", {}))
    for unit, number, external in cases:
        assert project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number))[0] == 0
        footer(unit, f"Session: https://claude.ai/code/session_01E2E{unit.replace('-', '')}")
        if external:
            footer(unit, f"External: {external}")
    sent = len(steers())
    ci = pass_over("ci")
    ci_after = len(steers())
    conflicts = pass_over("conflicts")
    run.step(
        "external ci-repair: a red pull request of an ordinary unit is steered once, one of an external unit gets a refusal row, no follow-up note on its card and no message to its session",
        ci.get(81, {}).get("action") == "steered"
        and ci_after == sent + 1
        and ci.get(82, {}).get("action") == "none"
        and REFUSAL in str(ci.get(82, {}).get("reason"))
        and "CI follow-up" not in board.body(key("ci-ext")),
        json.dumps({n: (r.get("action"), str(r.get("reason"))[:60]) for n, r in ci.items()}),
    )
    run.step(
        "external steer: a conflicting pull request of an ordinary unit is steered, one of an external unit gets a refusal row, no conflict note on its card and no message to its session",
        conflicts.get(83, {}).get("action") == "steered"
        and len(steers()) == ci_after + 1
        and conflicts.get(84, {}).get("action") == "none"
        and REFUSAL in str(conflicts.get(84, {}).get("reason"))
        and "Conflict follow-up" not in board.body(key("cf-ext")),
        json.dumps({n: (r.get("action"), str(r.get("reason"))[:60]) for n, r in conflicts.items()}),
    )
    final = launch("pick-plain")
    run.step("external routes: after all of it an ordinary unit still launches and claims its card", claimed(final), final[2])
    run.step(
        "external routes: the jobs the refusals named are untouched, still in the states they were in",
        lab.call("show", {"id": live.id}).state == "running" and lab.call("show", {"id": ready.id}).state == "takeover_ready" and lab.call("show", {"id": thread_job.id}).state == "submitted",
        "",
    )


def retry_route(run: Run) -> None:
    bed = Bed(run)
    board = Board(run)
    lab = Lab(run, "aa-bot", "aa", "acme/aa")
    lab.policy()
    job = lab.running("RetryJob")
    run.team.joinpath("kanban-cutover.json").write_text(json.dumps({"version": 1, "at": run.clock}))
    folder = run.hermes / "profiles" / HEAL_CHIEF
    folder.mkdir(parents=True, exist_ok=True)
    folder.joinpath("jobs.json").write_text(json.dumps([{"id": "job-loop", "name": "faker-kit-loop", "schedule": "0 13 * * *", "enabled": True, "last_run": ""}]))

    def waits() -> dict[str, str]:
        failed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock))
        return {"Bot": "aa-bot", "Launch-failed": f"{failed} launch failed: overloaded", "Launch-waits": f"{failed} 1"}

    board.add_card("faker-kit:aa:ext-retry", "AA-3 Search the shop", card_body("ext-retry", "Add search", "none", run.clock, project="aa", fields={**waits(), "External": job.id}), "aa-bot", "ready")

    def launches(minutes: float) -> int:
        before = len(bed.spawned)
        bed.report(advance=minutes * 60)
        return bed.spawned[before:].count(["hermes", "-p", "aa-bot", "cron", "run", "job-aa"])

    external = (launches(14), launches(2), launches(30))
    board.add_card("faker-kit:aa:plain-retry", "AA-2 Search the shop", card_body("plain-retry", "Add search", "none", run.clock, project="aa", fields=waits()), "aa-bot", "ready")
    ordinary = (launches(14), launches(2), launches(10))
    run.step(
        "external retry: a card of an external job whose launch failed never wakes its bot's babysit job to start it again, while an ordinary failed launch does, once, after 15 minutes",
        external == (0, 0, 0) and ordinary == (0, 1, 0),
        json.dumps([external, ordinary]),
    )


def landing_route(run: Run, machine_yaml: str, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    (run.team / "machine.yaml").write_text(machine_yaml)
    env = run.hermes / ".env"
    env.write_text(f"FAKER_KIT_WEBHOOK_SECRET_{BOT.upper().replace('-', '_')}={HOOK_KEY}\n")
    env.chmod(0o600)
    run.update_gh(lambda gh: gh.update(pulls=[], login=MACHINE, pr_comments={}))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    lab = Lab(run)
    lab.policy()
    live = lab.running("LandRunning")
    ready = lab.ready("q-landing")

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, tool=cron)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def pr(number: int, unit: str, external: str = "") -> str:
        head = sha(number)
        suite = (200 + number) * 100

        def change(gh: dict) -> None:
            gh["pulls"].append({**run.pull(number, head), "author": "alice", "body": f"Unit: {unit}\n\nChange for {unit}", **BIG, "labels": [{"name": "faker-kit"}]})
            gh["pull_files"][str(number)] = [{"filename": "src/part0.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b", "changes": 2}]
            gh["check_runs"][head] = [check_run("check", suite, "success")]
            gh["runs"][str(200 + number)] = workflow_run(head, path=ci_path, pulls=((number, "main"),), run_id=200 + number, branch=f"dispatch/unit-{number}")
            gh["pr_comments"][str(number)] = [{"user": {"login": "alice"}, "body": "Closing summary:\nDone: the change.\nSkipped: nothing.", "created_at": "2026-10-01T01:00:00Z"}]

        run.update_gh(change)
        rows = [
            f"Key: {key(unit)}",
            "Kind: unit",
            f"Project: {PROJECT}",
            f"Bot: {BOT}",
            "Outcome: merged-pr",
            "State: in-progress",
            f"PRs: {number}",
            "Added: 1.0",
            "Updated: 1.0",
            "Run: 90 session session_01E2Eowner",
            *([f"External: {external}"] if external else []),
        ]
        body = "\n".join([f"**Goal:** {GOAL}", "", "**Done means:** the search box takes the shortcut.", "", FOOTER, *rows])
        board.add_card(key(unit), unit, body, BOT, "ready")
        return head

    def starts() -> list[dict]:
        log = [json.loads(line) for line in run.claude_log.read_text().splitlines()] if run.claude_log.exists() else []
        return [entry for entry in log if not entry.get("steer")]

    def land(*extra: str) -> dict:
        done = project("loop", "land", *extra)
        return json_of(done) if done[0] == 0 else {"error": done[2]}

    assert run.kit("pickup", "off", bot=CHIEF, tool=cron)[0] == 0
    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    plain_head = pr(91, "land-plain")
    external_head = pr(92, "land-ext-running", live.id)
    takeover_head = pr(93, "land-ext-takeover", ready.id)

    dry = land("--dry-run")
    waiting = {row["pr"]: row["reason"] for row in dry.get("waiting", [])}
    run.step(
        "external landing verifier: a dry run would verify the ordinary unit's big pull request and names the external ones as waiting with the refusal, with no line for the owner",
        [row["pr"] for row in dry.get("verifying", [])] == [91]
        and set(waiting) == {92, 93}
        and all(REFUSAL in text and "verify is an owner route" in text for text in waiting.values())
        and dry.get("lines") == []
        and not starts(),
        json.dumps(dry)[:500],
    )
    first = land()
    began = [row for row in first.get("verifying", []) if row.get("action") == "started"]
    prompts = " ".join(entry["argv"][-1] for entry in starts())
    run.step(
        "external landing verifier: a real pass starts the one verification session for the ordinary unit's head and none for either external unit, with the same waiting rows",
        [row["pr"] for row in began] == [91]
        and len(starts()) == 1
        and plain_head in prompts
        and external_head not in prompts
        and takeover_head not in prompts
        and {row["pr"] for row in first.get("waiting", [])} == {92, 93}
        and first.get("lines") == [],
        json.dumps(first)[:500],
    )
    again = land()
    held = project("merge", "--pr", "92")
    merged = [m["pr"] for m in run.merged()]
    run.step(
        "external landing verifier: later passes start nothing more, the external pull requests are never merged without the verification, and the bot's own merge of one is refused",
        len(starts()) == 1
        and {row["pr"] for row in again.get("waiting", [])} == {92, 93}
        and held[0] != 0
        and not {92, 93, 91} & set(merged)
        and "Verify: " not in board.body(key("land-ext-running"))
        and "Verify: " not in board.body(key("land-ext-takeover")),
        held[2].strip()[:200] + json.dumps(merged),
    )


def external_routes_scenario(run: Run, retry: Run, landing: Run, machine_yaml: str, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    owner_routes(run, check_run, workflow_run, ci_path)
    retry_route(retry)
    landing_route(landing, machine_yaml, check_run, workflow_run, ci_path)
