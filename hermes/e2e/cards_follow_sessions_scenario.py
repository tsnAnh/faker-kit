from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, DECISIONS, PROJECT, Board, commit_of, head_of, json_of, ledger
from t3code_scenario import GOOD, dispatch

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HOUR = 3600
TTL = 8 * HOUR
HERMES = Path(__file__).resolve().parent.parent


class Gates:
    def __init__(self, run: Run) -> None:
        self.run = run
        self.folder = run.root / "rendered-gates"
        shutil.copytree(HERMES / "cron" / "scripts", self.folder)
        self.wrapper = run.root / "rendered-wrapper" / "faker-kit"
        self.wrapper.parent.mkdir()
        wrapper = self.wrapper
        tokens = {"@WRAPPER@": str(wrapper), "@HERMES_HOME@": str(run.profile), "@FAKER_KIT_HOME@": str(run.team), "@PATH@": run.env()["PATH"]}
        for script in self.folder.glob("*.py"):
            text = script.read_text()
            for token, value in tokens.items():
                text = text.replace(token, value)
            script.write_text(text)

    def tick(self, name: str, bot: str, fake_clock: bool = False) -> subprocess.CompletedProcess[str]:
        exports = "".join(f"export {name}={shlex.quote(value)}\n" for name, value in self.run.env().items())
        shim = ("import sys; sys.path[:0] = [{lib!r}, {bin!r}]; import faker_kit; "
                "sys.exit(faker_kit.main(sys.argv[1:], bot={bot!r}, now=lambda: {clock!r}))").format(lib=str(HERMES / "lib"), bin=str(HERMES / "bin"), bot=bot, clock=float(self.run.clock))
        command = f'-c {shlex.quote(shim)}' if fake_clock else shlex.quote(str(HERMES / "bin" / "faker_kit.py"))
        self.wrapper.write_text(f'#!/bin/sh\n{exports}exec {sys.executable} {command} "$@"\n')
        self.wrapper.chmod(0o755)
        env = {**self.run.env(), "HERMES_HOME": str(self.run.hermes / "profiles" / bot), "PYTHONPATH": str(HERMES / "lib")}
        return subprocess.run([sys.executable, str(self.folder / name)], env=env, cwd=str(self.run.home), capture_output=True, text=True, timeout=240, check=False)


def cards_follow_sessions_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    run.update_gh(lambda state: state.update(pulls=[]))
    board = Board(run)
    ledger(run)
    gates = Gates(run)

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def card(unit: str) -> dict:
        return board.by_key()[key(unit)]

    def live_runs(unit: str) -> list[dict]:
        return [r for r in board.state()["runs"] if r["task_id"] == card(unit)["id"] and r["ended_at"] is None]

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in card(unit)["body"].splitlines() if line.startswith(f"{name}: ")), "")

    def part_field(ident: str, name: str) -> str:
        body = board.by_key()[f"faker-kit:chief:{ident}"]["body"]
        return next((line.partition(": ")[2] for line in body.splitlines() if line.startswith(f"{name}: ")), "")

    assert chief("loop", "migrate", "--apply")[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0

    dispatch(run, GOOD)
    assert project("loop", "unit", "t3-export", "--title", "Visitors export the catalog")[0] == 0
    board.set(fail_at=board.mutations() + 1)
    launched = project("launch", "--brief-file", str(run.brief("t3-export.md", "/faker-mode\n\nGOAL: add a CSV export.\nNEEDS-MAC-TEST: yes e2e fixture\n")))
    out = json_of(launched)
    before = project("loop", "check")
    named = [f for f in json.loads(before[1]).get("findings", []) if f["class"] == "live_not_running"] if before[1].strip() else []
    run.step("cards follow sessions 1: a T3 launch whose claim Kanban refused leaves the unit card ready but marked with the launch "
             "(Run: pending session ...), and loop check names it live with no run",
             launched[0] == 0 and out.get("backend") == "t3code" and out["card"]["claim"] == "refused" and card("t3-export")["status"] == "ready" and not live_runs("t3-export")
             and field("t3-export", "Run").startswith("pending session t3code launch ") and before[0] == 4 and any("session t3code launch" in f["line"] for f in named),
             json.dumps(out.get("card")) + field("t3-export", "Run"))
    tick = gates.tick("faker-kit-babysit-gate.py", BOT)
    run.step("cards follow sessions 1: one babysit gate tick (the real script, the real faker-kit, no pull request changed) claims the T3 unit's card: running, one live run with the 8 hour TTL, "
             "and the Run line holds the run id",
             tick.returncode == 0 and card("t3-export")["status"] == "running" and len(live_runs("t3-export")) == 1 and live_runs("t3-export")[0]["ttl"] == TTL
             and field("t3-export", "Run").startswith(f"{live_runs('t3-export')[0]['id']} session t3code launch "), (tick.stdout + tick.stderr).strip()[-300:] + field("t3-export", "Run"))

    run.update_gh(lambda state: state["files"].pop(".agents/dispatch.json", None))
    assert project("loop", "unit", "cloud-export", "--title", "Visitors export the cart")[0] == 0
    started = project("launch", "--brief-file", str(run.brief("cloud-export.md", "/faker-mode\n\nGOAL: add a cart export.\n")))
    first_run = live_runs("cloud-export")[0]["id"] if live_runs("cloud-export") else None
    board.stale_claim(key("cloud-export"))
    gone = project("loop", "check")
    stale = gates.tick("faker-kit-babysit-gate.py", BOT)
    run.step("cards follow sessions 1: a cloud unit whose claim expired in Kanban (card back to ready, session still live) is claimed again by one babysit gate tick on a new run",
             started[0] == 0 and gone[0] == 4 and stale.returncode == 0 and card("cloud-export")["status"] == "running" and len(live_runs("cloud-export")) == 1
             and live_runs("cloud-export")[0]["id"] != first_run, (stale.stdout + stale.stderr).strip()[-300:])

    run.clock += 7 * HOUR
    extended = json_of(project("loop", "reconcile"))
    ours = [c for c in extended.get("claims", []) if c.get("unit") == "cloud-export"]
    run.step("cards follow sessions 1: with an hour left on a live unit's claim, loop reconcile alone heartbeats it back to 8 hours, with no loop check in between",
             len(ours) == 1 and ours[0]["claim"] == "extended" and live_runs("cloud-export")[0]["claim_expires"] == run.clock + TTL, json.dumps(ours))

    single = str(json_of(chief("handoff", "--project", PROJECT, "--part", "Visitors search the catalog", "--title", "Visitors search the catalog", "--decisions", DECISIONS))["id"])
    run.update_gh(lambda state: state["pulls"].append({**run.pull(901, head_of(901)), "body": "Unit: search-box\n\nsearch box", "state": "closed", "merged_at": "2026-10-10T00:00:00Z",
                                                     "merge_commit_sha": commit_of(901)}))
    assert project("loop", "unit", "search-box", "--title", "Visitors search the catalog", "--part", single, "--pr", "901")[0] == 0
    run.step("cards follow sessions 2: the unit whose pull request merged while its card is ready is still open before any tick",
             card("search-box")["status"] == "ready" and part_field(single, "State") != "merged", card("search-box")["status"])
    unit_tick = gates.tick("faker-kit-babysit-gate.py", BOT)
    after_unit = (card("search-box")["status"], part_field(single, "State"))
    part_tick = gates.tick("faker-kit-loop-gate.py", CHIEF)
    run.step("cards follow sessions 2: one babysit gate tick completes the unit card, and one loop gate tick makes the part merged with the unit's pull request recorded, with no manual reconcile",
             unit_tick.returncode == 0 and after_unit[0] == "done" and part_tick.returncode == 0 and part_field(single, "State") == "merged" and part_field(single, "PRs") == "901"
             and board.by_key()[f"faker-kit:chief:{single}"]["status"] == "done", json.dumps(after_unit) + (part_tick.stdout + part_tick.stderr).strip()[-200:])
