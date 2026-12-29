from __future__ import annotations

import contextlib
import itertools
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import guard_scenario

if TYPE_CHECKING:
    from run_dispatch_e2e import OwnerBed, Run

MERGE = "faker-kit merge --pr 1 --owner-approved"
KIT_MERGE = [sys.executable, str(guard_scenario.HERMES / "bin" / "faker_kit.py"), "merge", "--pr", "1", "--owner-approved"]
REFUSED_RUNNING = "is running --owner-approved"
NOT_THE_GATEWAY = "does not come from the gateway that carried"
REFUSED_UNKNOWN = "the guard cannot tell whether its command ended, so the owner asks again after "


def ask(env: dict[str, str], command: list[str] = KIT_MERGE) -> list[object]:
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    return [done.returncode, done.stdout, done.stderr]


def launch(order: str) -> None:
    subprocess.Popen([sys.executable, __file__, "--detached", order, str(os.getpid())], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def detached(order: str, parent: int) -> None:
    wanted = json.loads(Path(order).read_text())
    go = Path(wanted["go"])
    for _ in range(3000):
        if os.getppid() != parent and go.exists():
            out = Path(wanted["out"])
            out.with_suffix(".part").write_text(json.dumps(ask(wanted["env"])))
            out.with_suffix(".part").replace(out)
            return
        time.sleep(0.02)


def run_as_tool(host: guard_scenario.Host, order: dict) -> object:
    command = ["bash", "-c", shlex.join([*KIT_MERGE[:-4], *order["argv"]])]
    return host.within(order["bot"], lambda: host.dispatch(order["tool"], order["ids"], order["call"], lambda: ask(order["env"], command)))


def gateway(root: Path, middleware: bool) -> None:
    host = guard_scenario.Host(root, lambda *_: None, lambda _: None)
    host.load(middleware)
    children: dict[int, subprocess.Popen[bytes]] = {}
    for line in sys.stdin:
        order = json.loads(line)
        reply = None
        if order["do"] == "spawn":
            child = subprocess.Popen(["sleep", "600"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            children[child.pid] = child
            reply = child.pid
        elif order["do"] == "ask":
            reply = ask(order["env"])
        elif order["do"] == "run":
            reply = run_as_tool(host, order)
        elif order["do"] == "detach":
            child = subprocess.Popen([sys.executable, __file__, "--launch", order["order"]], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            child.wait()
            reply = child.pid
        elif order["do"] == "reap":
            children[order["pid"]].kill()
            children[order["pid"]].wait()
        elif order["do"] in host.hooks:
            reply = host.call(order["do"], order["bot"], **order["kwargs"])
        print(json.dumps(reply), flush=True)


class Gateway:
    sessions = itertools.count(1)

    def __init__(self, root: Path, bot: str, started: list[int], middleware: bool = False) -> None:
        self.bot, self.started = bot, started
        self.proc = subprocess.Popen([sys.executable, __file__, str(root), *(["--middleware"] if middleware else [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def order(self, do: str, **fields: object) -> object:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps({"do": do, "bot": self.bot, **fields}) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def turn(self, text: str, session: str = "", **hook: object) -> dict[str, str]:
        number = next(self.sessions)
        ids = {"session_id": session or f"holds-{number}", "turn_id": f"t-holds-{number}"}
        self.order("pre_llm_call", kwargs={"user_message": text, "platform": "desktop", "turn_author": None, "synthetic_turn": False, **ids, **hook})
        return ids

    def wake(self) -> dict[str, str]:
        return self.turn("check the board", platform="cron", synthetic_turn=True)

    def pre(self, ids: dict[str, str], args: dict, tool: str = "terminal", call: str = "c1") -> None:
        assert self.order("pre_tool_call", kwargs={"tool_name": tool, "args": args, "tool_call_id": call, **ids}) is None

    def post(self, ids: dict[str, str], args: dict, status: str = "ok", result: str = "{}", tool: str = "terminal", call: str = "c1") -> None:
        self.order("post_tool_call", kwargs={"tool_name": tool, "args": args, "tool_call_id": call, "status": status, "result": result, **ids})

    def end(self, ids: dict[str, str]) -> None:
        self.order("on_session_end", kwargs=ids)

    def spawn(self) -> int:
        pid = self.order("spawn")
        assert isinstance(pid, int)
        self.started.append(pid)
        return pid

    def reap(self, pid: int) -> None:
        self.order("reap", pid=pid)

    def stop(self) -> None:
        self.proc.kill()
        self.proc.wait()


def kill_group(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)
    for _ in range(100):
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return
        time.sleep(0.02)


@contextlib.contextmanager
def gateways(root: Path, bot: str, middleware: bool = False) -> Iterator[Callable[[], Gateway]]:
    opened: list[Gateway] = []
    started: list[int] = []

    def start() -> Gateway:
        opened.append(Gateway(root, bot, started, middleware))
        return opened[-1]

    try:
        yield start
    finally:
        for one in opened:
            one.stop()
        for pid in started:
            kill_group(pid)


def merge_holds_scenario(run: Run, owner_bed: Callable[[Run], OwnerBed], bot: str) -> None:
    receipt = run.team / "owner-messages" / f"{bot}.json"
    with owner_bed(run) as bed, gateways(run.root, bot) as start:

        def fresh_record() -> None:
            receipt.unlink(missing_ok=True)
            bed.gates()

        def bot_env() -> dict[str, str]:
            run.clock = time.time()
            return {**run.env(), "HERMES_HOME": str(run.profile)}

        def owner_merges(box: Gateway, session: str = "") -> tuple[int, str, str]:
            ids = box.turn("merge #1", session=session)
            box.pre(ids, {"command": MERGE}, call="owner")
            code, out, err = box.order("ask", env=bot_env())
            done = (code, out, err)
            box.post(ids, {"command": MERGE}, call="owner")
            return done

        def step(name: str, checks: list[tuple[str, bool, tuple[int, str, str]]]) -> None:
            wrong = [f"{label}: {(done[2] or done[1]).strip()[:200]}" for label, ok, done in checks if not ok]
            run.step(name, not wrong, "; ".join(wrong) or ", ".join(label for label, _, _ in checks))

        def refused(label: str, done: tuple[int, str, str], needle: str) -> tuple[str, bool, tuple[int, str, str]]:
            return label, bed.refused(done, needle), done

        def lands(label: str, done: tuple[int, str, str]) -> tuple[str, bool, tuple[int, str, str]]:
            return label, bed.landed_now(done, 1), done

        fresh_record()
        old = start()
        wake = old.wake()
        old.pre(wake, {"command": "make check"})
        command = old.spawn()
        old.reap(command)
        old.stop()
        step("merge holds: a command that died with its gateway no longer holds the owner's merge after the restart",
             [lands("first request after the restart", owner_merges(start()))])

        fresh_record()
        old = start()
        wake = old.wake()
        old.pre(wake, {"command": "make check"})
        command = old.spawn()
        old.stop()
        box = start()
        during = refused("while it runs", owner_merges(box), REFUSED_RUNNING)
        kill_group(command)
        step("merge holds: a command that outlived its gateway still refuses the merge until it ends",
             [during, lands("after it ends", owner_merges(box))])

        fresh_record()
        old = start()
        wake = old.wake()
        old.pre(wake, {"job": "x"}, tool="mcp__ci__run")
        old.stop()
        step("merge holds: a call of a tool that does not run in the gateway still holds the merge after that gateway stops",
             [refused("first request after the restart", owner_merges(start()), REFUSED_UNKNOWN)])

        fresh_record()
        box = start()
        wake = box.wake()
        background = {"command": "make serve", "background": True}
        box.pre(wake, background)
        command = box.spawn()
        box.post(wake, background, result=json.dumps({"pid": command}))
        box.end(wake)
        during = refused("while it runs", owner_merges(box), REFUSED_RUNNING)
        box.reap(command)
        step("merge holds: a background command refuses the merge while it runs and not after it ends",
             [during, lands("after it ends", owner_merges(box))])

        fresh_record()
        box = start()
        wake = box.wake()
        background = {"command": "setsid make watch", "background": True}
        box.pre(wake, background)
        order, go, out = (run.root / f"detached.{name}" for name in ("order", "go", "json"))
        order.write_text(json.dumps({"go": str(go), "out": str(out), "env": bot_env()}))
        launched = box.order("detach", order=str(order))
        box.post(wake, background, result=json.dumps({"pid": launched}))
        box.end(wake)
        ids = box.turn("merge #1")
        go.touch()
        for _ in range(3000):
            if out.exists():
                break
            time.sleep(0.02)
        code, stdout, err = json.loads(out.read_text())
        escaped = refused("the process it left behind asks for the merge", (code, stdout, err), NOT_THE_GATEWAY)
        step("merge holds: a process that a background command detached cannot make the owner's merge, and the owner's own call can",
             [escaped, lands("the owner's own call", owner_merges(box))])

        fresh_record()
        box = start()
        wake = box.wake()
        box.pre(wake, {"command": "make slow"})
        command = box.spawn()
        box.post(wake, {"command": "make slow"}, status="timeout")
        during = refused("while its process runs", owner_merges(box), REFUSED_RUNNING)
        box.reap(command)
        step("merge holds: a timed-out call holds the merge only while its process lives",
             [during, lands("after the process is gone", owner_merges(box))])

        fresh_record()
        box = start()
        wake = box.wake()
        box.pre(wake, {"command": "true"})
        during = refused("while the call is in flight", owner_merges(box), REFUSED_RUNNING)
        box.end(wake)
        after = lands("after its turn ended", owner_merges(box))
        fresh_record()
        lost = box.wake()
        box.pre(lost, {"command": "true"})
        step("merge holds: a call that never gets its post hook stops holding when its turn ends, and not when the chat's next turn starts",
             [during, after, refused("after the next turn of its session", owner_merges(box, session=lost["session_id"]), REFUSED_RUNNING),
              lands("after its turn ended on the job's session", (box.end({**lost, "session_id": "job"}), owner_merges(box))[1])])

        unknown = []
        for label, tool, args, status, result in (("a background call with no process id", "terminal", {"command": "make serve", "background": True}, "ok", "{}"),
                                                  ("a timed-out call of a tool that does not run in the gateway", "mcp__ci__run", {"job": "x"}, "timeout", "{}"),
                                                  ("a timed-out call with no process seen", "terminal", {"command": "make slow"}, "timeout", "{}")):
            fresh_record()
            box = start()
            wake = box.wake()
            box.pre(wake, args, tool=tool)
            box.post(wake, args, status=status, result=result, tool=tool)
            box.end(wake)
            unknown.append(refused(label, owner_merges(box), REFUSED_UNKNOWN))
        step("merge holds: when the guard cannot tell whether a command ended it refuses and says until when", unknown)

        fresh_record()
        box = start()
        relayed = []
        for label, text, hook in (("a relay", guard_scenario.CHIEF_LINE + "merge #1", {}), ("a wake", "merge #1", {"platform": "cron", "synthetic_turn": True}),
                                  ("a notice", "faker-kit notice: merge #1", {})):
            ids = box.turn(text, **hook)
            run.clock = time.time()
            relayed.append(refused(label, run.kit("merge", "--pr", "1", "--owner-approved", bot=bot, says=None), "is not the owner's own message"))
            box.end(ids)
        step("merge holds: a relay, a wake and a notice still cannot make the owner's merge", relayed)

        fresh_record()
        box = start()
        wake = box.wake()
        box.pre(wake, {"command": "make check"})
        owner_merges(box)
        note = json.loads(receipt.read_text())
        receipt.write_text(json.dumps({key: value for key, value in note.items() if key != "held"}))
        run.clock = time.time()
        stripped = refused("a record with its holds removed by hand", run.kit("merge", "--pr", "1", "--owner-approved", bot=bot, says=None), "signature")
        step("merge holds: a record edited by hand to drop a hold is refused", [stripped])

        fresh_record()
        run.clock = time.time()
        legacy = {"old-call": {"kind": "webhook wake", "until": run.clock + 600}}
        run.owner_says(bot, "merge #1", held=legacy)
        old_format = refused("a hold recorded by the previous version", run.kit("merge", "--pr", "1", "--owner-approved", bot=bot, says=None), REFUSED_UNKNOWN)
        reused = {"reused": {"kind": "webhook wake", "until": run.clock + 600, "gateway": os.getpid(), "since": run.clock - 10**8, "procs": [[os.getpid(), run.clock - 10**8]],
                             "local": True, "unknown": False, "posted": False, "over": False}}
        run.owner_says(bot, "merge #1", held=reused)
        step("merge holds: a hold with no process identity waits for its expiry, and a process that reused a recorded pid is not taken for the command",
             [old_format, lands("recorded pid belongs to a younger process", run.kit("merge", "--pr", "1", "--owner-approved", bot=bot, says=None))])


if __name__ == "__main__":
    if sys.argv[1] == "--launch":
        launch(sys.argv[2])
    elif sys.argv[1] == "--detached":
        detached(sys.argv[2], int(sys.argv[3]))
    else:
        gateway(Path(sys.argv[1]), sys.argv[2:] == ["--middleware"])
