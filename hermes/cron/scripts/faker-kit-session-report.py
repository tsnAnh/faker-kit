import json
import subprocess
import sys

import faker_kit_gate as gate

KIT_OWNED = True
MAX_CHARS = 100_000
TIMEOUT_SECONDS = 20


def wakes(payload: str) -> bool:
    try:
        done = subprocess.run([gate.WRAPPER, "session", "report"], input=payload, env={**gate.child_env(), "HERMES_HOME": gate.HERMES_HOME}, capture_output=True, text=True,
                              timeout=TIMEOUT_SECONDS, check=False)
        answer = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return isinstance(answer, dict) and answer.get("wake") is True


def main() -> None:
    payload = sys.stdin.read(MAX_CHARS + 1)
    if len(payload) <= MAX_CHARS and wakes(payload):
        sys.stdout.write(json.dumps({"event_type": "session_report"}) + "\n")
    else:
        sys.stdout.write("[SILENT]\n")


main()
