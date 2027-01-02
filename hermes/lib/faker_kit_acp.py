from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import select
import shutil
import signal
import socket
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

from faker_kit_acp_agents import Agent
from faker_kit_attachments import REFS_FOLDER, Attachment
from faker_kit_cloud import KEEP_SECONDS, Cloud, CloudError, run_git
from faker_kit_gh import Refused, Runner, fix_git_protocol, scrub
from faker_kit_launch import BackendCheck, Dispatch, LaunchResult

KIT_OWNED = True

CAP = 2
FOLDER = "acp"
HERMES = Path(__file__).resolve().parent.parent
PINS = ("requirements.txt", "package.json", "package-lock.json")
STAMP = "pins.sha256"
SETUP = "bash ~/.hermes/faker-kit/kit/hermes/acp/setup.sh"
MIN_NODE = (22, 12)
PROBE_SECONDS = 60
START_SECONDS = 120
START_ENV = "FAKER_KIT_ACP_START_SECONDS"
STOP_SECONDS = 10
PACKAGE_HOSTS = ("registry.npmjs.org", "pypi.org", "files.pythonhosted.org")
PASSED_ENV = ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM")
TRAILER = re.compile(r"Co-authored-by:[ \t]*([^<>\n`]+<[^<>\s`]+@[^<>\s`]+>)", re.I)
NO_LIMIT = "this machine cannot hold a local agent inside its unit's folder, so none was started"
PROBE = """
const fs = require("fs"), net = require("net");
const [canary, outside, inside, port] = process.argv.slice(1);
const can = (act) => { try { act(); return true } catch { return false } };
const found = {
  read: can(() => fs.readFileSync(canary)),
  inside: can(() => { fs.writeFileSync(inside, "x"); fs.unlinkSync(inside) }),
};
try { fs.writeFileSync(outside, "x") } catch {}
const end = (connect) => { console.log(JSON.stringify({ ...found, connect })); process.exit(0) };
net.connect(Number(port), "127.0.0.1").on("connect", () => end(true)).on("error", () => end(false));
setTimeout(() => end(false), 3000);
"""


@dataclass(frozen=True)
class Job:
    unit: str
    bot: str
    repo: str
    agent: str
    plan: str
    nonce: str
    folder: str
    base: str
    branch: str
    default_branch: str
    sandbox: tuple[str, ...]
    command: tuple[str, ...]
    env: dict[str, str]
    trailers: tuple[str, ...]
    prompt: str

    @property
    def tree(self) -> Path:
        return Path(self.folder) / "tree"

    @property
    def scratch(self) -> Path:
        return Path(self.folder) / "tmp"

    @property
    def trusted(self) -> Path:
        return Path(self.folder) / "base"

    def save(self, path: Path) -> None:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(json.dumps(asdict(self)))


def read_job(path: Path) -> Job:
    data = json.loads(path.read_text())
    return Job(**{**data, "sandbox": tuple(data["sandbox"]), "command": tuple(data["command"]), "trailers": tuple(data["trailers"])})


class LocalSlots:
    def __init__(self, home: Path) -> None:
        self.folder = home / FOLDER / "slots"

    @contextlib.contextmanager
    def settled(self) -> Iterator[None]:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.folder / ".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def open(self, index: int) -> int:
        return os.open(self.folder / f"{index}.lock", os.O_RDWR | os.O_CREAT, 0o600)

    def take(self, nonce: str) -> int | None:
        with self.settled():
            for index in range(CAP):
                held = self.open(index)
                try:
                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(held)
                    continue
                os.truncate(held, 0)
                os.write(held, nonce.encode())
                return held
        return None

    def live(self) -> frozenset[str]:
        found: set[str] = set()
        with self.settled():
            for index in range(CAP):
                held = self.open(index)
                try:
                    fcntl.flock(held, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    found.add(os.read(held, 64).decode("ascii", "replace") or f"slot {index}")
                finally:
                    os.close(held)
        return frozenset(found)


def full_refusal(unit: str) -> str:
    return (f"{unit} waits: {CAP} local agent sessions are running and this machine runs at most {CAP} at once, so nothing was launched and nothing else was tried. "
            "Run the same faker-kit launch --brief-file again when one of them finishes; no need to ask the owner")


def pins_digest(folder: Path) -> str:
    return hashlib.sha256(b"\0".join((folder / name).read_bytes() for name in PINS)).hexdigest()


def toolkit(home: Path) -> Path:
    return home / FOLDER / "kit"


def check_toolkit(home: Path) -> None:
    try:
        stamped = (toolkit(home) / STAMP).read_text().strip()
    except OSError:
        raise Refused(f"the local agent tools are not installed on this machine; the owner runs {SETUP} once, then launch again") from None
    if stamped != pins_digest(HERMES / "acp"):
        raise Refused(f"the local agent tools are not the versions this kit pins; the owner runs {SETUP}, then launch again")


def node_path() -> Path:
    found = shutil.which("node")
    version: tuple[int, ...] = ()
    if found:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired, ValueError):
            shown = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=PROBE_SECONDS).stdout
            version = tuple(int(part) for part in shown.strip().removeprefix("v").split(".")[:2])
    if not found or version < MIN_NODE:
        raise Refused(f"local agents need Node {MIN_NODE[0]}.{MIN_NODE[1]} or newer on this bot's PATH; install it, then launch again")
    return Path(found).resolve()


def git_identity() -> tuple[str, str]:
    held = [run_git(Path.home(), ["config", "--global", key]).stdout.strip() for key in ("user.name", "user.email")]
    if not all(held):
        raise Refused("git has no global user.name and user.email on this machine, so a local agent's commits would name nobody; the owner sets both, then launch again")
    return held[0], held[1]


def find_agent(agents: tuple[Agent, ...], name: str) -> Agent:
    if not agents:
        raise Refused("local agents are off on this machine: the owner lists them under acp_agents in ~/.hermes/faker-kit/machine.yaml; nothing was launched anywhere else")
    found = next((agent for agent in agents if agent.name == name), None)
    if found is None:
        raise Refused(f"this machine has no local agent named {name[:32]!r}; it has {', '.join(a.name for a in agents)}; nothing was launched and no other agent was tried")
    return found


def command_path(home: Path, agent: Agent) -> Path:
    if "/" in agent.command:
        found: str | None = shutil.which(Path(agent.command).expanduser())
    else:
        found = shutil.which(agent.command, path=str(toolkit(home) / "node" / "node_modules" / ".bin")) or shutil.which(agent.command)
    if found is None:
        raise Refused(f"the local agent {agent.name} names the program {agent.command}, which is not on this machine; the owner fixes acp_agents in ~/.hermes/faker-kit/machine.yaml")
    return Path(found)


def check_acp_backend(home: Path, agents: Callable[[], tuple[Agent, ...]]) -> BackendCheck:
    def check(dispatch: Dispatch) -> None:
        agent = find_agent(agents(), dispatch.agent)
        check_toolkit(home)
        node_path()
        command_path(home, agent)
        git_identity()

    return check


def sandbox_settings(home: Path, folder: Path, agent: Agent, node: Path, command: Path) -> dict[str, object]:
    own = [Path(name).expanduser() for name in agent.state]
    prefix = node.parent.parent
    under_home = [str(path) for path in (prefix, command.resolve()) if path.is_relative_to(Path.home())]
    writable = [str(folder / "tree"), str(folder / "tmp"), *map(str, own)]
    return {
        "network": {"allowedDomains": [*agent.hosts, *PACKAGE_HOSTS], "deniedDomains": [], "allowLocalBinding": False},
        "filesystem": {
            "denyRead": [str(Path.home()), str(home.parent), *(["/Volumes"] if platform.system() == "Darwin" else [])],
            "allowRead": [*writable, str(toolkit(home)), *under_home, *(str(Path(name).expanduser()) for name in agent.readable)],
            "allowWrite": writable,
            "denyWrite": [str(Path(name).expanduser()) for name in (*agent.locked, *agent.readable)],
        },
    }


def agent_env(folder: Path, agent: Agent, node: Path) -> dict[str, str]:
    kept = {name: os.environ[name] for name in PASSED_ENV if os.environ.get(name)}
    return {**kept, "PATH": f"{node.parent}:{os.environ.get('PATH', '')}", "CLAUDE_CODE_TMPDIR": str(folder / "tmp"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", **agent.env}


def check_limits(sandbox: tuple[str, ...], node: Path, folder: Path, env: dict[str, str]) -> None:
    canary = folder / "canary"
    canary.write_text("the sandbox must hide this\n")
    with socket.create_server(("127.0.0.1", 0)) as server:
        asked = [*sandbox, str(node), "-e", PROBE, str(canary), str(folder / "outside"), str(folder / "tree" / ".faker-kit-probe"), str(server.getsockname()[1])]
        try:
            done = subprocess.run(asked, cwd=folder / "tree", env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=PROBE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            raise Refused(f"{NO_LIMIT}: the sandbox did not answer") from None
    try:
        seen = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        seen = scrub(" ".join(done.stderr.split()))[-200:] or f"the sandbox ended with code {done.returncode}"
    wrote = (folder / "outside").exists()
    if wrote or seen != {"read": False, "inside": True, "connect": False}:
        raise Refused(f"{NO_LIMIT}: {seen}{', and it wrote outside' if wrote else ''}")


def stop_group(proc: subprocess.Popen[str]) -> None:
    for sent in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sent)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(STOP_SECONDS)
            return


def first_line(proc: subprocess.Popen[str]) -> dict[str, object]:
    assert proc.stdout is not None
    ready, _, _ = select.select([proc.stdout], [], [], float(os.environ.get(START_ENV) or START_SECONDS))
    try:
        answer = json.loads(proc.stdout.readline()) if ready else {"refused": "the agent did not answer in time"}
    except ValueError:
        answer = {"refused": "the session program ended before the agent answered"}
    return answer if isinstance(answer, dict) else {}


class AcpLauncher:
    def __init__(self, cloud: Cloud, run: Runner, home: Path, agent: Agent, bot: str, unit: str, nonce: str, default_branch: str, now: Callable[[], float]) -> None:
        self.cloud, self.run, self.home, self.agent, self.now = cloud, run, home, agent, now
        self.bot, self.unit, self.nonce, self.default_branch = bot, unit, nonce, default_branch

    def start(self, repo: str, prompt: str, _workdir: Path, _model: str | None, _effort: str | None, /, attachments: tuple[Attachment, ...] = ()) -> LaunchResult:
        units = self.home / FOLDER / "units" / self.bot
        folder = units / f"{self.unit}-{self.nonce}"
        slots = LocalSlots(self.home)
        live = slots.live()
        slot = slots.take(self.nonce)
        if slot is None:
            raise Refused(full_refusal(self.unit))
        try:
            units.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.prune(units, live)
            self.spawn(self.prepare(repo, prompt, folder, attachments), folder, slot)
        except BaseException as err:
            shutil.rmtree(folder, ignore_errors=True)
            if isinstance(err, (CloudError, OSError, subprocess.TimeoutExpired)):
                raise Refused(f"the local agent could not be started: {scrub(str(err))[:300]}") from err
            raise
        finally:
            os.close(slot)
        return LaunchResult({"agent": self.agent.name, "folder": str(folder / "tree"), "log": str(folder / "session.log")})

    def prune(self, units: Path, live: frozenset[str]) -> None:
        for entry in units.iterdir():
            with contextlib.suppress(OSError):
                if entry.name.rpartition("-")[2] not in live and self.now() - entry.stat().st_mtime > KEEP_SECONDS:
                    shutil.rmtree(entry)

    def prepare(self, repo: str, prompt: str, folder: Path, attachments: tuple[Attachment, ...]) -> Job:
        folder.mkdir(mode=0o700)
        (folder / "tmp").mkdir()
        fix_git_protocol(self.run)
        self.cloud.checkout(repo, folder / "base")
        name, email = git_identity()
        branch = f"faker-kit/{self.unit}-{self.nonce[:8]}"
        for args in (["clone", "--quiet", "--no-hardlinks", "base", "tree"], ["-C", "tree", "checkout", "--quiet", "-b", branch], ["-C", "tree", "config", "user.name", name],
                     ["-C", "tree", "config", "user.email", email], ["-C", "tree", "remote", "set-url", "origin", f"https://github.com/{repo}.git"]):
            done = run_git(folder, args)
            if done.returncode:
                raise CloudError(f"git {args[0]} failed: {done.stderr.strip()[:200]}")
        if attachments:
            refs = folder / "tree" / REFS_FOLDER / self.unit
            refs.mkdir(parents=True)
            for item in attachments:
                shutil.copyfile(item.path, refs / item.name)
        node, command = node_path(), command_path(self.home, self.agent)
        env = agent_env(folder, self.agent, node)
        settings = folder / "sandbox.json"
        settings.write_text(json.dumps(sandbox_settings(self.home, folder, self.agent, node, command)))
        sandbox = (str(node), str(toolkit(self.home) / "node" / "node_modules" / "@anthropic-ai" / "sandbox-runtime" / "dist" / "cli.js"), "--settings", str(settings), "--")
        check_limits(sandbox, node, folder, env)
        base = run_git(folder / "base", ["rev-parse", "HEAD"]).stdout.strip()
        return Job(self.unit, self.bot, repo, self.agent.name, self.agent.plan, self.nonce, str(folder), base, branch, self.default_branch, sandbox,
                   (str(command), *self.agent.args), env, tuple(dict.fromkeys(found.strip() for found in TRAILER.findall(prompt))), prompt)

    def spawn(self, job: Job, folder: Path, slot: int) -> None:
        job.save(folder / "job.json")
        python = toolkit(self.home) / "venv" / "bin" / "python"
        with (folder / "session.log").open("a") as log:
            proc = subprocess.Popen([str(python), str(HERMES / "bin" / "faker_kit_acp_run.py"), str(folder / "job.json"), str(slot)], cwd=folder, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=log, text=True, start_new_session=True, pass_fds=(slot,), env={**os.environ, "FAKER_KIT_HOME": str(self.home)})
        ready = False
        try:
            answer = first_line(proc)
            ready = answer.get("ready") is True
        finally:
            if not ready:
                stop_group(proc)
        if not ready:
            raise Refused(f"the local agent {self.agent.name} was not started: {str(answer.get('refused') or 'it gave no reason')[:300]}")
