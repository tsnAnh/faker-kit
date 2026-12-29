from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import IO

BUSY = 75
BUILD_WAIT_SECONDS = 300.0
SIMULATOR_WAIT_SECONDS = 60.0
POLL_SECONDS = 1.0
LIST_SECONDS = (5.0, 30.0)
ABANDONED_MINUTES = 45
BUILD_NICENESS = 10
LOCK_FILE = "apple.lock"
HELD = {"FAKER_KIT_APPLE_GATE": "held"}
WAIT_ENV = "FAKER_KIT_APPLE_WAIT"
FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
LIGHT_FLAGS = frozenset({
    "-version", "-list", "-help", "-usage", "-license", "-showsdks", "-showBuildSettings", "-showBuildSettingsForIndex",
    "-showdestinations", "-showTestPlans", "-showComponent", "-checkFirstLaunchStatus", "-runFirstLaunch", "-find",
    "-find-executable", "-find-library", "-resolvePackageDependencies", "-create-xcframework", "-downloadPlatform",
    "-downloadAllPlatforms", "-importPlatform",
})


class Unlisted(Exception):
    pass


@dataclass(frozen=True)
class Device:
    udid: str
    name: str
    booted_at: float | None

    def answers_to(self, wanted: str) -> bool:
        return wanted.lower() in (self.udid.lower(), self.name.lower())


@dataclass(frozen=True)
class Boot:
    simctl: list[str]
    device: str


def is_build(tool: str, args: list[str]) -> bool:
    if tool == "xcrun":
        if "xcodebuild" not in args:
            return False
        args = args[args.index("xcodebuild") + 1:]
    return LIGHT_FLAGS.isdisjoint(args)


def requested_boot(args: list[str]) -> Boot | None:
    if "simctl" not in args:
        return None
    at = args.index("simctl") + 1
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at] in ("--set", "--profiles") else 1
    simctl, verb, rest = args[:at], args[at:at + 1], args[at + 1:]
    devices = [arg for arg in rest if not arg.startswith("-")]
    starts = verb == ["boot"] or (verb == ["bootstatus"] and "-b" in rest)
    return Boot(simctl, devices[0]) if starts and devices else None


def booted_at(text: str | None) -> float | None:
    try:
        return datetime.fromisoformat(text).timestamp() if text else None
    except ValueError:
        return None


def open_devices(real: str, simctl: list[str], seconds: float) -> list[Device]:
    try:
        done = subprocess.run([real, *simctl, "list", "devices", "booted", "-j"], capture_output=True, text=True,
                              timeout=seconds, check=True)
        return [Device(row["udid"], row["name"], booted_at(row.get("lastBootedAt") or row.get("lastUsedAt")))
                for rows in json.loads(done.stdout)["devices"].values() for row in rows if row.get("state") == "Booted"]
    except subprocess.TimeoutExpired:
        raise Unlisted(f"did not answer in {seconds:.0f}s") from None
    except subprocess.CalledProcessError as failure:
        raise Unlisted(f"failed with {' '.join(failure.stderr.split())[-300:] or failure.returncode}") from None
    except (ValueError, KeyError, TypeError, AttributeError) as failure:
        raise Unlisted(f"gave an answer this check cannot read ({failure!r})") from None


def minutes(since: float | None, now: float) -> int | None:
    return None if since is None else max(0, int((now - since) // 60))


def lasting(age: int | None) -> str:
    return "" if age is None else f" for {age} min"


def busy_simulator(device: Device, now: float) -> str:
    age = minutes(device.booted_at, now)
    close = f"xcrun simctl shutdown {device.udid}"
    if age is not None and age >= ABANDONED_MINUTES:
        advice = f"Nobody needs one that long: close it with `{close}`, then run this command again."
    else:
        advice = (f"If you opened it, close it with `{close}` and run this command again. If not, another job is using it: "
                  "leave it open and try again in a few minutes.")
    return (f"This Mac keeps one simulator open at a time, and {device.name} ({device.udid}) has been open"
            f"{lasting(age)}. {advice}")


def run(command: list[str]) -> int:
    child = subprocess.Popen(command, env={**os.environ, **HELD})
    for number in FORWARDED:
        signal.signal(number, lambda received, _frame: child.send_signal(received))
    code = child.wait()
    return 128 - code if code < 0 else code


def wait_for(attempt: Callable[[], int | str], seconds: float) -> int:
    deadline = time.monotonic() + seconds
    told = False
    while isinstance(result := attempt(), str):
        if time.monotonic() >= deadline:
            print(f"faker-kit: nothing was started. {result}", file=sys.stderr)
            return BUSY
        if not told:
            print(f"faker-kit: waiting up to {seconds:.0f}s. {result}", file=sys.stderr, flush=True)
            told = True
        time.sleep(POLL_SECONDS)
    return result


@dataclass(frozen=True)
class Gate:
    lock: IO[str]
    command: list[str]
    now: Callable[[], float]

    def take(self) -> bool:
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        with contextlib.suppress(OSError):
            os.ftruncate(self.lock.fileno(), 0)
            os.write(self.lock.fileno(), json.dumps({"since": self.now(), "folder": str(Path.cwd()), "pid": os.getpid()}).encode())
        return True

    def busy_build(self) -> str:
        detail, advice = "", "Run this command again in a few minutes."
        self.lock.seek(0)
        with contextlib.suppress(ValueError, KeyError, TypeError):
            holder = json.load(self.lock)
            age, folder, pid = minutes(float(holder["since"]), self.now()) or 0, holder["folder"], int(holder["pid"])
            detail = f"{lasting(age)}, started in {folder}"
            if age >= ABANDONED_MINUTES:
                advice = f"No Xcode job here needs that long, so it is stuck: stop it with `kill {pid}`, then run this command again."
        return f"This Mac runs one Xcode job at a time, and another one is running{detail}. {advice}"

    def build(self) -> int | str:
        if not self.take():
            return self.busy_build()
        os.nice(BUILD_NICENESS)
        return run(self.command)

    def boot(self, wanted: Boot, list_seconds: float) -> int | str:
        real = self.command[0]
        try:
            if any(device.answers_to(wanted.device) for device in open_devices(real, wanted.simctl, list_seconds)):
                return run(self.command)
            if not self.take():
                return self.busy_build()
            if devices := open_devices(real, wanted.simctl, list_seconds):
                return busy_simulator(devices[0], self.now())
            return run(self.command)
        except Unlisted as why:
            return (f"This Mac cannot say which simulators are open: `xcrun simctl list devices booted` {why}. "
                    "Run this command again in a few minutes; if it still says this, tell the owner.")
        finally:
            fcntl.flock(self.lock, fcntl.LOCK_UN)


def patience(default: float) -> float:
    try:
        return max(0.0, float(os.environ[WAIT_ENV]))
    except (KeyError, ValueError):
        return default


def main(kit_home: str, *command: str, now: Callable[[], float] = time.time) -> int:
    argv = list(command)
    wanted = requested_boot(argv[1:])
    if wanted is None and not is_build(Path(argv[0]).name, argv[1:]):
        return run(argv)
    path = Path(kit_home) / LOCK_FILE
    try:
        lock = path.open("a+", encoding="utf-8")
    except OSError as failure:
        print(f"faker-kit: cannot open {path} ({failure.strerror}), so nothing checks what else runs on this Mac; running the command without it",
              file=sys.stderr, flush=True)
        return run(argv)
    with lock:
        gate = Gate(lock, argv, now)
        if wanted is None:
            return wait_for(gate.build, patience(BUILD_WAIT_SECONDS))
        seconds = patience(SIMULATOR_WAIT_SECONDS)
        return wait_for(partial(gate.boot, wanted, min(max(seconds, LIST_SECONDS[0]), LIST_SECONDS[1])), seconds)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
