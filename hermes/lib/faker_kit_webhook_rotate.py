from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from faker_kit_env import parse_env_file, set_env
from faker_kit_gh import Refused, Runner
from faker_kit_guard.policy import Bot
from faker_kit_host import clean
from faker_kit_machine import Machine, github_events, route_url, routes, secret_env, session_route_name, session_secret
from faker_kit_session_link import LINK_COMMAND, linked_bots
from faker_kit_subscriptions import SubscriptionsError, sync_subscriptions
from faker_kit_webhook_heal import STATE_DIR, exclusive
from install_config import InstallError

LISTENER = ("platforms", "webhook")
UNDO_ERRORS = (Refused, InstallError, SubscriptionsError, OSError, ValueError, KeyError, TypeError)
HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)")


class Ports(Protocol):
    run: Runner
    home: Path
    root: Path

    def kept_machine(self) -> Machine | None: ...
    def secrets_known(self) -> tuple[str, ...]: ...
    def gateway_answers(self) -> bool: ...
    def listener_base(self) -> str: ...
    def signed_ping(self, url: str, secret: str, attempts: int = ...) -> int | str: ...
    def drop_static_routes(self, bot: str, listener: tuple[str, str]) -> None: ...
    def github_hook(self, repo: str, url: str, events: list[str], secret: str, renew_secret: bool = False) -> str: ...


def accepted(answer: int | str) -> bool:
    return isinstance(answer, int) and 200 <= answer < 300


class Rotation:
    def __init__(self, kit: Ports, bot: Bot) -> None:
        self.kit, self.bot, self.repo = kit, bot, str(bot.repo)
        self.known: tuple[str, ...] = ()

    def refused(self, why: str) -> Refused:
        return Refused(f"webhook rotation of {self.bot.project} did not start and nothing was changed: {why}")

    def cause(self, err: BaseException) -> str:
        text = str(err)
        if text.startswith("gh "):
            status = HTTP_STATUS.search(text)
            return f"GitHub answered HTTP {status[1]}" if status else "gh failed or did not answer"
        return clean(text, (*self.known, *self.kit.secrets_known()))

    def preflight(self) -> tuple[str, str]:
        machine = self.kit.kept_machine()
        if machine is None or not machine.webhook_url:
            raise self.refused("this machine has no public webhook address")
        old = parse_env_file(self.kit.root / ".env").get(secret_env(self.bot.name), "")
        if not old:
            raise self.refused(f"no webhook secret is saved for it; run faker-kit add-project {self.repo} --bot {self.bot.name} --project {self.bot.project}")
        self.known = (old, session_secret(old))
        if not self.kit.gateway_answers():
            raise self.refused("the gateway is not answering; run faker-kit gateway restart, then this command again")
        try:
            self.kit.run(["api", f"repos/{self.repo}/hooks?per_page=100"])
        except (Refused, OSError) as err:
            raise self.refused(f"the GitHub hooks of {self.repo} cannot be read ({self.cause(err)})") from None
        return machine.webhook_url, old

    def store(self, secret: str) -> None:
        set_env(self.kit.root, secret_env(self.bot.name), secret)
        sync_subscriptions(self.kit.root, self.bot.name, secret)
        self.kit.drop_static_routes(self.bot.name, LISTENER)

    def check_gateway(self, new: str, old: str) -> None:
        for name in routes(self.bot.name):
            url = f"{self.kit.listener_base()}/p/{self.bot.name}/webhooks/{name}"
            answer = self.kit.signed_ping(url, new)
            if not accepted(answer):
                raise Refused(f"route {name} answered {answer} to the new value; if the gateway still holds routes from its start, run faker-kit gateway restart first")
            if accepted(self.kit.signed_ping(url, old, 1)):
                raise Refused(f"route {name} still accepts the previous value; run faker-kit gateway restart first")

    def hook(self, base: str, name: str, secret: str) -> None:
        self.kit.github_hook(self.repo, route_url(base, self.bot.name, name), github_events(routes(self.bot.name)[name]), secret, renew_secret=True)

    def restore(self, base: str, old: str, touched: list[str]) -> list[str]:
        steps: list[tuple[str, Callable[[], None]]] = [("gateway routes", lambda: self.store(old))]
        steps += [(f"GitHub hook {name}", lambda name=name: self.hook(base, name, old)) for name in touched]
        failed = []
        for what, undo in steps:
            try:
                undo()
            except UNDO_ERRORS as err:
                failed.append(f"{what} ({self.cause(err)})")
        return failed

    def run(self) -> dict:
        base, old = self.preflight()
        new = secrets.token_urlsafe(32)
        self.known = (*self.known, new, session_secret(new))
        step, touched = "gateway routes", []
        try:
            self.store(new)
            self.check_gateway(new, old)
            for name in routes(self.bot.name):
                step = f"GitHub hook {name}"
                touched.append(name)
                self.hook(base, name, new)
        except BaseException as err:
            failed = self.restore(base, old, touched)
            if not isinstance(err, Exception):
                raise
            state = (f"Putting the previous value back also failed at: {'; '.join(failed)}. Run the same command again: it sets every part to one new value"
                     if failed else "The project is back on its previous value, which therefore still works; fix the cause and run the same command again")
            raise Refused(f"webhook rotation of {self.bot.project} failed at step {step} ({self.cause(err)}). {state}") from None
        return {
            "project": self.bot.project, "repo": self.repo, "rotated": True,
            "routes": [*routes(self.bot.name), session_route_name(self.bot.name)], "hooks": list(routes(self.bot.name)),
            "notice": "the previous value is rejected; sessions launched before this can no longer report, so follow them on GitHub"
                      + (f"; T3 sessions of {self.bot.project} report again once the owner links their Mac: ssh <this host> {LINK_COMMAND} | sh"
                         if self.bot.name in linked_bots(self.kit.home) else ""),
        }


def rotate(kit: Ports, bot: Bot) -> dict:
    with exclusive(kit.home / STATE_DIR) as free:
        rotation = Rotation(kit, bot)
        if not free:
            raise rotation.refused("a webhook check is running; run this command again in a few minutes")
        return rotation.run()
