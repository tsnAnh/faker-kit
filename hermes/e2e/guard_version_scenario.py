from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import guard_host
from refresh_scenario import Step, commit, git

LEAD = "lead-bot"
BOOT = "boot-bot"
RESTART = ["-p", "default", "gateway", "restart"]
OLDER = "faker-kit guard"
WAIT_SECONDS = 200


def guard_version_scenario(work: Path, step: Step, base_env: dict[str, str], fake_hermes: Path, make_source: Callable[[Path], tuple[Path, str]]) -> None:
    home = work / "home"
    root = home / ".hermes"
    state = root / "faker-kit"
    source, first = make_source(work)
    git(source, "branch", "-M", "main")
    tools = work / "tools"
    tools.mkdir()
    (tools / "hermes").write_bytes(fake_hermes.read_bytes())
    (tools / "hermes").chmod(0o755)
    env = {**base_env, "HOME": str(home), "FAKER_KIT_HOME": str(state), "PATH": f"{tools}:{base_env['PATH']}"}
    env.pop("HERMES_HOME", None)
    calls = root / "hermes-calls.log"
    wrapper = root / "bin" / "faker-kit"
    cards = "hermes/plugin/faker_kit_guard/cards.py"

    def install(ref: str, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(source / "hermes" / "install.sh"), "--ref", ref, "--source", str(source), "--no-gateway", *extra],
                              env=env, capture_output=True, text=True, timeout=300)

    def status() -> str:
        done = subprocess.run([str(wrapper), "status"], env=env, capture_output=True, text=True, timeout=120)
        return done.stdout + done.stderr

    def older(text: str) -> list[str]:
        return sorted(bot for bot in (LEAD, BOOT) if any(line.startswith(f"{bot}:") and OLDER in line for line in text.splitlines()))

    def gateway_calls() -> list[list[str]]:
        lines = calls.read_text().splitlines() if calls.exists() else []
        return [json.loads(line) for line in lines if '"gateway"' in line]

    def restarts_within(seconds: float) -> list[list[str]]:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not gateway_calls():
            time.sleep(0.5)
        return gateway_calls()

    state.mkdir(parents=True)
    state.chmod(0o700)
    (state / "bots.yaml").write_text(f"version: 1\nbots:\n  {BOOT}:\n    role: bootstrap\n  {LEAD}:\n    role: chief\n")
    done = install(first, "--bootstrap-bot", BOOT)
    step("guard version: the first install writes the guard into both bots' profiles and, with no gateway running, asks for no restart",
         done.returncode == 0 and all((root / "profiles" / bot / "plugins" / "faker_kit_guard" / "__init__.py").is_file() for bot in (LEAD, BOOT)) and gateway_calls() == [],
         (done.stdout + done.stderr)[-400:])

    with guard_host.gateway(root, env) as box:
        box.load(LEAD)
        box.load(BOOT)
        step("guard version: bots whose running guard is the installed one are not reported", older(status()) == [], status()[-400:])
        box.stop()

    second = commit(source, cards, (source / cards).read_text() + "\nSECOND_GUARD = True\n", "change the guard")
    with guard_host.gateway(root, env) as box:
        box.load(LEAD)
        done = install(second)
        asked = restarts_within(WAIT_SECONDS)
        step("guard version: an install that changes the guard under a running gateway asks Hermes for its wait-until-idle restart, once, with no force and no kill, "
             "so a turn still running is never interrupted", done.returncode == 0 and asked == [RESTART] and box.alive(), json.dumps(asked) + (done.stdout + done.stderr)[-300:])
        seen = status()
        step("guard version: a bot that loaded its guard before the files were written is reported as running an older one, and so is a bot the gateway has not loaded it for",
             older(seen) == [BOOT, LEAD], seen[-500:])
        box.load(BOOT)
        seen = status()
        step("guard version: a process that still holds an older guard reports every bot it serves, one loaded after the files were written included, until it restarts",
             older(seen) == [BOOT, LEAD], seen[-500:])

    with guard_host.gateway(root, env) as box:
        box.load(BOOT)
        seen = status()
        step("guard version: after the restart a bot that loaded the installed guard is current, and one not loaded yet cannot be read, so it is not treated as current",
             older(seen) == [LEAD], seen[-500:])
        box.load(LEAD)
        step("guard version: once every bot has loaded the installed guard nothing is reported", older(status()) == [], status()[-500:])

    with guard_host.gateway(root, env) as box:
        box.load(BOOT, guard_host.changed_guard(root / "profiles" / BOOT / "plugins" / "faker_kit_guard", work / "earlier"))
        seen = status()
        step("guard version: a guard that differs from the installed one is reported whatever wrote it", BOOT in older(seen), seen[-500:])

    (root / "gateway.pid").write_text("not json")
    seen = status()
    step("guard version: a gateway the kit cannot identify leaves every bot's version unread, so none is treated as current", older(seen) == [BOOT, LEAD], seen[-500:])
    (root / "gateway.pid").unlink()
    step("guard version: the installed commit is the one asked for", git(state / "kit", "rev-parse", "HEAD") == second, "")
