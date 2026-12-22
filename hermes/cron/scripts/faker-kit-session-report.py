import json
import subprocess
import sys

import faker_kit_gate as gate

KIT_OWNED = True
MAX_CHARS = 100_000
TIMEOUT_SECONDS = 20
PASSED_ON = ("unit", "state", "note")


def waking_report(payload: str) -> dict[str, str] | None:
    try:
        done = subprocess.run([gate.WRAPPER, "session", "report"], input=payload, env={**gate.child_env(), "HERMES_HOME": gate.HERMES_HOME}, capture_output=True, text=True,
                              timeout=TIMEOUT_SECONDS, check=False)
        answer = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(answer, dict) or answer.get("wake") is not True:
        return None
    return {name: str(answer.get(name, "")) for name in PASSED_ON}


def main() -> None:
    payload = sys.stdin.read(MAX_CHARS + 1)
    report = waking_report(payload) if len(payload) <= MAX_CHARS else None
    if report is not None:
        sys.stdout.write(json.dumps({"event_type": "session_report", **report}) + "\n")
    else:
        sys.stdout.write("[SILENT]\n")


main()
