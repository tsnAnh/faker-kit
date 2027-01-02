from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of, ledger

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
TRAILER = "Co-authored-by: Octo Owner <octo@users.noreply.github.com>"
POLL_SECONDS = 0.2
WAIT_SECONDS = 45
QUIET_MINUTES = 31


def acp_scenario(run: Run, machine: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    run.clock = time.time()
    run.update_gh(lambda state: state.update(pulls=[]))
    board = Board(run)
    ledger(run)
    (run.bin / "node").symlink_to(str(shutil.which("node")))
    (run.home / ".gitconfig").write_text("[user]\n\tname = Local Owner\n\temail = local@example.com\n")
    for folder in (".ssh", ".codex", "Code/other"):
        (run.home / folder).mkdir(parents=True)
    key = run.home / ".ssh" / "id_ed25519"
    key.write_text("not a real key\n")
    settings = run.home / ".codex" / "config.toml"
    settings.write_text("model = 'kept'\n")
    extra = {"FAKER_KIT_ACP_WATCH_SECONDS": "0.3", "OPENAI_API_KEY": "must-not-reach-the-agent", "ANTHROPIC_API_KEY": "must-not-reach-the-agent"}
    kit = run.team / "acp" / "kit"

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, env=extra)

    def card(unit: str) -> dict:
        return board.by_key()[f"faker-kit:{PROJECT}:{unit}"]

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in card(unit)["body"].splitlines() if line.startswith(f"{name}: ")), "")

    def brief(unit: str, agent: str | None, fake: str, mac: str = "no e2e fixture") -> Path:
        line = f"LOCAL-AGENT: {agent}\n" if agent is not None else ""
        return run.brief(f"{unit}.md", f"/faker-mode\n\nGOAL: change {unit}.\nNEEDS-MAC-TEST: {mac}\n{line}Every commit ends with `{TRAILER}`.\nFAKE: {fake}\n")

    def unit(name: str) -> str:
        assert project("loop", "unit", name, "--title", f"Visitors use {name}")[0] == 0
        return name

    def launch(name: str, agent: str | None, fake: str, *flags: str) -> tuple[int, str, str]:
        return project("launch", "--brief-file", str(brief(name, agent, fake)), *flags)

    def report(name: str) -> dict:
        path = run.team / "reports" / BOT / f"{name}.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def until(ready: Callable[[], bool]) -> bool:
        for _ in range(int(WAIT_SECONDS / POLL_SECONDS)):
            if ready():
                return True
            time.sleep(POLL_SECONDS)
        return ready()

    def finished(name: str) -> dict:
        until(lambda: report(name).get("state") in ("done", "failed"))
        return report(name)

    def status() -> dict:
        return json_of(project("pickup", "status", "--no-job"))

    def idle() -> bool:
        return until(lambda: status().get("running_local_agents") == 0)

    def pulls() -> list[dict]:
        return run.gh_now()["pulls"]

    def cloud_starts() -> int:
        return len(run.claude_log.read_text().splitlines())

    def sessions() -> dict[str, tuple[int, int]]:
        rows = subprocess.run(["ps", "-eo", "pid=,sess=,args="], capture_output=True, text=True, check=True).stdout.splitlines()
        found = [row.split(None, 2) for row in rows if "faker_kit_acp_run.py" in row and str(run.team) in row]
        return {args.split("/units/")[1].split("/")[1].rpartition("-")[0]: (int(pid), int(session)) for pid, session, args in found}

    def reconcile() -> dict:
        run.clock = max(run.clock, time.time())
        return json_of(project("loop", "reconcile"))

    def held(result: tuple[int, str, str], name: str, *words: str) -> bool:
        return (result[0] != 0 and all(word in result[2] for word in words) and card(name)["status"] == "ready" and field(name, "Run") == "" and not pulls()
                and cloud_starts() == 0 and not sessions())

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0

    unit("export")
    off = launch("export", "codex", "ship {}")
    run.step("acp: local agents are off until the owner lists one: a brief that asks for one is refused and nothing starts in the cloud instead",
             held(off, "export", "local agents are off"), off[2].strip())

    def agent(name: str, account: str, more: str = "") -> str:
        args = json.dumps([str(HERMES / "e2e" / "fake_acp_agent.py"), "--account", account])
        return f"  - name: {name}\n    command: {kit}/venv/bin/python\n    args: {args}\n{more}"

    listed = agent("codex", "ChatGPT Pro") + agent("claude", "Claude Max") + agent("keyed", "Fake API key", "    plan: Fake Plan\n") + agent("signed-out", "none", "    plan: Fake Plan\n")
    (run.team / "machine.yaml").write_text(f"{machine}acp_agents:\n{listed}")
    unknown = launch("export", "gemini", "ship {}")
    run.step("acp: an agent the machine file does not list is refused by name, and no other agent is tried", held(unknown, "export", "no local agent named 'gemini'", "codex, claude"),
             unknown[2].strip())
    vague = [project("launch", "--brief-file", str(brief("export", None, "ship {}")), "--backend", "acp"), launch("export", "", "ship {}"), launch("export", "codex", "ship {}", "--model", "opus")]
    run.step("acp: --backend acp without an agent, an empty LOCAL-AGENT line and a cloud --model are each refused", all(held(row, "export") for row in vague),
             " | ".join(row[2].strip() for row in vague))
    mac = json_of(project("launch", "--brief-file", str(brief("export", "codex", "ship {}", "yes e2e fixture")), "--check"))
    run.step("acp: a brief that needs a Mac test stays on T3 Code and says that LOCAL-AGENT was ignored", mac.get("backend") == "t3code"
             and "LOCAL-AGENT: codex ignored" in str(mac.get("notice")), json.dumps(mac))

    unit("catalog")
    bare = launch("catalog", "codex", "ship {}")
    run.step("acp: without the pinned tools the launch is refused and names the owner's setup command", held(bare, "catalog", "not installed", "acp/setup.sh"), bare[2].strip())
    home = os.environ["HOME"]
    setup = subprocess.run(["bash", str(HERMES / "acp" / "setup.sh")], env={**os.environ, "HOME": home, "FAKER_KIT_HOME": str(run.team)}, capture_output=True, text=True, check=False)
    run.step("acp: setup.sh installs the pinned ACP SDK, agent adapters and sandbox from their lock files",
             setup.returncode == 0 and all((kit / "node" / "node_modules" / ".bin" / name).exists() for name in ("codex-acp", "claude-agent-acp", "srt")), setup.stdout + setup.stderr[-300:])
    pins = (kit / "pins.sha256").read_text()
    (kit / "pins.sha256").write_text("0" * 64)
    drifted = launch("catalog", "codex", "ship {}")
    (kit / "pins.sha256").write_text(pins)
    run.step("acp: tools at other versions than the kit pins are refused", held(drifted, "catalog", "not the versions this kit pins"), drifted[2].strip())
    moved = launch("catalog", "claude", "ship {}")
    run.step("acp: a unit keeps the agent it was first asked for, so a brief that names another one is refused", held(moved, "catalog", "asked for on the local agent codex"), moved[2].strip())
    plain = launch("catalog", None, "ship {}")
    run.step("acp: a unit asked for on a local agent never starts in the cloud because a rewritten brief lost the line", held(plain, "catalog", "LOCAL-AGENT: codex"), plain[2].strip())
    for name, asked in (("keyed-unit", "keyed"), ("signed-unit", "signed-out")):
        refused = launch(unit(name), asked, "ship {}")
        wanted = "could bill an API key" if asked == "keyed" else "not signed in"
        run.step(f"acp: the {asked} agent is refused before its turn starts, and the card goes back to ready with the reason", held(refused, name, wanted) and wanted in field(name,
                 "Launch-failed"), refused[2].strip())
    sandbox = kit / "node" / "node_modules" / "@anthropic-ai" / "sandbox-runtime" / "dist" / "cli.js"
    real = sandbox.read_bytes()
    sandbox.unlink()
    sandbox.write_text('import { spawnSync } from "node:child_process";\nconst args = process.argv.slice(process.argv.indexOf("--") + 1);\n'
                       'process.exit(spawnSync(args[0], args.slice(1), { stdio: "inherit" }).status);\n')
    open_wide = launch("catalog", "codex", "ship {}")
    sandbox.unlink()
    run.step("acp: a sandbox that does not hold the agent in is found before the start, and no agent runs", held(open_wide, "catalog", "cannot hold a local agent", "'read': True",
             "wrote outside"), open_wide[2].strip())
    missing = launch("catalog", "codex", "ship {}")
    sandbox.write_bytes(real)
    run.step("acp: a machine with no working sandbox refuses and says why", held(missing, "catalog", "cannot hold a local agent"), missing[2].strip())

    with socket.create_server(("127.0.0.1", 0)) as server:
        outside = {"key": str(key), "guard": str(run.team / "guard.yaml"), "write": str(run.home / "Code" / "other" / "x"), "settings": str(settings), "port": str(server.getsockname()[1]),
                   "origin": str(run.root / "origin")}
        env = {**os.environ, **run.env(), **extra, "HERMES_HOME": str(run.profile)}
        turn = subprocess.Popen([sys.executable, str(HERMES / "bin" / "faker_kit.py"), "launch", "--brief-file", str(brief("catalog", "codex", f"ship {json.dumps(outside)}"))], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        out, err = turn.communicate(timeout=WAIT_SECONDS)
        running = sessions()
        try:
            os.killpg(turn.pid, signal.SIGKILL)
        except ProcessLookupError:
            running = {**running}
        done = finished("catalog")
    printed = json.loads(out) if turn.returncode == 0 else {}
    run.step("acp: the launch returns while the agent works in a session of its own, outside the bot turn's process group, and the card is claimed for it",
             printed.get("backend") == "acp" and printed.get("agent") == "codex" and printed["card"]["claim"] == "claimed" and "catalog" in running
             and running["catalog"][1] == running["catalog"][0] != turn.pid, out + err)
    opened = pulls()
    run.step("acp: the unit ends in one draft pull request on its own branch, labelled, whose body starts with the unit and keeps the agent's words",
             done.get("state") == "done" and len(opened) == 1 and opened[0]["draft"] is True and opened[0]["base"] == "main" and opened[0]["branch"].startswith("faker-kit/catalog-")
             and opened[0]["title"] == "feat: export the catalog" and opened[0]["body"].startswith("Unit: catalog\n") and "Visitors export the catalog." in opened[0]["body"]
             and "Closing summary" not in opened[0]["body"] and [label["name"] for label in opened[0]["labels"]] == ["faker-kit"]
             and [row["body"].splitlines()[0] for row in run.gh_now()["comments"]] == ["Closing summary:"], json.dumps([done, opened]))

    def origin(*args: str) -> str:
        return subprocess.run(["git", "-C", str(run.root / "origin"), *args], capture_output=True, text=True, check=True).stdout

    branch = opened[0]["branch"]
    messages = origin("log", "--format=%B%x00", f"main..{branch}").split("\0")[:-1]
    run.step("acp: every pushed commit carries the co-author trailer the brief asks for, and the default branch has not moved",
             len(messages) == 2 and all(TRAILER in message for message in messages) and origin("rev-list", "--count", "main").strip() == "1", json.dumps(messages))
    saw = json.loads(origin("show", f"{branch}:report.json"))
    allowed, refused_asks = {"edit inside", "command inside", "commit"}, {"credentials", "credential file", "other checkout", "push", "merge", "nothing named"}
    run.step("acp: the client allows once what stays in the unit's folder and refuses credentials, other checkouts, pushes, merges and what names nothing",
             saw["answers"] == {**dict.fromkeys(allowed, "once"), **dict.fromkeys(refused_asks, "no")}, json.dumps(saw["answers"]))
    run.step("acp: whatever the client answers, the agent cannot read a key or the kit's files, write outside, change its own settings, reach a local port or push",
             not any(saw[name] for name in ("reads key", "reads kit", "writes own settings", "connects", "pushes")) and not Path(outside["write"]).exists()
             and settings.read_text() == "model = 'kept'\n", json.dumps(saw))
    run.step("acp: the agent runs at low priority with no API key and no GitHub token in its environment", saw["keys"] == [] and saw["nice"] >= 10, json.dumps([saw["keys"], saw["nice"]]))
    prompt = origin("show", f"{branch}:prompt.txt")
    run.step("acp: the agent gets the brief with the local rules in place of the push, label and status rules",
             prompt.startswith("Local session rule") and "GOAL: change catalog." in prompt and "Scope rule:" in prompt and not any(word in prompt for word in ("Stop rule:",
             "Label rule:", "Status rule:", "CI rule:")), prompt[:300])
    reconcile()
    run.step("acp: the card shows the finished local session and its pull request", field("catalog", "Session-state").startswith("done ") and field("catalog", "PRs") == str(opened[0]["number"])
             and "local agent codex: done" in card("catalog")["body"] and card("catalog")["status"] == "running", card("catalog")["body"])
    asked_again = project("session", "followup", "catalog", "--text-file", str(run.brief("followup-catalog.md", "one more thing")))
    run.step("acp: a follow-up to a local unit is refused and reaches no other session", asked_again[0] != 0 and "takes no message" in asked_again[2] and cloud_starts() == 0, asked_again[2].strip())

    for name in ("one", "two", "three"):
        unit(name)
    assert idle()
    before = status()
    both = [launch("one", "codex", "wait"), launch("two", "claude", "wait")]
    third = launch("three", "codex", "wait")
    now = status()
    run.step("acp: two local agents run at once and a third waits with its card ready, whatever is still open as a pull request",
             all(row[0] == 0 for row in both) and len(sessions()) == 2 and third[0] != 0 and "three waits" in third[2] and card("three")["status"] == "ready" and field("three", "Agent") == "codex",
             third[2].strip() or json.dumps([row[2] for row in both]))
    run.step("acp: local units use no cloud and no T3 Code slot", now["running_local_agents"] == 2 and now["local_agent_cap"] == 2
             and all(now[name] == before[name] for name in ("running", "running_total", "running_t3code_total")), json.dumps(now))
    reconcile()
    run.step("acp: a live session shows as running on its card", field("one", "Session-state").startswith("working ") and "local agent codex: running" in card("one")["body"], card("one")["body"])
    cloud = launch(unit("cloudy"), None, "ship {}")
    run.step("acp: a brief without LOCAL-AGENT still starts in the cloud while local agents run", json_of(cloud).get("backend") == "claude" and cloud_starts() == 1 and field("cloudy",
             "Agent") == "", cloud[1] + cloud[2])

    def tree_of(name: str) -> Path:
        return next((run.team / "acp" / "units" / BOT).glob(f"{name}-*")) / "tree"

    (tree_of("one") / "go").write_text("")
    first = finished("one")
    until(lambda: status()["running_local_agents"] == 1)
    after = launch("three", "codex", "wait")
    run.step("acp: the third starts as soon as a session ends, while the first one's pull request is still open", first.get("state") == "done" and len(pulls()) == 2 and after[0] == 0,
             after[1] + after[2])

    os.kill(sessions()["two"][0], signal.SIGKILL)
    until(lambda: status()["running_local_agents"] == 1)
    reconcile()
    run.step("acp: a session whose process was killed shows as stopped and frees its slot", field("two", "Session-state").startswith("stopped ")
             and "local agent claude: stopped" in card("two")["body"]
             and status()["running_local_agents"] == 1, card("two")["body"])
    (run.team / "andon").mkdir(exist_ok=True)
    (tree_of("three") / "go").write_text("")
    (run.team / "andon" / f"{BOT}.json").write_text(json.dumps({"reason": "stop the line", "by": "the owner", "at": run.clock, "issues": {}}))
    stopped = finished("three")
    (run.team / "andon" / f"{BOT}.json").unlink()
    run.step("acp: a pulled andon cord ends the session and nothing is pushed", stopped.get("state") == "failed" and "andon pulled" in stopped["note"] and len(pulls()) == 2, json.dumps(stopped))
    assert idle()

    for name, fake, words in (("limited", "limit", "the plan's limit is reached: Quota exceeded You have hit your usage limit, it resets at 5pm"),
                              ("crashed", "crash", "the agent's program ended with code 3: fatal: the fake agent lost its mind"),
                              ("empty", "nothing", "without a commit, so there is no pull request; its last words: I had nothing to change."),
                              ("leaky", "token", "seems to hold a secret")):
        started = launch(unit(name), "codex", fake)
        failed = finished(name)
        reconcile()
        run.step(f"acp: a session that ends in {fake} fails the unit with the agent's own reason on the card, and no other agent takes over",
                 started[0] == 0 and failed.get("state") == "failed" and words in failed["note"] and field(name, "Session-state").startswith("failed ") and words[:60] in field(name, "Session-note")
                 and len(pulls()) == 2 and cloud_starts() == 1, json.dumps([failed, started[2]]))
        assert idle()

    assert launch(unit("hushed"), "claude", "quiet")[0] == 0
    run.clock = time.time() + QUIET_MINUTES * 60
    json_of(project("loop", "reconcile"))
    checked = project("loop", "check")
    run.step("acp: a live session with no sign of life for half an hour shows as silent, and the advice never moves it to another agent or the cloud",
             field("hushed", "Session-state").startswith("silent ") and "a local agent takes no message" in checked[1], field("hushed", "Session-state") + checked[1][-600:])
    closed = project("loop", "close", "hushed", "--as", "superseded", "--reason", "it went silent")
    run.step("acp: closing the card stops its local session and nothing is pushed", closed[0] == 0 and idle() and not sessions() and len(pulls()) == 2, closed[1] + closed[2])
