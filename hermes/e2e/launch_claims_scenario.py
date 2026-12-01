from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of, ledger
from t3code_scenario import GOOD, claude_calls, dispatch, remove_dispatch

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
FOOTER = "---- faker-kit machine fields (read by the kit, do not edit) ----"
STALE_MINUTES = 30
SESSION_LINK = "https://claude.ai/code/session_01E2Eabc"


def unit_body(unit: str, *extra: str) -> str:
    lines = [f"Key: faker-kit:{PROJECT}:{unit}", "Kind: unit", f"Project: {PROJECT}", f"Bot: {BOT}", "Outcome: merged-pr", "State: in-progress", "Added: 1.0", "Updated: 1.0", *extra]
    return "\n".join([f"Unit {unit}", "", FOOTER, *lines])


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
    for unit in ("warm-up", "race-one", "race-callers", "race-t3", "fails-first", "stale-launch", "stale-gate", "fresh-launch"):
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
    run.step("launch claims: two T3 launches of one card started together print exactly one call; the other is refused and prints none",
             len(printed) == 1 and len(refused) == 1 and ("already has a session" in refused[0][2] or "a launch is in progress" in refused[0][2]) and not refused[0][1].strip()
             and len(runs("race-t3", True)) == 1 and claude_calls(run) == before, refused[0][2] if refused else json.dumps([r[0] for r in t3_results]))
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

    dispatch(run, GOOD)
    owner_brief = run.brief_for("default", "early-t3.md", "/faker-mode\n\nGOAL: one thread.\nNEEDS-MAC-TEST: yes e2e fixture\n")

    def owner_launch() -> tuple[int, str, str]:
        return run.kit("launch", "--project", PROJECT, "--brief-file", str(owner_brief), bot=None)

    first, again = owner_launch(), owner_launch()
    run.clock += 3601
    later = owner_launch()
    run.step("launch claims: a T3 unit launched with no card (by the owner) gets one printed call; a second call for the same unit inside the 60 minute record window is refused, "
             "and one after the window prints again",
             first[0] == 0 and '"call"' in first[1] and again[0] != 0 and "already has a T3 launch prepared" in again[2] and not again[1].strip() and later[0] == 0 and '"call"' in later[1],
             again[2])
