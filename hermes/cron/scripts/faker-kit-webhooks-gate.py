import subprocess
import sys
import time

import faker_kit_gate as gate

KIT_OWNED = True
JOB = "faker-kit-webhooks"
FAILURE = "failure"


def heal_output() -> tuple[str, str | None]:
    try:
        done = subprocess.run([gate.WRAPPER, "webhooks", "heal"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as err:
        return "", f"did not run ({type(err).__name__})"
    if done.returncode == 0:
        return done.stdout, None
    tail = " ".join(done.stderr.split())[-gate.STDERR_TAIL:]
    return "", f"exited {done.returncode}" + (f": {tail}" if tail else "")


def main() -> None:
    output, failure = heal_output()
    if failure is None:
        if output.strip():
            sys.stdout.write(output)
        else:
            gate.quiet()
        return
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if day in gate.read_told(JOB, FAILURE):
        gate.quiet()
        return
    gate.write_told(JOB, {day}, FAILURE)
    sys.stdout.write(f"The webhook check could not run: faker-kit webhooks heal {failure}. The owner runs faker-kit webhooks heal to see why.\n")


main()
