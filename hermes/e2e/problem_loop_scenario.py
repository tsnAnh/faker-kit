from __future__ import annotations

import base64
import hashlib
import hmac
import json
import stat
from typing import TYPE_CHECKING

import yaml
from webhook_heal_scenario import BASE, BOOTSTRAP, CHIEF, Bed
from webhook_hot_load_scenario import PalReader, read_env

if TYPE_CHECKING:
    from run_dispatch_e2e import Ctx, Run

BOT, PROJECT, REPO = "aa-bot", "aa", "acme/aa"
RELEASE_URL = f"{BASE}/p/{BOT}/webhooks/problem-release"
WEBHOOK_KEY = "FAKER_KIT_WEBHOOK_SECRET_AA_BOT"
ROUTES = ("problem-report", "problem-release")
ENV_KEYS = {"problem-report": "FAKER_KIT_PROBLEM_REPORT_SECRET", "problem-release": "FAKER_KIT_PROBLEM_RELEASE_SECRET"}
GITHUB = ("PROBLEM_RELEASE_SECRET", "PROBLEM_RELEASE_URL")
JOB = "faker-kit-pal-problems"
OLD_LINE = "the installed Pal is older than commit 46984ae6; update Pal first (hermes update), then run this command again"
ROUTE_SCRIPT = 'import json, sys\nprint(f"release fix run {json.load(sys.stdin).get(\'run\')} finished")\n'
RESULT = "    failed: str | None\n    held: str | None = None\n"
PLANTED = "planted-release-value-4f9a1c77d20b"


class Loop:
    def __init__(self, run: Run) -> None:
        self.run = run
        self.bed = Bed(run)
        self.gateway = PalReader(run.hermes, clock=lambda: run.clock)
        self.bed.reader = self.bed.net.reader = self.gateway
        self.pal = run.hermes / "hermes-agent"
        for name, text in (("gateway/problem_release.py", RESULT), ("plugins/problem-wake/plugin.yaml", "name: problem-wake\n"), ("scripts/problem_release/route.py", ROUTE_SCRIPT)):
            (self.pal / name).parent.mkdir(parents=True, exist_ok=True)
            (self.pal / name).write_text(text)
        self.profile = run.hermes / "profiles" / BOT
        self.script = self.profile / "scripts" / "problem-release.py"
        self.state = run.team / "webhooks" / "problem-loop.json"
        self.outputs: list[str] = []
        self.marks = (0, 0)

    def command(self, *argv: str, bot: str | None = CHIEF) -> tuple[int, str, str]:
        self.marks = (len(self.bed.calls()), len(self.bed.hermes_calls()))
        try:
            done = self.run.kit("webhooks", *argv, bot=bot, post=self.bed.net)
        except SystemExit as stop:
            done = (int(stop.code or 0), "", f"the faker-kit command line rejected `webhooks {' '.join(argv)}`")
        self.outputs.append(done[1] + done[2])
        return done

    def connect(self, *extra: str, bot: str | None = CHIEF, project: str = PROJECT) -> tuple[int, str, str]:
        return self.command("problem-loop", "--project", project, *extra, bot=bot)

    def disable_plugin(self) -> None:
        path = self.run.hermes / "config.yaml"
        config = yaml.safe_load(path.read_text())
        config["plugins"]["enabled"].remove("problem-wake")
        path.write_text(yaml.safe_dump(config))

    def secret_sets(self) -> list[str]:
        return [call[2] for call in self.bed.calls()[self.marks[0]:] if call[:2] == ["secret", "set"]]

    def hermes_writes(self) -> list[list[str]]:
        return [call for call in self.bed.hermes_calls()[self.marks[1]:] if "create" in call or "enable" in call]

    def github(self) -> dict[str, str]:
        return {name: held["value"] for name, held in self.run.gh_now().get("secrets", {}).get(REPO, {}).items()}

    def env(self) -> dict[str, str]:
        return read_env(self.run.hermes)

    def values(self) -> dict[str, str]:
        return {name: self.env().get(key, "") for name, key in ENV_KEYS.items()}

    def store(self) -> dict:
        path = self.run.hermes / "webhook_subscriptions.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def jobs(self) -> list[dict]:
        return [job for job in json.loads((self.profile / "jobs.json").read_text()) if job["name"] == JOB]

    def plugins(self) -> list[str]:
        path = self.run.hermes / "config.yaml"
        config = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
        return (config.get("plugins") or {}).get("enabled") or []

    def files(self) -> list:
        paths = (self.run.hermes / ".env", self.run.hermes / "webhook_subscriptions.json", self.script, self.state, self.run.hermes / "config.yaml")
        return [*((p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) if p.exists() else None for p in paths), (self.profile / "jobs.json").read_bytes()]

    def send(self, name: str, payload: dict, secret: str) -> int:
        body = json.dumps(payload).encode()
        ident, at = f"real-{name}-{len(self.gateway.hits)}", str(int(self.run.clock))
        signature = base64.b64encode(hmac.new(secret.encode(), f"{ident}.{at}.".encode() + body, hashlib.sha256).digest()).decode()
        return int(self.gateway(f"{BASE}/p/{BOT}/webhooks/{name}", {"webhook-id": ident, "webhook-timestamp": at, "webhook-signature": f"v1,{signature}"}, body))

    def leaked(self, values: list[str]) -> list[str]:
        logs = (self.run.gh_log, self.run.hermes / "hermes-calls.log", self.state, self.profile / "jobs.json", self.run.team / "webhooks" / "heal.json")
        seen = "".join([*self.outputs, *(p.read_text() for p in logs if p.exists())])
        return [value[:4] for value in values if value and value in seen]

    def wired(self) -> bool:
        store, values = self.store(), self.values()
        return (all(values.values()) and len(set(values.values())) == 2 and all(store.get(name, {}).get("secret") == values[name] for name in ROUTES)
                and self.github() == {"PROBLEM_RELEASE_SECRET": values["problem-release"], "PROBLEM_RELEASE_URL": RELEASE_URL})


def problem_loop_scenario(c: Ctx) -> None:
    setup_steps(c.run("problem-first"))
    failure_steps(c.run("problem-failure"))
    refusal_steps(c.run("problem-refusal"))
    heal_steps(c.run("problem-heal"))
    rotate_steps(c.run("problem-rotate"))


def setup_steps(run: Run) -> None:
    loop = Loop(run)
    code, out, err = loop.connect()
    report = json.loads(out) if code == 0 else {}
    run.step("problem loop: the chief's one command connects both routes and reports each test event accepted, with a restart notice for the newly enabled plugin",
             code == 0 and report.get("test_events") == dict.fromkeys(ROUTES, "accepted") and report.get("changed") and "faker-kit gateway restart" in str(report.get("notice"))
             and report.get("repo") == REPO and report.get("bot") == BOT, out + err)
    jobs, store = loop.jobs(), loop.store()
    run.step("problem loop: problem-wake is enabled, the bot holds one far one-shot job delivering to its own chat, and both routes wake it with no Slack, Discord or Telegram delivery",
             "problem-wake" in loop.plugins() and len(jobs) == 1 and jobs[0]["schedule"] == "2099-01-01T00:00:00" and jobs[0]["deliver"] == f"bot-chat:{BOT}"
             and jobs[0]["skill"] == "dispatch" and "[SILENT]" in jobs[0]["prompt"] and "hermes diag problem show" in jobs[0]["prompt"]
             and all(store[name]["cron_job"] == JOB and store[name]["profile"] == BOT and store[name]["deliver"] == "log" and store[name]["signature"] == "generic"
                     and "deliver_only" not in store[name] for name in ROUTES)
             and store["problem-release"]["script"] == "problem-release.py" and store["problem-release"]["prompt"] == "{script_output}" and "script" not in store["problem-report"],
             json.dumps([jobs, {n: {k: v for k, v in store.get(n, {}).items() if k != "secret"} for n in ROUTES}]))
    run.step("problem loop: the script is a regular copy of Pal's route.py, GitHub holds the release value and address, and the test events woke nothing",
             loop.script.is_file() and not loop.script.is_symlink() and loop.script.read_text() == ROUTE_SCRIPT and loop.wired() and loop.gateway.fired == [], out + err)
    values = loop.values()
    real = (loop.send("problem-report", {"report": 7}, values["problem-report"]), loop.send("problem-release", {"run": 5}, values["problem-release"]))
    run.step("problem loop: a real report and a real release event signed with the stored values start the job, and the release prompt carries what route.py printed",
             real == (202, 202) and len(loop.gateway.fired) == 2 and loop.gateway.scripted[-1][1].get("script_output") == "release fix run 5 finished", json.dumps([real, loop.gateway.scripted]))
    before = loop.files()
    code, out, err = loop.connect(bot=None)
    run.step("problem loop: a second run, from the owner's shell, changes nothing: no secret set, no cron create, no plugin enable, every file byte-identical",
             code == 0 and json.loads(out)["changed"] == [] and json.loads(out)["notice"] is None and loop.secret_sets() == [] and loop.hermes_writes() == [] and loop.files() == before, out + err)
    run.step("problem loop: no value appears in any output, gh or hermes argv, state file or job prompt", loop.leaked(list(loop.values().values())) == [], str(loop.leaked(list(values.values()))))
    loop.script.unlink()
    loop.script.symlink_to(loop.pal / "scripts" / "problem_release" / "route.py")
    code, out, err = loop.connect()
    run.step("problem loop: a symlinked route script becomes a regular file again, and Pal's file stays as it was",
             code == 0 and not loop.script.is_symlink() and stat.S_ISREG(loop.script.lstat().st_mode)
             and (loop.pal / "scripts" / "problem_release" / "route.py").read_text() == ROUTE_SCRIPT, out + err)


def failure_steps(run: Run) -> None:
    loop = Loop(run)
    with (run.hermes / ".env").open("a") as env:
        env.write(f"{ENV_KEYS['problem-release']}={PLANTED}\n")
    loop.bed.net.local[BOT] = 404
    code, out, err = loop.connect()
    run.step("problem loop: a test event the local listener does not accept stops at that step and GitHub gets no secret",
             code == 1 and "test event of problem-report" in err and "same command again" in err and loop.secret_sets() == [] and loop.github() == {}, out + err)
    loop.bed.net.reset()
    loop.bed.net.public[BOT] = 404
    code, out, err = loop.connect()
    run.step("problem loop: a test event the public address does not accept stops at that step and GitHub gets no secret",
             code == 1 and "test event of problem-release" in err and loop.secret_sets() == [] and loop.github() == {}, out + err)
    loop.bed.net.reset()
    run.update_gh(lambda state: state.update(secret_fail=["PROBLEM_RELEASE_SECRET"]))
    code, out, err = loop.connect()
    held = loop.values()
    run.step("problem loop: a failure between the gateway and GitHub steps names the step and leaves GitHub with neither the value nor the address",
             code == 1 and "GitHub secret PROBLEM_RELEASE_SECRET" in err and "same command again" in err and loop.github() == {} and loop.secret_sets() == ["PROBLEM_RELEASE_SECRET"], out + err)
    run.update_gh(lambda state: state.update(secret_fail=["PROBLEM_RELEASE_URL"]))
    code, out, err = loop.connect()
    run.step("problem loop: a failure of the second GitHub secret names it, leaves no address beside the value, and keeps the same value",
             code == 1 and "GitHub secret PROBLEM_RELEASE_URL" in err and sorted(loop.github()) == ["PROBLEM_RELEASE_SECRET"] and loop.values() == held, out + err)
    run.update_gh(lambda state: state.update(secret_fail=[]))
    code, out, err = loop.connect()
    run.step("problem loop: the next run finishes only what was left, with the value the first run made",
             code == 0 and loop.secret_sets() == ["PROBLEM_RELEASE_URL"] and loop.values() == held and held["problem-release"] == PLANTED and loop.wired(), out + err)
    run.step("problem loop: a planted value echoed by a failing gh appears in no output, gh or hermes argv, state file or job prompt",
             loop.leaked([PLANTED, *held.values()]) == [], str(loop.leaked([PLANTED, *held.values()])))


def refusal_steps(run: Run) -> None:
    loop = Loop(run)

    def untouched() -> bool:
        return (loop.values() == dict.fromkeys(ROUTES, "") and not loop.state.exists() and not loop.script.exists() and not any(n in loop.store() for n in ROUTES)
                and loop.jobs() == [] and loop.plugins() == [] and loop.github() == {})

    refused = [loop.connect(bot=BOT), loop.connect(bot=BOOTSTRAP), loop.connect(project="zz"), loop.command("problem-loop", bot=CHIEF)]
    run.step("problem loop: a project bot and the bootstrap bot are refused, as are an unknown project and no project, and nothing changes",
             [r[0] for r in refused] == [1, 1, 1, 1] and "only the chief of staff" in refused[0][2] and "only the chief of staff" in refused[1][2]
             and "no project zz" in refused[2][2] and "--project" in refused[3][2] and untouched(), "".join(r[2] for r in refused))
    (loop.pal / "gateway" / "problem_release.py").write_text("    failed: str | None\n")
    code, out, err = loop.connect()
    run.step("problem loop: an installed Pal older than 46984ae6 is refused in one line that says to update first, and nothing changes",
             code == 1 and err == f"faker-kit: refused: {OLD_LINE}\n" and out == "" and loop.secret_sets() == [] and loop.hermes_writes() == [] and untouched(), out + err)


def heal_steps(run: Run) -> None:
    loop = Loop(run)
    assert loop.bed.heal()[0] == 0
    run.step("problem loop: heal does nothing for Pal before the command has connected it", not loop.state.exists() and loop.jobs() == [] and loop.github() == {}, "")
    assert loop.connect()[0] == 0
    loop.command("heal")
    before = loop.files()
    code, out, err = loop.command("heal")
    run.step("problem loop: heal on healthy routes says nothing and changes nothing",
             (code, out, err) == (0, "", "") and loop.secret_sets() == [] and loop.hermes_writes() == [] and loop.files() == before, out + err)
    store = loop.store()
    del store["problem-release"]
    (run.hermes / "webhook_subscriptions.json").write_text(json.dumps(store))
    loop.script.unlink()
    run.update_gh(lambda state: state["secrets"][REPO].pop("PROBLEM_RELEASE_URL"))
    code, out, err = loop.command("heal", "--json")
    repaired = json.loads(out)["repaired"] if code == 0 else []
    run.step("problem loop: heal restores a deleted route, script and GitHub secret, and says so only in its report",
             code == 0 and loop.wired() and loop.script.is_file() and loop.secret_sets() == ["PROBLEM_RELEASE_URL"] and sum(line.startswith("problem-loop: ") for line in repaired) == 3
             and json.loads(out)["told"] == [], out + err)
    loop.disable_plugin()
    told = loop.bed.told()
    run.step("problem loop: when heal enables problem-wake itself, the owner is told to restart the gateway",
             "problem-wake" in loop.plugins() and len(told) == 1 and "faker-kit gateway restart" in told[0] and loop.bed.told() == [], json.dumps(told))
    loop.disable_plugin()
    run.update_gh(lambda state: state.update(stamp_reply="not json"))
    told = loop.bed.told()
    run.step("problem loop: the restart notice is told even when a later step of the same heal fails",
             "problem-wake" in loop.plugins() and len(told) == 1 and "faker-kit gateway restart" in told[0], json.dumps(told))
    code, out, err = loop.connect()
    run.step("problem loop: a GitHub answer that is not JSON is refused at its step", code == 1 and "GitHub secret PROBLEM_RELEASE_SECRET" in err, out + err)
    run.update_gh(lambda state: state.update(stamp_reply="{}"))
    try:
        crashed = str(loop.connect())
    except KeyError as err:
        crashed = f"KeyError {err}"
    run.step("problem loop: an answer the kit did not expect crashes with its cause and is not reported as a run to repeat", crashed == "KeyError 'updated_at'", crashed)
    run.update_gh(lambda state: state.pop("stamp_reply"))
    loop.command("heal")
    run.update_gh(lambda state: (state.update(secret_fail=["PROBLEM_RELEASE_URL"]), state["secrets"][REPO].pop("PROBLEM_RELEASE_URL")))
    told = [loop.bed.told(), loop.bed.told()]
    run.step("problem loop: a repair heal cannot make is told once on its second run, naming the command to run and no value",
             told[0] == [] and len(told[1]) == 1 and "faker-kit webhooks problem-loop --project aa" in told[1][0] and loop.leaked(list(loop.values().values())) == [], json.dumps(told))


def rotate_steps(run: Run) -> None:
    loop = Loop(run)
    for name in (REPO, "acme/bb", "acme/cc"):
        loop.bed.gh(name, lambda state: [h["config"].update({"secret": "x"}) for h in state["hooks"]])
    assert loop.connect()[0] == 0
    old = loop.values()
    code, out, err = loop.command("rotate", "--project", PROJECT)
    new = loop.values()
    done = json.loads(out) if code == 0 else {}
    stale = (loop.send("problem-report", {"report": 1}, old["problem-report"]), loop.send("problem-release", {"run": 1}, old["problem-release"]))
    fresh = (loop.send("problem-report", {"report": 2}, new["problem-report"]), loop.send("problem-release", {"run": 2}, new["problem-release"]))
    run.step("problem loop: rotate renews both Pal values: the old ones are refused, the new ones accepted, and GitHub holds the new release value",
             code == 0 and all(new[n] != old[n] for n in ROUTES) and stale == (404, 404) and fresh == (202, 202) and loop.wired() and set(ROUTES) <= set(done.get("routes", [])), out + err)
    run.update_gh(lambda state: state.update(secret_fail=["PROBLEM_RELEASE_SECRET"]))
    webhook = loop.env()[WEBHOOK_KEY]
    code, out, err = loop.command("rotate", "--project", PROJECT)
    run.step("problem loop: a GitHub failure during rotate puts the previous Pal values and the project's webhook value back",
             code == 1 and "failed at step Pal problem routes" in err and "back on its previous value" in err and loop.values() == new and loop.wired()
             and loop.env()[WEBHOOK_KEY] == webhook and {h["config"]["secret"] for h in loop.bed.repo_state(REPO)["hooks"]} == {webhook}
             and {f"{BOT}-pr", f"{BOT}-issues"} <= set(loop.store()), out + err)
    run.step("problem loop: no rotated value appears in any output, gh or hermes argv, state file or job prompt",
             loop.leaked([*old.values(), *new.values()]) == [], str(loop.leaked([*old.values(), *new.values()])))
