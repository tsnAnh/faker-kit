from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from faker_kit_canary import day_of, key_for, line_for
from faker_kit_reports import SessionReports
from kanban_scenario import BOT, CHIEF, PROJECT, REPO, Board, ledger
from metrics_scenario import bot_records, chief_records
from pickup_scenario import cron
from session_reports_scenario import STATUS_RULE

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
MINUTE = 60
HOUR = 3600
DAY = 86400
STAMP = "%Y-%m-%dT%H:%M:%SZ"
TASK = "Canary task for project"
FAULT = "Canary fault:"
HOOK_KEY = "kit-webhook-secret-for-the-canary-prune"
OUTCOME = '[message_agent outcome from the scheduled job "Canary", not your user. That run sent a request to @{bot} and has ended.]\n\nOutcome: @{bot} {what}.\nStatus: settled'
CANARY = '\ncanary:\n  bot: {bot}\n  at: "09:00"\n'


def canary_scenario(run: Run, machine_yaml: str) -> None:
    os.environ["TZ"] = "UTC"
    time.tzset()
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    machine = run.team / "machine.yaml"
    plain = machine_yaml
    configured = machine_yaml + CANARY.format(bot=BOT)
    run.update_gh(lambda state: state.update(pulls=[]))
    morning = run.clock + HOUR

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF)

    def tick() -> dict:
        code, out, err = chief("canary", "tick")
        assert code == 0, err
        return json.loads(out)

    def status() -> dict:
        code, out, err = chief("canary", "--json")
        assert code == 0, err
        return json.loads(out)

    def stamp(moment: float) -> str:
        return time.strftime(STAMP, time.gmtime(moment))

    def add_pull(number: int, created: float, **extra: object) -> None:
        run.update_gh(lambda state: state["pulls"].append({**run.pull(number, f"{number:040x}"), "created_at": stamp(created), "branch": f"claude/canary-{number}", **extra}))

    def merge_pull(number: int, merged: float, text: str) -> None:
        def change(state: dict) -> None:
            next(p for p in state["pulls"] if p["number"] == number).update(state="closed", merged_at=stamp(merged))
            state["files"]["canary.txt"] = text + "\n"
        run.update_gh(change)

    def reports() -> SessionReports:
        return SessionReports(run.team, BOT, lambda: run.clock)

    chat = run.hermes / "profiles" / CHIEF / "state.db"

    def reaches_chief(what: str) -> None:
        with contextlib.closing(sqlite3.connect(chat)) as store, store:
            store.execute("CREATE TABLE IF NOT EXISTS messages (role TEXT, content TEXT, timestamp REAL)")
            store.execute("INSERT INTO messages VALUES ('user', ?, ?)", (OUTCOME.format(bot=BOT, what=what), run.clock))

    def silent(said: dict) -> bool:
        return said["kind"] is None and said["text"] == ""

    refusals = []
    for text, needle in ((plain + CANARY.format(bot="nobody"), "must be one of the project bots"),
                         (configured.replace('at: "09:00"', 'at: "9am"'), "is not valid"),
                         (configured.replace('at: "09:00"', 'at: "09:00"\n  extra: 1'), "takes only bot and at"),
                         (configured.replace(f"chief:\n  bot: {CHIEF}\n", ""), "needs a chief bot")):
        machine.write_text(text)
        code, _, err = chief("canary")
        refusals.append(code == 1 and needle in err)
    run.step("the canary needs the chief, a project bot of this machine and a clock time, and the check refuses anything else", all(refusals), str(refusals))

    machine.write_text(plain)
    code, out, err = chief("canary")
    said = tick()
    run.step("with no canary in the machine config the command says so, a tick says nothing, and no state is created",
             code == 0 and "no canary" in out and silent(said) and not (run.team / "canary").exists() and json.loads(chief("canary", "--json")[1]) == {"configured": False}, out + err)

    machine.write_text(configured)
    early = tick()
    run.step("a tick before the configured time says nothing and starts nothing",
             silent(early) and status()["stage"] == "idle", json.dumps(early))

    run.clock = morning
    today = day_of(run.clock)
    key = key_for(today, REPO)
    line = line_for(today, key)
    started = tick()
    again = tick()
    run.step("at the configured time the tick hands the chief one fixed task for the project bot's repository, once, and a second tick repeats nothing",
             started["kind"] == "task" and started["text"].startswith(f"{TASK} {PROJECT} (bot {BOT}, repository {REPO})") and f"`{line}`" in started["text"]
             and "canary.txt" in started["text"] and "Change nothing else" in started["text"] and silent(again) and status()["stage"] == "asked", json.dumps(started)[:300])

    store = run.hermes / "profiles" / CHIEF / "cron" / "jobs.json"
    store.parent.mkdir(parents=True, exist_ok=True)

    def last_run(status: str, at: float) -> None:
        store.write_text(json.dumps({"jobs": [{"name": "faker-kit-canary", "last_status": status, "last_run_at": stamp(at), "last_error": "connection dropped"}]}))

    last_run("ok", run.clock + 1)
    handled = tick()
    last_run("error", run.clock + 1)
    run.clock += 30
    asked_again = tick()
    once = tick()
    run.clock -= 30
    run.step("a task whose chief turn died is handed over again with the same text, once per failed turn, and a turn that finished repeats nothing",
             silent(handled) and asked_again == started and silent(once) and status()["stage"] == "asked", json.dumps([handled, asked_again, once])[:300])
    store.unlink()

    quiet_ticks = [tick()]
    run.clock += 2 * MINUTE
    unit = "canary-unit"
    first = reports().launch(unit, "0123456789abcdef")
    quiet_ticks.append(tick())
    launched = status()
    run.clock += 3 * MINUTE
    reports().record(unit, "0123456789abcdef", "working", "")
    reaches_chief("answered")
    quiet_ticks.append(tick())
    reported = status()
    run.clock += 10 * MINUTE
    add_pull(1, run.clock)
    quiet_ticks.append(tick())
    opened = status()
    run.clock += 6 * MINUTE
    merge_pull(1, run.clock, line)
    quiet_ticks.append(tick())
    done = status()
    run.step("a full pass is silent at every tick and moves asked, launched, reported, opened, then back to idle with the day's result",
             first is None and all(silent(s) for s in quiet_ticks) and [launched["stage"], reported["stage"], opened["stage"], done["stage"]] == ["launched", "reported", "opened", "idle"]
             and done["history"][-1]["ok"] is True and done["history"][-1]["key"] == key, json.dumps(done["history"]))
    run.step("the state keeps each step's duration in seconds so slowdowns can be measured",
             done["history"][-1]["durations"] == {"launched": 2 * MINUTE, "reported": 3 * MINUTE, "opened": 10 * MINUTE, "merged": 6 * MINUTE, "answered": 5 * MINUTE}
             and reported["durations"] == {"launched": 2 * MINUTE, "reported": 3 * MINUTE, "answered": 5 * MINUTE} and "deadline_seconds" in done, json.dumps(done["history"][-1]))
    run.step("later ticks the same day start nothing and say nothing", all(silent(tick()) for _ in range(2)) and status()["stage"] == "idle", json.dumps(status()["history"]))

    run.clock = morning + DAY
    second_day = tick()
    late = second_day["text"]
    run.clock += 31 * MINUTE
    fault = tick()
    repeated = tick()
    state = status()
    run.step("a step past its deadline sends one plain fault that names the step, how long it waited and a link, and then the state is idle",
             second_day["kind"] == "task" and fault["kind"] == "fault" and fault["stage"] == "launched" and fault["text"].startswith(FAULT) and "`launched`" in fault["text"]
             and "started no coding session" in fault["text"] and "waited 31 minutes" in fault["text"] and f"https://github.com/{REPO}" in fault["text"] and state["stage"] == "idle"
             and state["history"][-1]["ok"] is False and state["history"][-1]["failed_stage"] == "launched" and line_for(day_of(run.clock), key_for(day_of(run.clock), REPO)) in late,
             json.dumps(fault)[:300])
    run.step("a second tick does not repeat the fault and the same day starts no new check", silent(repeated) and silent(tick()), json.dumps(repeated))
    run.clock += 2 * HOUR
    run.step("a later tick the same day starts no new check", silent(tick()) and status()["stage"] == "idle", json.dumps(status()["history"][-1]))

    run.clock = morning + 2 * DAY
    third = tick()
    unit = "canary-unit-2"
    reports().launch(unit, "fedcba9876543210")
    run.clock += 3 * MINUTE
    reports().record(unit, "fedcba9876543210", "working", "")
    reaches_chief("answered")
    waiting = tick()
    run.clock += 55 * MINUTE
    quiet = tick()
    run.clock += 10 * MINUTE
    stalled = tick()
    again = tick()
    run.step("the next day tries again, and a pull request that never opens is named as the missed step once",
             third["kind"] == "task" and silent(waiting) and silent(quiet) and stalled["kind"] == "fault" and stalled["stage"] == "opened" and "opened no pull request" in stalled["text"]
             and "within 60 minutes" in stalled["text"] and silent(again) and [row["failed_stage"] for row in status()["history"]] == [None, "launched", "opened"], json.dumps(stalled)[:300])

    run.clock = morning + 3 * DAY
    jobs = run.hermes / "profiles" / CHIEF / "cron"
    jobs.mkdir(parents=True, exist_ok=True)
    held_until = stamp(run.clock + 5 * HOUR).replace("Z", "+00:00")
    (jobs / "jobs.json").write_text(json.dumps({"jobs": [{"name": "faker-kit-loop", "quota_hold_until": held_until}], "updated_at": held_until}))
    held = tick()
    run.clock += HOUR
    (jobs / "jobs.json").write_text(json.dumps({"jobs": [{"name": "faker-kit-loop"}]}))
    after = tick()
    run.step("a day the model account is known to be out of quota is skipped quietly, and the check does not start late that day",
             silent(held) and silent(after) and status()["stage"] == "idle" and len(status()["history"]) == 3, json.dumps(status())[:300])

    run.clock = morning + 4 * DAY
    fourth = tick()
    run.step("the check resumes the day after a skipped day", fourth["kind"] == "task", json.dumps(fourth)[:200])

    def lands(number: int, name: str) -> None:
        reports().launch(name, "00112233445566aa")
        run.clock += MINUTE
        add_pull(number, run.clock)
        merge_pull(number, run.clock + MINUTE, line_for(day_of(run.clock), key_for(day_of(run.clock), REPO)))
        run.clock += 2 * MINUTE

    lands(2, "canary-mute")
    reaches_chief("answered")
    unseen = tick()
    run.clock += 31 * MINUTE
    mute = tick()
    run.step("a pull request that merged from a session that never reported is a failed check, not a filled-in step",
             silent(unseen) and mute["kind"] == "fault" and mute["stage"] == "reported" and status()["history"][-1]["ok"] is False
             and "reported" not in status()["history"][-1]["durations"], json.dumps([mute, status()["history"][-1]])[:400])

    run.clock = morning + 5 * DAY
    fifth = tick()
    lands(3, "canary-lost-answer")
    reports().record("canary-lost-answer", "00112233445566aa", "working", "")
    reaches_chief("did not answer within the delivery bound")
    unanswered = tick()
    run.clock += 31 * MINUTE
    lost = tick()
    run.step("a merged pull request whose bot's answer never reached the chief is a failed check that names the answer, and a failed delivery is no answer",
             fifth["kind"] == "task" and silent(unanswered) and lost["kind"] == "fault" and lost["stage"] == "answered" and "answer did not reach the chief of staff" in lost["text"]
             and "within 30 minutes" in lost["text"] and silent(tick()) and status()["history"][-1]["failed_stage"] == "answered", json.dumps(lost)[:300])
    chat.unlink()

    Board(run)
    ledger(run)
    run.clock = morning + 6 * DAY
    machine.write_text(plain)
    code, _, err = chief("loop", "migrate", "--apply")
    assert code == 0, err
    shown_before = chief("loop", "--all")[1]
    digest_before = chief("loop", "digest")[1]
    lines_before = chief("status", "--all")[1]
    machine.write_text(configured)
    shown_after = chief("loop", "--all")[1]
    digest_after = chief("loop", "digest")[1]
    lines_after = chief("status", "--all")[1]
    run.step("the canary project's parts and project line leave the chief's loop, digest and status, and come back when the canary is removed",
             f'"project": "{PROJECT}"' in shown_before and '"project": "shop"' not in shown_after and f'"project": "{PROJECT}"' in digest_before and f'"project": "{PROJECT}"' not in digest_after
             and f"{PROJECT} (" in lines_before and f"{PROJECT} (" not in lines_after, shown_after[:200])

    since = run.clock - 30 * DAY
    dump_args = [sys.executable, str(HERMES / "lib" / "faker_kit_metrics_dump.py"), "--home", str(run.hermes), "--since", str(since), "--until", str(run.clock)]
    chief_records(run.hermes / "profiles" / CHIEF / "state.db")
    bot_records(run.profile / "state.db")

    def dumped(text: str) -> dict:
        machine.write_text(text)
        done = subprocess.run(dump_args, capture_output=True, text=True, timeout=120, check=False)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    with_canary, without_canary = dumped(configured), dumped(plain)
    run.step("the metrics reader leaves the canary project's bot and parts out of what it reports, and reports them again without the canary",
             BOT in without_canary["bots"] and BOT not in with_canary["bots"]
             and not any(part["project"] == PROJECT for part in with_canary["chief"]["parts"]) and any(part["project"] == PROJECT for part in without_canary["chief"]["parts"]),
             f"{sorted(with_canary['bots'])} / {sorted(without_canary['bots'])}")


def prune_scenario(run: Run, machine_yaml: str) -> None:
    os.environ["TZ"] = "UTC"
    time.tzset()
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    (run.team / "machine.yaml").write_text(machine_yaml + CANARY.format(bot=BOT))
    with (run.hermes / ".env").open("a") as env_file:
        env_file.write(f"\nFAKER_KIT_WEBHOOK_SECRET_{BOT.upper().replace('-', '_')}={HOOK_KEY}\n")
    run.update_gh(lambda state: state.update(pulls=[]))
    run.clock += HOUR
    morning = run.clock
    Board(run)
    chat = run.hermes / "profiles" / CHIEF / "state.db"
    assert run.kit("pickup", "off", bot=CHIEF, tool=cron)[0] == 0
    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert run.kit("loop", "migrate", "--apply", tool=cron)[0] == 0

    def tick() -> tuple[int, dict, str]:
        code, out, err = run.kit("canary", "tick", bot=CHIEF)
        return code, json.loads(out) if code == 0 else {}, err

    def status() -> dict:
        return json.loads(run.kit("canary", "--json", bot=CHIEF)[1])

    def stamp(moment: float) -> str:
        return time.strftime(STAMP, time.gmtime(moment))

    def line() -> str:
        return line_for(day_of(run.clock), key_for(day_of(run.clock), REPO))

    def stored(unit: str) -> Path:
        return run.team / "reports" / BOT / f"{unit}.json"

    def launch(unit: str) -> dict[str, str]:
        assert run.kit("loop", "unit", unit, "--title", f"Visitors see {unit}", tool=cron)[0] == 0
        brief = str(run.brief(f"{unit}.md", f"/faker-mode\n\nGOAL: {unit}.\n"))
        code, _, err = run.kit("launch", "--brief-file", brief, tool=cron)
        assert code == 0, err
        rule = STATUS_RULE.search(json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][-1])
        assert rule is not None
        return {"unit": unit, "launch": rule.group(4), "key": rule.group(5)}

    def report(session: dict[str, str], state: str) -> None:
        body = {**session, "state": state, "note": ""}
        code, _, err = run.kit("session", "report", stdin=json.dumps(body).encode(), tool=cron)
        assert code == 0, err

    def merged_pull(number: int, unit: str) -> None:
        head, text, now = f"{number:040x}", line(), stamp(run.clock)

        def change(state: dict) -> None:
            done = {"created_at": now, "merged_at": now, "state": "closed", "merge_commit_sha": head}
            state["pulls"].append({**run.pull(number, head), **done, "body": f"Unit: {unit}\n\nchange", "branch": f"claude/{unit}"})
            state["files"]["canary.txt"] = text + "\n"
        run.update_gh(change)

    def prune() -> list[str]:
        code, out, err = run.kit("loop", "reconcile", tool=cron)
        assert code == 0, err
        return json.loads(out).get("reports_pruned", [])

    def answered() -> None:
        with contextlib.closing(sqlite3.connect(chat)) as store, store:
            store.execute("CREATE TABLE IF NOT EXISTS messages (role TEXT, content TEXT, timestamp REAL)")
            store.execute("INSERT INTO messages VALUES ('user', ?, ?)", (OUTCOME.format(bot=BOT, what="answered"), run.clock))

    assert tick()[1]["kind"] == "task"
    run.clock += 2 * MINUTE
    fast = launch("canary-fast")
    run.clock += MINUTE
    report(fast, "working")
    answered()
    run.clock += 2 * MINUTE
    merged_pull(1, "canary-fast")
    run.clock += MINUTE
    report(fast, "done")
    pruned = prune()
    code, said, err = tick()
    row = (status()["history"] or [{}])[-1]
    run.step("a session that launches, reports, opens, merges and has its report pruned between two ticks passes with the times of each step's first record",
             "canary-fast" in pruned and not stored("canary-fast").exists() and code == 0 and said["kind"] is None and row.get("ok") is True
             and row["durations"] == {"launched": 2 * MINUTE, "reported": MINUTE, "opened": 2 * MINUTE, "merged": 0, "answered": 3 * MINUTE}, json.dumps([pruned, said, row, err])[:400])

    run.clock = morning + DAY
    assert tick()[1]["kind"] == "task"
    launch("canary-mute")
    answered()
    merged_pull(2, "canary-mute")
    pruned = prune()
    waiting = tick()[1]
    run.clock += 31 * MINUTE
    mute = tick()[1]
    run.step("a pruned session that never reported still fails the day at the reported step",
             "canary-mute" in pruned and waiting["kind"] is None and mute["kind"] == "fault" and mute["stage"] == "reported", json.dumps([pruned, waiting, mute])[:400])

    run.clock = morning + 2 * DAY
    assert tick()[1]["kind"] == "task"
    run.clock += 31 * MINUTE
    none = tick()[1]
    run.step("a day with no session launched fails at the launched step, whatever earlier days left behind",
             none["kind"] == "fault" and none["stage"] == "launched", json.dumps(none)[:300])

    run.clock = morning + 3 * DAY
    assert tick()[1]["kind"] == "task"
    report(launch("canary-torn"), "working")
    stored("canary-torn").write_text("{")
    os.utime(stored("canary-torn"), (run.clock, run.clock))
    run.clock += 31 * MINUTE
    live = tick()
    merged_pull(3, "canary-torn")
    pruned = prune()
    kept = tick()
    days = len(status()["history"])
    run.step("an unreadable session record stops the tick with a message naming it, before and after the prune, and no step is called missed",
             "canary-torn" in pruned and all(code == 1 and "canary-torn.json cannot be read" in err and "move it aside" in err for code, _, err in (live, kept))
             and days == 3 and status()["stage"] == "asked", json.dumps([live, kept, days])[:400])


def render_gates(run: Run) -> tuple[Path, Path]:
    folder = run.root / "canary-gates"
    shutil.copytree(HERMES / "cron" / "scripts", folder)
    wrapper = run.root / "canary-wrapper"
    tokens = {"@WRAPPER@": str(wrapper), "@HERMES_HOME@": str(run.hermes / "profiles" / CHIEF), "@FAKER_KIT_HOME@": str(run.team), "@PATH@": run.env()["PATH"]}
    for script in folder.glob("*.py"):
        text = script.read_text()
        for token, value in tokens.items():
            text = text.replace(token, value)
        script.write_text(text)
    return folder, wrapper


def gate_scenario(run: Run) -> None:
    folder, wrapper = render_gates(run)
    env = {**run.env(), "HERMES_HOME": str(run.hermes / "profiles" / CHIEF), "PYTHONPATH": str(HERMES / "lib")}

    def tick(reply: str, code: int = 0) -> subprocess.CompletedProcess[str]:
        wrapper.write_text(f"#!/bin/sh\n[ \"$1 $2\" = \"canary tick\" ] || exit 9\nprintf '%s\\n' '{reply}'\nexit {code}\n")
        wrapper.chmod(0o755)
        return subprocess.run([sys.executable, str(folder / "faker-kit-canary-gate.py")], env=env, capture_output=True, text=True, timeout=60, check=False)

    quiet = tick(json.dumps({"kind": None, "text": "", "stage": "idle"}))
    task = tick(json.dumps({"kind": "task", "text": f"{TASK} shop (bot b, repository a/b).\nSet it.", "stage": "asked"}))
    fault = tick(json.dumps({"kind": "fault", "text": f"{FAULT} stopped at `opened`.", "stage": "opened"}))
    broken = tick("not json")
    again = tick("not json")
    crashed = tick("{}", 3)
    run.step("the gate wakes the chief with the task or the fault text as printed, and costs no turn when there is nothing to say",
             json.loads(quiet.stdout) == {"wakeAgent": False} and task.stdout.startswith(TASK) and "Set it." in task.stdout and fault.stdout.strip() == f"{FAULT} stopped at `opened`.",
             f"{quiet.stdout!r} {task.stdout!r} {fault.stdout!r}")
    run.step("a tick that cannot run is told once a day and then stays quiet",
             broken.stdout.startswith(f"{FAULT} the daily check of the coding flow could not run") and "printed no JSON" in broken.stdout and json.loads(again.stdout) == {"wakeAgent": False}
             and json.loads(crashed.stdout) == {"wakeAgent": False}, f"{broken.stdout!r} {again.stdout!r} {crashed.stdout!r}")


def install_scenario(run: Run, hermes: Path, bot: str, chief: str, env: dict[str, str], work: Path) -> None:
    wrapper = hermes / "bin" / "faker-kit"
    owner_env = {key: value for key, value in env.items() if key != "HERMES_HOME"}
    state = work / "home" / ".hermes" / "faker-kit"
    jobs_file = hermes / "profiles" / chief / "jobs.json"
    script = hermes / "profiles" / chief / "scripts" / "faker-kit-canary-gate.py"

    def converge(text: str) -> subprocess.CompletedProcess[str]:
        (state / "machine.yaml").write_text(text)
        secret = state / "host-secret"
        flags = ["--secret-stdin"] if secret.exists() else []
        return subprocess.run([str(wrapper), "install", "--config", str(state / "machine.yaml"), *flags], env=owner_env, input=secret.read_text() if flags else "",
                              capture_output=True, text=True, timeout=300, check=False)

    def listed() -> dict[str, dict]:
        return {job["name"]: job for job in json.loads(jobs_file.read_text())}

    plain = (state / "machine.yaml").read_text()
    run.step("a machine with no canary has no canary job and no gate script", "faker-kit-canary" not in listed() and not script.exists(), json.dumps(sorted(listed())))
    done = converge(plain + CANARY.format(bot=bot))
    job = listed().get("faker-kit-canary", {})
    run.step("setting the canary creates one job on the chief that runs a gate script every ten minutes and delivers the agent's own words to the chief's chat",
             done.returncode == 0 and job.get("schedule") == "every 10m" and job.get("skill") == "chief" and job.get("script") == "faker-kit-canary-gate.py" and not job.get("no_agent")
             and job.get("deliver") == f"bot-chat:{chief}" and script.is_file() and "\nKIT_OWNED = True\n" in script.read_text() and '"@' not in script.read_text()
             and "Canary task for project" in job.get("prompt", "") and "[SILENT]" in job.get("prompt", "") and "do not ask with clarify" in job.get("prompt", ""),
             (done.stdout + done.stderr).strip()[-300:] or json.dumps(job)[:300])
    same = converge(plain + CANARY.format(bot=bot))
    run.step("running the install again with the same canary changes no job", same.returncode == 0 and listed().get("faker-kit-canary", {}).get("id") == job["id"],
             (same.stdout + same.stderr).strip()[-200:])
    removed = converge(plain)
    run.step("taking the canary out of the machine config removes the job and its gate script", removed.returncode == 0 and "faker-kit-canary" not in listed() and not script.exists(),
             json.dumps(sorted(listed())) + (removed.stdout + removed.stderr).strip()[-200:])
