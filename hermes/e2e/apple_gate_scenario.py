from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from typing import TYPE_CHECKING

import yaml
from run_dispatch_e2e import BOOTSTRAP, BOT, HERMES, install_bed

if TYPE_CHECKING:
    from pathlib import Path

    from run_dispatch_e2e import Run

BUSY = 75
PHONE, TABLET = "AAAA-1", "BBBB-2"
FAKE_TOOL = '''#!{python}
import json, os, subprocess, sys, time
from pathlib import Path
state = Path({state!r})
tool, args = Path(sys.argv[0]).name, sys.argv[1:]
if tool == "xcrun" and args[0] == "xcodebuild":
    tool, args = args[0], args[1:]
def log(event):
    with (state / "log").open("a") as out:
        out.write(json.dumps({{"event": event, "args": args, "at": time.time(), "nice": os.nice(0), "pid": os.getpid()}}) + "\\n")
opened = state / "open.json"
devices = json.loads(opened.read_text())
if tool == "xcodebuild" and "-version" not in args:
    log("start")
    if "nested" in args:
        subprocess.run([*json.loads((state / "gated").read_text()), "xcodebuild", "build"], check=True)
    time.sleep(float(next((a.split("=")[1] for a in args if a.startswith("SECONDS=")), "0")))
    log("end")
elif args[:4] == ["simctl", "list", "devices", "booted"]:
    time.sleep(60 if (state / "silent").exists() else 0)
    if (state / "broken").exists():
        sys.exit("CoreSimulatorService connection became invalid")
    print(json.dumps({{"devices": {{"iOS": [{{"udid": udid, "name": name, "state": "Booted", "lastBootedAt": at}} for udid, (name, at) in devices.items()]}}}}))
elif args[:2] == ["simctl", "boot"]:
    devices[args[2]] = ["device " + args[2], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())]
    opened.write_text(json.dumps(devices))
    log("boot")
elif args[:2] == ["simctl", "shutdown"]:
    del devices[args[2]]
    opened.write_text(json.dumps(devices))
else:
    print("ran", *args)
    sys.exit(7)
'''


class Mac:
    def __init__(self, run: Run) -> None:
        self.state = run.root / "mac"
        self.tools = self.state / "tools"
        self.tools.mkdir(parents=True)
        for tool in ("xcrun", "xcodebuild"):
            path = self.tools / tool
            path.write_text(FAKE_TOOL.format(python=sys.executable, state=str(self.state)))
            path.chmod(0o755)
        self.gated = self.gate(run.team)
        (self.state / "gated").write_text(json.dumps(self.gated))
        self.opened({})

    def gate(self, kit_home: Path) -> list[str]:
        return ["sh", str(HERMES / "bin" / "apple_gate.sh"), str(kit_home), sys.executable, str(self.tools)]

    def opened(self, devices: dict[str, list[str]]) -> None:
        (self.state / "open.json").write_text(json.dumps(devices))

    def rows(self, event: str) -> list[dict]:
        log = self.state / "log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [row for row in map(json.loads, lines) if row["event"] == event]

    def env(self, wait: float) -> dict[str, str]:
        return {**os.environ, "HERMES_HOME": str(self.state), "FAKER_KIT_APPLE_WAIT": str(wait)}

    def start(self, *command: str, wait: float = 20, gated: list[str] | None = None) -> subprocess.Popen[str]:
        return subprocess.Popen([*(gated or self.gated), *command], env=self.env(wait), cwd=self.state,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def call(self, *command: str, wait: float = 0, gated: list[str] | None = None) -> tuple[int, str, str]:
        started = self.start(*command, wait=wait, gated=gated)
        out, err = started.communicate(timeout=30)
        return started.returncode, out, err

    def building(self, seconds: float) -> subprocess.Popen[str]:
        count = len(self.rows("start"))
        started = self.start("xcodebuild", "build", f"SECONDS={seconds}")
        deadline = time.monotonic() + 20
        while len(self.rows("start")) == count and time.monotonic() < deadline:
            time.sleep(0.05)
        return started


def build_steps(run: Run, mac: Mac) -> None:
    first = mac.building(1.5)
    second, _, waited = mac.call("xcrun", "xcodebuild", "-scheme", "App", "test", wait=20)
    first.communicate(timeout=30)
    starts, ends = mac.rows("start"), mac.rows("end")
    run.step("two Xcode jobs run one after the other, both finish, and both run at low priority",
             (first.returncode, second) == (0, 0) and starts[1]["at"] >= ends[0]["at"] and {row["nice"] for row in starts} == {min(19, os.nice(0) + 10)}
             and "waiting up to 20s" in waited, waited.strip())
    long = mac.building(20)
    code, out, err = mac.call("xcodebuild", "archive")
    run.step("an Xcode job that gets no turn starts nothing, exits 75 and names the folder of the job it waited for",
             code == BUSY and not out and "nothing was started" in err and str(mac.state) in err and len(mac.rows("start")) == 3, err.strip())
    light = [mac.call("xcodebuild", "-version"), mac.call("xcrun", "simctl", "install", PHONE, "App.app"), mac.call("xcrun", "--find", "boot")]
    run.step("commands that build nothing and open no simulator run at once with their own output and exit code, also during a build",
             light == [(7, "ran -version\n", ""), (7, f"ran simctl install {PHONE} App.app\n", ""), (7, "ran --find boot\n", "")], json.dumps(light))
    person = {name: value for name, value in mac.env(0).items() if name != "HERMES_HOME"}
    own = subprocess.run([*mac.gated, "xcodebuild", "build"], env=person, cwd=mac.state, capture_output=True, text=True, timeout=30, check=False)
    run.step("a person's own terminal, which no bot runs, has no limit", (own.returncode, own.stderr) == (0, ""), own.stderr.strip())
    code, _, err = mac.call("xcrun", "simctl", "boot", PHONE)
    run.step("no simulator opens while an Xcode job runs", code == BUSY and not mac.rows("boot") and "one Xcode job at a time" in err, err.strip())
    lock = run.team / "apple.lock"
    holder = json.loads(lock.read_text())
    lock.write_text(json.dumps({**holder, "since": holder["since"] - 3600}))
    _, _, err = mac.call("xcodebuild", "archive")
    run.step("an Xcode job that runs for an hour is named as stuck, with the command that stops it", f"kill {long.pid}" in err and "60 min" in err, err.strip())
    built = mac.rows("start")[-2]["pid"]
    subprocess.run(["kill", str(long.pid)], check=True)
    long.communicate(timeout=30)
    code, _, err = mac.call("xcodebuild", "build")
    run.step("that command stops Xcode itself and frees the turn", long.returncode == 143 and not alive(built) and code == 0, err.strip() or str(long.returncode))
    code, _, err = mac.call("xcodebuild", "build", "nested", wait=1)
    run.step("a build that starts another build inside itself does not wait for its own turn", code == 0, err.strip())


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def simulator_steps(run: Run, mac: Mac) -> None:
    both = f"for d in {PHONE} {TABLET}; do {' '.join(mac.gated)} xcrun simctl boot $d; echo $?; done"
    looped = subprocess.run(["sh", "-c", both], env=mac.env(0), capture_output=True, text=True, timeout=30, check=False)
    run.step("one command that opens two simulators in a loop gets the first, and the second is refused with the command that closes the first",
             looped.stdout.split() == ["0", str(BUSY)] and [row["args"][2] for row in mac.rows("boot")] == [PHONE] and f"xcrun simctl shutdown {PHONE}" in looped.stderr
             and "leave it open" in looped.stderr, looped.stderr.strip())
    job = mac.building(20)
    code, out, err = mac.call("xcrun", "simctl", "bootstatus", PHONE, "-b")
    run.step("the simulator that is already open stays usable during a build", (code, out, err) == (7, f"ran simctl bootstatus {PHONE} -b\n", ""), err.strip() or out.strip())
    job.terminate()
    job.communicate(timeout=30)
    closing = mac.start("xcrun", "simctl", "boot", TABLET)
    mac.call("xcrun", "simctl", "shutdown", PHONE)
    closing.communicate(timeout=30)
    run.step("a simulator that waits opens as soon as the other one closes", closing.returncode == 0 and [row["args"][2] for row in mac.rows("boot")] == [PHONE, TABLET], str(closing.returncode))
    mac.opened({TABLET: ["old tablet", "2020-01-01T00:00:00Z"]})
    code, _, err = mac.call("xcrun", "simctl", "boot", PHONE)
    run.step("a simulator left open for long is named as abandoned, so the next job may close it", code == BUSY and "Nobody needs one that long" in err and "old tablet" in err, err.strip())


def apple_gate_scenario(run: Run) -> None:
    mac = Mac(run)
    build_steps(run, mac)
    simulator_steps(run, mac)
    boots = len(mac.rows("boot"))
    (mac.state / "broken").touch()
    code, _, err = mac.call("xcrun", "simctl", "boot", PHONE)
    run.step("no simulator opens while the list of open ones fails, and the refusal repeats what the list said",
             code == BUSY and len(mac.rows("boot")) == boots and "connection became invalid" in err, err.strip())
    (mac.state / "broken").unlink()
    (mac.state / "silent").touch()
    code, _, err = mac.call("xcrun", "simctl", "boot", PHONE)
    run.step("no simulator opens while the Mac is too busy to say which ones are open", code == BUSY and len(mac.rows("boot")) == boots and "did not answer" in err, err.strip())
    code, _, err = mac.call("xcodebuild", "build", gated=mac.gate(run.root / "no-such-folder"))
    run.step("a gate that cannot open its lock file runs the command anyway and names the file and the reason",
             code == 0 and "running the command without it" in err and str(run.root / "no-such-folder") in err, err.strip())


def apple_gate_install_scenario(run: Run, work: Path) -> None:
    home, hermes, state, _, _, env, install, _, hermes_bin = install_bed(run, work)
    folder = work / "uname-bin"
    folder.mkdir()
    uname = folder / "uname"

    def install_on(system: str) -> subprocess.CompletedProcess[str]:
        uname.write_text(f"#!/bin/sh\necho {system}\n")
        uname.chmod(0o755)
        return install(extra_env={"PATH": f"{folder}:{env['PATH']}"})

    def settings(bot: str) -> dict:
        return yaml.safe_load((hermes / "profiles" / bot / "config.yaml").read_text())

    def shell_files(bot: str) -> list[str] | None:
        return settings(bot).get("terminal", {}).get("shell_init_files")

    linux = install_on("Linux")
    run.step("a machine that is not a Mac gets no Xcode launchers and no terminal setting for them",
             linux.returncode == 0 and not (state / "apple-bin").exists() and not (hermes_bin / "xcrun").exists() and shell_files(BOT) is None, linux.stderr.strip()[-200:])
    own = settings(BOOTSTRAP)
    (hermes / "profiles" / BOOTSTRAP / "config.yaml").write_text(json.dumps({**own, "terminal": {"shell_init_files": ["~/.mine"]}}))
    mac = install_on("Darwin")
    links = {tool: hermes_bin / tool for tool in ("xcrun", "xcodebuild")}
    run.step("on a Mac both Xcode launchers sit next to the hermes executable, where every bot terminal finds them before Apple's own",
             mac.returncode == 0 and all(link.is_symlink() and link.readlink() == state / "apple-bin" / tool and os.access(link, os.X_OK) for tool, link in links.items())
             and "warning" not in mac.stderr, mac.stderr.strip()[-200:])
    script = state / "apple-path.sh"
    run.step("every bot's terminal reads the kit's path file last, after the files Hermes reads by default or the ones the owner listed",
             (shell_files(BOT), shell_files(BOOTSTRAP)) == (["~/.profile", "~/.bash_profile", "~/.bashrc", str(script)], ["~/.mine", str(script)]),
             json.dumps([shell_files(BOT), shell_files(BOOTSTRAP)]))
    terminal = subprocess.run(["bash", "-l", "-c", f"PATH=/usr/bin:/bin:$PATH; . {shlex.quote(str(script))}; . {shlex.quote(str(script))}; command -v xcrun xcodebuild; echo $PATH"],
                              env=env, capture_output=True, text=True, timeout=30, check=False).stdout.splitlines()
    run.step("a login shell that puts the system folders first still finds the kit's launchers, and the folder is added once",
             terminal[:2] == [str(state / "apple-bin" / tool) for tool in ("xcrun", "xcodebuild")] and terminal[2].count(str(state / "apple-bin")) == 1, " ".join(terminal)[:300])
    text = links["xcrun"].read_text()
    launcher = home / "xcrun-here"
    launcher.write_text(text.replace("/usr/bin/xcrun", "/bin/echo").replace(str(state / "kit"), str(home / "gone")))
    launcher.chmod(0o755)
    fallen = subprocess.run([str(launcher), "simctl", "boot", PHONE], capture_output=True, text=True, timeout=30, check=False)
    run.step("a launcher whose kit is gone runs Apple's tool directly", fallen.stdout == f"simctl boot {PHONE}\n", fallen.stderr.strip() or fallen.stdout.strip())
    shutil.copy2(uname, links["xcodebuild"].with_name("xcodebuild.mine"))
    links["xcodebuild"].unlink()
    links["xcodebuild"].with_name("xcodebuild.mine").rename(links["xcodebuild"])
    kept = install_on("Darwin")
    run.step("an xcodebuild the owner put there stays, with one warning", kept.returncode == 0 and "Darwin" in links["xcodebuild"].read_text() and kept.stderr.count("warning") == 1
             and "xcodebuild" in kept.stderr, kept.stderr.strip()[-200:])
