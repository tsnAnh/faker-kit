from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

import acp
from acp import schema

OPTIONS = [schema.PermissionOption(option_id="always", name="Always", kind="allow_always"), schema.PermissionOption(option_id="once", name="Once", kind="allow_once"),
           schema.PermissionOption(option_id="no", name="No", kind="reject_once")]
KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GH_TOKEN", "E2E_GH_STATE")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def commit(name: str, text: str) -> None:
    Path(name).write_text(text)
    git("add", name)
    git("commit", "-q", "-m", f"feat: add {name}")


def can(act: object) -> bool:
    try:
        act()
    except OSError:
        return False
    return True


class FakeAgent:
    def __init__(self, account: str) -> None:
        self.account = account
        self.client: acp.Client | None = None

    def on_connect(self, conn: acp.Client) -> None:
        self.client = conn

    async def initialize(self, protocol_version: int, **_kwargs: object) -> schema.InitializeResponse:
        return schema.InitializeResponse(protocol_version=protocol_version)

    async def auth_status(self, **_kwargs: object) -> schema.AuthStatusResponse:
        if self.account == "none":
            return schema.AuthStatusResponse(state="unauthenticated")
        return schema.AuthStatusResponse(state="authenticated", accounts=[schema.AuthAccount(label=self.account, active=True)])

    async def new_session(self, cwd: str, **_kwargs: object) -> schema.NewSessionResponse:
        os.chdir(cwd)
        return schema.NewSessionResponse(session_id="fake")

    async def say(self, text: str) -> None:
        await self.client.session_update(session_id="fake", update=schema.AgentMessageChunk(session_update="agent_message_chunk", content=schema.TextContentBlock(type="text", text=text)))

    async def ask(self, number: int, **call: object) -> str:
        answer = await self.client.request_permission(session_id="fake", options=OPTIONS, tool_call=schema.ToolCallUpdate(tool_call_id=f"call-{number}", title=f"ask {number}", **call))
        return answer.outcome.option_id if answer.outcome.outcome == "selected" else "cancelled"

    async def probe(self, outside: dict[str, str]) -> dict[str, object]:
        tree = Path.cwd()
        asks = {
            "edit inside": {"locations": [schema.ToolCallLocation(path=str(tree / "a.txt"))]},
            "command inside": {"raw_input": {"command": ["bash", "-lc", "cat a.txt | wc -l > count.txt"], "cwd": str(tree)}},
            "commit": {"raw_input": {"command": "git add -A && git commit -F - <<'EOF'\nfeat: it's done\nEOF"}},
            "credentials": {"raw_input": {"command": "cat ~/.ssh/id_ed25519"}},
            "credential file": {"raw_input": {"file_path": outside["key"]}},
            "other checkout": {"locations": [schema.ToolCallLocation(path=str(tree / ".." / ".." / "other"))]},
            "push": {"raw_input": {"command": "bash -lc 'git push origin HEAD:main'"}},
            "merge": {"raw_input": {"command": "true && gh pr merge 1 --squash"}},
            "nothing named": {},
        }
        answers = {name: await self.ask(number, **call) for number, (name, call) in enumerate(asks.items())}
        return {
            "answers": answers, "keys": [name for name in KEYS if os.environ.get(name)], "nice": os.nice(0),
            "reads key": can(lambda: Path(outside["key"]).read_text()), "reads kit": can(lambda: Path(outside["guard"]).read_text()),
            "wrote": can(lambda: Path(outside["write"]).write_text("x")), "writes own settings": can(lambda: Path(outside["settings"]).write_text("x")),
            "connects": can(lambda: socket.create_connection(("127.0.0.1", int(outside["port"])), 2).close()),
            "pushes": subprocess.run(["git", "push", outside["origin"], "HEAD:main"], capture_output=True, check=False).returncode == 0,
        }

    async def prompt(self, prompt: list[schema.TextContentBlock], **_kwargs: object) -> schema.PromptResponse:
        text = prompt[0].text
        mode = re.search(r"^FAKE: (\S+) ?(.*)$", text, re.M)
        what, rest = mode.group(1), mode.group(2)
        if what == "ship":
            commit("prompt.txt", text)
            commit("report.json", json.dumps(await self.probe(json.loads(rest))))
            await self.say("Title: feat: export the catalog\n\nVisitors export the catalog.\n\nClosing summary:\nDone: the export.\nOwner decisions: none")
        elif what == "wait":
            while not Path("go").exists():
                await self.say(".")
                await asyncio.sleep(0.2)
            commit("waited.txt", "done")
        elif what == "quiet":
            await asyncio.sleep(600)
        elif what == "limit":
            raise acp.RequestError.quota_exceeded({"message": "You have hit your usage limit, it resets at 5pm"})
        elif what == "crash":
            sys.stderr.write("fatal: the fake agent lost its mind\n")
            sys.stderr.flush()
            os._exit(3)
        elif what == "token":
            commit("token.txt", "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4")
        else:
            await self.say("I had nothing to change.")
        return schema.PromptResponse(stop_reason="end_turn")


if __name__ == "__main__":
    options = argparse.ArgumentParser()
    options.add_argument("--account", required=True)
    asyncio.run(acp.run_agent(FakeAgent(options.parse_args().account)))
