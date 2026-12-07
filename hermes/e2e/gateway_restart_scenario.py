from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING

from run_dispatch_e2e import BOOTSTRAP, BOT, CHIEF, HERMES

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

DRAIN = "20"


def gateway_restart_scenario(run: Run) -> None:
    state_file = run.team / "gateway-restart.json"
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    rows: list[str] = []

    def calls() -> list[list[str]]:
        log = run.hermes / "hermes-calls.log"
        return [json.loads(line) for line in log.read_text().splitlines() if '"gateway"' in line] if log.exists() else []

    def listing() -> str:
        return "\n".join(rows)

    def restart(*argv: str, bot: str | None = BOT, up: bool = True, env: dict[str, str] | None = None, then: list | None = None) -> tuple[int, str, str]:
        run.on_sleep = list(then or [])
        wiring = {"monotonic": lambda: run.clock, "process_rows": listing}
        post = (lambda *_: 202) if up else (lambda *_: "unreachable (OSError)")
        spawned: list[str] = []

        def spawn(run_id: str, drain: int) -> None:
            spawned.append(run_id)
            saved, run.on_sleep = run.on_sleep, saved_sleep
            run.kit("gateway", "restart", "--worker", "--run-id", run_id, "--drain", str(drain), bot=bot, post=post, env=env, wiring=wiring)
            run.on_sleep = saved

        saved_sleep = list(run.on_sleep)
        out = run.kit("gateway", *argv, bot=bot, post=post, env=env, wiring={**wiring, "gateway_spawn": spawn})
        run.on_sleep = []
        restart.spawned = spawned
        return out

    restart.spawned = []
    before = len(calls())
    code, out, err = restart("restart", "--drain", DRAIN)
    state = json.loads(state_file.read_text())
    run.step("gateway restart: with no kit command running a project bot's restart calls the default gateway once, checks its health and prints one ok line",
             code == 0 and out.count("\n") == 1 and out.startswith("gateway restart ok: answering") and "no kit command was running" in out
             and calls()[before:] == [["-p", "default", "gateway", "restart"]] and state["state"] == "ok" and len(restart.spawned) == 1, out + err)

    rows[:] = [f"{os.getpid()} 1 python3 faker-kit launch --brief-file x.md", "700 1 /bin/zsh faker-kit status", "701 1 faker-kit gateway status", "702 1 faker-kit andon"]
    before = len(calls())
    code, out, err = restart("restart", "--drain", DRAIN)
    run.step("gateway restart: the calling process, status, andon and gateway commands are not mid-flight work, so the restart goes at once",
             code == 0 and "no kit command was running" in out and len(calls()) == before + 1 and run.sleeps[-1:] != [5], out + err)

    rows[:] = ["900 1 python3 /k/hermes/bin/faker_kit.py launch --brief-file y.md"]
    before = len(calls())
    code, out, err = restart("restart", "--drain", DRAIN, then=[lambda: rows.clear()])
    run.step("gateway restart: a launch still running is waited for, and the restart happens after it ends and says how long it waited",
             code == 0 and "waited 5s for running kit commands" in out and len(calls()) == before + 1, out + err)

    rows[:] = ["900 1 faker-kit merge --pr 4", "901 1 faker-kit loop reconcile"]
    before = len(calls())
    code, out, err = restart("restart", "--drain", DRAIN, then=[lambda: None] * 10)
    run.step("gateway restart: a command that outlasts the drain bound is not waited for forever: the gateway restarts after the bound and the line names what was still running",
             code == 0 and f"restarted after the {DRAIN}s drain with merge (pid 900), loop (pid 901) still running" in out and len(calls()) == before + 1, out + err)
    rows.clear()

    before = len(calls())
    code, out, err = restart("restart", "--drain", DRAIN, env={"E2E_GATEWAY_FAIL": "launchd refused"})
    run.step("gateway restart: when Hermes refuses the restart the command exits non-zero with one failed line that names the cause",
             code == 1 and out == "" and err.count("\n") == 1 and "gateway restart failed: the gateway restart failed" in err
             and json.loads(state_file.read_text())["state"] == "failed", out + err)

    code, out, err = restart("restart", "--drain", "0", up=False, then=[lambda: None] * 40)
    run.step("gateway restart: a gateway that never answers its health check fails after 60 seconds naming the health check",
             code == 1 and "gateway restart failed: the gateway did not answer its health check within 60s" in err and json.loads(state_file.read_text())["state"] == "failed", out + err)

    code, out, err = restart("status")
    code_down, _out_down, err_down = restart("status", up=False)
    run.step("gateway status prints whether the gateway answers and how the last restart ended, and refuses when it does not answer",
             code == 0 and out.startswith("gateway answering; last restart: gateway restart failed") and code_down == 1 and "gateway not answering" in err_down, out + err_down)

    state_file.write_text(json.dumps({"id": "gone", "state": "running", "line": "a gateway restart is running"}))
    code, out, err = restart("status")
    run.step("gateway status does not report a restart as running when the worker that wrote it ended without a result",
             code == 0 and "last restart: the last restart ended before it recorded a result" in out, out + err)

    results = {who: restart("restart", "--drain", "0", bot=who) for who in (CHIEF, BOOTSTRAP, None)}
    run.step("gateway restart: the chief, the bootstrap bot and the owner's own shell run it too",
             all(r[0] == 0 and r[1].startswith("gateway restart ok") for r in results.values()), json.dumps({k or "owner": v[0] for k, v in results.items()}))

    code, out, err = restart("restart", "--drain", "901")
    run.step("gateway restart: a drain outside 0 to 900 seconds refuses and restarts nothing", code == 1 and "--drain takes 0 to 900 seconds" in err, err)

    state_file.write_text(json.dumps({"id": "other", "state": "ok", "line": "gateway restart ok: answering 3s after the restart (no kit command was running)"}))
    held = (run.team / "gateway-restart.lock").open("a")
    fcntl.flock(held, fcntl.LOCK_EX)
    before = len(calls())
    code, out, err = restart("restart", "--drain", "0", then=[lambda: fcntl.flock(held, fcntl.LOCK_UN)])
    held.close()
    run.step("gateway restart: while another restart runs, a second call joins it and prints its result instead of restarting again",
             code == 0 and out.startswith("gateway restart ok: answering 3s") and restart.spawned == [] and len(calls()) == before, out + err)

    served: list[str] = []

    class Health(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            served.append(self.path)
            self.send_response(200)
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = run.hermes / "profiles" / BOT
    env = {**os.environ, **run.env(), "HERMES_HOME": str(profile), "FAKER_KIT_WEBHOOK_LISTENER": f"http://127.0.0.1:{server.server_address[1]}"}
    release = run.team / "gateway-turns-ended"
    before = len(calls())
    done = subprocess.run([sys.executable, str(HERMES / "bin" / "faker_kit.py"), "gateway", "restart", "--drain", "0"], env={**env, "E2E_GATEWAY_HOLD": str(release)},
                          capture_output=True, text=True, timeout=120)
    held_state = json.loads(state_file.read_text())
    status = subprocess.run([sys.executable, str(HERMES / "bin" / "faker_kit.py"), "gateway", "status"], env=env, capture_output=True, text=True, timeout=120)
    run.step("gateway restart: while Hermes holds the restart until no turn is in flight, the command hands back a requested line at once instead of blocking the turn that would hold it up",
             done.returncode == 0 and done.stdout.startswith("gateway restart requested") and "once no turn is in flight" in done.stdout and held_state["state"] == "requested"
             and "gateway restart requested" in status.stdout, done.stdout + done.stderr + status.stdout)
    release.write_text("")
    for _ in range(100):
        final = json.loads(state_file.read_text())
        if final["state"] != "requested":
            break
        time.sleep(0.1)
    server.shutdown()
    run.step("gateway restart: once the turns end the detached worker finishes the restart, polls the health URL and records the ok line that gateway status then reports",
             final["state"] == "ok" and final["line"].startswith("gateway restart ok: answering") and len(calls()) == before + 1 and served, json.dumps(final))
