from __future__ import annotations

import argparse
import contextlib
import json
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml

SCHEMA = "faker-kit-metrics-pi/1"
CHIEF_ROLE = "chief"
PROJECT_ROLE = "project"
OWNER_SOURCE = "desktop"
CRON_SOURCE = "cron"
OWNER_DISPLAY_KINDS = (None, "steer")
MACHINE_PREFIXES = ("[IMPORTANT", "[CONTEXT COMPACTION", "CONTEXT:")
COMPACTION_PREFIX = "[CONTEXT COMPACTION"
STEER_OPEN = re.compile(r"^\[OUT-OF-BAND USER MESSAGE[^\]]*\]\s*")
STEER_CLOSE = "[/OUT-OF-BAND USER MESSAGE]"
POLL_MAX_CHARS = 120
POLL = re.compile(
    r"xong\s+ch[ưu]a|sao\s+r[ồo]i|sao\s+roi|t[ớo]i\s+đ[âa]u|toi\s+dau|đ[ếe]n\s+đ[âa]u|done\s+yet|\bstatus\b|any\s+update|có\s+gì\s+mới|update\s+(gì|chưa)|đang\s+làm\s+gì|"
    r"\bchưa\s*\?*\s*$|xong\s+rồi\s+(chưa|ko|không)|đã\s+xong\s+chưa|làm\s+xong\s+chưa|tình\s+hình")
COMPLAINT = re.compile(
    r"k?ko\s+(làm\s+)?theo|không\s+(làm\s+)?theo|tao\s+(đã\s+)?(nói|bảo|dặn)|đã\s+(nói|bảo|dặn)|nói\s+(rồi|bao\s+nhiêu\s+lần)|sao\s+(mày|m|bot|chief)?\s*(không|ko|chưa|lại)|"
    r"chưa\s+bao\s+giờ|\bnever\b|quên|bỏ\s+sót|không\s+nhớ|\bmiss(ed|ing)?\b|thiếu|ci\s+(đỏ|red|fail)|changes?\s+requested|vẫn\s+(chưa|sai|lỗi|fail)|lại\s+(sai|lỗi|fail|đỏ)|"
    r"sai\s+(rồi|hết)|not\s+following|didn.?t\s+(do|follow)|đéo|vcl|\bvl\b|\bdm\b|đm|đ\.m|mẹ|\bngu\b|\btệ\b|chán|lười|dốt")
PART = re.compile(r"\bpart\s?#?(\d+)", re.IGNORECASE)
NUDGE = re.compile(r"\b(nudge|ping|status check|any update|checking in|follow-?up|are you still|still running|duplicate|already running)\b", re.IGNORECASE)
HANDS_ON_TOOLS = ("terminal", "device", "execute_code")
LOCAL_CHAT = re.compile(r"hermes\s+-p\s+\S+\s+chat\s+-q")
BRIEF_FILE = re.compile(r"faker-kit\s+launch[^\n;|&]*?--brief-file\s+(\S+)")
BABYSIT_JOB = "faker-kit-babysit"
BABYSIT_PROMPT = "[IMPORTANT: The user has invoked the"
BABYSIT_SKILL = '"dispatch" skill'
SILENT = "[SILENT]"
ACTING_TOOLS = frozenset({"message_agent", "send_message", "write_file", "patch", "cronjob_manage", "cronjob_create"})
ACTING_COMMAND = re.compile(
    r"faker-kit\s+(launch|merge(?![^;|&\n]*--(pending|help))|session\s+steer|loop\s+(set|close|unit|title|thread|backfill|align)|item\s+(close|resolve|reopen|set)|packet\s|handoff|andon\s+(pull|clear))"
    r"|gh\s+pr\s+(comment|merge|edit|ready|review|close|reopen)|gh\s+api\s+\S+\s+(-X|--method)\s*(POST|PUT|PATCH|DELETE)|git\s+(push|commit)")
TRIGGER = re.compile(r"cron-trigger event=\S+ route=(\S+) ")
REFIRE = re.compile(r"cron-trigger job=\S+ route=(\S+) did not complete cleanly: Job is already being fired")
LOG_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def owner_text(content: str) -> str:
    return STEER_OPEN.sub("", content).replace(STEER_CLOSE, "").strip()


def label_owner_text(text: str) -> str:
    lowered = text.lower()
    if len(lowered) <= POLL_MAX_CHARS and POLL.search(lowered):
        return "poll"
    if COMPLAINT.search(lowered):
        return "complaint"
    return "other"


def is_owner_message(source: str, display_kind: str | None, content: str) -> bool:
    return source == OWNER_SOURCE and display_kind in OWNER_DISPLAY_KINDS and not content.startswith(MACHINE_PREFIXES)


def expand_calls(raw: str) -> list[tuple[str, str, dict]]:
    out: list[tuple[str, str, dict]] = []
    for call in json.loads(raw):
        function = call["function"]
        arguments = json.loads(function.get("arguments") or "{}")
        ident = str(call.get("call_id") or call.get("id") or "")
        if function["name"] == "tool_call":
            out.extend((f"{ident}#{index}", str(sub.get("name")), sub.get("arguments") or {}) for index, sub in enumerate(arguments.get("calls", [])))
        else:
            out.append((ident, function["name"], arguments))
    return out


def readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def chief_section(db: Path, since: float, until: float, loop_file: Path) -> dict:
    with contextlib.closing(readonly(db)) as con:
        sources = {row[0]: row[1] for row in con.execute("select id, source from sessions")}
        rows = con.execute("select session_id, role, content, tool_calls, timestamp, display_kind, message_uid from messages where timestamp >= ? and timestamp < ? order by timestamp, "
                           "id", (since, until)).fetchall()
        usage = con.execute(
            "select s.id, s.source, u.api_call_count, u.input_tokens + u.cache_read_tokens + u.cache_write_tokens, u.first_seen, u.last_seen from session_model_usage u "
            "join sessions s on s.id = u.session_id where u.task = '' and s.source != ? and u.last_seen >= ? and u.first_seen < ?", (CRON_SOURCE, since, until)).fetchall()
    by_session: dict[str, list[tuple[str, str, float]]] = {}
    owner: dict[object, tuple[float, str, str]] = {}
    calls: dict[str, tuple[float, str, dict, str]] = {}
    copies: dict[str, int] = {}
    compactions: set[float] = set()
    for session, role, content, tool_calls, at, kind, uid in rows:
        text = content or ""
        by_session.setdefault(session, []).append((role, text, at))
        if role == "user" and text.startswith(COMPACTION_PREFIX):
            compactions.add(at)
        if role == "user" and is_owner_message(sources.get(session, ""), kind, text):
            owner.setdefault(uid or at, (at, session, owner_text(text)))
        if role == "assistant" and tool_calls:
            for ident, name, arguments in expand_calls(tool_calls):
                copies[ident] = copies.get(ident, 0) + 1
                calls.setdefault(ident, (at, name, arguments, sources.get(session, "")))
    messages = []
    for at, session, text in sorted(owner.values()):
        reply = next((moment for role, body, moment in by_session[session] if role == "assistant" and moment > at and body.strip()), None)
        messages.append({"at": at, "label": label_owner_text(text), "chars": len(text), "reply_after": None if reply is None else reply - at})
    delegations, local_chats = [], 0
    hands_on, hands_on_cron = dict.fromkeys(HANDS_ON_TOOLS, 0), dict.fromkeys(HANDS_ON_TOOLS, 0)
    for ident, (at, name, arguments, source) in sorted(calls.items(), key=lambda item: item[1][0]):
        if name == "message_agent":
            body = str(arguments.get("message") or "")
            parts = sorted({int(found) for found in PART.findall(body)})
            first = PART.search(body[:600])
            target = arguments.get("target") or arguments.get("agent")
            delegations.append({"at": at, "target": str(target), "parts": parts, "primary_part": int(first.group(1)) if first else None,
                                "nudge": bool(NUDGE.search(body[:400])), "copies": copies[ident]})
        if name == "terminal" and LOCAL_CHAT.search(str(arguments.get("command") or "")):
            local_chats += 1
        if name in hands_on:
            (hands_on_cron if source == CRON_SOURCE else hands_on)[name] += 1
    return {
        "owner_messages": messages, "delegations": delegations, "local_chats": local_chats, "hands_on": hands_on, "hands_on_cron": hands_on_cron,
        "usage": [{"session": s, "source": src, "calls": c, "tokens": t, "first_seen": f, "last_seen": last} for s, src, c, t, f, last in usage],
        "compactions": sorted(compactions), "parts": loop_parts(loop_file),
    }


def loop_parts(loop_file: Path) -> list[dict]:
    if not loop_file.exists():
        return []
    parts = json.loads(loop_file.read_text()).get("parts", [])
    return [{"id": p["id"], "project": p.get("project"), "bot": p.get("bot"), "state": p.get("state"), "prs": p.get("prs") or [], "added": p.get("added")} for p in parts]


def command_acts(name: str, arguments: dict) -> bool:
    if name in ACTING_TOOLS:
        return True
    return name == "terminal" and bool(ACTING_COMMAND.search(str(arguments.get("command") or "")))


def normalise_brief(path: str) -> str | None:
    cleaned = path.strip("\"'\\")
    return None if "$" in cleaned else cleaned.rsplit("/", 1)[-1]


def delivery_section(cron: Path, since: float, until: float) -> dict | None:
    if not (cron / "jobs.json").exists() or not (cron / "executions.db").exists():
        return None
    listing = json.loads((cron / "jobs.json").read_text())
    ids = [job["id"] for job in (listing["jobs"] if isinstance(listing, dict) else listing) if job.get("name") == BABYSIT_JOB]
    outcomes: dict[str, int] = {}
    first: float | None = None
    with contextlib.closing(readonly(cron / "executions.db")) as con:
        for job, claimed, outcome in con.execute("select job_id, claimed_at, delivery_outcome from executions").fetchall():
            at = datetime.fromisoformat(claimed).timestamp()
            if job in ids and since <= at < until:
                outcomes[outcome or "none"] = outcomes.get(outcome or "none", 0) + 1
                first = at if first is None else min(first, at)
    return {"outcomes": outcomes, "first_at": first}


def bot_section(db: Path, since: float, until: float) -> dict:
    runs: list[dict] = []
    with contextlib.closing(readonly(db)) as con:
        for session, started, tokens in con.execute("select id, started_at, input_tokens + cache_read_tokens + cache_write_tokens from sessions where source = ? and started_at >= ? and "
                                                    "started_at < ?", (CRON_SOURCE, since, until)).fetchall():
            messages = con.execute("select role, content, tool_calls from messages where session_id = ? order by id", (session,)).fetchall()
            if not messages or not (messages[0][1] or "").startswith(BABYSIT_PROMPT) or BABYSIT_SKILL not in (messages[0][1] or ""):
                continue
            acted = any(command_acts(name, arguments) for role, _, raw in messages if role == "assistant" and raw for _, name, arguments in expand_calls(raw))
            final = next((body.strip() for role, body, _ in reversed(messages) if role == "assistant" and (body or "").strip()), "")
            runs.append({"at": started, "acted": acted, "delivered": bool(final) and not final.startswith(SILENT), "tokens": tokens})
        seen: dict[str, dict] = {}
        for at, raw in con.execute("select timestamp, tool_calls from messages where role = 'assistant' and tool_calls like '%faker-kit launch%' and timestamp >= ? and timestamp < ? "
                                   "order by timestamp", (since, until)).fetchall():
            for ident, name, arguments in expand_calls(raw):
                found = BRIEF_FILE.search(str(arguments.get("command") or "")) if name == "terminal" else None
                if found:
                    seen.setdefault(ident, {"at": at, "brief": normalise_brief(found.group(1)), "copies": 0})["copies"] += 1
    return {"babysit_runs": runs, "launches": sorted(seen.values(), key=lambda launch: launch["at"]), "deliveries": delivery_section(db.parent / "cron", since, until)}


def stamp(line: str) -> float | None:
    found = LOG_STAMP.match(line)
    return time.mktime(time.strptime(found.group(1), "%Y-%m-%d %H:%M:%S")) if found else None


def webhook_section(logs: Path, since: float, until: float) -> dict:
    triggers: dict[str, int] = {}
    refires: dict[str, int] = {}
    first: float | None = None
    for path in sorted(logs.glob("agent.log*")):
        with path.open(errors="replace") as handle:
            for line in handle:
                if "cron-trigger" not in line:
                    continue
                at = stamp(line)
                if at is None or not since <= at < until:
                    continue
                first = at if first is None else min(first, at)
                if (found := REFIRE.search(line)):
                    refires[found.group(1)] = refires.get(found.group(1), 0) + 1
                elif (found := TRIGGER.search(line)):
                    triggers[found.group(1)] = triggers.get(found.group(1), 0) + 1
    return {"triggers": triggers, "already_firing": refires, "first_seen": first}


def machine_bots(bots_file: Path) -> dict[str, dict]:
    return (yaml.safe_load(bots_file.read_text()) or {}).get("bots", {})


def canary_bot(machine_file: Path) -> str | None:
    try:
        canary = (yaml.safe_load(machine_file.read_text()) or {}).get("canary")
    except (OSError, yaml.YAMLError, AttributeError):
        return None
    return canary.get("bot") if isinstance(canary, dict) else None


def collect(hermes_home: Path, since: float, until: float, host: str = "") -> dict:
    kit = hermes_home / "faker-kit"
    bots = machine_bots(kit / "bots.yaml")
    hidden = canary_bot(kit / "machine.yaml")
    hidden_project = (bots.get(hidden) or {}).get("project") if hidden else None
    bots = {name: bot for name, bot in bots.items() if name != hidden}
    chiefs = [name for name, bot in bots.items() if bot.get("role") == CHIEF_ROLE]
    out: dict = {"schema": SCHEMA, "host": host, "generated_at": time.time(), "window": {"since": since, "until": until}, "chief": None, "bots": {}}
    if chiefs:
        out["chief"] = {"profile": chiefs[0], **chief_section(hermes_home / "profiles" / chiefs[0] / "state.db", since, until, kit / "loop" / f"{chiefs[0]}.json")}
        out["chief"]["parts"] = [part for part in out["chief"]["parts"] if hidden_project is None or part.get("project") != hidden_project]
    for name, bot in sorted(bots.items()):
        if bot.get("role") == PROJECT_ROLE and (hermes_home / "profiles" / name / "state.db").exists():
            out["bots"][name] = {"repo": bot.get("repo"), "project": bot.get("project"), **bot_section(hermes_home / "profiles" / name / "state.db", since, until)}
    out["webhooks"] = webhook_section(hermes_home / "logs", since, until)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="faker-kit-metrics-dump")
    parser.add_argument("--home", type=Path, default=Path.home() / ".hermes")
    parser.add_argument("--since", type=float, required=True)
    parser.add_argument("--until", type=float, required=True)
    parser.add_argument("--host", default="")
    args = parser.parse_args(argv)
    json.dump(collect(args.home, args.since, args.until, args.host), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
