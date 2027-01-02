from __future__ import annotations

import re
from dataclasses import dataclass, field

KIT_OWNED = True

NAME = re.compile(r"\A[a-z0-9][a-z0-9-]{0,31}\Z")
COMMAND = re.compile(r"\A(?:~?/)?[A-Za-z0-9_.@+-]+(?:/[A-Za-z0-9_.@+-]+)*\Z")
HOST = re.compile(r"\A(?:\*\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+\Z")
STATE = re.compile(r"\A~(?:/[A-Za-z0-9_.@+-]+)+\Z")
MAX_ARG = 300
BASE_KEYS = frozenset({"name", "command", "args"})
OWN_KEYS = frozenset({"plan", "hosts", "state"})


@dataclass(frozen=True)
class Agent:
    name: str
    command: str
    args: tuple[str, ...]
    plan: str
    hosts: tuple[str, ...]
    state: tuple[str, ...] = ()
    readable: tuple[str, ...] = ()
    locked: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)


KNOWN = {
    "codex": Agent(
        "codex", "codex-acp", (), "ChatGPT", ("chatgpt.com", "auth.openai.com"), ("~/.codex",),
        locked=tuple(f"~/.codex/{name}" for name in ("config.toml", "AGENTS.md", "AGENTS.override.md", "hooks.json", "hooks", "rules", "skills", "prompts", "plugins", "agents")),
        env={"CODEX_ACP_EXTERNAL_SANDBOX": "true", "INITIAL_AGENT_MODE": "external-sandbox", "NO_BROWSER": "1"}),
    "claude": Agent(
        "claude", "claude-agent-acp", (), "Claude", ("api.anthropic.com", "platform.claude.com", "claude.ai"), ("~/.claude",),
        readable=("~/.claude.json", "~/Library/Keychains"),
        locked=tuple(f"~/.claude/{name}" for name in ("settings.json", "settings.local.json", "CLAUDE.md", "hooks", "plugins", "skills", "agents", "commands", "rules", "workflows")),
        env={"NO_BROWSER": "1"}),
}


def strings(entry: dict[str, object], key: str, where: str, pattern: re.Pattern[str] | None) -> tuple[str, ...]:
    value = entry.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v and len(v) <= MAX_ARG and v.isprintable() for v in value):
        raise ValueError(f"{where}.{key} must be a list of short texts")
    wrong = next((v for v in value if pattern is not None and (not pattern.match(v) or ".." in v.split("/"))), None)
    if wrong is not None:
        raise ValueError(f"{where}.{key} {wrong!r} is not valid")
    return tuple(value)


def parse_agent(raw: object, where: str) -> Agent:
    if not isinstance(raw, dict):
        raise TypeError(f"{where} must be a mapping with name, command and args")
    entry = {str(key): value for key, value in raw.items()}
    name, command = entry.get("name"), entry.get("command")
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError(f"{where}.name must be a short lowercase name, such as codex")
    if not isinstance(command, str) or not COMMAND.match(command) or ".." in command.split("/"):
        raise ValueError(f"{where}.command must be a program name or an absolute path; its arguments go in args")
    known = KNOWN.get(name)
    extra = sorted(set(entry) - BASE_KEYS - (OWN_KEYS if known is None else frozenset()))
    if extra:
        raise ValueError(f"{where} takes no {', '.join(extra)}" + (f"; the kit holds them for {name}" if known is not None else ""))
    args = strings(entry, "args", where, None)
    if known is not None:
        return Agent(name, command, args, known.plan, known.hosts, known.state, known.readable, known.locked, known.env)
    plan = entry.get("plan")
    if not isinstance(plan, str) or not plan.strip():
        raise ValueError(f"{where}.plan must hold the first words of the account this agent reports when it is signed in on a plan, so that API key billing is refused")
    return Agent(name, command, args, plan.strip(), strings(entry, "hosts", where, HOST), strings(entry, "state", where, STATE))


def parse_agents(raw: object) -> tuple[Agent, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise TypeError("acp_agents must be a list of agents, each with name, command and args")
    found = tuple(parse_agent(item, f"acp_agents[{i}]") for i, item in enumerate(raw))
    if len({agent.name for agent in found}) != len(found):
        raise ValueError("acp_agents lists an agent name twice")
    return found
