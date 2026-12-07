import json
import subprocess
import sys
import time

import faker_kit_gate as gate

KIT_OWNED = True
JOB = "faker-kit-canary"
FAILURE = "failure"
SAYING = ("task", "fault")


def tick_output() -> tuple[dict | None, str | None]:
    try:
        done = subprocess.run([gate.WRAPPER, "canary", "tick"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as err:
        return None, f"did not run ({type(err).__name__})"
    if done.returncode != 0:
        tail = " ".join(done.stderr.split())[-gate.STDERR_TAIL:]
        return None, f"exited {done.returncode}" + (f": {tail}" if tail else "")
    try:
        said = json.loads(done.stdout)
    except ValueError:
        return None, "printed no JSON"
    return (said, None) if isinstance(said, dict) else (None, "printed no JSON object")


def main() -> None:
    said, failure = tick_output()
    if failure is None and said is not None:
        text = said.get("text")
        if said.get("kind") in SAYING and isinstance(text, str) and text:
            sys.stdout.write(text + "\n")
        else:
            gate.quiet()
        return
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if day in gate.read_told(JOB, FAILURE):
        gate.quiet()
        return
    gate.write_told(JOB, {day}, FAILURE)
    sys.stdout.write(f"Canary fault: the daily check of the coding flow could not run: faker-kit canary tick {failure}. The owner runs faker-kit canary to see why.\n")


main()
