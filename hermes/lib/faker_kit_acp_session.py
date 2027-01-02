from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import cast

import acp
from acp import schema
from faker_kit_acp import Job
from faker_kit_acp_permissions import refusal
from faker_kit_acp_publish import PublishError, publish
from faker_kit_gh import Gh, Refused
from faker_kit_reports import DONE, FAILED, ReportRefused, SessionReports, clean_note

KIT_OWNED = True

WATCH_ENV = "FAKER_KIT_ACP_WATCH_SECONDS"
WATCH_SECONDS = 60.0
HANDSHAKE_SECONDS = 90
STOP_SECONDS = 10
MESSAGE_BYTES = 50 * 1024 * 1024
LOW_PRIORITY = 10
QUOTA, SIGN_IN = -32003, -32000
STOPPED_TURNS = {"max_tokens": "it ran out of tokens", "max_turn_requests": "it reached its own limit of steps", "refusal": "it refused the work", "cancelled": "its turn was cancelled"}
Stop = Callable[[], str | None]


class SessionFailed(Exception):
    pass


def say(line: str) -> None:
    sys.stderr.write(f"{line}\n")
    sys.stderr.flush()


def reason_of(err: acp.RequestError) -> str:
    data = err.data if isinstance(err.data, dict) else {}
    detail = next((str(data[key]) for key in ("message", "details", "error") if data.get(key)), "")
    said = clean_note(f"{err} {detail}")
    if err.code == QUOTA:
        return f"the plan's limit is reached: {said}"
    return f"the agent is not signed in: {said}" if err.code == SIGN_IN else said


class UnitClient:
    def __init__(self, job: Job) -> None:
        self.job = job
        self.said = ""
        self.active = True
        self.calls: dict[str, dict[str, object]] = {}

    async def session_update(self, update: object, **_kwargs: object) -> None:
        self.active = True
        if isinstance(update, schema.AgentMessageChunk) and isinstance(update.content, schema.TextContentBlock):
            self.said += update.content.text
        elif isinstance(update, (schema.ToolCallStart, schema.ToolCallProgress)):
            self.remember(update)
            if isinstance(update, schema.ToolCallStart):
                self.said = ""

    def remember(self, call: schema.ToolCallStart | schema.ToolCallProgress | schema.ToolCallUpdate) -> dict[str, object]:
        known = self.calls.setdefault(call.tool_call_id, {})
        known.update(call.model_dump(mode="json", by_alias=True, exclude_none=True, include={"raw_input", "locations", "content", "title"}))
        return known

    async def request_permission(self, tool_call: schema.ToolCallUpdate, options: list[schema.PermissionOption], **_kwargs: object) -> schema.RequestPermissionResponse:
        self.active = True
        problem = refusal(self.remember(tool_call), self.job.tree, self.job.scratch)
        wanted = ("allow_once",) if problem is None else ("reject_once", "reject_always")
        chosen = next((option for kind in wanted for option in options if option.kind == kind), None)
        say(f"permission {'allowed' if problem is None and chosen else 'refused'}: {clean_note(str(tool_call.title or ''))}{f' ({problem})' if problem else ''}")
        outcome = schema.AllowedOutcome(option_id=chosen.option_id) if chosen else schema.DeniedOutcome()
        return schema.RequestPermissionResponse(outcome=outcome)


async def handshake(conn: acp.ClientSideConnection, job: Job) -> str:
    try:
        await conn.initialize(protocol_version=acp.PROTOCOL_VERSION, client_capabilities=schema.ClientCapabilities(),
                              client_info=schema.Implementation(name="faker-kit", version="1"))
        status = await conn.auth_status()
        accounts = [account for account in status.accounts or [] if account.active is not False]
        if status.state == "unauthenticated":
            raise SessionFailed(f"{job.agent} is not signed in on this machine; the owner signs in with its own command, then launch again")
        if not accounts or not all(account.label.startswith(job.plan) for account in accounts):
            shown = ", ".join(account.label for account in accounts) or "no account"
            raise SessionFailed(f"{job.agent} would not run on a plan sign-in but on {shown}, and the kit starts no session that could bill an API key")
        session = await conn.new_session(cwd=str(job.tree), mcp_servers=[])
    except acp.RequestError as err:
        raise SessionFailed(reason_of(err)) from err
    return str(session.session_id)


async def turn(conn: acp.ClientSideConnection, session: str, job: Job) -> str:
    try:
        ended = await conn.prompt(session_id=session, prompt=[schema.TextContentBlock(type="text", text=job.prompt)])
    except acp.RequestError as err:
        raise SessionFailed(reason_of(err)) from err
    if ended.stop_reason != "end_turn":
        raise SessionFailed(f"the agent stopped before it finished: {STOPPED_TURNS.get(ended.stop_reason, ended.stop_reason)}")
    return str(ended.stop_reason)


async def watch(client: UnitClient, reports: SessionReports, job: Job, stop: Stop) -> None:
    while True:
        await asyncio.sleep(float(os.environ.get(WATCH_ENV) or WATCH_SECONDS))
        try:
            reason = await asyncio.to_thread(stop)
        except Refused as err:
            say(f"could not check whether to stop: {err}")
            continue
        if reason:
            raise SessionFailed(reason)
        if client.active:
            client.active = False
            reports.beat(job.unit, job.nonce)


async def ended(proc: asyncio.subprocess.Process, log: Path) -> None:
    code = await proc.wait()
    lines = [line for line in log.read_text(errors="replace").splitlines() if line.strip()]
    raise SessionFailed(f"the agent's program ended with code {code}{f': {clean_note(lines[-1])}' if lines else ''}")


async def first_of(work: Coroutine[object, object, str], *guards: Coroutine[object, object, None]) -> str:
    main = asyncio.ensure_future(work)
    tasks: list[asyncio.Future[str] | asyncio.Future[None]] = [main, *(asyncio.ensure_future(guard) for guard in guards)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks[1:]:
            if task in done:
                task.result()
        try:
            return await main
        except ConnectionError:
            closed, _ = await asyncio.wait(tasks[1:], timeout=STOP_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            for task in closed:
                task.result()
            raise SessionFailed("the agent closed its connection") from None
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def stop_agent(proc: asyncio.subprocess.Process) -> None:
    for sent in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sent)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), STOP_SECONDS)


def tell_launcher(answer: dict[str, object]) -> None:
    sys.stdout.write(f"{json.dumps(answer)}\n")
    sys.stdout.flush()
    with Path(os.devnull).open("w") as quiet:
        os.dup2(quiet.fileno(), sys.stdout.fileno())


class Session:
    def __init__(self, job: Job, reports: SessionReports, gh: Gh, stop: Stop) -> None:
        self.job, self.reports, self.gh, self.stop = job, reports, gh, stop
        self.started = False

    async def converse(self) -> str:
        job, log_path = self.job, Path(self.job.folder) / "agent.log"
        with log_path.open("ab") as log:
            proc = await asyncio.create_subprocess_exec(*job.sandbox, *job.command, cwd=job.tree, env=job.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                                        start_new_session=True, limit=MESSAGE_BYTES)
        client = UnitClient(job)
        conn = acp.connect_to_agent(cast("acp.Client", client), proc.stdin, proc.stdout)
        try:
            session = await asyncio.wait_for(first_of(handshake(conn, job), ended(proc, log_path)), HANDSHAKE_SECONDS)
            tell_launcher({"ready": True})
            self.started = True
            self.reports.beat(job.unit, job.nonce)
            await first_of(turn(conn, session, job), watch(client, self.reports, job, self.stop), ended(proc, log_path))
            return client.said
        finally:
            await stop_agent(proc)
            with contextlib.suppress(ConnectionError, OSError):
                await conn.close()

    async def until_stopped(self) -> str:
        task = asyncio.ensure_future(self.converse())
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        return await task

    def fail(self, reason: str) -> int:
        note = clean_note(reason)
        say(f"failed: {note}")
        if self.started:
            with contextlib.suppress(ReportRefused):
                self.reports.record(self.job.unit, self.job.nonce, FAILED, note, summary=f"The local {self.job.agent} session failed: {note}")
        else:
            tell_launcher({"refused": note})
        return 1

    def run(self) -> int:
        os.nice(LOW_PRIORITY)
        try:
            number, words = publish(self.job, asyncio.run(self.until_stopped()), self.gh, self.stop)
        except (SessionFailed, PublishError, Refused) as err:
            return self.fail(str(err))
        except TimeoutError:
            return self.fail("the agent or git did not answer in time")
        except (OSError, subprocess.SubprocessError) as err:
            return self.fail(f"{err.__class__.__name__}: {err}")
        with contextlib.suppress(ReportRefused):
            self.reports.record(self.job.unit, self.job.nonce, DONE, f"draft pull request #{number}", summary=words.summary)
        return 0
