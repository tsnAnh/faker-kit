from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from attach_refs_scenario import attach_refs_steps
from kanban_scenario import BOT, CHIEF, PROJECT, Board, commit_of, head_of, json_of, ledger
from mockup_scenario import mockup_steps
from one_writer_scenario import one_writer_steps
from requirements_packet_scenario import CHANGE, variant
from t3code_scenario import GOOD, claude_calls, dispatch, records, remove_dispatch

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
FOOTER = "---- faker-kit machine fields (read by the kit, do not edit) ----"
STALE_MINUTES = 30
UNREACHED_GRACE_SECONDS = 60.0
SESSION_LINK = "https://claude.ai/code/session_01E2Eabc"


def unit_body(unit: str, *extra: str) -> str:
    lines = [f"Key: faker-kit:{PROJECT}:{unit}", "Kind: unit", f"Project: {PROJECT}", f"Bot: {BOT}", "Outcome: merged-pr", "State: in-progress", "Added: 1.0", "Updated: 1.0", *extra]
    return "\n".join([f"Unit {unit}", "", FOOTER, *lines])


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def first_run_setup_steps(run: Run, board: Board, project: Callable, spawn: Callable, card: Callable, runs: Callable, field: Callable, again: Callable, told_owner: Callable) -> None:
    faker_kit_cloud = sys.modules["faker_kit_cloud"]
    unit = "first-run"
    assert project("loop", "unit", unit, "--title", "Visitors see the first run")[0] == 0
    body = re.sub(r"(?m)^\*\*Owner decisions:\*\* .*\n", "", card(unit)["body"]).replace(FOOTER, f"**Owner decisions:** a plain page\n\n{FOOTER}")
    board.edit_card(f"faker-kit:{PROJECT}:{unit}", body=body)
    assert project("loop", "unit", "quoted-screen", "--title", "Visitors see the quoted screen")[0] == 0
    assert run.kit("pickup", "on", bot=CHIEF)[0] == 0

    def picked() -> list[str]:
        return [row["unit"] for row in json_of(project("pickup", "status", "--no-job")).get("pickup", [])]

    setup = run.root / "claude-needs-setup"
    setup.write_text("")
    offered = unit in picked()
    before = claude_calls(run)

    def attempt() -> tuple[int, str]:
        code, _, err = project("launch", "--brief-file", str(run.brief(f"{unit}.md", f"/faker-mode\n\nGOAL: {unit}.\n")), env={"E2E_CLAUDE_SETUP": str(setup)})
        return code, err.strip()

    started = time.monotonic()
    proc = spawn(unit, env={"E2E_CLAUDE_SETUP": str(setup), "E2E_CLAUDE_SLEEP": "0"})
    _, err = proc.communicate(timeout=300)
    first = (proc.returncode, err.strip(), time.monotonic() - started)
    pids = [int(pid) for pid in Path(f"{setup}.pids").read_text().split()]
    left = [pid for pid in pids if alive(pid)]
    for pid in left:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    run.step("first-run setup: a launch that meets Claude Code's theme picker fails at once instead of waiting for the timeout, says what a person must do, and leaves no process of it running",
             first[0] != 0 and "first-run setup" in first[1] and "a person runs `claude`" in first[1] and first[2] < 60 and len(pids) == 2 and not left,
             json.dumps([first[0], round(first[2]), left, first[1][:300]]))
    reason = field(unit, "Launch-failed").partition(" ")[2]
    run.clock += 5 * 3600
    paused = (offered, unit in picked(), again(unit), told_owner().get(unit, {}))
    setup.write_text("alone")
    signalled: list[tuple[int, bool, float]] = []
    killpg = os.killpg

    def watched(group: int, sent: int) -> None:
        signalled.append((sent, alive(group), time.monotonic()))
        killpg(group, sent)

    os.killpg = watched
    grace, faker_kit_cloud.STOP_GRACE_SECONDS = faker_kit_cloud.STOP_GRACE_SECONDS, UNREACHED_GRACE_SECONDS
    try:
        second = attempt()
    finally:
        os.killpg, faker_kit_cloud.STOP_GRACE_SECONDS = killpg, grace
    run.step("first-run setup: stopping a launch signals its process group only while the launch's own process is not yet reaped, so the group id cannot belong to anyone else",
             [sent for sent, _, _ in signalled] == [signal.SIGTERM, signal.SIGKILL] and all(held for _, held, _ in signalled), json.dumps(signalled))
    waited = signalled[-1][2] - signalled[0][2]
    run.step("first-run setup: stopping ends because the process group is gone, not because the grace ran out", waited < UNREACHED_GRACE_SECONDS / 2, f"{waited:.2f}s")
    run.step("first-run setup: the unit stays ready with no run and no session, pickup and the launch-again wake stop offering it, the owner hears at once, and another try gives the same reason",
             paused[0] and not paused[1] and paused[2] == [] and "a person runs `claude`" in paused[3].get("line", "") and "keeps trying" not in paused[3].get("line", "")
             and second[0] != 0 and field(unit, "Launch-failed").partition(" ")[2] == reason != "" and card(unit)["status"] == "ready" and not runs(unit, True)
             and "Session: " not in card(unit)["body"] and again(unit) == [] and unit not in picked() and claude_calls(run) == before,
             json.dumps([paused, second[1][:200], field(unit, "Launch-failed")])[:700])
    setup.unlink()
    done = attempt()
    repeat = attempt()
    run.step("first-run setup: once the setup is done the same unit launches, and a further launch starts no second session",
             done[0] == 0 and repeat[0] != 0 and "already has a session" in repeat[1] and claude_calls(run) == before + 1 and card(unit)["status"] == "running"
             and len(runs(unit, True)) == 1 and field(unit, "Launch-failed") == "" and field(unit, "Launch-waits") == "", json.dumps([done[1][:200], repeat[1][:200]]))

    screen = "Choose the text style that looks best with your terminal\n \u276f 1. Dark mode\n   2. Light mode\n"
    code, _, err = project("launch", "--brief-file", str(run.brief("quoted-screen.md", f"/faker-mode\n\nGOAL: quoted-screen.\n{screen}")), env={"E2E_CLAUDE_ECHO": "1"})
    run.step("first-run setup: output that only mentions the picker, or echoes a brief that quotes the whole screen, is not taken for the picker, and the session starts",
             code == 0 and card("quoted-screen")["status"] == "running", err.strip()[:300])
    assert run.kit("pickup", "off", bot=CHIEF)[0] == 0
    for name in (unit, "quoted-screen"):
        board.edit_card(f"faker-kit:{PROJECT}:{name}", status="archived")


def launch_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    run.update_gh(lambda state: state.update(pulls=[]))
    run.clock = time.time()
    board = Board(run)
    ledger(run)

    def project(*argv: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, env=env)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def card(unit: str) -> dict:
        return board.by_key()[key(unit)]

    def runs(unit: str, live: bool = False) -> list[dict]:
        return [r for r in board.state()["runs"] if r["task_id"] == card(unit)["id"] and (r["ended_at"] is None or not live)]

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in card(unit)["body"].splitlines() if line.startswith(f"{name}: ")), "")

    def brief(unit: str, extra: str = "") -> Path:
        return run.brief(f"{unit}.md", f"/faker-mode\n\nGOAL: {unit}.\n{extra}")

    def spawn(unit: str, *flags: str, env: dict[str, str] | None = None, extra: str = "") -> subprocess.Popen[str]:
        wanted = {**run.env(), "HERMES_HOME": str(run.hermes / "profiles" / BOT), "PYTHONPATH": str(HERMES / "lib"), "E2E_CLAUDE_SLEEP": "2.5", "E2E_CLAUDE_UNIQUE": "1", **(env or {})}
        return subprocess.Popen([sys.executable, str(HERMES / "bin" / "faker_kit.py"), "launch", "--brief-file", str(brief(unit, extra)), *flags], env=wanted, cwd=str(run.home),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def finish(*procs: subprocess.Popen[str]) -> list[tuple[int, str, str]]:
        done = []
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            done.append((proc.returncode, out, err.strip()))
        return done

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    for unit in ("warm-up", "race-one", "race-callers", "race-t3", "fails-first", "stale-launch", "stale-gate", "fresh-launch", "thread-launch", "thread-bad"):
        assert project("loop", "unit", unit, "--title", f"Visitors see {unit}")[0] == 0

    assert project("launch", "--brief-file", str(brief("warm-up")))[0] == 0
    before = claude_calls(run)
    a, b = spawn("race-one"), spawn("race-one")
    results = finish(a, b)
    won = [r for r in results if r[0] == 0]
    lost = [r for r in results if r[0] != 0]
    session = json.loads(won[0][1]).get("session", "") if len(won) == 1 else ""
    run.step("launch claims: two launches of one card started together through the real faker-kit command start exactly one session, run and claim; the other is refused naming the "
             "first one (its session link, or that a launch is in progress)",
             len(won) == 1 and len(lost) == 1 and claude_calls(run) == before + 1 and len(runs("race-one")) == 1 and len(runs("race-one", True)) == 1 and card("race-one")["status"] == "running"
             and field("race-one", "Run").endswith(f"session {session}") and session.startswith("https://claude.ai/code/session_")
             and ("a launch is in progress" in lost[0][2] or f"already has a session: {session}" in lost[0][2]) and "no second session was launched" in lost[0][2],
             (lost[0][2] if lost else "") + json.dumps([r[0] for r in results]))

    before = claude_calls(run)
    chat = spawn("race-callers", "--model", "sonnet", "--effort", "medium")
    time.sleep(1.0)
    cron = spawn("race-callers")
    chat_done, cron_done = finish(chat, cron)
    sessions = [line for line in card("race-callers")["body"].splitlines() if line.startswith("Session: ")]
    run.step("launch claims: a launch that arrives while another caller's session is still starting (a chat turn with flags, then a cron-style launch of the same card) is refused with "
             "\"a launch is in progress\", and once the session is recorded the next caller gets its link",
             chat_done[0] == 0 and cron_done[0] != 0 and "a launch is in progress (started " in cron_done[2] and claude_calls(run) == before + 1 and len(runs("race-callers")) == 1
             and len(sessions) == 1, cron_done[2])
    link = sessions[0].partition(": ")[2] if sessions else ""
    third = project("launch", "--brief-file", str(brief("race-callers")))
    run.step("launch claims: once the session is recorded, a pickup-style launch of the card is refused with the session link, its start time and run id, and the commands to read or steer it",
             third[0] != 0 and f"already has a session: {link} (started " in third[2] and f", run {runs('race-callers')[0]['id']})" in third[2]
             and "faker-kit session summary race-callers, steer it with faker-kit session steer race-callers" in third[2] and claude_calls(run) == before + 1, third[2])

    dispatch(run, GOOD)
    before = claude_calls(run)
    t3_results = finish(*[spawn("race-t3", env={"E2E_CLAUDE_SLEEP": "0"}, extra="NEEDS-MAC-TEST: yes e2e fixture\n") for _ in range(2)])
    printed = [r for r in t3_results if r[0] == 0 and '"call"' in r[1]]
    refused = [r for r in t3_results if r[0] != 0]
    calls_printed = {json.dumps(json.loads(r[1])["call"], sort_keys=True) for r in printed}
    run.step("launch claims: two T3 launches of one card started together print the identical call (never two different ones), keep one claim, one run and one prepared launch, and a caller "
             "that is refused prints none",
             len(printed) >= 1 and len(calls_printed) == 1 and all(("already has a session" in r[2] or "a launch is in progress" in r[2]) and not r[1].strip() for r in refused)
             and len(runs("race-t3", True)) == 1 and len(runs("race-t3")) == 1 and len(records(run, BOT)) == 1 and claude_calls(run) == before, json.dumps([r[0] for r in t3_results]))
    token = run.hermes / "mcp-tokens" / "t3code.json"
    token.parent.mkdir(exist_ok=True)
    token.write_text(json.dumps({"expires_at": run.clock - 60}))
    assert project("loop", "unit", "t3-signed-out", "--title", "Visitors see the signed-out unit")[0] == 0
    signed_out_brief = str(brief("t3-signed-out", extra="NEEDS-MAC-TEST: yes e2e fixture\n"))
    ended = project("launch", "--brief-file", signed_out_brief)
    waiting = (card("t3-signed-out")["status"], field("t3-signed-out", "Launch-failed"), records(run, BOT))
    token.write_text(json.dumps({"expires_at": run.clock + 86400}))
    renewed = project("launch", "--brief-file", signed_out_brief)
    run.step("launch claims: while the bots' sign-in to T3 Code has ended, a T3 launch prints no call, its card stays ready and says why, and the same launch works once the owner signed in again",
             ended[0] != 0 and "sign-in to T3 Code ended on" in ended[2] and '"call"' not in ended[1] and waiting[0] == "ready" and "Apps, T3 Code" in waiting[1] and len(waiting[2]) == 1
             and renewed[0] == 0 and '"call"' in renewed[1] and field("t3-signed-out", "Launch-failed") == "", json.dumps([ended[2], waiting[1], renewed[2]])[:600])
    token.unlink()
    board.edit_card(key("t3-signed-out"), status="archived")
    remove_dispatch(run)

    flag = run.root / "claude-fails"
    flag.write_text("")
    failed = project("launch", "--brief-file", str(brief("fails-first")), env={"E2E_CLAUDE_FAIL": str(flag)})
    run.step("launch claims: a session start that fails releases the claim, records the failure on the card, and leaves it ready with no live run",
             failed[0] != 0 and "launch failed" in failed[2] and card("fails-first")["status"] == "ready" and not runs("fails-first", True) and len(runs("fails-first")) == 1
             and field("fails-first", "Run") == "" and field("fails-first", "Launch-failed").startswith("20") and field("fails-first", "Launch-at") == "", failed[2])
    flag.unlink()
    retried = project("launch", "--brief-file", str(brief("fails-first")))
    run.step("launch claims: the card that failed to start launches on the next call, with one live run and the failure note cleared",
             retried[0] == 0 and card("fails-first")["status"] == "running" and len(runs("fails-first", True)) == 1 and field("fails-first", "Launch-failed") == "", retried[2])

    clock = run.clock
    for unit in ("waits-first", "waits-signin"):
        assert project("loop", "unit", unit, "--title", f"Visitors see {unit}")[0] == 0

    def again(unit: str) -> list[dict]:
        return [f for f in json.loads(project("loop", "check")[1])["findings"] if f["class"] == "launch_again" and f["subject"] == f"unit {unit}"]

    def told_owner() -> dict[str, dict]:
        rows = json_of(run.kit("loop", "story", "--told-stdin", bot=CHIEF, stdin=b'{"told": []}'))["story"]
        return {row["unit"]: row for row in rows if row["events"] == ["launch-waits"]}

    flag.write_text("")
    waits = str(brief("waits-first"))
    assert project("launch", "--brief-file", waits, env={"E2E_CLAUDE_FAIL": str(flag)})[0] != 0
    at_once, unheard = again("waits-first"), told_owner()
    run.clock += 16 * 60
    due = again("waits-first")
    assert project("launch", "--brief-file", waits, env={"E2E_CLAUDE_FAIL": str(flag)})[0] != 0
    run.clock += 16 * 60
    too_soon, heard = again("waits-first"), told_owner().get("waits-first", {})
    run.clock += 15 * 60
    second = again("waits-first")
    flag.unlink()
    started = project("launch", "--brief-file", waits)
    run.step("launch waits: a launch that fails because the service is down is due again after 15 minutes and then after 30 with the command to run, the owner hears once it waited 30 minutes "
             "and not for a first hiccup, and the launch that works clears it",
             at_once == [] and unheard == {} and len(due) == 1 and "faker-kit launch --brief-file" in due[0]["line"] and "failed 1 time(s)" in due[0]["line"] and too_soon == []
             and "keeps trying" in heard.get("line", "") and heard.get("waited") == "32 min" and len(second) == 1 and "failed 2 time(s)" in second[0]["line"]
             and started[0] == 0 and again("waits-first") == [] and told_owner() == {} and field("waits-first", "Launch-waits") == "",
             json.dumps([at_once, unheard, due, too_soon, heard, second, started[2]])[:700])
    signed_out = {"claude_state": lambda: "signed_out"}
    looked = run.kit("launch", "--brief-file", str(brief("waits-signin")), "--check", bot=BOT, wiring=signed_out)
    untouched = field("waits-signin", "Launch-failed")
    refused_signin = run.kit("launch", "--brief-file", str(brief("waits-signin")), bot=BOT, wiring=signed_out)
    asked = told_owner().get("waits-signin", {})
    silent = run.kit("launch", "--brief-file", str(brief("waits-signin")), bot=BOT, wiring={"claude_state": lambda: "silent"})
    run.step("launch waits: with Claude Code signed out the unit keeps its card, a check writes nothing, the owner hears at once that a sign-in is needed, and a CLI that did not answer is never "
             "called signed out",
             untouched == "" and json.loads(looked[1])["ok"] is False and refused_signin[0] != 0 and card("waits-signin")["status"] == "ready"
             and not runs("waits-signin") and asked.get("needs_sign_in") is True
             and "signed in again" in asked.get("line", "") and "did not answer whether it is signed in" in silent[2] and "not signed in" not in silent[2],
             json.dumps([looked[2], refused_signin[2], asked, silent[2]])[:600])
    board.edit_card(key("waits-first"), status="archived")
    board.edit_card(key("waits-signin"), status="archived")
    first_run_setup_steps(run, board, project, spawn, card, runs, field, again, told_owner)
    run.clock = clock

    held = f"Launch-at: {run.clock - (STALE_MINUTES + 1) * 60}"
    for unit in ("stale-launch", "stale-gate"):
        board.edit_card(key(unit), body=unit_body(unit, "Run: pending launch claude launch deadbeef", held))
        board.leave_claim(key(unit), url="u", head="h", commit="c")
    board.edit_card(key("fresh-launch"), body=unit_body("fresh-launch", "Run: pending launch claude launch cafe1234", f"Launch-at: {run.clock - 60}"))
    board.leave_claim(key("fresh-launch"), url="u", head="h", commit="c")

    before = claude_calls(run)
    fresh = project("launch", "--brief-file", str(brief("fresh-launch")))
    run.step("launch claims: a launch claim younger than 30 minutes with no session recorded blocks a second launch: a launch is in progress, and nothing starts",
             fresh[0] != 0 and "a launch is in progress" in fresh[2] and card("fresh-launch")["status"] == "running" and len(runs("fresh-launch", True)) == 1 and claude_calls(run) == before, fresh[2])
    stale = project("launch", "--brief-file", str(brief("stale-launch")))
    run.step("launch claims: a launch of a card that holds a claim older than 30 minutes with no session releases it and starts exactly one session on a new run",
             stale[0] == 0 and card("stale-launch")["status"] == "running" and len(runs("stale-launch")) == 2 and len(runs("stale-launch", True)) == 1
             and field("stale-launch", "Run").endswith(f"session {json_of(stale).get('session')}"), stale[2])
    swept = json_of(project("loop", "reconcile")).get("claims", [])
    released = [c for c in swept if c.get("claim") == "released"]
    run.step("launch claims: a gate pass (loop reconcile) releases the other stale claim in Kanban, clears its launch marker, notes the failure on the card so it is ready again, and leaves the "
             "young claim alone",
             [c["unit"] for c in released] == ["stale-gate"] and card("stale-gate")["status"] == "ready" and not runs("stale-gate", True) and field("stale-gate", "Run") == ""
             and "older than 30 minutes" in field("stale-gate", "Launch-failed") and card("fresh-launch")["status"] == "running" and len(runs("fresh-launch", True)) == 1,
             json.dumps(swept)[:240])
    before = claude_calls(run)
    wrong = project("launch", "--brief-file", str(brief("thread-bad")), "--origin", "slack:C1")
    checked = project("launch", "--check", "--brief-file", str(brief("thread-bad")), "--origin", "slack:C1")
    thread = "slack:C0CN11X9UBT:1733830000.000100"
    asked = project("launch", "--brief-file", str(brief("thread-launch")), "--origin", thread)
    run.step("launch --origin: a malformed origin refuses the launch with one plain sentence before any session starts, --check reports it too, and a valid one is recorded on the unit's card "
             "while its session starts",
             wrong[0] != 0 and "--origin takes <surface>:<channel>:<thread>" in wrong[2] and "nothing was launched" in wrong[2] and "--origin takes" in checked[1] + checked[2]
             and field("thread-bad", "Origin") == "" and asked[0] == 0 and field("thread-launch", "Origin") == thread and claude_calls(run) == before + 1, wrong[2] + asked[2])

    dispatch(run, GOOD)
    owner_brief = run.brief_for("default", "early-t3.md", "/faker-mode\n\nGOAL: one thread.\nNEEDS-MAC-TEST: yes e2e fixture\n")

    def owner_launch() -> tuple[int, str, str]:
        return run.kit("launch", "--project", PROJECT, "--brief-file", str(owner_brief), bot=None)

    first, again = owner_launch(), owner_launch()
    owner_records = records(run, "default")
    same_call = first[0] == 0 and again[0] == 0 and json.loads(first[1])["call"] == json.loads(again[1])["call"]
    run.step("launch claims: a T3 unit launched with no card (by the owner) gets one printed call; the same launch again while that call is unused prints the identical call and writes no "
             "second prepared launch",
             same_call and len(owner_records) == 1 and "same call again" in json.loads(again[1]).get("notice", "") and "same call again" not in json.loads(first[1]).get("notice", ""), again[2])
    record = json.loads(owner_records[0].read_text())
    owner_records[0].write_text(json.dumps({**record, "used": True, "used_at": run.clock}))
    spent = owner_launch()
    run.step("launch claims: once the guard marked the prepared call used, the same launch is refused, names that the call was used, and prints no call",
             spent[0] != 0 and "already used its prepared T3 launch" in spent[2] and not spent[1].strip() and len(records(run, "default")) == 1, spent[2])
    run.clock += 3601
    later = owner_launch()
    run.step("launch claims: a launch after the 60 minute record window prints a call again", later[0] == 0 and '"call"' in later[1], later[2])

    remove_dispatch(run)
    dispatch(run, GOOD)
    t3 = "NEEDS-MAC-TEST: yes e2e fixture\n"
    for unit in ("lost-call", "lost-edit", "lost-used"):
        assert project("loop", "unit", unit, "--title", f"Visitors see {unit}")[0] == 0

    def t3_launch(unit: str, extra: str = t3) -> tuple[int, str, str]:
        return project("launch", "--brief-file", str(brief(unit, extra)))

    kept = len(records(run, BOT))
    lost_first, lost_again = t3_launch("lost-call"), t3_launch("lost-call")
    run.step("launch claims: a T3 launch run again while its printed call is unused and its card is claimed prints the identical call, with no second claim, run or prepared launch, and is not "
             "refused as already having a session",
             lost_first[0] == 0 and lost_again[0] == 0 and json_of(lost_first)["call"] == json_of(lost_again)["call"] and len(runs("lost-call")) == 1 and len(runs("lost-call", True)) == 1
             and len(records(run, BOT)) == kept + 1 and json_of(lost_again)["card"]["claim"] == "held" and "same call again" in json_of(lost_again)["notice"], lost_again[2])
    t3_launch("lost-edit")
    edited = t3_launch("lost-edit", t3 + "SCOPE: only the header.\n")
    message = json_of(edited).get("call", {}).get("args", {}).get("message", "")
    stored = [json.loads(path.read_text()) for path in records(run, BOT) if json.loads(path.read_text()).get("unit") == "lost-edit"]
    run.step("launch claims: the same T3 launch with a changed brief replaces the unused prepared launch, so exactly one record of the unit remains and it matches the new message",
             edited[0] == 0 and len(stored) == 1 and stored[0]["prompt_sha256"] == hashlib.sha256(message.encode()).hexdigest() and len(runs("lost-edit")) == 1
             and "replaced" in json_of(edited)["notice"], edited[2])
    t3_launch("lost-used")
    for path in records(run, BOT):
        record = json.loads(path.read_text())
        if record.get("unit") == "lost-used":
            path.write_text(json.dumps({**record, "used": True, "used_at": run.clock}))
    spent = t3_launch("lost-used")
    run.step("launch claims: a T3 launch whose call was already used is refused and prints no call", spent[0] != 0 and "already has a session" in spent[2] and not spent[1].strip()
             and len(runs("lost-used")) == 1, spent[2])
    remove_dispatch(run)

    def pr(number: int, unit: str, merged: bool = False, draft: bool = False, branch: str | None = None, title: str | None = None) -> None:
        extra = {"state": "closed", "merged_at": "2026-10-10T00:00:00Z", "merge_commit_sha": commit_of(number)} if merged else {}
        run.update_gh(lambda state: state["pulls"].append({**run.pull(number, head_of(number)), "body": f"Unit: {unit}\n\nchange {number}", "draft": draft,
                                                           "branch": branch or f"claude/{unit}", "title": title or f"Change {number}", **extra}))

    def open_unit(unit: str) -> None:
        assert project("loop", "unit", unit, "--title", f"Visitors see {unit}")[0] == 0

    def listings() -> int:
        return sum(1 for line in run.gh_log.read_text().splitlines() if "state=closed" in line)

    pr(801, "shipped-copy", merged=True, title="Ship the copy")
    open_unit("shipped-copy")
    board.leave_claim(key("shipped-copy"), url="u", head=head_of(801), commit=commit_of(801))
    mutations = board.mutations()
    dry = project("loop", "close", "shipped-copy", "--reason", "replaced by shipped-copy-2", "--as", "superseded", "--dry-run")
    run.step("launch claims: loop close --dry-run of a unit with a merged pull request answers that it is already merged and writes nothing",
             dry[0] == 0 and "already merged as #801" in json_of(dry)["answer"] and json_of(dry)["closed"] is False and board.mutations() == mutations, dry[2] or dry[1][:200])
    closed = project("loop", "close", "shipped-copy", "--reason", "replaced by shipped-copy-2", "--as", "superseded")
    run.step("launch claims: loop close of a unit with a merged pull request settles the card as merged and answers that it must not be relaunched, instead of closing it as abandoned",
             closed[0] == 0 and json_of(closed)["answer"] == "shipped-copy is already merged as #801; the card is settled, do not relaunch it" and json_of(closed)["settled"] is True
             and card("shipped-copy")["status"] == "done" and "State: abandoned" not in card("shipped-copy")["body"], closed[2] or closed[1][:300])
    open_unit("blind-close")
    run.update_gh(lambda state: state.__setitem__("fail_reads", ["pull_list"]))
    blind = project("loop", "close", "blind-close", "--reason", "gave up")
    run.update_gh(lambda state: state.__setitem__("fail_reads", []))
    run.step("launch claims: loop close with GitHub unreadable closes as before and says in its answer that no merged pull request was looked for",
             blind[0] == 0 and json_of(blind)["closed"] is True and "no merged pull request of blind-close was looked for" in json_of(blind)["notice"], blind[2] or blind[1][:300])

    pr(811, "ship-it", merged=True, title="Ship it")
    open_unit("ship-it-2")
    sessions = claude_calls(run)
    refused_copy = project("launch", "--brief-file", str(brief("ship-it-2")))
    checked = json_of(project("launch", "--check", "--brief-file", str(brief("ship-it-2"))))
    run.step("launch claims: launching <unit>-2 whose <unit> has a merged pull request is refused with the number and title, names the new-brief way out and the FOLLOW-UP-TO line, and starts "
             "nothing; "
             "--check reports the same problem",
             refused_copy[0] != 0 and "ship-it is already merged as #811 (Ship it); nothing to redo. If something is still missing, write a new brief under a new id that names only the missing part"
             in refused_copy[2] and "FOLLOW-UP-TO: #N" in refused_copy[2] and claude_calls(run) == sessions and card("ship-it-2")["status"] == "ready"
             and any("already merged as #811" in p for p in checked.get("problems", [])), refused_copy[2])
    follow = project("launch", "--brief-file", str(brief("ship-it-2", "FOLLOW-UP-TO: #811\n")))
    run.step("launch claims: a brief with a FOLLOW-UP-TO line naming the merged pull request launches, and the output lists the merged pull request under previous",
             follow[0] == 0 and claude_calls(run) == sessions + 1 and json_of(follow)["previous"][0]["merged"][0]["pr"] == 811, follow[2])

    open_unit("ts-7")
    plain = project("launch", "--brief-file", str(brief("ts-7")))
    run.step("launch claims: a unit id that only ends in digits, with no earlier unit card or pull request of its base, launches with no previous attempt", plain[0] == 0
    and "previous" not in json_of(plain), plain[2])

    open_unit("half-done")
    section = ("Session summary (a claim, not proof):\nRead at 2026-10-01T00:00:00Z at head " + "a" * 40
               + "\nDone: header. Blockers: needs the staging key, which the session cannot read.\nEnd of session summary.")
    board.edit_card(key("half-done"), body=unit_body("half-done", "Branch: claude/half-done-x1@abc1234").replace(f"Unit half-done\n\n{FOOTER}", f"Unit half-done\n\n{section}\n\n{FOOTER}"))
    pr(812, "half-done", draft=True, branch="claude/half-done-x1")
    open_unit("half-done-2")
    extra = "Unit id half-done; the pull request body begins `Unit: half-done`.\n"
    shown = json_of(project("launch", "--check", "--show-prompt", "--brief-file", str(brief("half-done-2", extra))))
    before_listings, sessions = listings(), claude_calls(run)
    started = project("launch", "--brief-file", str(brief("half-done-2", extra)))
    sent = json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][1]
    paragraph = shown.get("prompt", "")
    run.step("launch claims: launching <unit>-2 after an unfinished <unit> adds a Previous attempt paragraph with the open pull request, its branch, the pushed branch and the stored blockers, "
             "tells the session to continue there or stop on a blocker, shows the same in --show-prompt and previous, and reads the pull request listing once",
             started[0] == 0 and sent == paragraph and "Previous attempt" in sent and "open pull request #812 (draft) on branch `claude/half-done-x1`" in sent
             and "pushed branch `claude/half-done-x1@abc1234`" in sent
             and "needs the staging key" in sent and "stop and report that blocker" in sent and json_of(started)["previous"][0]["open"][0]["pr"] == 812
             and shown["previous"] == json_of(started)["previous"]
             and listings() == before_listings + 1 and claude_calls(run) == sessions + 1, started[2])
    run.step("launch claims: the prompt names the real unit id for the pull request body whatever the brief says, and a notice names the other id the brief mentions",
             "whatever the brief says".lower() in sent.lower() and "first line is `Unit: half-done-2`" in sent
             and "names unit id half-done, but this session's unit id is half-done-2" in json_of(started)["notice"],
             json_of(started).get("notice", ""))

    open_unit("blind-2")
    run.update_gh(lambda state: state.__setitem__("fail_reads", ["pull_list"]))
    unread = project("launch", "--brief-file", str(brief("blind-2")))
    run.update_gh(lambda state: state.__setitem__("fail_reads", []))
    run.step("launch claims: a launch whose earlier-attempt lookup failed still starts and says so in notice", unread[0] == 0
    and "earlier attempts of blind-2 were not looked for" in json_of(unread).get("notice", ""), unread[2])

    one_writer_steps(run, board, unit_body)
    attach_refs_steps(run, board)
    ops_launch_steps(run, board)
    mockup_steps(run, board)


def ops_launch_steps(run: Run, board: Board) -> None:
    folder = run.team / "packets"
    folder.mkdir(exist_ok=True)

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def part(title: str, packet: dict, *more: str) -> int:
        path = folder / f"ops-{len(list(folder.iterdir()))}.json"
        path.write_text(json.dumps(packet))
        made = json_of(chief("handoff", "--project", PROJECT, "--part", title, "--title", title, "--packet", str(path), "--outcome", "verified", *more))
        return int(made["id"])

    def unit(name: str, serves: int | None) -> None:
        assert project("loop", "unit", name, "--title", f"Fren prod env {name}", *(["--part", str(serves)] if serves is not None else []))[0] == 0

    def status(name: str) -> str:
        return board.by_key()[f"faker-kit:{PROJECT}:{name}"]["status"]

    def launch(name: str, mac: str) -> tuple[int, str, str]:
        text = (f"/faker-mode\n\nGOAL: set FREN_ADS_ENABLED on the fren deployment.\nCHANGES: none: an ops change on the cluster, no repository\n"
                f"OWNER DECISIONS: d1: the owner approved this env change on 2026-12-07\nNEEDS-MAC-TEST: {mac}\n")
        return run.kit("launch", "--brief-file", str(run.brief(f"{name}.md", text, decided=False, routed=False)), bot=BOT)

    dispatch(run, GOOD)
    owned = part("Fren prod env change", CHANGE)
    bot_said = part("Fren prod env by the bot", variant(CHANGE, decisions=[{**CHANGE["decisions"][0], "source": {"surface": "desktop", "message_id": "m9", "who": "meo-beo"}}]))
    line = json_of(chief("handoff", "--project", PROJECT, "--part", "Fren prod env from a line", "--title", "Fren prod env from a line", "--decisions", "d1: owner approved", "--outcome", "verified"))
    for name, serves in (("ops-on-t3", owned), ("ops-on-cloud", owned), ("ops-bot-part", bot_said), ("ops-line-part", int(line["id"])), ("ops-no-part", None)):
        unit(name, serves)
    before = claude_calls(run), {role: set(records(run, role)) for role in (BOT, "default")}, board.mutations()
    denied = {
        name: launch(name, mac)
        for name, mac in (("ops-on-t3", "yes Mac tools"), ("ops-on-cloud", "no an API call"),
                          ("ops-bot-part", "yes Mac tools"), ("ops-line-part", "no an API call"), ("ops-no-part", "yes Mac tools"))
    }
    for mac in ("yes", "no"):
        text = f"/faker-mode\n\nGOAL: Apply a runtime setting.\nCHANGES: none: ops only\nOWNER DECISIONS: d1: owner approved\nNEEDS-MAC-TEST: {mac} ops\n"
        path = run.brief_for("default", f"ops-shell-{mac}.md", text, decided=False, routed=False)
        denied[f"owner-terminal-{mac}"] = run.kit("launch", "--project", PROJECT, "--brief-file", str(path), bot=None)
    run.step("ops launch: even an owner-approved ops brief is refused on both backends before a card claim or a session, in the bot or owner's shell",
             all(code == 1 and "coding sessions require a repository change" in err for code, _, err in denied.values())
             and (claude_calls(run), {role: set(records(run, role)) for role in (BOT, "default")}, board.mutations()) == before
             and all(status(name) == "ready" for name in ("ops-on-cloud", "ops-on-t3")), json.dumps({k: v[0] for k, v in denied.items()}))

    def old_ops_session(name: str, t3: bool = False) -> None:
        # An already-running card written before repository-only launch admission.
        key = f"faker-kit:{PROJECT}:{name}"
        claim = board.leave_claim(key, url="", head="", commit="")
        session = "t3code launch fixture" if t3 else f"session {SESSION_LINK}"
        backend = "\nBackend: t3code" if t3 else ""
        board.edit_card(key, body=board.body(key).replace("State: ready", "State: in-progress").rstrip()
                        + f"\nOps: yes{backend}\nRun: {claim} {session}")

    old_ops_session("ops-on-t3", t3=True)
    old_ops_session("ops-on-cloud")

    followup = run.brief("followup-ops-on-cloud.md", "Apply another runtime setting.", decided=False)
    before_calls = claude_calls(run)
    code, _, err = project("session", "followup", "ops-on-cloud", "--text-file", str(followup))
    run.step("ops migration: a legacy ops unit remains closable but can receive no new work via session followup",
             code == 1 and "existing ops unit" in err and claude_calls(run) == before_calls, err.strip())

    def code_launch(name: str) -> tuple[int, str, str]:
        text = "/faker-mode\n\nGOAL: a visible change.\nOWNER DECISIONS: none: a visible change\nCHANGES: repository: a visible change\nNEEDS-MAC-TEST: no x\n"
        return run.kit("launch", "--brief-file", str(run.brief(f"{name}.md", text, decided=False, routed=False)), bot=BOT)

    for name in ("code-in-ops-part", "code-thread"):
        unit(name, owned)
        launched = code_launch(name)
        assert launched[0] == 0, launched[2]

    def field(name: str, label: str) -> str:
        return next((ln.partition(": ")[2] for ln in board.by_key()[f"faker-kit:{PROJECT}:{name}"]["body"].splitlines() if ln.startswith(f"{label}: ")), "")

    run.step("ops migration: existing ops cards keep their marker, and a code unit of the same verified part has none",
             field("ops-on-t3", "Ops") == "yes" and field("ops-on-cloud", "Ops") == "yes" and field("code-in-ops-part", "Ops") == "" and field("code-in-ops-part", "Outcome") == "verified",
             json.dumps([field("ops-on-cloud", "Ops"), field("code-in-ops-part", "Ops"), field("code-in-ops-part", "Outcome")]))
    names = ("ops-on-cloud", "ops-on-t3", "code-in-ops-part")

    def flags() -> dict[str, list[dict]]:
        assert project("loop", "reconcile")[0] == 0
        seen = json.loads(project("loop", "check")[1])["findings"]
        return {name: [f for f in seen if f.get("unit") == name] for name in names}

    run.clock += 3600
    early = flags()
    run.clock += 3 * 3600
    late = flags()
    run.step("ops migration: an hour in nothing is flagged; four hours in with no pull request a code unit of a verified part is no_push, and a silent ops unit is silent_session (never no_push) "
             "with the fix that closes it verified or abandoned",
             all(v == [] for v in early.values()) and [f["class"] for f in late["code-in-ops-part"]] == ["no_push"]
             and all([f["class"] for f in late[n]] == ["silent_session"] and "--as verified" in late[n][0]["fix"] and "--as abandoned" in late[n][0]["fix"] for n in ("ops-on-cloud", "ops-on-t3")),
             json.dumps({k: [f["class"] for f in v] for k, v in late.items()}))
    ended = {name: json_of(project("loop", "thread", name, "--state", "completed")) for name in ("ops-on-t3", "code-thread")}
    run.step("ops migration: a completed thread of an existing ops unit is told to close with --as verified and its report, and a code unit of the same verified part still gets the folded verdict",
             "--as verified" in ended["ops-on-t3"]["reason"] and "--as verified" in ended["ops-on-t3"]["tell"] and "--as folded" in ended["code-thread"]["reason"]
             and "--as verified" not in ended["code-thread"]["tell"], json.dumps([ended["ops-on-t3"]["reason"][:80], ended["code-thread"]["reason"][:80]]))
    after = flags()
    run.step("ops migration: once the thread of an existing ops unit is recorded completed it is no longer flagged, while the ops unit that stayed silent still is",
             after["ops-on-t3"] == [] and [f["class"] for f in after["ops-on-cloud"]] == ["silent_session"], json.dumps({k: [f["class"] for f in v] for k, v in after.items()}))

    report = "set FREN_ADS_ENABLED=true on the fren deployment (value not shown); rollout fren-7 ready 2/2; GET /healthz 200 and ads slot rendered in the logs"

    def state() -> tuple[int, str]:
        return board.mutations(), json.dumps(board.state()["evidence"], sort_keys=True)

    def piped_close(unit_id: str, text: str, *more: str) -> tuple[int, str, str]:
        return run.kit("loop", "close", unit_id, "--as", "verified", "--evidence", "-", *more, stdin=text.encode(), bot=BOT)

    before = state()
    refusals = {
        "an empty report": piped_close("ops-on-t3", ""),
        "a blank report": piped_close("ops-on-t3", "   "),
        "no report": project("loop", "close", "ops-on-t3", "--as", "verified"),
        "a report in argv": project("loop", "close", "ops-on-t3", "--as", "verified", "--evidence", report),
        "two reports": project("loop", "close", "ops-on-t3", "--as", "verified", "--evidence", "one", "--evidence", "two"),
        "a reason instead of a report": project("loop", "close", "ops-on-t3", "--as", "verified", "--reason", "done"),
        "a report that holds a token": piped_close("ops-on-t3", "ghp_" + "A" * 36),
        "evidence on another close": project("loop", "close", "ops-on-t3", "--as", "junk", "--reason", "x", "--evidence", report),
        "a code unit of the same verified part": piped_close("code-in-ops-part", report),
        "a unit of a part with no launch as ops": piped_close("ops-bot-part", report),
        "an ops unit whose session has not finished": piped_close("ops-on-cloud", report),
        "a unit with no part": piped_close("ops-no-part", report),
    }
    run.step("ops close: an empty, blank, missing, doubled, argv-given or token-like report, a reason in place of the report, an ops unit whose session has not finished, and any unit the ops launch "
             "did not mark (a code unit of the same verified part, or one that never launched) are refused and change nothing; the units stay open",
             all(r[0] != 0 for r in refusals.values()) and state() == before and "report" in refusals["an empty report"][2]
             and all("only on stdin" in refusals[k][2] for k in ("a report in argv", "two reports", "no report"))
             and all("not an ops unit" in refusals[k][2] for k in ("a code unit of the same verified part", "a unit of a part with no launch as ops"))
             and "not by a verified report" in refusals["a unit with no part"][2] and "has not finished" in refusals["an ops unit whose session has not finished"][2]
             and all(board.by_key()[f"faker-kit:{PROJECT}:{n}"]["status"] not in ("done", "archived") for n in ("ops-on-t3", "ops-on-cloud", "code-in-ops-part")),
             " | ".join(f"{k}: {v[2].strip()[:70]}" for k, v in refusals.items()))
    dry = json_of(piped_close("ops-on-t3", report, "--dry-run"))
    run.step("ops close: --dry-run names the report it would record and writes nothing",
             dry["closed"] is False and dry["dry_run"] is True and dry["would_record"] == {"verified": report} and state() == before, json.dumps(dry)[:200])
    closed = json_of(piped_close("ops-on-t3", report))
    card = board.by_key()[f"faker-kit:{PROJECT}:ops-on-t3"]
    found = [e for e in board.state()["evidence"] if e["task_id"] == card["id"] and e["kind"] == "other_result"]
    run.step("ops close: --as verified on the launched ops unit records one verified result with the report and completes the card, with no pull request recorded or opened",
             closed["closed"] is True and closed["kind"] == "verified" and card["status"] == "done" and len(found) == 1 and report in json.dumps(found[0]["payload"])
             and "PRs:" not in card["body"], json.dumps([card["status"], len(found)]))
    again = piped_close("ops-on-t3", report)
    run.step("ops close: closing it again is refused as already closed", again[0] != 0 and "already closed" in again[2], again[2].strip()[:120])

    unit("ops-refused", owned)
    old_ops_session("ops-refused")
    assert project("loop", "thread", "ops-refused", "--state", "completed")[0] == 0
    leak = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0"
    piped = f"set the fren ads flag;\nrollout fren-8 ready 2/2; FREN_ADS_KEY={leak} was applied (value not shown)".encode()
    board.set(complete_refuse="pending")
    shut = piped_close("ops-refused", piped.decode())
    stuck = json.loads(shut[1]) if shut[0] == 0 else {}
    held = board.by_key()[f"faker-kit:{PROJECT}:ops-refused"]
    run.step("ops close: a report read from stdin has its secret-looking value removed before it reaches the card, and when Kanban refuses the completion the close says the card is not completed and "
             "that no evidence row exists yet, instead of calling it recorded",
             shut[0] == 0 and stuck.get("closed") is False and "no evidence row exists yet" in stuck.get("notice", "") and "removed" in stuck.get("redacted", "")
             and leak not in held["body"] and "[removed]" in held["body"] and "Stage: verified=" in held["body"] and held["status"] != "done", shut[2].strip() or json.dumps(stuck)[:300])
    board.set(complete_refuse=None)
    run.clock += 15000
    assert project("loop", "reconcile")[0] == 0
    done = board.by_key()[f"faker-kit:{PROJECT}:ops-refused"]
    rows = [e for e in board.state()["evidence"] if e["task_id"] == done["id"] and e["kind"] == "other_result"]
    run.step("ops close: once Kanban accepts it, loop reconcile completes the unit from the stored report with one verified result row and no leaked value",
             done["status"] == "done" and len(rows) >= 1 and leak not in json.dumps(rows) and leak not in done["body"], json.dumps([done["status"], len(rows)]))
