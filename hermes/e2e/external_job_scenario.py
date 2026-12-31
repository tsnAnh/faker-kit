from __future__ import annotations

import contextlib
import fcntl
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import BOT, PROJECT

if TYPE_CHECKING:
    from collections.abc import Iterator

    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
SENDER = {"platform": "slack", "workspace": "T1", "sender": "U1"}
OWN = "\0own"
ALLOWED = {"bot": BOT, **SENDER, "projects": [PROJECT]}
STATES = [
    "submitted",
    "offered",
    "running",
    "quota_exhausted",
    "waiting_requester",
    "transfer_eligible",
    "waiting_owner",
    "takeover_ready",
    "takeover_running",
    "awaiting_approval",
    "approved",
    "cancelled",
]
ACTIONS = ["submit", "offer", "accept", "event", "consent", "assess", "transfer", "takeover", "charge", "approve", "cancel", "show", "pr-gate"]
EVENT_TYPES = ["progress", "head", "quota_exhausted", "final", "resume"]
OWNER_ROUTES = ["launch", "pickup", "review", "ci-repair", "followup", "steer", "retry", "verify"]
BASE = "a" * 40
DIGEST = "d" * 64
CRITERIA = [{"id": "core", "core": True, "units": 3}, {"id": "small", "core": False, "units": 2}, {"id": "other", "core": False, "units": 2}]
HOLDER = "import fcntl, sys, time\nh = open(sys.argv[1], 'w')\nfcntl.flock(h, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(600)\n"


def sha(letter: str) -> str:
    return letter * 40


def results(core: str = "pass", small: str = "pass", other: str = "pass") -> list[dict]:
    return [{"id": "core", "status": core}, {"id": "small", "status": small}, {"id": "other", "status": other}]


@dataclass
class Reply:
    code: int
    out: dict | None
    err: str

    def said(self, text: str) -> bool:
        return self.code != 0 and self.out is None and text in self.err

    @property
    def state(self) -> str:
        return str((self.out or {}).get("state"))


@dataclass
class Tracked:
    view: dict
    token: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return str(self.view["id"])

    def take(self, reply: Reply) -> Reply:
        if reply.out is not None:
            self.view = {k: v for k, v in reply.out.items() if k not in ("writer", "takeover")}
            self.token = reply.out.get("writer", self.token)
            self.extra = {k: v for k, v in reply.out.items() if k in ("takeover", "reserved", "reason")}
        return reply


class Lab:
    def __init__(self, run: Run, bot: str = BOT, project: str = PROJECT, repo: str = "acme/shop") -> None:
        self.run = run
        self.bot, self.project, self.slug = bot, project, repo
        self.allowed = {"bot": bot, **SENDER, "projects": [project]}
        self.root = run.root / "requester"
        self.repo = self.root / "Repo"
        self.tree = self.repo / "wt"
        self.tree.mkdir(parents=True)
        self.store = run.team / "external"
        self.origins = 0

    def policy(self, allow: bool = True, cap: int = 10, remainder: int = 3, providers: tuple[str, ...] = ("claude",), checkouts: tuple[str, ...] = (), enabled: bool = True) -> None:
        body = {
            "version": 1,
            "enabled": enabled,
            "allow": [self.allowed] if allow else [],
            "eligible_providers": list(providers),
            "owner_cap_units": cap,
            "max_remainder_units": remainder,
            "owner_checkouts": list(checkouts),
        }
        (self.run.team / "external-policy.json").write_text(json.dumps(body))

    def call(self, action: str, payload: dict | None = None, bot: str | None = OWN, env: dict[str, str] | None = None) -> Reply:
        argv = ["external", action, *([] if payload is None else ["--payload", "-"])]
        code, out, err = self.run.kit(*argv, bot=self.bot if bot == OWN else bot, stdin=json.dumps(payload).encode() if payload is not None else None, env=env)
        return Reply(code, json.loads(out) if out.strip() else None, err)

    def disk(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(self.store.iterdir()) if p.is_file() and p.name != ".lock"} if self.store.is_dir() else {}

    def refused(self, action: str, payload: dict, text: str) -> tuple[bool, str]:
        before = self.disk()
        reply = self.call(action, payload)
        return reply.said(text) and self.disk() == before, reply.err.strip()[:160] or json.dumps(reply.out)[:160]

    def device(self, **over: object) -> dict:
        return {"id": "laptop-1", "os": "macos", "expires_at": self.run.clock + 3600, "local": True, **over}

    def submit_payload(self, origin: str | None = None, **over: object) -> dict:
        self.origins += 1
        return {
            **SENDER,
            "project": self.project,
            "repo": self.slug,
            "origin_event": origin or f"Ev{self.origins}",
            "thread": f"slack:C1:T{self.origins}",
            "base": BASE,
            "criteria_revision": 1,
            "criteria": CRITERIA,
            **over,
        }

    def must(self, reply: Reply) -> Reply:
        assert reply.code == 0 and reply.out is not None, reply.err
        return reply

    def submitted(self, origin: str | None = None, **over: object) -> Tracked:
        return Tracked(self.must(self.call("submit", self.submit_payload(origin, **over))).out or {})

    def offer(self, job: Tracked, repo: Path | None = None, tree: Path | None = None, **device: object) -> Reply:
        return job.take(self.call("offer", {"id": job.id, "rev": job.view["rev"], "device": self.device(**device), "repo_path": str(repo or self.repo), "worktree_path": str(tree or self.tree)}))

    def accept(self, job: Tracked) -> Reply:
        return job.take(self.call("accept", {"id": job.id, "rev": job.view["rev"], **SENDER, "device_id": "laptop-1", "task_digest": DIGEST}))

    def running(self, origin: str | None = None, repo: Path | None = None, tree: Path | None = None) -> Tracked:
        job = self.submitted(origin)
        self.must(self.offer(job, repo, tree))
        self.must(self.accept(job))
        return job

    def event(self, job: Tracked, kind: str, **extra: object) -> Reply:
        payload = {"id": job.id, "run": job.view["run"], "seq": job.view["seq"] + 1, "writer": job.token, "type": kind, **extra}
        return job.take(self.call("event", payload))

    def exhausted(self, job: Tracked, head: str, evidence: str, tree: Path | None = None) -> Reply:
        self.must(self.event(job, "head", head=head, worktree_path=str(tree or self.tree)))
        return self.event(job, "quota_exhausted", evidence={"kind": "quota_exhausted", "id": evidence, "observed_at": self.run.clock})

    def assess(self, job: Tracked, **over: object) -> Reply:
        payload = {"id": job.id, "rev": job.view["rev"], "criteria_revision": 1, "head": job.view["head"], "results": results(), "diff_sha256": DIGEST, **over}
        return job.take(self.call("assess", {k: v for k, v in payload.items() if v is not None}))

    def consent(self, job: Tracked, scope: str, granted: bool = True) -> Reply:
        return job.take(self.call("consent", {"id": job.id, "rev": job.view["rev"], **SENDER, "consent_id": f"c-{job.view['rev']}", "scope": scope, "granted": granted}))

    def transfer(self, job: Tracked, provider: str = "claude") -> Reply:
        return job.take(self.call("transfer", {"id": job.id, "rev": job.view["rev"], "provider": provider}))

    def takeover(self, job: Tracked, workdir: Path, token: str | None = None) -> Reply:
        return job.take(self.call("takeover", {"id": job.id, "rev": job.view["rev"], "token": token or job.extra.get("takeover", ""), "workdir": str(workdir)}))

    def eligible(self, evidence: str, repo: Path | None = None, tree: Path | None = None) -> Tracked:
        job = self.running(None, repo, tree)
        self.must(self.exhausted(job, sha("5"), evidence))
        self.must(self.assess(job, results=results(small="fail")))
        self.must(self.consent(job, sha("5")))
        return job

    def ready(self, evidence: str, repo: Path | None = None, tree: Path | None = None) -> Tracked:
        job = self.eligible(evidence, repo, tree)
        self.must(self.transfer(job))
        assert job.view["state"] == "takeover_ready", job.view
        return job

    def ledger(self) -> dict:
        path = self.store / "ledger.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def fresh_dir(self, name: str) -> Path:
        folder = self.root / name
        folder.mkdir(parents=True)
        return folder

    def process_env(self) -> dict[str, str]:
        return {**os.environ, **self.run.env(), "HERMES_HOME": str(self.run.profile)}

    def spawn(self, action: str, payload: dict) -> subprocess.Popen[str]:
        proc = subprocess.Popen(
            [sys.executable, str(HERMES / "bin" / "faker_kit.py"), "external", action, "--payload", "-"],
            env=self.process_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload))
        proc.stdin.close()
        proc.stdin = None
        return proc

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.store.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.store / ".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def race(self, calls: list[tuple[str, dict]]) -> list[Reply]:
        with self.locked():
            procs = [self.spawn(action, payload) for action, payload in calls]
            time.sleep(2.5)
        replies = []
        for proc in procs:
            out, err = proc.communicate(timeout=90)
            replies.append(Reply(proc.returncode, json.loads(out) if out.strip() else None, err))
        return replies


def lifecycle_steps(run: Run, lab: Lab) -> None:
    contract = lab.call("contract", bot=None)
    shown = contract.out or {}
    run.step(
        "external contract: prints version 1 with every state, action, event type and owner route, to the owner's shell and to a project bot, with the policy file missing",
        contract.code == 0
        and shown == {"contract": 1, "states": STATES, "actions": ACTIONS, "event_types": EVENT_TYPES, "owner_routes": OWNER_ROUTES}
        and lab.call("contract").out == shown
        and not (run.team / "external-policy.json").exists(),
        json.dumps(shown)[:200],
    )

    page = (HERMES.parent / "docs" / "reference" / "external-job-contract.md").read_text()
    names = [*shown.get("states", []), *shown.get("actions", []), *shown.get("event_types", []), *shown.get("owner_routes", [])]
    run.step(
        "external contract page: states the printed version and names every state, action, event type and owner route",
        f"Contract version: {shown.get('contract')}\n" in page and bool(names) and all(f"`{name}`" in page for name in names),
        ", ".join(name for name in names if f"`{name}`" not in page),
    )

    def lock_down(body: str | None) -> bool:
        path = run.team / "external-policy.json"
        if body is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(body)
        replies = {action: lab.call(action, {}) for action in ACTIONS}
        return all(r.said("external jobs are off") for r in replies.values()) and not lab.store.exists()

    off = {
        "no policy file": None,
        "enabled false": json.dumps({"version": 1, "enabled": False, "allow": [ALLOWED]}),
        "enabled as text": json.dumps({"version": 1, "enabled": "yes", "allow": [ALLOWED]}),
        "wrong version": json.dumps({"version": 2, "enabled": True, "allow": [ALLOWED]}),
        "not json": "{nope",
        "a list": "[]",
    }
    outcomes = {name: lock_down(body) for name, body in off.items()}
    run.step(
        "external policy off: with no policy file, enabled false or as text, another version, bad JSON or a list, every one of the 13 actions is refused and nothing is written under external/",
        all(outcomes.values()),
        json.dumps(outcomes),
    )
    lab.policy()
    owner = lab.call("submit", lab.submit_payload(), bot=None)
    run.step(
        "external caller: the owner's own shell is refused a lifecycle action, and a refused call writes nothing",
        owner.said("runs in a project bot's chat or job") and not lab.store.exists(),
        owner.err.strip(),
    )

    first = lab.submitted("Happy")
    early = lab.call("pr-gate", {"id": first.id})
    run.step(
        "external submit: a sender on the allowlist makes one job in state submitted at rev 1 with a stable id, and the pull request gate refuses it before any approval",
        first.view["state"] == "submitted" and first.view["rev"] == 1 and first.id.startswith("ext-") and early.said("needs approved") and first.view["contract"] == 1,
        json.dumps(first.view)[:200] + early.err.strip(),
    )
    lab.must(lab.offer(first))
    accepted = lab.accept(first)
    on_disk = "".join(v.decode() for v in lab.disk().values())
    shown_job = lab.call("show", {"id": first.id}).out or {}
    run.step(
        "external accept: the requester's confirmation starts run 1 epoch 1, hands out the writer token once, and neither the token nor a hash of it appears in show; the disk keeps only a digest",
        accepted.state == "running"
        and len(first.token) > 30
        and first.token not in on_disk
        and "writer_hash" not in shown_job
        and "writer" not in shown_job
        and shown_job["state"] == "running"
        and shown_job["epoch"] == 1
        and shown_job["run"] == 1,
        json.dumps(shown_job)[:240],
    )
    headed = lab.event(first, "head", head=sha("1"), worktree_path=str(lab.tree))
    exhausted = lab.event(first, "quota_exhausted", evidence={"kind": "quota_exhausted", "id": "q-happy", "observed_at": run.clock})
    run.step(
        "external events: the writer reports its head, then provider quota exhaustion with evidence made during the run, and the job moves to quota_exhausted at sequence 2",
        headed.state == "running" and headed.out["head"] == sha("1") and exhausted.state == "quota_exhausted" and first.view["seq"] == 2,
        json.dumps(first.view)[:200],
    )
    ready = lab.assess(first, head=sha("1"))
    run.step(
        "external assess: every criterion passing makes the job awaiting_approval with the final head, diff and epoch recorded",
        ready.state == "awaiting_approval" and first.view["final"] == {"head": sha("1"), "diff_sha256": DIGEST, "epoch": 1} and first.view["assessed"]["verdict"] == "ready",
        json.dumps(first.view["final"]),
    )
    wrong_diff = lab.refused("approve", {"id": first.id, "rev": first.view["rev"], **SENDER, "head": sha("1"), "diff_sha256": "e" * 64, "epoch": 1}, "not for the exact final diff")
    wrong_head = lab.refused("approve", {"id": first.id, "rev": first.view["rev"], **SENDER, "head": sha("2"), "diff_sha256": DIGEST, "epoch": 1}, "not for the exact final diff")
    stranger = lab.refused(
        "approve", {"id": first.id, "rev": first.view["rev"], "platform": "slack", "workspace": "T1", "sender": "U9", "head": sha("1"), "diff_sha256": DIGEST, "epoch": 1}, "only the requester"
    )
    gate_early = lab.refused("pr-gate", {"id": first.id}, "needs approved")
    run.step(
        "external approve: an approval of another diff, another head or by another sender is refused and changes nothing, and the pull request gate stays shut",
        wrong_diff[0] and wrong_head[0] and stranger[0] and gate_early[0],
        json.dumps([wrong_diff[1], wrong_head[1], stranger[1], gate_early[1]]),
    )
    approved = lab.call("approve", {"id": first.id, "rev": first.view["rev"], **SENDER, "head": sha("1"), "diff_sha256": DIGEST, "epoch": 1})
    gate = lab.call("pr-gate", {"id": first.id})
    run.step(
        "external pr-gate: the requester's approval of the exact final diff opens the gate with that head and diff, and a cancelled or unapproved job never does",
        approved.state == "approved" and gate.out == {"open_pr": True, "head": sha("1"), "diff_sha256": DIGEST, "id": first.id},
        json.dumps(gate.out),
    )


def reject_steps(run: Run, lab: Lab) -> None:
    submitted = lab.submitted("Rejects")
    stale = lab.refused("offer", {"id": submitted.id, "rev": 7, "device": lab.device(), "repo_path": str(lab.repo), "worktree_path": str(lab.tree)}, "stale write")
    zero = lab.refused("offer", {"id": submitted.id, "rev": 0, "device": lab.device(), "repo_path": str(lab.repo), "worktree_path": str(lab.tree)}, "rev must be a whole number")
    run.step("external reject: a write made against a stale or impossible revision is refused naming the revision and changes nothing", stale[0] and zero[0], json.dumps([stale[1], zero[1]]))
    replay = lab.refused("submit", lab.submit_payload("Rejects"), "replay: the origin event Rejects already made job")
    run.step("external reject: the same origin event submitted again is refused as a replay and makes no second job", replay[0] and len(list(lab.store.glob("ext-*.json"))) == 2, replay[1])

    job = lab.running("Writers")
    lab.must(lab.event(job, "progress"))
    again = {"id": job.id, "run": 1, "seq": 1, "writer": job.token, "type": "progress"}
    ahead = {**again, "seq": 5}
    other_run = {**again, "seq": 2, "run": 2}
    forged = {**again, "seq": 2, "writer": "x" * 43}
    results_ = [
        lab.refused("event", again, "stale or duplicate write"),
        lab.refused("event", ahead, "stale or duplicate write"),
        lab.refused("event", other_run, "stale writer"),
        lab.refused("event", forged, "fenced: that writer is not the current writer"),
        lab.refused("event", {**again, "seq": 2, "type": "final"}, "head is missing"),
        lab.refused("event", {**again, "seq": 2, "type": "resume"}, "a resume event is not accepted now"),
    ]
    run.step(
        "external reject: a duplicate or old sequence, one that skips ahead, another run, a forged writer, an incomplete final and a resume of a running job are each refused and change nothing",
        all(ok for ok, _ in results_),
        json.dumps([text for _, text in results_])[:300],
    )

    flagged = lab.refused("submit", {**lab.submit_payload(), "owner_cap": 99}, "fields this action does not take: owner_cap")
    event_flag = lab.refused("event", {**again, "seq": 2, "extra": 1}, "fields this action does not take: extra")
    assess_writer = lab.refused(
        "assess", {"id": job.id, "rev": job.view["rev"], "writer": job.token, "criteria_revision": 1, "head": sha("1"), "results": results()}, "fields this action does not take: writer"
    )
    run.step(
        "external reject: an unknown field is refused on submit, event and assess, the writer's token is not an assess field, and nothing changes",
        flagged[0] and event_flag[0] and assess_writer[0],
        json.dumps([flagged[1], event_flag[1], assess_writer[1]]),
    )

    elsewhere = [
        lab.refused("submit", lab.submit_payload(repo="acme/other"), "no other repo, personal repo or fork"),
        lab.refused("submit", lab.submit_payload(repo="stranger/shop"), "no other repo, personal repo or fork"),
        lab.refused("submit", lab.submit_payload(project="crm"), "no other repo, personal repo or fork"),
        lab.refused("submit", lab.submit_payload(repo="not a slug"), "repo is missing or not in the contract's form"),
    ]
    run.step(
        "external reject: another repository, a fork of it, another project and a malformed repository are refused and make no job",
        all(ok for ok, _ in elsewhere),
        json.dumps([t for _, t in elsewhere])[:300],
    )
    outsider = lab.refused("submit", lab.submit_payload(sender="U9"), "not on the owner's allowlist")
    other_workspace = lab.refused("submit", lab.submit_payload(workspace="T2"), "not on the owner's allowlist")
    mobile = lab.refused("submit", lab.submit_payload(platform="ios"), "mobile and other surfaces are chat only")
    phone = lab.submitted("Phone")
    os_refusals = [
        lab.refused("offer", {"id": phone.id, "rev": 1, "device": lab.device(os=name), "repo_path": str(lab.repo), "worktree_path": str(lab.tree)}, "mobile is chat only")
        for name in ("ios", "android")
    ]
    run.step(
        "external reject: a sender or workspace off the allowlist, a mobile chat platform and an iOS or Android machine are refused",
        outsider[0] and other_workspace[0] and mobile[0] and all(ok for ok, _ in os_refusals),
        json.dumps([outsider[1], mobile[1], os_refusals[0][1]]),
    )
    expired = lab.refused("offer", {"id": phone.id, "rev": 1, "device": lab.device(expires_at=run.clock - 1), "repo_path": str(lab.repo), "worktree_path": str(lab.tree)}, "has expired")
    never = lab.refused("offer", {"id": phone.id, "rev": 1, "device": lab.device(expires_at=float("inf")), "repo_path": str(lab.repo), "worktree_path": str(lab.tree)}, "not valid JSON")
    lab.must(lab.offer(phone, expires_at=run.clock + 100))
    run.clock += 200
    late = lab.refused("accept", {"id": phone.id, "rev": phone.view["rev"], **SENDER, "device_id": "laptop-1", "task_digest": DIGEST}, "the grant expired")
    other_device = lab.refused("accept", {"id": phone.id, "rev": phone.view["rev"], **SENDER, "device_id": "laptop-2", "task_digest": DIGEST}, "did not come from the granted requester machine")
    run.step(
        "external reject: an expired device grant, one that expires between offer and accept, and a confirmation from another machine are refused; a grant without a finite expiry never gets in",
        expired[0] and late[0] and other_device[0] and never[0],
        json.dumps([expired[1], late[1], other_device[1], never[1]]),
    )
    run.clock = time.time()

    mate = lab.running("Evidence")
    first_proof = lab.running("Evidence-1")
    lab.must(lab.exhausted(first_proof, sha("4"), "q-reused"))
    reuse = lab.refused(
        "event",
        {"id": mate.id, "run": 1, "seq": 1, "writer": mate.token, "type": "quota_exhausted", "evidence": {"kind": "quota_exhausted", "id": "q-reused", "observed_at": run.clock}},
        "replay: that evidence was already used",
    )
    old = lab.refused(
        "event",
        {"id": mate.id, "run": 1, "seq": 1, "writer": mate.token, "type": "quota_exhausted", "evidence": {"kind": "quota_exhausted", "id": "q-old", "observed_at": run.clock - 100000}},
        "not observed during this job's run",
    )
    bare = lab.refused("event", {"id": mate.id, "run": 1, "seq": 1, "writer": mate.token, "type": "quota_exhausted"}, "needs the provider's evidence")
    run.step(
        "external reject: quota evidence another job already used, evidence from before the run and an exhaustion with no evidence are refused",
        reuse[0] and old[0] and bare[0],
        json.dumps([reuse[1], old[1], bare[1]]),
    )

    live = lab.running("Revoked")
    lab.policy(allow=False)
    revoked = [
        lab.call("event", {"id": live.id, "run": 1, "seq": 1, "writer": live.token, "type": "progress"}),
        lab.call("show", {"id": live.id}),
        lab.call("submit", lab.submit_payload()),
        lab.call("approve", {"id": live.id, "rev": live.view["rev"], **SENDER, "head": sha("1"), "diff_sha256": DIGEST, "epoch": 1}),
    ]
    run.step(
        "external revoked: with the allowlist entry removed from the policy, the next write, read, submit and approve are all denied, even for a job with a valid writer",
        all(r.said("access is revoked") or r.said("not on the owner's allowlist") for r in revoked),
        json.dumps([r.err.strip()[:80] for r in revoked]),
    )
    lab.policy()
    back = lab.call("event", {"id": live.id, "run": 1, "seq": 1, "writer": live.token, "type": "progress"})
    run.step(
        "external revoked: the same job writes again once the owner lists the sender again, so the denial came from the policy and not from the job",
        back.state == "running" and back.out["seq"] == 1,
        back.err,
    )


def assess_steps(run: Run, lab: Lab) -> None:
    job = lab.running("Early")
    too_early = lab.refused("assess", {"id": job.id, "rev": job.view["rev"], "criteria_revision": 1, "head": sha("1"), "results": results(), "diff_sha256": DIGEST}, "needs quota_exhausted")
    run.step("external assess: a job still running is not assessed, only one whose writer reported quota exhaustion is", too_early[0], too_early[1])

    verdicts = {}
    for index, (name, rows, want) in enumerate(
        (
            ("core fails", results(core="fail"), "waiting_requester"),
            ("core unknown", results(core="unknown"), "waiting_requester"),
            ("remainder 4 over the bound 3", results(small="fail", other="unknown"), "waiting_requester"),
            ("small non-core remainder", results(small="fail"), "transfer_eligible"),
            ("everything passes", results(), "awaiting_approval"),
        )
    ):
        subject = lab.running()
        lab.must(lab.exhausted(subject, sha("6"), f"q-verdict-{index}"))
        lab.assess(subject, results=rows)
        verdicts[name] = (subject.view["state"], want, (subject.view.get("assessed") or {}).get("remainder"))
    run.step(
        "external assess: a core gap or unknown, or a remainder over the owner's bound, waits for the requester, a small non-core remainder is transfer eligible with its units, and a pass is ready",
        all(got == want for got, want, _ in verdicts.values()) and verdicts["small non-core remainder"][2] == 2 and verdicts["remainder 4 over the bound 3"][2] == 4,
        json.dumps(verdicts),
    )

    subject = lab.running()
    lab.must(lab.exhausted(subject, sha("7"), "q-edges"))
    edges = [
        lab.refused("assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 2, "head": sha("7"), "results": results()}, "not the one this job was accepted with"),
        lab.refused("assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "head": sha("8"), "results": results()}, "exact head the writer last reported"),
        lab.refused("assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "results": results()}, "exactly one of the head"),
        lab.refused(
            "assess",
            {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "head": sha("7"), "patch": {"sha256": DIGEST, "base": BASE}, "results": results()},
            "exactly one of the head",
        ),
        lab.refused("assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "head": sha("7"), "results": results()[:2]}, "results must cover exactly the job's criteria"),
        lab.refused(
            "assess",
            {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "head": sha("7"), "results": [*results()[:2], {"id": "ghost", "status": "pass"}]},
            "known criterion id once",
        ),
        lab.refused("assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "head": sha("7"), "results": results(core="maybe")}, "status of pass, fail, unknown"),
    ]
    run.step(
        "external assess: another criteria revision, a head the writer did not report, both or neither of head and patch, missing, unknown or invalid results are each refused and change nothing",
        all(ok for ok, _ in edges),
        json.dumps([t for _, t in edges])[:400],
    )

    patch = {"sha256": "9" * 64, "base": BASE}
    unconsented = lab.refused(
        "assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "patch": patch, "results": results(), "diff_sha256": DIGEST}, "has not consented to share exactly this patch"
    )
    lab.must(lab.consent(subject, "8" * 64))
    other_patch = lab.refused(
        "assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "patch": patch, "results": results(), "diff_sha256": DIGEST}, "has not consented to share exactly this patch"
    )
    lab.must(lab.consent(subject, "9" * 64, granted=False))
    declined = lab.refused(
        "assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "patch": patch, "results": results(), "diff_sha256": DIGEST}, "has not consented to share exactly this patch"
    )
    lab.must(lab.consent(subject, "9" * 64))
    wrong_base = lab.refused(
        "assess",
        {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "patch": {**patch, "base": "b" * 40}, "results": results(), "diff_sha256": DIGEST},
        "not reproducible on this job's base",
    )
    through = lab.call("assess", {"id": subject.id, "rev": subject.view["rev"], "criteria_revision": 1, "patch": patch, "results": results(small="fail"), "diff_sha256": DIGEST})
    run.step(
        "external assess: a patch needs the requester's consent for its exact digest and base: none, consent for another digest,"
        " a declined consent and another base are refused, the exact one is assessed",
        unconsented[0] and other_patch[0] and declined[0] and wrong_base[0] and through.state == "transfer_eligible" and (through.out or {})["assessed"]["scope"] == "9" * 64,
        json.dumps([unconsented[1], other_patch[1], declined[1], wrong_base[1], through.state]),
    )


def transfer_steps(run: Run, lab: Lab) -> None:
    job = lab.eligible("q-transfer")
    lab.policy(cap=0)
    free = lab.transfer(job)
    lab.policy(cap=1)
    small = lab.transfer(job)
    run.step(
        "external transfer: with no owner cap, or a cap smaller than the remainder, the job waits for the owner and nothing is reserved: no ledger file, no takeover token",
        free.state == "waiting_owner"
        and small.state == "waiting_owner"
        and not (lab.store / "ledger.json").exists()
        and "takeover" not in (free.out or {})
        and "takeover" not in (small.out or {})
        and "no enforceable owner cap" in (free.out or {}).get("reason", "")
        and "too small" in (small.out or {}).get("reason", ""),
        json.dumps([free.out, small.out])[:300],
    )
    lab.policy()
    other_provider = lab.refused("transfer", {"id": job.id, "rev": job.view["rev"], "provider": "stranger-ai"}, "not eligible for owner takeover")
    lab.must(lab.consent(job, sha("5"), granted=False))
    revoked = lab.refused("transfer", {"id": job.id, "rev": job.view["rev"], "provider": "claude"}, "consent is missing, revoked or for other work")
    lab.must(lab.consent(job, sha("4")))
    elsewhere = lab.refused("transfer", {"id": job.id, "rev": job.view["rev"], "provider": "claude"}, "consent is missing, revoked or for other work")
    run.step(
        "external transfer: a provider off the owner's list, a revoked consent and a consent for other work each deny the transfer and reserve nothing",
        other_provider[0] and revoked[0] and elsewhere[0] and not (lab.store / "ledger.json").exists(),
        json.dumps([other_provider[1], revoked[1], elsewhere[1]]),
    )
    lab.must(lab.consent(job, sha("5")))
    old_writer = job.token
    funded = lab.transfer(job)
    ledger = lab.ledger()
    run.step(
        "external transfer: a sufficient cap reserves the remainder in the ledger, makes the job takeover_ready on epoch 2 and run 2, and hands out one takeover token",
        funded.state == "takeover_ready"
        and ledger == {job.id: {"reserved": 2, "spent": 0}}
        and job.view["epoch"] == 2
        and job.view["run"] == 2
        and len(job.extra["takeover"]) > 30
        and job.view["reserved"] == 2,
        json.dumps([job.view["state"], ledger]),
    )
    fenced_ready = lab.refused("event", {"id": job.id, "run": 1, "seq": 3, "writer": old_writer, "type": "progress"}, "needs running or")

    token = str(job.extra["takeover"])
    owner_checkout = lab.fresh_dir("owner-checkout")
    lab.policy(checkouts=(str(owner_checkout),))
    inside_repo = lab.tree / "child"
    inside_repo.mkdir()
    alias_repo, alias_tree, alias_checkout = lab.root / "alias-repo", lab.root / "alias-tree", lab.root / "alias-owner"
    alias_repo.symlink_to(lab.repo)
    alias_tree.symlink_to(lab.tree)
    alias_checkout.symlink_to(owner_checkout)
    busy = lab.fresh_dir("busy")
    (busy / "file").write_text("x")
    denied = {
        name: lab.refused("takeover", {"id": job.id, "rev": job.view["rev"], "token": token, "workdir": str(path)}, text)
        for name, path, text in (
            ("the requester repo", lab.repo, "must be isolated"),
            ("inside the worktree", inside_repo, "must be isolated"),
            ("a symlink to the repo", alias_repo, "must be isolated"),
            ("a symlink to the worktree", alias_tree, "must be isolated"),
            ("the owner checkout", owner_checkout, "must be isolated"),
            ("a symlink to the owner checkout", alias_checkout, "must be isolated"),
            ("a directory with files", busy, "must exist and be empty"),
            ("a directory that does not exist", lab.root / "nowhere", "must exist and be empty"),
        )
    }
    wrong_token = lab.refused("takeover", {"id": job.id, "rev": job.view["rev"], "token": "z" * 43, "workdir": str(lab.fresh_dir("t-wrong"))}, "takeover token is wrong or was already used")
    run.step(
        "external takeover: the requester's repo and worktree, a directory inside them, symlinks to them, the owner's checkout,"
        " a busy or missing directory and a wrong token are all refused, and the token survives",
        all(ok for ok, _ in denied.values()) and wrong_token[0] and (job.view["state"] == "takeover_ready"),
        json.dumps({k: t for k, (_, t) in denied.items()})[:500],
    )
    workdir = lab.fresh_dir("takeover-1")
    started = lab.takeover(job, workdir, token)
    reuse = lab.refused("takeover", {"id": job.id, "rev": job.view["rev"], "token": token, "workdir": str(lab.fresh_dir("takeover-2"))}, "needs takeover_ready")
    fenced = lab.refused("event", {"id": job.id, "run": 2, "seq": 1, "writer": old_writer, "type": "progress"}, "fenced: that writer is not the current writer")
    run.step(
        "external takeover: an isolated empty directory starts the takeover with a new writer; the old writer is fenced,"
        " in takeover_ready and after, and the single-use token takes no second takeover",
        started.state == "takeover_running" and fenced_ready[0] and fenced[0] and reuse[0] and job.token != old_writer,
        json.dumps([fenced_ready[1], fenced[1], reuse[1]]),
    )
    second = lab.ready("q-second")
    overlap = lab.refused("takeover", {"id": second.id, "rev": second.view["rev"], "token": second.extra["takeover"], "workdir": str(workdir)}, "must be isolated")
    run.step("external takeover: a directory another takeover already holds is refused for a second job", overlap[0], overlap[1])

    stray = lab.refused("event", {"id": job.id, "run": 2, "seq": 1, "writer": job.token, "type": "head", "head": sha("a"), "worktree_path": str(lab.tree)}, "wrong worktree")
    lab.must(lab.event(job, "head", head=sha("a"), worktree_path=str(workdir)))
    nothing = lab.refused(
        "event",
        {"id": job.id, "run": 2, "seq": 2, "writer": job.token, "type": "quota_exhausted", "evidence": {"kind": "quota_exhausted", "id": "x", "observed_at": run.clock}},
        "a quota_exhausted event is not accepted now",
    )
    run.step("external takeover: the takeover writer writes only from its own directory and cannot report quota exhaustion again", stray[0] and nothing[0], json.dumps([stray[1], nothing[1]]))

    spend = lab.call("charge", {"id": job.id, "run": 2, "seq": 2, "writer": job.token, "units": 1})
    job.take(spend)
    spent_ledger = lab.ledger()
    over = lab.call("charge", {"id": job.id, "run": 2, "seq": 3, "writer": job.token, "units": 5})
    after = lab.call("show", {"id": job.id}).out or {}
    run.step(
        "external charge: a charge within the reservation is recorded in the ledger, one beyond it is denied, fences the takeover writer, and leaves the job waiting for the owner",
        spend.code == 0
        and spent_ledger[job.id] == {"reserved": 2, "spent": 1}
        and over.said("goes past the 2 units reserved")
        and after["state"] == "waiting_owner"
        and after["epoch"] == 3
        and lab.ledger()[job.id] == {"reserved": 2, "spent": 1},
        json.dumps([spent_ledger, over.err.strip()[:120], after.get("state")]),
    )
    fenced_after = lab.refused("event", {"id": job.id, "run": 2, "seq": 3, "writer": job.token, "type": "progress"}, "needs running or")
    run.step("external charge: the fenced takeover writer's next write is refused", fenced_after[0], fenced_after[1])

    flow = lab.running("Redo")
    first_proof = lab.exhausted(flow, sha("b"), "q-redo")
    lab.must(first_proof)
    lab.must(lab.assess(flow, results=results(small="fail")))
    lab.must(lab.consent(flow, sha("b")))
    lab.must(lab.transfer(flow))
    lab.must(lab.takeover(flow, lab.fresh_dir("takeover-3")))
    new_diff = "f" * 64
    final = lab.event(flow, "final", head=sha("c"), diff_sha256=new_diff, worktree_path=str(lab.root / "takeover-3"))
    old_try = lab.refused("approve", {"id": flow.id, "rev": flow.view["rev"], **SENDER, "head": sha("b"), "diff_sha256": DIGEST, "epoch": 1}, "not for the exact final diff")
    old_epoch = lab.refused("approve", {"id": flow.id, "rev": flow.view["rev"], **SENDER, "head": sha("c"), "diff_sha256": new_diff, "epoch": 1}, "not for the exact final diff")
    fresh = lab.call("approve", {"id": flow.id, "rev": flow.view["rev"], **SENDER, "head": sha("c"), "diff_sha256": new_diff, "epoch": 2})
    gate = lab.call("pr-gate", {"id": flow.id})
    run.step(
        "external approve: after a takeover wrote the final diff, an approval of the earlier head and diff,"
        " or of the new diff on the old epoch, is refused, and a fresh approval of the new epoch's diff opens the gate",
        final.state == "awaiting_approval" and old_try[0] and old_epoch[0] and fresh.state == "approved" and gate.out == {"open_pr": True, "head": sha("c"), "diff_sha256": new_diff, "id": flow.id},
        json.dumps([old_try[1], old_epoch[1], gate.out]),
    )
    cancelled = lab.running("Cancel")
    lab.must(lab.call("cancel", {"id": cancelled.id, "rev": cancelled.view["rev"]}))
    dead = lab.refused("event", {"id": cancelled.id, "run": 1, "seq": 1, "writer": cancelled.token, "type": "progress"}, "needs running or")
    nothing_to_gate = lab.refused("pr-gate", {"id": cancelled.id}, "needs approved")
    run.step("external cancel: a cancelled job fences its writer and never opens a pull request", dead[0] and nothing_to_gate[0], json.dumps([dead[1], nothing_to_gate[1]]))


def race_steps(run: Run, lab: Lab) -> None:
    run.clock = time.time()
    job = lab.running("Race")
    payload = {"id": job.id, "run": 1, "seq": 1, "writer": job.token, "type": "progress"}
    replies = lab.race([("event", payload)] * 6)
    wins = [r for r in replies if r.code == 0]
    losses = [r for r in replies if r.code != 0]
    shown = lab.call("show", {"id": job.id}).out or {}
    run.step(
        "external race: six faker-kit processes write the same sequence at once and exactly one succeeds, the other five are refused as duplicates, and the job holds sequence 1 and one write",
        len(wins) == 1 and len(losses) == 5 and all("stale or duplicate write" in r.err for r in losses) and shown["seq"] == 1 and shown["rev"] == job.view["rev"] + 1,
        json.dumps([[r.code for r in replies], shown.get("seq"), shown.get("rev")]),
    )

    held = lab.ledger()
    reserved = sum(max(row["reserved"], row["spent"]) for row in held.values())
    lab.policy(cap=reserved + 2)
    a, b = lab.eligible("q-race-a"), lab.eligible("q-race-b")
    spawned = lab.race([("transfer", {"id": x.id, "rev": x.view["rev"], "provider": "claude"}) for x in (a, b)])
    states = sorted(r.state for r in spawned)
    ledger = lab.ledger()
    total = sum(max(row["reserved"], row["spent"]) for row in ledger.values())
    run.step(
        "external race: two jobs ask for the last 2 units under the cap at once and exactly one becomes takeover_ready, the other waits for the owner, and the ledger never holds more than the cap",
        states == ["takeover_ready", "waiting_owner"] and total == reserved + 2 and len(ledger) == len(held) + 1 and all(r.code == 0 for r in spawned),
        json.dumps([states, total, reserved]),
    )
    lab.policy()


def restart_steps(run: Run, lab: Lab) -> None:
    run.clock = time.time()
    job = lab.running("Restart")
    lab.must(lab.event(job, "progress"))
    before = json.loads((lab.store / f"{job.id}.json").read_text())
    stray = lab.store / f".{job.id}.json.99999"
    stray.write_text('{"state": "approved", "half writ')
    (lab.store / "ext-orphan.json.tmp").write_text("{")
    next_seq = {"id": job.id, "run": 1, "seq": 2, "writer": job.token, "type": "progress"}
    wrote = lab.spawn("event", next_seq).communicate(timeout=90)
    kept = json.loads((lab.store / f"{job.id}.json").read_text())
    run.step(
        "external restart: every call is a new process reading the disk; a half-written temp file and a stray .tmp beside the store"
        " change nothing, and the next write succeeds with the earlier state intact",
        before["seq"] == 1
        and kept["seq"] == 2
        and kept["state"] == "running"
        and kept["writer_hash"] == before["writer_hash"]
        and kept["rev"] == before["rev"] + 1
        and json.loads(wrote[0])["seq"] == 2,
        wrote[1][:200],
    )

    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(lab.store / ".lock")], stdout=subprocess.PIPE, text=True)
    assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
    waiting = lab.spawn("show", {"id": job.id})
    time.sleep(2.5)
    blocked = waiting.poll() is None
    holder.kill()
    holder.wait(timeout=30)
    out, err = waiting.communicate(timeout=60)
    resumed = lab.spawn("event", {**next_seq, "seq": 3}).communicate(timeout=90)
    run.step(
        "external restart: a process killed with kill -9 while it holds the lock blocks the others only while it lives, then the lock frees and the next write works on intact state",
        blocked and json.loads(out)["seq"] == 2 and json.loads(resumed[0])["seq"] == 3,
        json.dumps([blocked, err[:100], resumed[1][:100]]),
    )
    (lab.store / "ext-corrupt.json").write_text("{not json")
    corrupt = lab.call("show", {"id": "ext-corrupt"})
    fine = lab.call("show", {"id": job.id})
    run.step(
        "external restart: a job file that cannot be read is treated as denied with nothing changed, and the other jobs are unaffected",
        corrupt.said("cannot be read, so it is treated as denied") and fine.state == "running",
        corrupt.err.strip()[:160],
    )
    (lab.store / "ext-corrupt.json").unlink()
    (lab.store / "ledger.json").write_text("[]")
    held = lab.eligible("q-ledger-shape")
    bad_ledger = lab.refused("transfer", {"id": held.id, "rev": held.view["rev"], "provider": "claude"}, "ledger is not in the expected shape")
    (lab.store / "ledger.json").write_text("{broken")
    broken = lab.refused("transfer", {"id": held.id, "rev": held.view["rev"], "provider": "claude"}, "ledger cannot be read, so no budget is reserved")
    (lab.store / "ledger.json").unlink()
    run.step("external restart: an unreadable or malformed ledger reserves no budget and is never replaced by a fresh one", bad_ledger[0] and broken[0], json.dumps([bad_ledger[1], broken[1]]))


def alias_steps(run: Run, lab: Lab) -> None:
    run.clock = time.time()
    base = lab.fresh_dir("mac")
    repo = base / "Repo"
    tree = repo / "wt"
    tree.mkdir(parents=True)
    (base / "alias").symlink_to(repo)
    (base / "tree-alias").symlink_to(tree)
    other = base / "other"
    other.mkdir()
    insensitive = (base / "rEPO").exists()
    job = lab.running("Alias", repo=base / "alias", tree=repo / "wt")
    lab.must(lab.event(job, "progress"))
    via_alias = lab.event(job, "head", head=sha("1"), worktree_path=str(base / "tree-alias"))
    via_repo_alias = lab.event(job, "head", head=sha("2"), worktree_path=str(base / "alias" / "wt"))
    elsewhere = lab.refused("event", {"id": job.id, "run": 1, "seq": job.view["seq"] + 1, "writer": job.token, "type": "head", "head": sha("3"), "worktree_path": str(other)}, "wrong worktree")
    run.step(
        "external macOS alias: a symlinked path of the repo or of the worktree is the same place for a worktree event write, and a sibling directory is not",
        via_alias.state == "running" and via_repo_alias.state == "running" and elsewhere[0],
        json.dumps([via_alias.err.strip()[:100], via_repo_alias.err.strip()[:100], elsewhere[1]]),
    )
    swapped = base / "rEPO" / "wt"
    if insensitive:
        folded = lab.event(job, "head", head=sha("4"), worktree_path=str(swapped))
        same = folded.state == "running"
        label = "case-insensitive volume: a case-variant path is the same place"
    else:
        swapped.mkdir(parents=True)
        folded = lab.refused("event", {"id": job.id, "run": 1, "seq": job.view["seq"] + 1, "writer": job.token, "type": "head", "head": sha("4"), "worktree_path": str(swapped)}, "wrong worktree")
        same = folded[0]
        label = "case-sensitive volume: a case-variant directory is a distinct place"
    run.step(f"external macOS alias: on this {label}", same, str(folded)[:200])

    exhausted = lab.exhausted(job, sha("5"), "q-alias", tree)
    assert exhausted.state == "quota_exhausted", exhausted.err
    lab.must(lab.assess(job, results=results(small="fail")))
    lab.must(lab.consent(job, sha("5")))
    lab.must(lab.transfer(job))
    token = str(job.extra["takeover"])
    clones = {"a symlink to the repo": base / "alias", "a symlink to the worktree": base / "tree-alias", "a path through the repo symlink": base / "alias" / "wt"}
    empty = lab.fresh_dir("mac-empty")
    (base / "empty-alias").symlink_to(empty)
    if insensitive:
        clones["a case-variant of the repo"] = base / "rEPO"
    refused = {name: lab.refused("takeover", {"id": job.id, "rev": job.view["rev"], "token": token, "workdir": str(path)}, "must be isolated") for name, path in clones.items()}
    run.step(
        "external macOS alias: a symlink to the repo or the worktree, a path through the repo's symlink and,"
        " on a case-insensitive volume, a case-variant of the repo are each denied as takeover directories",
        all(ok for ok, _ in refused.values()),
        json.dumps({k: t for k, (_, t) in refused.items()})[:400],
    )
    begun = lab.takeover(job, base / "empty-alias", token)
    run.step(
        "external macOS alias: a symlink to an empty directory outside the requester's repo is accepted as the takeover directory and recorded as the resolved place",
        begun.state == "takeover_running" and job.view["takeover_place"]["path"] == str(empty.resolve()),
        json.dumps(job.view.get("takeover_place")),
    )

    linked = run.root / "home-link"
    linked.symlink_to(run.team)
    through = lab.call("show", {"id": job.id}, env={"FAKER_KIT_HOME": str(linked)})
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(linked / "external" / ".lock")], stdout=subprocess.PIPE, text=True)
    assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
    waiting = lab.spawn("show", {"id": job.id})
    time.sleep(2.5)
    blocked = waiting.poll() is None
    holder.kill()
    holder.wait(timeout=30)
    out, err = waiting.communicate(timeout=60)
    run.step(
        "external macOS alias: a kit home reached through a symlink reads the same jobs and policy, and its lock serializes a process that opens the lock by the real path",
        through.state == "takeover_running" and blocked and json.loads(out)["id"] == job.id,
        json.dumps([through.err[:100], blocked, err[:100]]),
    )


def external_job_scenario(run: Run) -> None:
    run.clock = time.time()
    lab = Lab(run)
    lifecycle_steps(run, lab)
    reject_steps(run, lab)
    assess_steps(run, lab)
    transfer_steps(run, lab)
    race_steps(run, lab)
    restart_steps(run, lab)
    alias_steps(run, lab)
