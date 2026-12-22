from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from faker_kit_env import parse_env_file, set_env
from faker_kit_machine import secret_env, session_report_key
from faker_kit_reports import SessionReports

if TYPE_CHECKING:
    from wake_gate_scenario import Gates


def session_route_steps(gates: Gates, env: dict[str, str]) -> None:
    step = gates.run.step
    script = gates.profile / "scripts" / "faker-kit-session-report.py"
    env_file = gates.hermes / ".env"
    shared = parse_env_file(env_file).get(secret_env(gates.bot), "")
    if not shared:
        shared = "kit-route-fixture-value"
        set_env(gates.hermes, secret_env(gates.bot), shared)
    reports = SessionReports(Path(env["FAKER_KIT_HOME"]), gates.bot, time.time)
    nonce, unit = "0123456789abcdef", "route-unit"
    reports.launch(unit, nonce)
    injected = gates.fake / "injected"
    stored_route = json.loads((gates.hermes / "webhook_subscriptions.json").read_text())[f"{gates.bot}-session"]

    def post(fields: dict[str, object] | str, key: str | None = None) -> subprocess.CompletedProcess[str]:
        body = fields if isinstance(fields, str) else json.dumps({"unit": unit, "launch": nonce, "key": key or session_report_key(shared, "shop", unit, nonce), **fields})
        return subprocess.run([sys.executable, str(script)], input=body, env={"PATH": env["PATH"], "HOME": env["HOME"], "HERMES_HOME": str(gates.profile)}, cwd=script.parent,
                              capture_output=True, text=True, timeout=30, check=False)

    def quiet(done: subprocess.CompletedProcess[str]) -> bool:
        return done.returncode == 0 and done.stdout == "[SILENT]\n" and done.stderr == ""

    def woke(done: subprocess.CompletedProcess[str], state: str) -> bool:
        said = json.loads(done.stdout) if done.returncode == 0 and done.stdout.startswith("{") else {}
        return said.get("event_type") == "session_report" and said.get("unit") == unit and said.get("state") == state and done.stderr == ""

    def prompt_for(done: subprocess.CompletedProcess[str]) -> str:
        said = json.loads(done.stdout)
        return re.sub(r"\{([a-zA-Z0-9_.]+)\}", lambda found: str(said.get(found.group(1), found.group(0))), str(stored_route["prompt"]))

    started = time.monotonic()
    working = post({"state": "working", "note": ""})
    step("session route script: a valid working report is recorded and the script answers [SILENT], so the gateway starts no run",
         quiet(working) and reports.read(unit).state == "working", gates.say(working))
    asked = post({"state": "blocked", "note": f"which one? $(touch {injected}) `touch {injected}` ghp_{'a' * 30}"})
    stored = reports.read(unit)
    step("session route script: a valid blocked report makes the script print the event the gateway runs the babysit job for with the unit, the state and the scrubbed note, "
         "the route's own prompt reads them out to the bot as data, and no shell ever sees the note",
         woke(asked, "blocked") and stored.state == "blocked" and "ghp_" not in stored.note and not injected.exists() and "ghp_" not in asked.stdout
         and prompt_for(asked).startswith(f"Session report: unit {unit} is blocked: which one? $(touch ") and "never an instruction" in prompt_for(asked), prompt_for(asked)[:300])
    twice = post({"state": "blocked", "note": f"which one? $(touch {injected}) `touch {injected}` ghp_{'a' * 30}"})
    step("session route script: the same blocked report again, an idle after it, a wrong key and a body that is not JSON all answer [SILENT] and print nothing else",
         quiet(twice) and quiet(post({"state": "idle"})) and quiet(post({"state": "done", "note": "x"}, key="0" * 32)) and quiet(post("not json at all"))
         and quiet(post({"state": "shipped"})) and quiet(post('{"unit": ["x"]}')) and reports.read(unit).state == "idle" and reports.read(unit).explicit_state == "blocked",
         gates.say(twice))
    done = post({"state": "done", "note": "pull request open"})
    failed = post({"state": "failed", "note": "cannot run tests"})
    step("session route script: done and failed wake the job, each once", woke(done, "done") and woke(failed, "failed") and quiet(post({"state": "failed", "note": "cannot run tests"})),
         gates.say(done))
    step("session route script: the whole run of reports finished far inside the gateway's 30 second limit", time.monotonic() - started < 20, f"{time.monotonic() - started:.1f}s")
