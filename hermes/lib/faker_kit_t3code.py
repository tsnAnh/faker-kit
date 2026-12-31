from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from faker_kit_attachments import Attachment
from faker_kit_cloud import EFFORT_LEVELS
from faker_kit_gh import Refused
from faker_kit_guard.t3code import (
    CATALOG_TOOL,
    LAUNCH_TOOL,
    LAUNCH_TTL_SECONDS,
    LIST_TTL_SECONDS,
    RECORD_KEEP_SECONDS,
    RECORD_VERSION,
    catalog_path,
    launches_dir,
    listing_digest,
    locked,
    message_digest,
    read_record,
    record_path,
    write_private,
)
from faker_kit_launch import DISPATCH_FILE, Dispatch, LaunchResult
from faker_kit_review import REVIEW_MODES, Review
from faker_kit_sign_ins import T3_SIGN_IN, day

SECTION = ".agents/dispatch.json t3code"
SETTINGS = ("project", "base_ref", "provider", "model")
IGNORED_SETTINGS = ("max_in_flight",)
PROJECT_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z")
PROJECT_UUID = re.compile(r"\A(?:mcp:)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
PROJECT_PATH = re.compile(r"\A/[^\x00-\x1f\x7f]{1,4095}\Z")
REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
SLUG = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}\Z")
UNIT_CHARS = re.compile(r"[^a-z0-9-]+")
UNIT_MAX_CHARS = 64
EFFORT_OPTION = "effort"
NO_XHIGH = tuple(level for level in EFFORT_LEVELS if level != "xhigh")
T3_MODEL_EFFORTS = {
    "claude-haiku-4-5": (), "claude-opus-4-5": NO_XHIGH, "claude-opus-4-6": NO_XHIGH, "claude-sonnet-4-6": NO_XHIGH,
}
DATE_SUFFIX = re.compile(r"-[0-9]{8}\Z")
ORIGIN_PREFIX = "origin/"
VERIFIED, MISMATCH, UNOBSERVABLE = "verified", "mismatch", "unobservable"
DEFAULT_PROVIDER = "claudeAgent"
DEFAULT_FAMILY = "sonnet"
FAMILIES = (DEFAULT_FAMILY, "opus")
RELEASE = re.compile(r"\Aclaude-(?P<family>[a-z]+)-(?P<major>[0-9]{1,3})(?:-(?P<minor>[0-9]{1,3}))?(?:-(?P<date>[0-9]{8}))?\Z")
PREVIEW_LABEL = re.compile(r"(?i)\b(preview|beta|experimental)\b")
CATALOG_STEP = f"call {CATALOG_TOOL} with no search and no environmentId, then run this launch again, or pass --model with a full claude- name"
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


@dataclass(frozen=True)
class Selection:
    instance: str
    model: str
    effort: str | None

    @property
    def name(self) -> str:
        return f"{self.instance}/{self.model}"

    @property
    def call(self) -> dict[str, object]:
        options = {"options": {EFFORT_OPTION: self.effort}} if self.effort else {}
        return {"instanceId": self.instance, "model": self.model, **options}


def unsupported(what: str, why: str) -> Refused:
    return Refused(f"{what} is not supported on T3 Code, so nothing was prepared and no other value is used: {why}")


def no_latest(instance: str, family: str, why: str) -> Refused:
    return Refused(f"cannot pick the latest {family} on T3 Code instance {shown(instance)}, so nothing was prepared and no other model or instance is used: {why}")


def latest_model(home: Path, bot: str, instance: str, family: str, now: float) -> str:
    snapshot = read_record(catalog_path(home, bot))
    at = snapshot.get("at") if snapshot else None
    providers = snapshot.get("providers") if snapshot else None
    if not isinstance(at, (int, float)) or not isinstance(providers, list) or not 0 <= now - at < LIST_TTL_SECONDS:
        raise no_latest(instance, family, f"the kit holds no T3 model catalog from the last {LIST_TTL_SECONDS // 60} minutes; {CATALOG_STEP}")
    entry = next((item for item in providers if isinstance(item, dict) and item.get("providerInstanceId") == instance), None)
    if entry is None or entry.get("driverKind") != DEFAULT_PROVIDER:
        raise no_latest(instance, family, f"the T3 model catalog holds no Claude instance of that id; {CATALOG_STEP}")
    models = entry.get("models")
    if not isinstance(models, list) or not models:
        raise no_latest(instance, family, f"the T3 model catalog lists no models for it; {CATALOG_STEP}")
    releases: list[tuple[int, int, str, str]] = []
    for item in models:
        slug = item.get("id") if isinstance(item, dict) else None
        found = RELEASE.match(slug) if isinstance(slug, str) else None
        if found and found["family"] == family and not PREVIEW_LABEL.search(str(item.get("label") or "")):
            releases.append((int(found["major"]), int(found["minor"] or 0), found["date"] or "99999999", found.string))
    if not releases:
        raise no_latest(instance, family, f"the T3 model catalog lists no stable {family} release for it; {CATALOG_STEP}")
    return max(releases)[3]


def asked_family(settings: T3Settings, model: str | None) -> str | None:
    asked = model or settings.model or DEFAULT_FAMILY
    return asked if asked in FAMILIES else None


def prepared_model(home: Path, bot: str, unit: str, instance: str, family: str, now: float) -> str | None:
    for path in launches_dir(home, bot).glob("*.json"):
        record = read_record(path)
        created = record.get("created") if record else None
        call = record.get("call") if record else None
        selection = call.get("modelSelection") if isinstance(call, dict) else None
        if (record and record.get("unit") == unit and record.get("family") == family and record.get("used") is False
                and isinstance(created, (int, float)) and 0 <= now - created < LAUNCH_TTL_SECONDS
                and isinstance(selection, dict) and selection.get("instanceId") == instance and isinstance(model := selection.get("model"), str)):
            return model
    return None


def requested_selection(settings: T3Settings, instance: str | None, model: str | None, effort: str | None, newest: Callable[[str, str], str], review: bool = False) -> Selection:
    if instance is not None and not SLUG.match(instance):
        raise unsupported("--instance", "pass the provider instance id T3 Code shows")
    family = asked_family(settings, model)
    if model is None:
        chosen_instance = instance or settings.provider or DEFAULT_PROVIDER
        chosen = newest(chosen_instance, family) if family else str(settings.model)
    else:
        if not family and not (model.startswith("claude-") and SLUG.match(model)):
            raise unsupported(f"--model {shown(model)}", "it has no verified T3 slug; pass sonnet, opus or the full claude- name from T3's model list")
        configured = settings.provider if (settings.model or "").startswith("claude-") or settings.model in FAMILIES else None
        chosen_instance = instance or configured or DEFAULT_PROVIDER
        chosen = newest(chosen_instance, family) if family else model
    claude = chosen.startswith("claude-")
    if effort is not None and (effort not in EFFORT_LEVELS or not claude):
        raise unsupported(f"--effort {shown(effort)}", f"a claude- model takes one of {', '.join(EFFORT_LEVELS)}")
    offered = T3_MODEL_EFFORTS.get(DATE_SUFFIX.sub("", chosen), EFFORT_LEVELS)
    if effort is not None and effort not in offered:
        fix = f"pass --effort as one of {', '.join(offered)}, or drop --effort" if offered else "it takes no effort, so drop --effort"
        raise unsupported(f"--effort {effort} on {chosen}", fix)
    if review and not claude:
        raise unsupported(f"a read-only review on {shown(chosen)}", "only the Claude provider's plan mode is verified; pass --model with a claude- name")
    return Selection(chosen_instance, chosen, effort)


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
        raise Refused("a T3 project id is the UUID that t3_project_list shows for the project (keep an mcp: in front); run it, take the id of the project for this repository, and map that")
    return found


URL_KEY = re.compile(r"(?i)repo|remote|origin|url")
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


def listed_repositories(entry: object, depth: int = 0) -> set[str]:
    urls: set[str] = set()
    if depth > 3 or not isinstance(entry, dict):
        return urls
    for key, value in entry.items():
        if str(key).lower() == IDENTITY_KEY:
            urls |= identity_repositories(value)
        elif isinstance(value, dict):
            urls |= listed_repositories(value, depth + 1)
        elif isinstance(value, str) and URL_KEY.search(str(key)):
            found_repo = REPO_OF_URL.search(value.strip())
            if found_repo:
                urls.add(found_repo.group(1).lower())
    return urls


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
    urls = listed_repositories(entry)
    if not urls:
        raise Refused(f"t3_project_list shows no repository URL for T3 project {project}, so the kit cannot tell it is {repo}'s: the owner maps it from their own shell")
    if repo.lower() not in urls:
        raise Refused(f"T3 project {project} is for {', '.join(sorted(urls))[:80]}, not {repo}: map the project whose repository is {repo}.")


def held_t3code(section: object, repo: str, machine_projects: Mapping[str, str]) -> tuple[object, str | None]:
    held = {**SEEDED_PROJECTS, **machine_projects}.get(repo.lower())
    if held is not None:
        return {"project": held}, None
    if isinstance(section, dict) and "project" in section:
        return section, (f"no kit-held T3 project for {repo}, so launch reads the t3code object of {DISPATCH_FILE}; "
                         "add the repository under t3code_projects in machine.yaml to stop reading the file")
    raise Refused(f"no T3 project for {repo}: call t3_project_list and take the project whose repository URL is {repo}, "
                  f"pipe that result to faker-kit t3 map {repo} <project-id> --list-stdin, then run this launch again")


def check_t3code_backend(dispatch: Dispatch, brief_name: str, signed_in_until: float | None, now: float) -> None:
    if signed_in_until is not None and signed_in_until <= now:
        raise Refused(f"launch is blocked: the bots' sign-in to T3 Code ended on {day(signed_in_until)}; the owner signs in again {T3_SIGN_IN}, then launch again")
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


def prepared_call(home: Path, bot: str, unit: str) -> dict[str, object]:
    newest: tuple[float, dict[str, object]] | None = None
    for path in launches_dir(home, bot).glob("*.json"):
        record = read_record(path)
        created = record.get("created") if record else None
        if record and record.get("unit") == unit and isinstance(created, (int, float)) and not isinstance(created, bool) and (newest is None or created > newest[0]):
            newest = (float(created), record)
    call = newest[1].get("call") if newest else None
    selection = call.get("modelSelection") if isinstance(call, dict) else None
    if not isinstance(call, dict) or not isinstance(selection, dict) or not isinstance(selection.get("model"), str):
        raise Refused(f"no prepared T3 launch of unit {unit} for this bot: nothing to compare the thread with; run faker-kit launch --brief-file for this unit first")
    return call


def option_values(options: object) -> dict[object, object]:
    if isinstance(options, dict):
        return options
    return {option.get("id"): option.get("value") for option in options if isinstance(option, dict)} if isinstance(options, list) else {}


def judged(wanted: object, seen: list[object], proven: object) -> str:
    if any(found is not None and found != wanted for found in (*seen, proven)):
        return MISMATCH
    return VERIFIED if proven is not None else UNOBSERVABLE


def verify_thread(home: Path, bot: str, unit: str, raw: bytes) -> dict[str, object]:
    call = prepared_call(home, bot, unit)
    selection = call["modelSelection"]
    assert isinstance(selection, dict)
    try:
        read = json.loads(raw[:READ_BACK_BYTES])
    except ValueError:
        raise Refused(f"the input is not the JSON that {READ_TOOL} returned: pipe that result to faker-kit session verify {unit}") from None
    thread = read["thread"] if isinstance(read, dict) and isinstance(read.get("thread"), dict) else read
    configured = thread["modelSelection"] if isinstance(thread, dict) and isinstance(thread.get("modelSelection"), dict) else {}
    if configured:
        thread = {"model": configured.get("model"), "providerInstanceId": configured.get("instanceId"), **thread}
    if not isinstance(thread, dict) or not isinstance(thread.get("model"), str):
        raise Refused(f"the thread read shows no model, so nothing proves which model runs it: treat unit {unit} as failed and tell the owner")
    listed = read.get("recentRuns") if isinstance(read, dict) else None
    runs = sorted((run for run in listed if isinstance(run, dict) and isinstance(run.get("ordinal"), int)), key=lambda run: run["ordinal"]) if isinstance(listed, list) else []
    instance, model = selection.get("instanceId"), selection["model"]
    executed = runs[-1].get("executedModel") if runs else None
    earlier = [run.get("executedModel") for run in runs]
    fields = {
        "backend": VERIFIED,
        "instance": judged(instance, [run.get("providerInstanceId") for run in runs], thread.get("providerInstanceId")),
        "model": judged(model, [thread["model"], *(run.get("model") for run in runs), *earlier], executed),
    }
    effort = option_values(selection.get("options")).get(EFFORT_OPTION)
    if effort is not None:
        found = option_values(configured.get("options", thread.get("options"))).get(EFFORT_OPTION)
        fields["effort"] = judged(effort, [], found)
    fields.update({name: judged(call[name], [], thread.get(name)) for name in REVIEW_MODES if name in call})
    wanted = f"{instance}/{model}"
    report: dict[str, object] = {"unit": unit, "requested": wanted, "model": shown(thread["model"]), "executedModel": shown(executed) if executed is not None else None, "fields": fields}
    differs = [name for name, state in fields.items() if state == MISMATCH]
    if differs:
        raise Refused(f"unit {unit} FAILED: the thread does not run what was requested ({', '.join(differs)} differ; requested {wanted}, "
                      f"model {report['model']}, executedModel {report['executedModel']}); "
                      "interrupt the thread with t3_thread_interrupt, never leave it running as if it were right, and tell the owner")
    missing = [name for name, state in fields.items() if state == UNOBSERVABLE]
    if not missing:
        return {**report, "status": VERIFIED}
    note = f"not verified: T3 shows no evidence of {', '.join(missing)}, so never report this run as exact"
    if "model" in missing:
        note += "; executedModel is not reported yet, so read the thread again after its first turn"
    return {**report, "status": "not_verified", "unverified": missing, "note": note}


def newest_for(home: Path, bot: str, unit: str, now: Callable[[], float]) -> Callable[[str, str], str]:
    return lambda instance, family: prepared_model(home, bot, unit, instance, family, now()) or latest_model(home, bot, instance, family, now())


class T3CodeLauncher:
    def __init__(self, settings: T3Settings, home: Path, bot: str, unit: str, now: Callable[[], float], instance: str | None = None, review: Review | None = None,
                 modes: Mapping[str, str] | None = None) -> None:
        self.settings, self.home, self.bot, self.unit, self.now = settings, home, bot, unit, now
        self.instance, self.review = instance, review
        self.modes = REVIEW_MODES if review is not None else modes or {}
        self.newest = newest_for(home, bot, unit, now)

    def base_ref(self) -> str:
        if self.review is None or self.review.ref is None:
            return self.settings.base_ref
        if not REF.match(self.review.ref) or ".." in self.review.ref:
            raise Refused("REVIEW-REF is not a valid branch name")
        return f"{ORIGIN_PREFIX}{self.review.ref.removeprefix(ORIGIN_PREFIX)}"

    def prepared_args(self, selection: Selection) -> dict[str, object]:
        base = self.base_ref()
        strategy: dict[str, object] = {"type": "worktree", "baseRef": base}
        if base.startswith(ORIGIN_PREFIX):
            strategy["startFromOrigin"] = True
        args: dict[str, object] = {"title": f"Unit: {self.unit}", "workspaceStrategy": strategy}
        if not self.settings.project_is_path:
            args["projectId"] = self.settings.project
        args["modelSelection"] = selection.call
        args.update(self.modes)
        return args

    def record(self, repo: str, digest: str, prepared: dict[str, object], family: str | None) -> str | None:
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
                    "used": False, "project_is_path": self.settings.project_is_path, "call": prepared, "family": family,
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
        selection = requested_selection(self.settings, self.instance, model, effort, self.newest, self.review is not None)
        prepared = self.prepared_args(selection)
        again = self.record(repo, message_digest(prompt), prepared, asked_family(self.settings, model))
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
        chosen = selection.name
        if again:
            fields["notice"] = again
        if selection.effort:
            fields["effort"] = selection.effort
        fields["model" if model or self.instance or self.settings.provider else "model_defaulted"] = chosen
        configured = f"{self.settings.provider}/{self.settings.model}"
        if (model or self.instance) and self.settings.provider and configured != chosen:
            fields["model_overrides_dispatch"] = configured
        fields["read_back"] = {
            "after": "the thread starts", "read": READ_TOOL, "then": f"pipe the result to: faker-kit session verify {self.unit}",
            "expect": chosen, "on_difference": "report the unit failed to the owner and interrupt the thread",
        }
        fields["record_thread"] = f"after the call, record the reply's threadId: faker-kit loop thread {self.unit} --state running --thread <threadId>"
        return LaunchResult(fields)
