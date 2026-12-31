from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from faker_kit_external_place import Place, inside, place_of, same_place

KIT_OWNED = True

CONTRACT_VERSION = 1
POLICY_FILE = "external-policy.json"
FIELD = "External"
BRIEF_LINE = re.compile(r"^EXTERNAL-JOB:[ \t]*(\S+)[ \t]*$", re.M)
PLATFORMS = ("slack", "discord")
SYSTEMS = ("macos", "windows", "linux")
OWNER_ROUTES = ("launch", "pickup", "review", "ci-repair", "followup", "steer", "retry", "verify")
TERMINAL = ("approved", "cancelled")
STATES = ("submitted", "offered", "running", "quota_exhausted", "waiting_requester", "transfer_eligible", "waiting_owner", "takeover_ready", "takeover_running",
          "awaiting_approval", "approved", "cancelled")
ACTIONS = ("submit", "offer", "accept", "event", "consent", "assess", "transfer", "takeover", "charge", "approve", "cancel", "show", "pr-gate")
EVENT_TYPES = ("progress", "head", "quota_exhausted", "final", "resume")
VERDICTS = ("ready", "waiting_requester", "transfer_eligible")
CRITERION_STATUSES = ("pass", "fail", "unknown")
SKEW_SECONDS = 60
SHA1, SHA256 = re.compile(r"[0-9a-f]{40}\Z"), re.compile(r"[0-9a-f]{64}\Z")
NAME = re.compile(r"[A-Za-z0-9_.:@/-]{1,120}\Z")
SLUG = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\Z")


class ExternalRefused(ValueError):
    pass


@dataclass(frozen=True)
class Policy:
    enabled: bool
    allow: tuple[dict, ...] = ()
    providers: tuple[str, ...] = ()
    cap: int = 0
    remainder: int = 0
    owner_checkouts: tuple[str, ...] = ()


def read_policy(home: Path) -> Policy:
    try:
        data = json.loads((home / POLICY_FILE).read_text())
    except (OSError, ValueError):
        return Policy(False)
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("enabled") is not True:
        return Policy(False)

    def count(key: str) -> int:
        value = data.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    def names(key: str) -> tuple[str, ...]:
        value = data.get(key)
        return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()

    allow = data.get("allow")
    entries = tuple(e for e in allow if isinstance(e, dict)) if isinstance(allow, list) else ()
    return Policy(True, entries, names("eligible_providers"), count("owner_cap_units"), count("max_remainder_units"), names("owner_checkouts"))


@dataclass
class Job:
    id: str
    bot: str
    platform: str
    workspace: str
    sender: str
    project: str
    repo: str
    origin_event: str
    thread: str
    base: str
    criteria_revision: int
    criteria: list[dict]
    state: str = "submitted"
    rev: int = 1
    run: int = 0
    seq: int = 0
    epoch: int = 0
    system: str = ""
    local: bool = False
    device: dict | None = None
    repo_place: dict | None = None
    worktree_place: dict | None = None
    takeover_place: dict | None = None
    accepted_at: float = 0.0
    task_digest: str = ""
    writer_hash: str = ""
    takeover_hash: str = ""
    head: str = ""
    final: dict | None = None
    approval: dict | None = None
    consent: dict | None = None
    assessed: dict | None = None
    provider: str = ""
    reserved: int = 0
    spent: int = 0
    launched: bool = False
    launch_claim: str = ""
    seen: list[str] = field(default_factory=list)

    def public(self) -> dict:
        shown = {k: v for k, v in self.__dict__.items() if k not in ("writer_hash", "takeover_hash", "launch_claim")}
        return {"contract": CONTRACT_VERSION, **shown}


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_matches(stored: str, given: str) -> bool:
    return bool(stored) and bool(given) and hmac.compare_digest(stored, digest(given))


def job_id(bot: str, platform: str, workspace: str, sender: str, origin_event: str) -> str:
    return "ext-" + hashlib.sha256("\0".join((bot, platform, workspace, sender, origin_event)).encode()).hexdigest()[:20]


class Store:
    def __init__(self, home: Path) -> None:
        self.root = home / "external"

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.root / ".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def path(self, ident: str) -> Path:
        return self.root / f"{ident}.json"

    def write(self, path: Path, data: object) -> None:
        temp = path.with_name(f".{path.name}.{os.getpid()}")
        with temp.open("w") as out:
            out.write(json.dumps(data, sort_keys=True))
            out.flush()
            os.fsync(out.fileno())
        temp.replace(path)
        fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def load(self, ident: str) -> Job:
        if not NAME.match(ident):
            raise ExternalRefused("the job id is not a valid id")
        try:
            data = json.loads(self.path(ident).read_text())
            return Job(**data)
        except FileNotFoundError:
            raise ExternalRefused(f"no external job {ident}") from None
        except (OSError, ValueError, TypeError):
            raise ExternalRefused(f"external job {ident} cannot be read, so it is treated as denied; nothing was changed") from None

    def save(self, job: Job) -> None:
        self.write(self.path(job.id), job.__dict__)

    def jobs(self) -> list[Job]:
        found = []
        for path in sorted(self.root.glob("ext-*.json")) if self.root.is_dir() else []:
            with contextlib.suppress(OSError, ValueError, TypeError):
                found.append(Job(**json.loads(path.read_text())))
        return found

    def ledger(self) -> dict[str, dict]:
        try:
            data = json.loads((self.root / "ledger.json").read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise ExternalRefused("the owner budget ledger cannot be read, so no budget is reserved; nothing was changed") from None
        if not isinstance(data, dict):
            raise ExternalRefused("the owner budget ledger is not in the expected shape; nothing was changed")
        return data

    def save_ledger(self, ledger: dict[str, dict]) -> None:
        self.write(self.root / "ledger.json", ledger)


def text(payload: Mapping, key: str, pattern: re.Pattern[str] = NAME) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not pattern.match(value):
        raise ExternalRefused(f"{key} is missing or not in the contract's form")
    return value


def count(payload: Mapping, key: str, low: int = 0, high: int = 10**9) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ExternalRefused(f"{key} must be a whole number from {low} to {high}")
    return value


def only(payload: Mapping, keys: tuple[str, ...]) -> bool:
    extra = sorted(set(payload) - set(keys))
    if extra:
        raise ExternalRefused(f"the payload has fields this action does not take: {', '.join(extra)}")
    return True


def entry_for(policy: Policy, bot: str, platform: str, workspace: str, sender: str, project: str) -> dict | None:
    for entry in policy.allow:
        projects = entry.get("projects")
        if (entry.get("bot") == bot and entry.get("platform") == platform and entry.get("workspace") == workspace and entry.get("sender") == sender
                and isinstance(projects, list) and project in projects):
            return entry
    return None


@dataclass(frozen=True)
class Caller:
    bot: str
    project: str
    repo: str


class Lifecycle:
    def __init__(self, home: Path, caller: Caller, now: float) -> None:
        self.home, self.caller, self.now = home, caller, now
        self.store = Store(home)
        self.policy = read_policy(home)

    def run(self, action: str, payload: Mapping) -> dict:
        if action not in ACTIONS:
            raise ExternalRefused(f"unknown action {action}; the contract's actions: {', '.join(ACTIONS)}")
        if not self.policy.enabled:
            raise ExternalRefused(f"external jobs are off: {POLICY_FILE} is missing, invalid or not enabled, and nothing is written; the owner enables it")
        with self.store.locked():
            return getattr(self, "do_" + action.replace("-", "_"))(payload)

    def live(self, payload: Mapping, states: tuple[str, ...], keys: tuple[str, ...], current: bool = True) -> Job:
        only(payload, ("id", "rev", *keys) if current else ("id", *keys))
        job = self.store.load(text(payload, "id"))
        self.revalidate(job)
        if current and count(payload, "rev", 1) != job.rev:
            raise ExternalRefused(f"stale write: job {job.id} is at rev {job.rev}, the write was made against rev {payload.get('rev')}; read it again with show")
        if job.state not in states:
            raise ExternalRefused(f"job {job.id} is {job.state}; this action needs {' or '.join(states)}")
        return job

    def revalidate(self, job: Job) -> None:
        if job.bot != self.caller.bot or job.project != self.caller.project or job.repo != self.caller.repo.casefold():
            raise ExternalRefused(f"job {job.id} belongs to another bot, project or repository")
        if entry_for(self.policy, job.bot, job.platform, job.workspace, job.sender, job.project) is None:
            raise ExternalRefused(f"the requester of job {job.id} is no longer on the owner's allowlist for {job.project}: access is revoked")

    def commit(self, job: Job) -> dict:
        job.rev += 1
        self.store.save(job)
        return job.public()

    def requester(self, job: Job, payload: Mapping) -> None:
        if (text(payload, "platform"), text(payload, "workspace"), text(payload, "sender")) != (job.platform, job.workspace, job.sender):
            raise ExternalRefused(f"only the requester of job {job.id} (same bot, platform, workspace and sender) can do this")

    def do_submit(self, payload: Mapping) -> dict:
        only(payload, ("platform", "workspace", "sender", "project", "repo", "origin_event", "thread", "base", "criteria_revision", "criteria"))
        platform, workspace, sender = text(payload, "platform"), text(payload, "workspace"), text(payload, "sender")
        project, repo = text(payload, "project"), text(payload, "repo", SLUG)
        if platform not in PLATFORMS:
            raise ExternalRefused(f"platform must be one of {', '.join(PLATFORMS)}; mobile and other surfaces are chat only")
        if project != self.caller.project or repo.casefold() != self.caller.repo.casefold():
            raise ExternalRefused(f"external jobs run only on this bot's shared project repo {self.caller.repo} for {self.caller.project}; no other repo, personal repo or fork")
        if entry_for(self.policy, self.caller.bot, platform, workspace, sender, project) is None:
            raise ExternalRefused("the sender is not on the owner's allowlist for this project")
        criteria = payload.get("criteria")
        if not isinstance(criteria, list) or not 1 <= len(criteria) <= 50:
            raise ExternalRefused("criteria must list 1 to 50 criteria")
        parsed = [{"id": text(c, "id"), "core": c.get("core") is True, "units": count(c, "units", 0, 1000)} for c in criteria if isinstance(c, dict) and only(c, ("id", "core", "units"))]
        if len(parsed) != len(criteria) or len({c["id"] for c in parsed}) != len(parsed):
            raise ExternalRefused("each criterion needs id, core and units, and ids must be unique")
        origin = text(payload, "origin_event")
        ident = job_id(self.caller.bot, platform, workspace, sender, origin)
        if self.store.path(ident).exists():
            raise ExternalRefused(f"replay: the origin event {origin} already made job {ident}")
        job = Job(ident, self.caller.bot, platform, workspace, sender, project, repo.casefold(), origin, text(payload, "thread"), text(payload, "base", SHA1),
                  count(payload, "criteria_revision", 1), parsed)
        self.store.save(job)
        return job.public()

    def do_offer(self, payload: Mapping) -> dict:
        job = self.live(payload, ("submitted",), ("device", "repo_path", "worktree_path"))
        device = payload.get("device")
        if not isinstance(device, dict):
            raise ExternalRefused("device must be the requester machine's grant")
        only(device, ("id", "os", "expires_at", "local"))
        system = text(device, "os")
        if system not in SYSTEMS:
            raise ExternalRefused(f"the requester machine must run {', '.join(SYSTEMS)}; mobile is chat only")
        expires = device.get("expires_at")
        if not isinstance(expires, (int, float)) or isinstance(expires, bool) or expires <= self.now:
            raise ExternalRefused("the device grant is missing an expiry or has expired")
        local = device.get("local") is True
        job.system, job.local = system, local
        job.device = {"id": text(device, "id"), "expires_at": float(expires)}
        job.repo_place = place_of(text(payload, "repo_path", re.compile(r".{1,4096}\Z", re.S)), system, local).as_json()
        job.worktree_place = place_of(text(payload, "worktree_path", re.compile(r".{1,4096}\Z", re.S)), system, local).as_json()
        repo_place, tree = Place.of_json(job.repo_place), Place.of_json(job.worktree_place)
        if repo_place is None or tree is None or (not inside(tree, repo_place) and not same_place(tree, repo_place)):
            raise ExternalRefused("the worktree must be the bound repo checkout or inside it")
        job.state = "offered"
        return self.commit(job)

    def do_accept(self, payload: Mapping) -> dict:
        job = self.live(payload, ("offered",), ("platform", "workspace", "sender", "device_id", "task_digest"))
        self.requester(job, payload)
        device = job.device or {}
        if text(payload, "device_id") != device.get("id") or float(device.get("expires_at", 0)) <= self.now:
            raise ExternalRefused("the confirmation did not come from the granted requester machine, or the grant expired")
        token = secrets.token_urlsafe(32)
        job.task_digest = text(payload, "task_digest", SHA256)
        job.state, job.run, job.seq, job.epoch, job.accepted_at, job.writer_hash = "running", 1, 0, 1, self.now, digest(token)
        return {**self.commit(job), "writer": token}

    def check_writer(self, job: Job, payload: Mapping, hash_of: str) -> None:
        if not token_matches(hash_of, text(payload, "writer")):
            raise ExternalRefused(f"fenced: that writer is not the current writer of job {job.id}")
        if count(payload, "run", 1) != job.run:
            raise ExternalRefused(f"stale writer: job {job.id} is on run {job.run}")
        if count(payload, "seq", 1) != job.seq + 1:
            raise ExternalRefused(f"stale or duplicate write: job {job.id} is at sequence {job.seq}; the next write is {job.seq + 1}")

    def do_event(self, payload: Mapping) -> dict:
        kind = payload.get("type")
        keys = ("run", "seq", "writer", "type", "head", "worktree_path", "diff_sha256", "evidence")
        job = self.live(payload, ("running", "quota_exhausted", "waiting_requester", "takeover_running"), keys, current=False)
        if kind not in EVENT_TYPES:
            raise ExternalRefused(f"type must be one of {', '.join(EVENT_TYPES)}")
        self.check_writer(job, payload, job.writer_hash)
        place = job.takeover_place if job.state == "takeover_running" else job.worktree_place
        if "worktree_path" in payload and place is not None:
            bound = Place.of_json(place)
            given = place_of(text(payload, "worktree_path", re.compile(r".{1,4096}\Z", re.S)), job.system, job.local and bound is not None and bound.ino is not None)
            if bound is None or not same_place(given, bound):
                raise ExternalRefused("wrong worktree: the write came from a path that is not the one bound to this job")
        allowed = {"running": ("progress", "head", "quota_exhausted", "final"), "waiting_requester": ("resume", "final"), "takeover_running": ("progress", "head", "final"),
                   "quota_exhausted": ()}[job.state]
        if kind not in allowed:
            raise ExternalRefused(f"job {job.id} is {job.state}; a {kind} event is not accepted now")
        if kind in ("head", "final"):
            job.head = text(payload, "head", SHA1)
        if kind == "final":
            job.final = {"head": job.head, "diff_sha256": text(payload, "diff_sha256", SHA256), "epoch": job.epoch}
            job.state = "awaiting_approval"
        elif kind == "quota_exhausted":
            self.quota(job, payload)
        elif kind == "resume":
            job.state = "running"
        job.seq += 1
        return self.commit(job)

    def quota(self, job: Job, payload: Mapping) -> None:
        proof = payload.get("evidence")
        if not isinstance(proof, dict):
            raise ExternalRefused("quota exhaustion needs the provider's evidence")
        only(proof, ("kind", "id", "observed_at"))
        seen_at = proof.get("observed_at")
        if text(proof, "kind") != "quota_exhausted" or not isinstance(seen_at, (int, float)) or isinstance(seen_at, bool):
            raise ExternalRefused("the evidence must be a quota_exhausted observation with a time")
        if not job.accepted_at <= seen_at <= self.now + SKEW_SECONDS:
            raise ExternalRefused("the evidence was not observed during this job's run")
        mark = "evidence:" + text(proof, "id")
        if mark in job.seen or any(mark in other.seen for other in self.store.jobs()):
            raise ExternalRefused("replay: that evidence was already used")
        job.seen.append(mark)
        job.state = "quota_exhausted"

    def do_consent(self, payload: Mapping) -> dict:
        job = self.live(payload, ("running", "quota_exhausted", "waiting_requester", "transfer_eligible", "waiting_owner", "takeover_ready"),
                        ("platform", "workspace", "sender", "consent_id", "scope", "granted"))
        self.requester(job, payload)
        scope = text(payload, "scope")
        if not (SHA1.match(scope) or SHA256.match(scope)) or not isinstance(payload.get("granted"), bool):
            raise ExternalRefused("scope is the exact head or patch digest the requester agrees to share, and granted is true or false")
        job.consent = {"id": text(payload, "consent_id"), "scope": scope, "granted": payload["granted"]}
        return self.commit(job)

    def consent_covers(self, job: Job, scope: str) -> bool:
        held = job.consent
        return bool(held and held["granted"] is True and held["scope"] == scope)

    def do_assess(self, payload: Mapping) -> dict:
        job = self.live(payload, ("quota_exhausted",), ("criteria_revision", "head", "patch", "results", "diff_sha256"))
        if count(payload, "criteria_revision", 1) != job.criteria_revision:
            raise ExternalRefused("the criteria revision is not the one this job was accepted with")
        patch = payload.get("patch")
        if (payload.get("head") is None) == (patch is None):
            raise ExternalRefused("assess exactly one of the head or a consented reproducible patch")
        if patch is None:
            scope = text(payload, "head", SHA1)
            if scope != job.head:
                raise ExternalRefused("the assessment must be of the exact head the writer last reported")
        else:
            if not isinstance(patch, dict):
                raise ExternalRefused("patch is {sha256, base}")
            only(patch, ("sha256", "base"))
            scope = text(patch, "sha256", SHA256)
            if text(patch, "base", SHA1) != job.base:
                raise ExternalRefused("the patch is not reproducible on this job's base")
            if not self.consent_covers(job, scope):
                raise ExternalRefused("the requester has not consented to share exactly this patch")
        results = payload.get("results")
        wanted = {c["id"]: c for c in job.criteria}
        if not isinstance(results, list):
            raise ExternalRefused("results must give every criterion a status")
        states: dict[str, str] = {}
        for row in results:
            if not isinstance(row, dict) or not only(row, ("id", "status")) or row.get("id") not in wanted or row["id"] in states or row.get("status") not in CRITERION_STATUSES:
                raise ExternalRefused(f"each result needs a known criterion id once and a status of {', '.join(CRITERION_STATUSES)}")
            states[row["id"]] = row["status"]
        if set(states) != set(wanted):
            raise ExternalRefused("results must cover exactly the job's criteria")
        short = [wanted[i] for i, s in states.items() if s != "pass"]
        remainder = sum(c["units"] for c in short)
        if not short:
            verdict = "ready"
        elif any(c["core"] for c in short) or remainder < 1 or remainder > self.policy.remainder:
            verdict = "waiting_requester"
        else:
            verdict = "transfer_eligible"
        job.assessed = {"scope": scope, "verdict": verdict, "remainder": remainder, "criteria_revision": job.criteria_revision}
        if verdict == "ready":
            job.final = {"head": scope, "diff_sha256": text(payload, "diff_sha256", SHA256), "epoch": job.epoch}
        job.state = "awaiting_approval" if verdict == "ready" else verdict
        return self.commit(job)

    def do_transfer(self, payload: Mapping) -> dict:
        job = self.live(payload, ("transfer_eligible", "waiting_owner"), ("provider",))
        assessed = job.assessed or {}
        if assessed.get("verdict") != "transfer_eligible" or assessed.get("criteria_revision") != job.criteria_revision:
            raise ExternalRefused("there is no current assessment that allows a transfer")
        provider = text(payload, "provider")
        if provider not in self.policy.providers:
            raise ExternalRefused(f"provider {provider} is not eligible for owner takeover")
        if not self.consent_covers(job, str(assessed["scope"])):
            raise ExternalRefused("the requester's sharing consent is missing, revoked or for other work")
        units = int(assessed["remainder"])
        if units > self.policy.remainder:
            raise ExternalRefused("the remainder is larger than the owner's bound; the requester keeps it")
        ledger = self.store.ledger()
        others = sum(max(int(row["reserved"]), int(row["spent"])) for key, row in ledger.items() if key != job.id)
        if self.policy.cap < 1 or others + units > self.policy.cap:
            job.state = "waiting_owner"
            return {**self.commit(job), "reserved": 0, "reason": "no enforceable owner cap" if self.policy.cap < 1 else "the owner cap is too small for this remainder"}
        spent = int(ledger.get(job.id, {}).get("spent", 0))
        ledger[job.id] = {"reserved": units, "spent": spent}
        self.store.save_ledger(ledger)
        token = secrets.token_urlsafe(32)
        job.provider, job.reserved, job.spent = provider, units, spent
        job.epoch, job.run, job.seq, job.writer_hash, job.takeover_hash, job.state = job.epoch + 1, job.run + 1, 0, "", digest(token), "takeover_ready"
        job.launched, job.launch_claim = False, ""
        return {**self.commit(job), "takeover": token}

    def do_takeover(self, payload: Mapping) -> dict:
        job = self.live(payload, ("takeover_ready",), ("token", "workdir"))
        if not self.funded(job):
            raise ExternalRefused("no enforceable owner cap holds a reservation for this takeover, so nothing starts")
        if not token_matches(job.takeover_hash, text(payload, "token")):
            raise ExternalRefused("the takeover token is wrong or was already used")
        local = job.local
        place = place_of(text(payload, "workdir", re.compile(r".{1,4096}\Z", re.S)), job.system, local)
        taken = [Place.of_json(p) for p in (job.repo_place, job.worktree_place)]
        taken += [Place(p, job.system in ("macos", "windows"), *self.ids(p)) for p in self.policy.owner_checkouts]
        taken += [Place.of_json(o.takeover_place) for o in self.store.jobs() if o.takeover_place is not None]
        if any(t is not None and (inside(place, t) or inside(t, place)) for t in taken):
            raise ExternalRefused("the takeover directory overlaps the requester's repo or worktree, an owner checkout or another takeover; it must be isolated")
        if local and (place.ino is None or any(Path(place.path).iterdir())):
            raise ExternalRefused("the takeover directory must exist and be empty")
        token = secrets.token_urlsafe(32)
        job.takeover_place, job.takeover_hash, job.writer_hash, job.state = place.as_json(), "", digest(token), "takeover_running"
        return {**self.commit(job), "writer": token}

    @staticmethod
    def ids(path: str) -> tuple[int | None, int | None]:
        try:
            found = Path(path).resolve().stat()
        except OSError:
            return None, None
        return found.st_dev, found.st_ino

    def funded(self, job: Job) -> bool:
        held = self.store.ledger().get(job.id)
        return self.policy.cap >= 1 and held is not None and int(held["reserved"]) >= job.reserved >= 1

    def do_charge(self, payload: Mapping) -> dict:
        job = self.live(payload, ("takeover_running",), ("run", "seq", "writer", "units"), current=False)
        self.check_writer(job, payload, job.writer_hash)
        units = count(payload, "units", 1, 10**6)
        ledger = self.store.ledger()
        if not self.funded(job) or job.spent + units > job.reserved:
            job.state, job.writer_hash = "waiting_owner", ""
            job.epoch += 1
            self.commit(job)
            raise ExternalRefused(f"denied: the charge goes past the {job.reserved} units reserved under the owner cap; the takeover is fenced and waits for the owner")
        job.spent += units
        ledger[job.id] = {"reserved": job.reserved, "spent": job.spent}
        self.store.save_ledger(ledger)
        job.seq += 1
        return self.commit(job)

    def do_approve(self, payload: Mapping) -> dict:
        job = self.live(payload, ("awaiting_approval",), ("platform", "workspace", "sender", "head", "diff_sha256", "epoch"))
        self.requester(job, payload)
        final = job.final
        if final is None or (text(payload, "head", SHA1), text(payload, "diff_sha256", SHA256), count(payload, "epoch", 1)) != (final["head"], final["diff_sha256"], final["epoch"]):
            raise ExternalRefused("the approval is not for the exact final diff now on record, so it is not used; the requester approves the current diff again")
        if final["epoch"] != job.epoch:
            raise ExternalRefused("the final diff is from before a takeover; approve the diff the takeover produced")
        job.approval, job.state = dict(final), "approved"
        return self.commit(job)

    def do_cancel(self, payload: Mapping) -> dict:
        job = self.live(payload, tuple(s for s in STATES if s not in TERMINAL), ())
        ledger = self.store.ledger()
        if job.id in ledger:
            ledger[job.id] = {"reserved": job.spent, "spent": job.spent}
            self.store.save_ledger(ledger)
        job.state, job.writer_hash, job.takeover_hash, job.reserved = "cancelled", "", "", job.spent
        job.epoch += 1
        return self.commit(job)

    def takeover_launch(self, ident: str, claim: bool) -> str:
        with self.store.locked():
            job = self.store.load(ident)
            if not self.policy.enabled:
                raise ExternalRefused("external jobs are off, so no takeover launches")
            self.revalidate(job)
            scope = str((job.assessed or {}).get("scope"))
            problem = (f"external job {job.id} runs only on the requester's machine and resources (now {job.state}); an owner launch needs the takeover_ready one"
                       if job.state != "takeover_ready"
                       else f"the takeover of job {job.id} already launched once; a takeover is single-use" if job.launched
                       else f"job {job.id} holds no reservation under an enforceable owner cap, so an owner launch would be unmetered" if not self.funded(job)
                       else f"the provider or the requester's sharing consent of job {job.id} is no longer valid" if job.provider not in self.policy.providers or not self.consent_covers(job, scope)
                       else None)
            if problem:
                raise ExternalRefused(problem)
            if not claim:
                return ""
            job.launched, job.launch_claim = True, secrets.token_urlsafe(12)
            self.commit(job)
            return job.launch_claim

    def do_show(self, payload: Mapping) -> dict:
        return self.live(payload, STATES, (), current=False).public()

    def do_pr_gate(self, payload: Mapping) -> dict:
        job = self.live(payload, ("approved",), (), current=False)
        if job.approval is None or job.approval != job.final or job.approval["epoch"] != job.epoch:
            raise ExternalRefused("no approval of the exact final diff is on record, so no pull request opens")
        return {"open_pr": True, "head": job.approval["head"], "diff_sha256": job.approval["diff_sha256"], "id": job.id}


def contract() -> dict:
    return {"contract": CONTRACT_VERSION, "states": list(STATES), "actions": list(ACTIONS), "event_types": list(EVENT_TYPES), "owner_routes": list(OWNER_ROUTES)}


def external_ref(fields: Mapping[str, str] | None = None, brief: str | None = None) -> str | None:
    if fields and fields.get(FIELD):
        return fields[FIELD]
    found = BRIEF_LINE.search(brief) if brief else None
    return found.group(1) if found else None


def bound_job(home: Path, ref: str | None, origin: str | None) -> Job | None:
    store = Store(home)
    if ref is not None:
        return store.load(ref)
    if origin and store.root.is_dir():
        return next((j for j in store.jobs() if origin == j.thread or origin.startswith(j.thread + ":")), None)
    return None


def owner_route_refusal(home: Path, route: str, ref: str | None = None, origin: str | None = None, caller: Caller | None = None, now: float = 0.0) -> str | None:
    try:
        job = bound_job(home, ref, origin)
    except ExternalRefused as refused:
        return f"{refused}; an external job never falls back to owner execution"
    if job is None:
        return None
    if route == "launch" and caller is not None:
        return takeover_launch_refusal(home, job.id, caller, now)
    return (f"external job {job.id} runs only on the requester's machine and resources (now {job.state}); {route} is an owner route and is refused. "
            "Only a consented, capped takeover reaches the owner: faker-kit external show --id " + job.id)


def takeover_launch_refusal(home: Path, ident: str, caller: Caller, now: float) -> str | None:
    try:
        Lifecycle(home, caller, now).takeover_launch(ident, False)
    except ExternalRefused as refused:
        return f"{refused}; an external job never falls back to unmetered owner execution"
    return None


def claim_takeover_launch(home: Path, ident: str, caller: Caller, now: float) -> str:
    try:
        return Lifecycle(home, caller, now).takeover_launch(ident, True)
    except ExternalRefused as refused:
        raise ExternalRefused(f"{refused}; an external job never falls back to unmetered owner execution") from None


def release_takeover_launch(home: Path, ident: str, caller: Caller, now: float, claim: str) -> bool:
    life = Lifecycle(home, caller, now)
    with life.store.locked():
        job = life.store.load(ident)
        if not claim or job.state != "takeover_ready" or job.launch_claim != claim:
            return False
        job.launched, job.launch_claim = False, ""
        life.commit(job)
        return True
