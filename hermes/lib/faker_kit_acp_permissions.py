from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from pathlib import Path

KIT_OWNED = True

PATH_KEYS = ("file_path", "filePath", "path", "notebook_path", "cwd", "workdir", "grantRoot")
OUTSIDE_PROGRAMS = frozenset({"gh", "hub", "glab", "hermes", "faker-kit", "security", "osascript", "launchctl", "sudo", "su", "ssh", "scp", "sftp"})
SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
WRAPPERS = frozenset({"env", "command", "exec", "nohup", "nice", "time", "xargs"})
SEPARATORS = re.compile(r"\A[;&|()\n]+\Z")
ASSIGNMENT = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=")
HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n.*?\n[ \t]*\3(?=\s|\Z)", re.S)
SYSTEM_FOLDERS = tuple(Path(name) for name in ("/usr", "/bin", "/sbin", "/opt/homebrew", "/dev/null"))


def inside(path: str, folders: tuple[Path, ...], base: Path) -> bool:
    expanded = re.sub(r"\A(?:\$HOME|\$\{HOME\})(?=/|\Z)", "~", path)
    if expanded.startswith("~"):
        return False
    target = (base / expanded).resolve()
    return any(target.is_relative_to(folder.resolve()) for folder in folders)


def words_of(command: str) -> list[str]:
    lexer = shlex.shlex(HEREDOC.sub(r"\1", command).replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def simple_commands(command: str) -> Iterator[list[str]]:
    current: list[str] = []
    for word in [*words_of(command), ";"]:
        if not SEPARATORS.match(word):
            current.append(word)
            continue
        while current and (ASSIGNMENT.match(current[0]) or Path(current[0]).name in WRAPPERS):
            current.pop(0)
        if current:
            yield current
        current = []


def command_refusal(command: str, folders: tuple[Path, ...], base: Path) -> str | None:
    try:
        found = list(simple_commands(command))
    except ValueError:
        return "its command cannot be read"
    for words in found:
        program = Path(words[0]).name
        if program in OUTSIDE_PROGRAMS:
            return f"it runs {program}, which acts outside the unit's folder"
        if program == "git" and "push" in words[1:]:
            return "it pushes; the kit checks and pushes the unit's branch itself"
        if program in SHELLS:
            scripts = [words[i + 1] for i, word in enumerate(words[:-1]) if re.fullmatch(r"-[a-z]*c", word)]
            problem = next((p for p in (command_refusal(script, folders, base) for script in scripts) if p), None)
            if problem:
                return problem
            if scripts:
                continue
        for word in words:
            path = word.partition("=")[2] if ASSIGNMENT.match(word) or word.startswith("--") else word
            looks_outside = path.startswith(("/", "~", "$HOME", "${HOME}")) or ".." in path.split("/")
            if looks_outside and not inside(path, folders, base) and not any(Path(path).is_relative_to(folder) for folder in SYSTEM_FOLDERS):
                return f"it names {path[:80]}, outside the unit's folder"
    return None


def paths_of(call: dict[str, object]) -> list[str]:
    found: list[str] = []
    for key in ("locations", "content"):
        rows = call.get(key)
        found += [str(row["path"]) for row in rows if isinstance(row, dict) and row.get("path")] if isinstance(rows, list) else []
    raw = call.get("rawInput")
    if isinstance(raw, dict):
        found += [str(raw[key]) for key in PATH_KEYS if isinstance(raw.get(key), str) and raw[key]]
    return found


def command_of(call: dict[str, object]) -> str | None:
    raw = call.get("rawInput")
    command = raw.get("command") if isinstance(raw, dict) else None
    if isinstance(command, list):
        return shlex.join(str(part) for part in command)
    return command if isinstance(command, str) and command.strip() else None


def refusal(call: dict[str, object], tree: Path, scratch: Path) -> str | None:
    folders = (tree, scratch)
    paths, command = paths_of(call), command_of(call)
    raw = call.get("rawInput")
    asked_for_more = isinstance(raw, dict) and raw.get("additionalPermissions")
    if asked_for_more:
        return "it asks for more rights than the unit has"
    outside = next((path for path in paths if not inside(path, folders, tree)), None)
    if outside is not None:
        return f"it names {outside[:80]}, outside the unit's folder"
    if command is not None:
        raw_cwd = raw.get("cwd") if isinstance(raw, dict) else None
        return command_refusal(command, folders, Path(raw_cwd) if isinstance(raw_cwd, str) and raw_cwd else tree)
    return None if paths else "it names no file or command the kit can judge"
