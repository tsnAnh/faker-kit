from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from faker_kit_kanban import KanbanRunner, hermes_runner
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

    def tick(self, name: str, bot: str) -> subprocess.CompletedProcess[str]:
        exports = "".join(f"export {name}={shlex.quote(value)}\n" for name, value in self.run.env().items())
        self.wrapper.write_text(f'#!/bin/sh\n{exports}exec {sys.executable} {HERMES / "bin" / "faker_kit.py"} "$@"\n')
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
    brief = run.brief("t3-export.md", "/faker-mode\n\nGOAL: add a CSV export.\nNEEDS-MAC-TEST: yes e2e fixture\n")
    refused = project("launch", "--brief-file", str(brief))
    run.step("cards follow sessions 1: a T3 launch whose claim Kanban refused prints no call and starts nothing, and leaves the unit card ready with no run and no Run line",
             refused[0] != 0 and "could not be claimed" in refused[2] and not refused[1].strip() and card("t3-export")["status"] == "ready" and not live_runs("t3-export")
             and field("t3-export", "Run") == "", refused[2].strip())
    launched = project("launch", "--brief-file", str(brief))
    out = json_of(launched)
    tick = gates.tick("faker-kit-babysit-gate.py", BOT)
    run.step("cards follow sessions 1: the launch claims the T3 unit's card before it prints the call: running, one live run with the 8 hour TTL, the Run line holds the run id and the launch label, "
             "and a babysit gate tick right after leaves that one run alone",
             launched[0] == 0 and out.get("backend") == "t3code" and out["card"]["claim"] == "claimed" and card("t3-export")["status"] == "running" and len(live_runs("t3-export")) == 1
             and live_runs("t3-export")[0]["ttl"] == TTL and tick.returncode == 0 and field("t3-export", "Run").startswith(f"{live_runs('t3-export')[0]['id']} session t3code launch "),
             (tick.stdout + tick.stderr).strip()[-300:] + field("t3-export", "Run"))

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

    def gh_reads() -> list[str]:
        calls = [json.loads(line) for line in run.gh_log.read_text().splitlines()] if run.gh_log.exists() else []
        listed = [call[-1] for call in calls if call[:2] == ["api", "--include"]]
        return [path for path in listed if "/pulls?" in path or "/issues?" in path or path.count("/") == 2]

    def hermes_listings() -> int:
        log = run.hermes / "hermes-calls.log"
        return sum(1 for line in log.read_text().splitlines() if json.loads(line)[-3:] == ["cron", "list", "--all"]) if log.exists() else 0

    starts, reads, listings = board.batch_starts(), len(gh_reads()), hermes_listings()
    again = gates.tick("faker-kit-babysit-gate.py", BOT)
    fresh = gh_reads()[reads:]
    run.step("cards follow sessions 1: a babysit gate tick starts one Kanban child, reads the job's last run without hermes cron list, and asks GitHub once for each list",
             again.returncode == 0 and board.batch_starts() == starts + 1 and hermes_listings() == listings and len(fresh) == len(set(fresh)),
             f"{board.batch_starts() - starts} Kanban children, reads {fresh}")

    def batch(steps: list[dict], bot: str | None = BOT, wiring: dict | None = None) -> tuple[int, list[dict], str]:
        code, out, err = run.kit("batch", bot=bot, stdin=json.dumps(steps).encode(), wiring=wiring)
        return code, [json.loads(line) for line in out.splitlines()], err

    news, check = ["news"], ["loop", "check"]
    ran = batch([{"argv": news, "required": False}, {"argv": check, "required": False}])
    alone = [json_of(project("news")), json_of(project("loop", "check"))]
    run.step("cards follow sessions 1: batch answers each listed command in order with that command's own exit code and output, the same as running it alone",
             ran[0] == 0 and [row["argv"] for row in ran[1]] == [news, check] and [row["code"] for row in ran[1]] == [0, project("loop", "check")[0]]
             and [json.loads(row["stdout"]) for row in ran[1]] == alone, json.dumps(ran[1])[:300])
    outside = {" ".join(argv): batch([{"argv": argv, "required": False}]) for argv in (["merge", "--pr", "1", "--owner-approved"], ["loop", "land", "--dry-run"], ["batch"])}
    run.step("cards follow sessions 1: batch refuses a command the babysit gate does not run, before it runs anything",
             all(code != 0 and not rows and "batch runs only the babysit gate's own commands" in err for code, rows, err in outside.values()), json.dumps({k: v[2][-80:] for k, v in outside.items()}))
    for_chief, for_owner = batch([{"argv": news, "required": False}], CHIEF), batch([{"argv": news, "required": False}], None)
    run.step("cards follow sessions 1: batch runs only in a project bot's job",
             for_chief[0] != 0 and not for_chief[1] and for_owner[0] != 0 and not for_owner[1], f"{for_chief[2][-60:]} | {for_owner[2][-60:]}")

    asked: Counter[str] = Counter()

    def counting(bot: str) -> KanbanRunner:
        inner = hermes_runner(bot)

        def ask(args: list[str], stdin: str | None) -> str:
            asked[" ".join(args[:2])] += 1
            return inner(args, stdin)
        return ask

    reads = batch([{"argv": argv, "required": False} for argv in (news, ["pickup", "status", "--no-job"], ["item", "summaries"], ["session", "ci"])], wiring={"kanban_runner": counting})
    run.step("cards follow sessions 1: four batch steps that read the cards ask Kanban for them once",
             reads[0] == 0 and [row["code"] for row in reads[1]] == [0, 0, 0, 0] and asked["list --json"] == 1, json.dumps(dict(asked)))
    def exploding(_bot: str) -> object:
        def fail(_args: list[str], _stdin: str | None) -> str:
            raise RuntimeError("secret-token-123")
        return fail

    both = json.dumps([{"argv": news, "required": False}, {"argv": ["issues"], "required": False}]).encode()
    code, out, err = run.kit("batch", bot=BOT, stdin=both, wiring={"kanban_runner": exploding})
    answers = [json.loads(line) for line in out.splitlines()]
    run.step("cards follow sessions 1: an unexpected failure inside one batch step answers that step with exit 1 and only the error's type, and the next step still runs",
             code == 0 and len(answers) == 2 and answers[0]["code"] != 0 and "RuntimeError" in answers[0]["stderr"] and "secret-token-123" not in out + err and answers[1]["code"] == 0,
             json.dumps(answers)[:300])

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
    run.update_gh(lambda state: state["pulls"].append({**run.pull(902, head_of(902)), "body": "Unit: batched\n\nbatched change", "state": "closed", "merged_at": "2026-10-10T00:00:00Z",
                                                     "merge_commit_sha": commit_of(902)}))
    assert project("loop", "unit", "batched", "--title", "Visitors batch the cart", "--pr", "902")[0] == 0
    asked.clear()
    settled = batch([{"argv": argv, "required": False} for argv in (news, ["loop", "reconcile"], ["pickup", "status", "--no-job"], ["item", "summaries"])], wiring={"kanban_runner": counting})
    run.step("cards follow sessions 2: a batch step that changes cards is followed by reads of the changed board: reconcile completes a merged unit and the cards are asked for again after its writes",
             settled[0] == 0 and card("batched")["status"] == "done" and asked["list --json"] > 1, f"{[row['code'] for row in settled[1]]} {card('batched')['status']} {dict(asked)}")
    unit_tick = gates.tick("faker-kit-babysit-gate.py", BOT)
    after_unit = (card("search-box")["status"], part_field(single, "State"))
    part_tick = gates.tick("faker-kit-loop-gate.py", CHIEF)
    run.step("cards follow sessions 2: one babysit gate tick completes the unit card, and one loop gate tick makes the part merged with the unit's pull request recorded, with no manual reconcile",
             unit_tick.returncode == 0 and after_unit[0] == "done" and part_tick.returncode == 0 and part_field(single, "State") == "merged" and part_field(single, "PRs") == "901"
             and board.by_key()[f"faker-kit:chief:{single}"]["status"] == "done", json.dumps(after_unit) + (part_tick.stdout + part_tick.stderr).strip()[-200:])
