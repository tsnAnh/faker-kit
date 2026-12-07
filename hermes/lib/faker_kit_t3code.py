from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from faker_kit_attachments import Attachment
from faker_kit_gh import Refused
from faker_kit_guard.t3code import LAUNCH_TOOL, LAUNCH_TTL_SECONDS, RECORD_KEEP_SECONDS, RECORD_VERSION, launches_dir, listing_digest, locked, message_digest, read_record, record_path, write_private
from faker_kit_launch import DISPATCH_FILE, Dispatch, LaunchResult

SECTION = ".agents/dispatch.json t3code"
SETTINGS = ("project", "base_ref", "provider", "model")
IGNORED_SETTINGS = ("max_in_flight",)
PROJECT_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z")
PROJECT_UUID = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
PROJECT_PATH = re.compile(r"\A/[^\x00-\x1f\x7f]{1,4095}\Z")
REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
SLUG = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}\Z")
UNIT_CHARS = re.compile(r"[^a-z0-9-]+")
UNIT_MAX_CHARS = 64
ORIGIN_PREFIX = "origin/"
DEFAULT_PROVIDER = "claudeAgent"
DEFAULT_MODEL = "claude-sonnet-5-5"
MODEL_ALIASES = {DEFAULT_PROVIDER: {"sonnet": DEFAULT_MODEL, "opus": "claude-opus-5-5"}}
READ_TOOL = "mcp__t3code__t3_thread_read"
ATTACH_TOOL = "mcp__t3code__t3_thread_send_attachments"
READ_BACK_BYTES = 1_000_000
REPRINTED_NOTE = "this unit's T3 call was printed before and has not been made yet: this is the same call again, not a second launch; make it once"
REPLACED_NOTE = "this unit had an earlier T3 call that was not made; it is replaced by this one, so make only this call"
SEEDED_PROJECTS = {
    "titoniumlab/titox-mobile-sdk": "03f86665-683a-41b2-9982-f56069044a53",
}


@dataclass(frozen=True)
class T3Settings:
    project: str
    base_ref: str
    provider: str | None
    model: str | None

    @property
    def project_is_path(self) -> bool:
        return self.project.startswith("/")

    @property
    def selection(self) -> tuple[str, str]:
        return (self.provider, self.model) if self.provider and self.model else (DEFAULT_PROVIDER, DEFAULT_MODEL)


def requested_selection(settings: T3Settings, model: str | None, effort: str | None) -> tuple[tuple[str, str], list[str]]:
    notes: list[str] = []
    if effort is not None:
        notes.append(f"--effort {effort} is not passed to T3 Code, whose effort option key is not verified; the thread uses its own default effort")
    if model is None:
        return settings.selection, notes
    if model.startswith("claude-"):
        return (DEFAULT_PROVIDER, model), notes
    slug = MODEL_ALIASES[DEFAULT_PROVIDER].get(model)
    if slug is None:
        notes.append(f"--model {model} has no verified T3 slug, so the thread uses {'/'.join(settings.selection)}; pass the full model name from T3's model list to choose another")
        return settings.selection, notes
    return (DEFAULT_PROVIDER, slug), notes


def text_setting(section: dict[str, object], key: str, shape: re.Pattern[str]) -> str | None:
    value = section.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not shape.match(value) or (key == "base_ref" and ".." in value):
        raise Refused(f"{SECTION}.{key} is not a valid value")
    return value


def parse_settings(section: object, default_branch: str) -> T3Settings:
    if not isinstance(section, dict):
        raise Refused("no T3 project settings: add the repository under t3code_projects in machine.yaml")
    unknown = sorted(str(key) for key in section if key not in SETTINGS and key not in IGNORED_SETTINGS)
    if unknown:
        raise Refused(f"{SECTION} may hold only {', '.join(SETTINGS)}, not {', '.join(unknown)}")
    project = section.get("project")
    if not isinstance(project, str) or not (PROJECT_ID.match(project) or PROJECT_PATH.match(project)):
        raise Refused(f"{SECTION}.project must be a T3 project id or an absolute path on the Mac")
    provider = text_setting(section, "provider", SLUG)
    model = text_setting(section, "model", SLUG)
    if (provider is None) != (model is None):
        raise Refused(f"{SECTION}.provider and {SECTION}.model go together")
    base = text_setting(section, "base_ref", REF) or f"{ORIGIN_PREFIX}{default_branch}"
    return T3Settings(project, base, provider, model)


def mapped_project(project: str) -> str:
    found = project.lower()
    if not PROJECT_UUID.match(found):
        raise Refused("a T3 project id is the UUID that t3_project_list shows for the project; run it, take the id of the project for this repository, and map that")
    return found


URL_KEY = re.compile(r"(?i)repo|remote|origin|url")
NAME_KEYS = ("name", "title")
REPO_OF_URL = re.compile(r"(?:\A|[:/@])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?\Z")
LIST_KEYS = ("projects", "items", "result", "data")


def piped_json(raw: bytes) -> object:
    text = raw[:READ_BACK_BYTES].decode("utf-8", "replace")
    starts = [index for index in (text.find("["), text.find("{")) if index >= 0]
    for candidate in (text, text[min(starts):] if starts else ""):
        try:
            return json.JSONDecoder().raw_decode(candidate.lstrip())[0]
        except ValueError:
            continue
    raise Refused("the input is not the JSON that t3_project_list returned: pipe that result to faker-kit t3 map")


IDENTITY_KEY = "repositoryidentity"
REPO_REFERENCE = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://(?:[^/@\s]+@)?[^/\s]+/|[^/@\s]+@[^:/\s]+:|[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?", re.I)
UNWRAP_DEPTH = 3


def unwrap_projects(data: object, depth: int = 0) -> list[dict[str, object]]:
    if isinstance(data, str) and depth < UNWRAP_DEPTH:
        try:
            return unwrap_projects(json.loads(data), depth + 1)
        except ValueError:
            return []
    if isinstance(data, list):
        return [entry for entry in data if isinstance(entry, dict)]
    if isinstance(data, dict):
        for key in LIST_KEYS:
            found = unwrap_projects(data[key], depth + 1) if isinstance(data.get(key), (list, str)) else []
            if found:
                return found
        return [data] if "id" in data or "projectId" in data else []
    return []


def listed_projects(data: object) -> list[dict[str, object]]:
    return unwrap_projects(data)


def identity_repositories(identity: object, depth: int = 0) -> set[str]:
    found: set[str] = set()
    if depth > 4:
        return found
    if isinstance(identity, str):
        match = REPO_REFERENCE.fullmatch(identity.strip())
        if match:
            found.add(f"{match.group(1)}/{match.group(2)}".lower())
    elif isinstance(identity, dict):
        owner, name = identity.get("owner"), identity.get("name") or identity.get("repo")
        if isinstance(owner, str) and isinstance(name, str) and owner and name:
            found |= identity_repositories(f"{owner}/{name}", depth + 1)
        for value in identity.values():
            found |= identity_repositories(value, depth + 1)
    elif isinstance(identity, list):
        for value in identity:
            found |= identity_repositories(value, depth + 1)
    return found


def listed_repositories(entry: object, depth: int = 0) -> tuple[set[str], set[str]]:
    urls: set[str] = set()
    names: set[str] = set()
    if depth > 3 or not isinstance(entry, dict):
        return urls, names
    for key, value in entry.items():
        if str(key).lower() == IDENTITY_KEY:
            urls |= identity_repositories(value)
        elif isinstance(value, dict):
            found = listed_repositories(value, depth + 1)
            urls |= found[0]
            names |= found[1]
        elif isinstance(value, str) and str(key).lower() in NAME_KEYS:
            names.add(value.strip().lower())
        elif isinstance(value, str) and URL_KEY.search(str(key)):
            found_repo = REPO_OF_URL.search(value.strip())
            if found_repo:
                urls.add(found_repo.group(1).lower())
    return urls, names


def check_listed_project(raw: bytes, repo: str, project: str, seen: Callable[[str], bool] | None = None) -> None:
    data = piped_json(raw)
    if seen is not None and not seen(listing_digest(data)):
        raise Refused("that list is not a t3_project_list result your guard saw in the last hour: call t3_project_list again and pipe its result unchanged to faker-kit t3 map")
    projects = listed_projects(data)
    if not projects:
        raise Refused("the list holds no T3 projects: pipe the t3_project_list result unchanged to faker-kit t3 map.")
    entry = next((item for item in projects if str(item.get("id") or item.get("projectId") or "").lower() == project), None)
    if entry is None:
        raise Refused(f"T3 project {project} is not in the t3_project_list result you passed: take the id from that list")
    urls, names = listed_repositories(entry)
    want = repo.lower()
    if urls:
        if want not in urls:
            raise Refused(f"T3 project {project} is for {', '.join(sorted(urls))[:80]}, not {repo}: map the project whose repository is {repo}.")
    elif names:
        if want not in names and want.split("/")[1] not in names:
            raise Refused(f"T3 project {project} is named {', '.join(sorted(n for n in names if SLUG.match(n)))[:80] or 'something else'}, not {repo}: map the project whose repository is {repo}.")
    else:
        raise Refused(f"t3_project_list shows no repository URL or name for T3 project {project}, so the kit cannot tell it is {repo}'s: the owner maps it from their own shell")


def held_t3code(section: object, repo: str, machine_projects: Mapping[str, str]) -> tuple[object, str | None]:
    held = {**SEEDED_PROJECTS, **machine_projects}.get(repo.lower())
    if held is not None:
        return {"project": held}, None
    if isinstance(section, dict) and "project" in section:
        return section, (f"no kit-held T3 project for {repo}, so launch reads the t3code object of {DISPATCH_FILE}; "
                         "add the repository under t3code_projects in machine.yaml to stop reading the file")
    raise Refused(f"no T3 project for {repo}: call t3_project_list and take the project whose repository URL or name is {repo}, "
                  f"pipe that result to faker-kit t3 map {repo} <project-id> --list-stdin, then run this launch again")


def check_t3code_backend(dispatch: Dispatch, brief_name: str) -> None:
    try:
        parse_settings(dispatch.t3code, dispatch.default_branch)
        unit_id(brief_name)
    except Refused as err:
        raise Refused(f"launch is blocked: the t3code project does not resolve ({err}); fix the T3 project of this repository") from None


def unit_id(brief_name: str) -> str:
    stem = brief_name.removesuffix(".md")
    unit = UNIT_CHARS.sub("-", stem.lower()).strip("-")[:UNIT_MAX_CHARS].strip("-")
    if not unit:
        raise Refused("name the brief file <unit-id>.md with lowercase letters, digits, and hyphens: the unit id titles the T3 thread")
    return unit


def shown(value: object) -> str:
    return value if isinstance(value, str) and SLUG.match(value) else "not a model name"


def unused_launch(home: Path, bot: str, unit: str, now: float) -> bool:
    for path in launches_dir(home, bot).glob("*.json"):
        record = read_record(path)
        created = record.get("created") if record else None
        if (record and record.get("unit") == unit and record.get("used") is False and isinstance(created, (int, float)) and not isinstance(created, bool)
                and 0 <= now - created < LAUNCH_TTL_SECONDS):
            return True
    return False


def prepared_selection(home: Path, bot: str, unit: str) -> dict[str, object]:
    newest: tuple[float, dict[str, object]] | None = None
    for path in launches_dir(home, bot).glob("*.json"):
        record = read_record(path)
        created = record.get("created") if record else None
        if record and record.get("unit") == unit and isinstance(created, (int, float)) and not isinstance(created, bool) and (newest is None or created > newest[0]):
            newest = (float(created), record)
    call = newest[1].get("call") if newest else None
    selection = call.get("modelSelection") if isinstance(call, dict) else None
    if not isinstance(selection, dict) or not isinstance(selection.get("model"), str):
        raise Refused(f"no prepared T3 launch of unit {unit} for this bot: nothing to compare the thread with; run faker-kit launch --brief-file for this unit first")
    return selection


def verify_thread(home: Path, bot: str, unit: str, raw: bytes) -> dict[str, object]:
    selection = prepared_selection(home, bot, unit)
    try:
        thread = json.loads(raw[:READ_BACK_BYTES])
    except ValueError:
        raise Refused(f"the input is not the JSON that {READ_TOOL} returned: pipe that result to faker-kit session verify {unit}") from None
    if isinstance(thread, dict) and isinstance(thread.get("thread"), dict):
        thread = thread["thread"]
    if not isinstance(thread, dict) or not isinstance(thread.get("model"), str):
        raise Refused(f"the thread read shows no model, so nothing proves which model runs it: treat unit {unit} as failed and tell the owner")
    wanted = f"{selection.get('instanceId')}/{selection['model']}"
    executed = thread.get("executedModel")
    reported = (("model", thread["model"], selection["model"]), ("providerInstanceId", thread.get("providerInstanceId"), selection.get("instanceId")),
                ("executedModel", executed, selection["model"]))
    differs = [name for name, found, expected in reported if found is not None and found != expected]
    report: dict[str, object] = {"unit": unit, "requested": wanted, "model": shown(thread["model"]), "executedModel": shown(executed) if executed is not None else None}
    if differs:
        raise Refused(f"unit {unit} FAILED: the thread does not run the requested {wanted} ({', '.join(differs)} differ; model {report['model']}, executedModel {report['executedModel']}); "
                      "tell the owner now and interrupt the thread with t3_thread_interrupt, never leave it running as if it were right")
    if executed is None:
        return {**report, "status": "pending", "note": "executedModel is not reported yet: read the thread again after its first turn"}
    return {**report, "status": "verified"}


class T3CodeLauncher:
    def __init__(self, settings: T3Settings, home: Path, bot: str, unit: str, now: Callable[[], float]) -> None:
        self.settings, self.home, self.bot, self.unit, self.now = settings, home, bot, unit, now

    def prepared_args(self, selection: tuple[str, str]) -> dict[str, object]:
        base = self.settings.base_ref
        strategy: dict[str, object] = {"type": "worktree", "baseRef": base}
        if base.startswith(ORIGIN_PREFIX):
            strategy["startFromOrigin"] = True
        args: dict[str, object] = {"title": f"Unit: {self.unit}", "workspaceStrategy": strategy}
        if not self.settings.project_is_path:
            args["projectId"] = self.settings.project
        provider, model = selection
        args["modelSelection"] = {"instanceId": provider, "model": model}
        return args

    def record(self, repo: str, digest: str, prepared: dict[str, object]) -> str | None:
        now = self.now()
        directory = launches_dir(self.home, self.bot)
        try:
            directory.parent.mkdir(mode=0o700, exist_ok=True)
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)
            with locked(directory):
                self.prune(directory, now)
                kept, dropped = self.drop_unused(directory, now, record_path(self.home, self.bot, digest), prepared)
                if kept:
                    return REPRINTED_NOTE
                write_private(record_path(self.home, self.bot, digest), {
                    "version": RECORD_VERSION, "prompt_sha256": digest, "bot": self.bot, "repo": repo, "unit": self.unit, "created": now,
                    "used": False, "project_is_path": self.settings.project_is_path, "call": prepared,
                })
                return REPLACED_NOTE if dropped else None
        except OSError as err:
            raise Refused(f"could not record the prepared launch ({err.__class__.__name__}); nothing starts") from None

    def drop_unused(self, directory: Path, now: float, keep: Path, prepared: dict[str, object]) -> tuple[bool, int]:
        kept, dropped = False, 0
        for entry in directory.glob("*.json"):
            record = read_record(entry)
            created = record.get("created") if record else None
            if not record or record.get("unit") != self.unit or not isinstance(created, (int, float)) or isinstance(created, bool) or not 0 <= now - created < LAUNCH_TTL_SECONDS:
                continue
            if record.get("used") is not False:
                raise Refused(f"unit {self.unit} already used its prepared T3 launch {int(now - created)}s ago, so no second call was printed; "
                              f"read the thread with faker-kit session summary {self.unit}, or run the launch again once {LAUNCH_TTL_SECONDS // 60} minutes have passed")
            if entry == keep and record.get("call") == prepared:
                kept = True
            else:
                entry.unlink()
                dropped += 1
        return kept, dropped

    @staticmethod
    def prune(directory: Path, now: float) -> None:
        for entry in directory.glob("*.json"):
            try:
                if entry.stat().st_mtime < now - RECORD_KEEP_SECONDS:
                    entry.unlink()
            except OSError:
                continue

    def start(self, repo: str, prompt: str, _workdir: Path, model: str | None, effort: str | None, /, attachments: tuple[Attachment, ...] = ()) -> LaunchResult:
        selection, notes = requested_selection(self.settings, model, effort)
        prepared = self.prepared_args(selection)
        again = self.record(repo, message_digest(prompt), prepared)
        notes = [*notes, *([again] if again else [])]
        fields: dict[str, object] = {"unit": self.unit, "call": {"tool": LAUNCH_TOOL, "args": {**prepared, "message": prompt}}}
        if self.settings.project_is_path:
            fields["resolve_project"] = {
                "tool": "mcp__t3code__t3_project_list", "workspaceRoot": self.settings.project,
                "then": "add the id of the project with that workspaceRoot to call.args as projectId",
            }
        if attachments:
            fields["attach_images"] = {
                "after": "the launch call returns its threadId", "tool": ATTACH_TOOL, "args": {"threadId": "<threadId from the launch reply>", "paths": [str(item.path) for item in attachments]},
                "then": "make this call right after the thread launch call, before anything else, so the thread has the owner's reference images",
            }
        chosen = "/".join(selection)
        if notes:
            fields["notice"] = "; ".join(notes)
        if model is not None and (model.startswith("claude-") or model in MODEL_ALIASES[DEFAULT_PROVIDER]):
            fields["model"] = chosen
            if self.settings.provider and self.settings.selection != selection:
                fields["model_overrides_dispatch"] = "/".join(self.settings.selection)
        else:
            fields["model" if self.settings.provider else "model_defaulted"] = chosen
        fields["read_back"] = {
            "after": "the thread starts", "read": READ_TOOL, "then": f"pipe the result to: faker-kit session verify {self.unit}",
            "expect": chosen, "on_difference": "report the unit failed to the owner and interrupt the thread",
        }
        fields["record_thread"] = f"after the call, record the reply's threadId: faker-kit loop thread {self.unit} --state running --thread <threadId>"
        return LaunchResult(fields)
