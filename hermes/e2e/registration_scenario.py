from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

NEW_BOT = "crm-bot"
REPO = "acme/crm"
PROJECT = "crm"
SPACED_REPO = "acme/gesture-meme-live"
GO_AHEAD = "ok go ahead"
SECRET = "registration-host-secret-" + "s" * 24
OWNER = {"id": f"uid:{os.getuid()}", "name": None, "is_bot": False}
TYPED = {"platform": "desktop", "turn_author": OWNER, "synthetic_turn": False}
ASK = f"Set up {REPO} as a new project, please"


def tree(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


class World:
    def __init__(self, run: Run, root: Path, make: Callable[[Path], Run], host_type: Callable, chief: str, bootstrap: str, env: dict[str, str], repo: str = REPO) -> None:
        self.repo = repo
        self.h = make(root)
        self.h.steps, self.h.verdicts = run.steps, run.verdicts
        self.h.build()
        self.h.clock = time.time()
        self.chief, self.bootstrap, self.agent = chief, bootstrap, env
        bots = (self.h.team / "bots.yaml").read_text() + f"  {chief}:\n    role: chief\n"
        self.host = host_type(self.h.root, self.h.step, self.h.verdicts.append)
        self.host.policy(ask=False, bots=bots)
        self.host.load()
        self.h.update_gh(lambda state: state.update(repo=repo))
        secret = self.h.team / "host-secret"
        secret.write_text(SECRET + "\n")
        secret.chmod(0o600)
        self.profile = self.h.hermes / "profiles" / NEW_BOT

    def turn(self, words: str = ASK, profile: str | None = None, chat: str | None = None, **hook: object) -> tuple[str, str, str]:
        profile = profile or self.chief
        turn = f"t-{self.host.sid()}"
        session = chat or turn
        self.host.message(words, profile=profile, session=session, turn=turn, **{**TYPED, "typed_message": words, **hook})
        return profile, session, turn

    def age(self, seconds: float) -> None:
        origins = self.host.hooks["pre_llm_call"].__self__._origins
        origins._now = (lambda: time.time() - seconds) if seconds else time.time

    def command(self, turn: tuple[str, str, str], command: str, act: Callable[[], object] = lambda: None) -> None:
        profile, session, turn_id = turn
        call = {"profile": profile, "session": session, "turn": turn_id}
        verdict = self.host.tool("terminal", {"command": command}, label=command, finishes=False, **call)
        assert verdict is None or verdict["action"] != "block", verdict
        act()
        self.host.finished("terminal", {"command": command}, **call)

    def hermes_create(self) -> None:
        env = {**self.h.env(), **self.agent, "HERMES_PROFILE_ADMIN_GRANT": "0" * 64}
        subprocess.run(["hermes", "profile", "create", NEW_BOT], env={**env, "PATH": env["PATH"]}, check=True, capture_output=True)

    def check(self, turn: tuple[str, str, str], repo: str = "", project: str = PROJECT) -> None:
        self.command(turn, f"faker-kit add-project {repo or self.repo} --bot {NEW_BOT} --project {project} --check")

    def create(self, turn: tuple[str, str, str], act: Callable[[], object] | None = None) -> None:
        self.command(turn, f"hermes profile create {NEW_BOT}", act or self.hermes_create)

    def ask(self, words: str = ASK, profile: str | None = None, **hook: object) -> None:
        turn = self.turn(words, profile, **hook)
        self.check(turn)
        self.create(turn)

    def keep_time(self) -> None:
        self.h.clock = max(self.h.clock, time.time())

    def set_up(self, repo: str = "", project: str = PROJECT, *extra: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        repo = repo or self.repo
        self.keep_time()
        return self.h.kit("add-project", repo, "--bot", NEW_BOT, "--project", project, *extra, bot=self.bootstrap, env={**self.agent, **(env or {})})

    def confirm(self, secret: str | None = SECRET, bot: str | None = None, name: str = NEW_BOT) -> dict:
        self.keep_time()
        offered = ("--secret-stdin",) if secret is not None else ()
        code, out, err = self.h.kit("host", "confirm", name, "--json", *offered, bot=bot, owner=False, stdin=f"{secret}\n".encode() if secret else b"")
        try:
            return {"exit": code, **json.loads(out)}
        except ValueError:
            return {"exit": code, "ok": False, "data": {}, "message": (out + err).strip()[-300:]}


def confirmed(answer: dict) -> bool:
    return answer.get("ok") is True and answer.get("code") == "ok" and answer["data"].get("confirmed") is True


def refused(answer: dict, reason: str) -> bool:
    return answer.get("ok") is False and answer.get("data", {}).get("confirmed") is False and answer["data"].get("reason") == reason


def registration_scenario(run: Run, work: Path, make: Callable[[Path], Run], host_type: Callable, chief: str, bootstrap: str, env: dict[str, str]) -> None:
    built: list[World] = []

    def world(repo: str = REPO) -> World:
        built.append(World(run, work / str(len(built)), make, host_type, chief, bootstrap, env, repo))
        return built[-1]

    w = world()
    w.ask()
    code, _, err = w.set_up()
    answer = w.confirm()
    data = answer.get("data", {})
    real = w.profile.stat()
    run.step("registration 1: the owner's request through the chief, completed by the bootstrap bot's add-project, is confirmed once with the repository, purpose and exact profile instance",
             code == 0 and confirmed(answer) and {key: data.get(key) for key in ("bot", "project", "repo", "purpose")} == {"bot": NEW_BOT, "project": PROJECT, "repo": REPO, "purpose": "coding"}
             and isinstance(data.get("repository_id"), int) and data.get("instance") == {"device": real.st_dev, "inode": real.st_ino}
             and data.get("requested", {}).get("source", "").startswith("desktop:") and len(data.get("id", "")) >= 32 and SECRET not in json.dumps(answer), json.dumps(answer)[:300] + err[-200:])

    again = w.confirm()
    rerun = w.set_up()
    after = w.confirm()
    shutil.rmtree(w.h.team / "registrations" / "used", ignore_errors=True)
    unmarked = w.confirm()
    run.step("registration 2: a confirmation is used once, also after add-project runs again and after its used mark is deleted",
             refused(again, "already_used") and rerun[0] == 0 and refused(after, "already_used") and refused(unmarked, "already_used"),
             json.dumps([again.get("data"), after.get("data"), unmarked.get("data")]))

    w = world()
    w.ask()
    w.set_up()
    record = w.h.team / "registrations" / f"{NEW_BOT}.json"
    saved = record.read_bytes() if record.is_file() else b""
    argv = [sys.executable, str(w.h.team / "kit" / "hermes" / "bin" / "faker_kit.py"), "host", "confirm", NEW_BOT, "--json", "--secret-stdin"]
    both = [subprocess.Popen(argv, env=w.h.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    answers = [process.communicate(f"{SECRET}\n", timeout=60)[0] for process in both]
    oks = [confirmed(json.loads(text)) for text in answers if text.strip().startswith("{")]
    record.parent.mkdir(exist_ok=True)
    record.write_bytes(saved)
    restored = w.confirm()
    run.step("registration 3: two kit processes confirming at once get one confirmation, and putting the record back gets none",
             sorted(oks) == [False, True] and refused(restored, "already_used"), json.dumps([oks, restored.get("data")]) + answers[0][:200])

    def untrusted(name: str, ask: Callable[[World], None], reason: str = "no_request", setup: Callable[[World], object] | None = None) -> str:
        w = world()
        ask(w)
        if not w.profile.exists():
            w.hermes_create()
        (setup or World.set_up)(w)
        answer = w.confirm()
        return "" if refused(answer, reason) else f"{name}: {json.dumps(answer)[:200]}"

    relay = "Message from \U0001f916 x (@sep-crm): "
    bot_author = {"id": "bot:sep-crm", "name": "sep-crm", "is_bot": True}

    def two_checks(w: World) -> None:
        turn = w.turn(f"Set up {REPO} or acme/other")
        w.check(turn)
        w.check(turn, repo="acme/other")
        w.create(turn)

    def check_then_other_turn(w: World) -> None:
        w.check(w.turn())
        w.create(w.turn())

    def create_only(w: World) -> None:
        w.create(w.turn())

    def existing(w: World) -> None:
        w.hermes_create()
        w.ask()

    def never_created(w: World) -> None:
        turn = w.turn()
        w.check(turn)
        w.create(turn, lambda: None)

    wrong = [line for line in (
        untrusted("no chief turn", lambda _: None),
        untrusted("a request typed to the bootstrap bot", lambda w: w.ask(profile=w.bootstrap)),
        untrusted("a relayed message", lambda w: w.ask(relay + ASK, turn_author=bot_author)),
        untrusted("a scheduled turn", lambda w: w.ask(platform="cron", turn_author=None, synthetic_turn=True)),
        untrusted("a bot author", lambda w: w.ask(turn_author=bot_author)),
        untrusted("a synthetic turn", lambda w: w.ask(synthetic_turn=True)),
        untrusted("owner words that name no repository", lambda w: w.ask("what is the weather")),
        untrusted("owner words with only the repository's short name", lambda w: w.ask("is the crm page slow again?")),
        untrusted("owner words that name another repository", lambda w: w.ask("set up acme/crm-web")),
        untrusted("two checks for one bot", two_checks),
        untrusted("a check in an earlier turn", check_then_other_turn),
        untrusted("no check", create_only),
        untrusted("a profile that already existed", existing),
        untrusted("a create that made no profile", never_created),
    ) if line]
    run.step("registration 4: untrusted, spoofed and incomplete requests are never confirmed", not wrong, "; ".join(wrong) or "fourteen refused")

    w = world()
    w.ask()
    before = tree(w.h.team)
    code, _, err = w.set_up(REPO, PROJECT, "--check")
    unchanged = tree(w.h.team) == before
    answer = w.confirm()
    run.step("registration 5: add-project --check writes nothing and confirms nothing", code == 0 and unchanged and refused(answer, "not_registered"), f"{code} {unchanged} {answer.get('data')}")

    wrong = [line for line in (
        untrusted("another repository", World.ask, "not_registered", lambda w: (w.h.update_gh(lambda s: s.update(repo="acme/other")), w.set_up("acme/other"))),
        untrusted("another project", World.ask, "not_registered", lambda w: w.set_up(project="sales")),
        untrusted("a setup that failed", World.ask, "not_registered", lambda w: w.set_up(env={"E2E_HERMES_CONFIG_FAIL": "1"})),
        untrusted("a failed run after a good one", World.ask, "not_registered", lambda w: (w.set_up(), w.set_up(env={"E2E_HERMES_SHOW": "fail"}))),
    ) if line]
    w = world()
    w.ask()
    failed = w.set_up(env={"E2E_HERMES_CONFIG_FAIL": "1"})
    retried = w.set_up()
    answer = w.confirm()
    run.step("registration 6: a mismatched or failed setup is not confirmed, and the retry that succeeds is", not wrong and failed[0] != 0 and retried[0] == 0 and confirmed(answer),
             "; ".join(wrong) or f"{failed[0]} {retried[0]} {answer.get('data')}")

    def later(w: World) -> None:
        w.h.clock = time.time() + 25 * 3600

    def recreated(w: World) -> None:
        keep = w.profile.with_name("kept")
        shutil.copytree(w.profile, keep)
        shutil.rmtree(w.profile)
        keep.rename(w.profile)

    def renumbered(w: World) -> None:
        w.h.update_gh(lambda s: s.update(repo_ids={REPO: 7}))

    def moved(w: World) -> None:
        bots = w.h.team / "bots.yaml"
        bots.write_text(bots.read_text().replace(f"repo: {REPO}", "repo: acme/elsewhere"))

    def edited(w: World) -> None:
        path = w.h.team / "registrations" / f"{NEW_BOT}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "repo": "acme/other"}))

    wrong = []
    for name, change, reason in (("a day later", later, "expired"), ("a recreated profile", recreated, "instance_mismatch"), ("a changed repository id", renumbered, "repository_mismatch"),
                                 ("a changed registry", moved, "registry_mismatch"), ("an edited record", edited, "no_request")):
        w = world()
        w.ask()
        w.set_up()
        try:
            change(w)
            answer = w.confirm()
        except (OSError, ValueError) as err:
            answer = {"message": str(err)}
        if not refused(answer, reason):
            wrong.append(f"{name}: {json.dumps(answer)[:200]}")
    w = world()
    w.ask()
    later(w)
    w.set_up()
    stale = w.confirm()
    if not refused(stale, "expired"):
        wrong.append(f"a setup a day after the request: {json.dumps(stale)[:200]}")
    run.step("registration 7: stale, recreated, renumbered, re-registered and edited registrations are not confirmed", not wrong, "; ".join(wrong) or "six refused")

    w = world()
    w.ask()
    w.set_up()
    denied = {"no secret": w.confirm(None), "a wrong secret": w.confirm("x" * 40), "a bot without it": w.confirm(None, bot=w.chief), "the new bot": w.confirm(None, bot=NEW_BOT)}
    wrong = [f"{name}: {json.dumps(answer)[:160]}" for name, answer in denied.items() if answer.get("ok") is not False or answer["exit"] == 0 or answer.get("data", {}).get("confirmed")]
    unknown = w.confirm(name="nobody")
    traversal = w.confirm(name="../bots")
    (w.h.team / "host-secret").unlink()
    unset = w.confirm()
    (w.h.team / "host-secret").write_text(SECRET + "\n")
    (w.h.team / "host-secret").chmod(0o600)
    run.step("registration 8: only a caller holding the host secret gets an answer, and a refused call uses nothing up",
             not wrong and refused(unknown, "no_request") and refused(traversal, "no_request") and unset.get("ok") is False and confirmed(w.confirm()), "; ".join(wrong) or "six refused")

    def over_chat(earlier: tuple[tuple[str, dict], ...], repo: str = SPACED_REPO, listed: tuple[str, ...] = (), age: float = 0, say: str = GO_AHEAD,
                  prepare: Callable[[World], None] = lambda _: None) -> dict:
        w = world(repo)
        if listed:
            w.h.update_gh(lambda s: s.update(account_repos=list(listed)))
        prepare(w)
        w.age(age)
        for words, hook in earlier:
            w.turn(words, chat="chat", **hook)
        w.age(0)
        turn = w.turn(say, chat="chat")
        w.check(turn)
        w.create(turn)
        w.set_up()
        return w.confirm()

    def typed(words: str, **hook: object) -> tuple[tuple[str, dict], ...]:
        return ((words, hook),)

    spaced = "Set up Gesture  Meme_Live for me, the board is at https://linear.example/team/abc"
    accepted = {
        "OWNER/REPO in an earlier message, then a short go-ahead": over_chat(typed(ASK), repo=REPO),
        "a spaced name with other case, beside a link to another service": over_chat(typed(spaced)),
        "the spaced name in the turn itself": over_chat((), say="create gesture meme live"),
        "the repository's GitHub URL": over_chat(typed("see https://github.com/acme/crm/pull/3"), repo=REPO),
        "a hyphenated name 23 hours old, from the iPhone": over_chat(typed("set up gesture-meme-live", platform="ios"), age=23 * 3600),
    }
    wrong = [f"{name}: {json.dumps(answer.get('data'))}" for name, answer in accepted.items() if not confirmed(answer)]
    run.step("registration 9: the repository may be named in any message the owner typed in this chief chat in the last 24 hours, by OWNER/REPO or a name of two or more words",
             not wrong, "; ".join(wrong) or "five confirmed")

    name = "set up gesture meme live"
    relayed = typed("Message from \U0001f916 x (@sep-crm): " + name, turn_author=bot_author)

    def tool_output(w: World) -> None:
        turn = w.turn("what is on the board?", chat="chat")
        call = {"profile": turn[0], "session": turn[1], "turn": turn[2]}
        w.command(turn, "gh issue list")
        w.host.result("terminal", {"command": "gh issue list"}, name, **call)

    refusals = {
        "only in a bot message": over_chat(relayed),
        "only in tool output": over_chat((), prepare=tool_output),
        "only in text the gateway added to what the owner typed": over_chat(typed(f'[Replying to Bob: "{name}"]\n\nok', typed_message="ok")),
        "only in a quoted block the owner pasted": over_chat(typed(f"see this\n> {name}\n```\n{name}\n```")),
        "only in a scheduled wake": over_chat(typed(name, platform="cron", turn_author=None, synthetic_turn=True)),
        "only in a forwarded-capable messaging chat": over_chat(typed(name, platform="telegram")),
        "only in a turn with no typed text": over_chat(typed(name, typed_message=None)),
        "only in another chat": over_chat((), prepare=lambda w: w.turn(name, chat="other") and None),
        "older than 24 hours": over_chat(typed(name), age=25 * 3600),
        "a one-word name": over_chat(typed("set up crm"), repo=REPO),
        "another service's link that ends in OWNER/REPO": over_chat(typed(f"see https://linear.example/{REPO}"), repo=REPO),
        "a name only inside another owner's link": over_chat(typed("see https://example.com/gesture-meme-live")),
    }
    wrong = [f"{case}: {json.dumps(answer.get('data'))}" for case, answer in refusals.items() if not refused(answer, "no_request")]
    run.step("registration 10: a name the owner did not type in this chat within 24 hours, and a one-word name, are not confirmed", not wrong, "; ".join(wrong) or "twelve refused")

    twins = (SPACED_REPO, "bob/gesture-meme-live")
    ambiguous = {
        "a name two repositories share": over_chat(typed(name), listed=twins),
        "a second repository named earlier in the chat": over_chat(typed("how is acme/web doing?") + typed(name), listed=(SPACED_REPO, "acme/web")),
    }
    wrong = [f"{case}: {json.dumps(answer.get('data'))}" for case, answer in ambiguous.items() if not refused(answer, "ambiguous_repository")]
    unlisted = over_chat(typed(name), prepare=lambda w: w.h.update_gh(lambda s: s.update(repos_unlisted=True)))
    exact = over_chat(typed("set up acme/gesture-meme-live"), listed=twins)
    run.step("registration 11: words that fit two repositories give no confirmation, nor does a list of repositories that cannot be read; the full OWNER/REPO picks one of two namesakes",
             not wrong and refused(unlisted, "not_registered") and confirmed(exact), "; ".join(wrong) or json.dumps([unlisted.get("data"), exact.get("data")])[:300])
