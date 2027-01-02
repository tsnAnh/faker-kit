from __future__ import annotations

import re
from dataclasses import dataclass

from faker_kit_ci_rule import CI_FOOTER, CI_RULE
from faker_kit_coding_rule import SESSION_CODING_FOOTER, SESSION_CODING_RULE
from faker_kit_mockup import MOCKUP_FOOTER, MOCKUP_RULE, surface_footer
from faker_kit_review import REVIEW_FOOTER
from faker_kit_routing import is_review_brief

BRIEF_NOTICE_CHARS = 6_000
BRIEF_NOTICE = "brief is {chars} chars; the usual brief is under 3,000: cut recited rules and hypotheses"
CHARS_PER_TOKEN = 4
CI_WAIT_NOTICE = (
    "the brief tells the session to wait for, watch or reach green CI: it never waits for CI (the kit and you watch it) and ends after its push; "
    "ask for the repository's local checks to pass and be named instead"
)
CI_WAIT = re.compile(
    r"\b(?:(?:wait|watch|poll|monitor|babysit)\b[^.\n]{0,40}?\b(?:CI|checks?|workflows?|pipelines?|builds?|green)"
    r"|(?:until|till|get|make|keep|reach)\b[^.\n]{0,40}?\bgreen"
    r"|green\s+(?:CI|builds?|checks?|pipelines?|tests?))\b",
    re.I,
)
NEGATION = re.compile(r"\b(?:never|not|no|nor|without)\b|n't", re.I)
NEGATION_REACH = 30

ANDON_FOOTER = (
    "\n\nStop rule: before every push run `gh api 'repos/{repo}/issues?labels=agent:andon&state=open' --jq length`; "
    "if not 0, push nothing, say so and end.\n"
    "Never read or print a secret or merge. Subagents: Sonnet at medium, never xhigh, max or Opus.\n"
    "Label rule: when you open your pull request add the label `faker-kit` (create it if missing), "
    "check it is there, put `Label: faker-kit` in the body, and label no other.\n"
)
MOCKUP_ANDON_FOOTER = (
    "\n\nStop rule: before you build run `gh api 'repos/{repo}/issues?labels=agent:andon&state=open' --jq length`; "
    "if not 0, build nothing, say so and end.\n"
    "Never read or print a secret or merge. Subagents: Sonnet at medium, never xhigh, max or Opus.\n"
)
LOCAL_RULE = (
    "Local session rule, which wins over any other line here: you run on the owner's machine, in your own clone of {repo}, on the unit's branch. Work only in this folder. "
    "You have no GitHub access: commit on this branch and end your turn, and the kit checks the commits, pushes them and opens the one draft pull request. "
    "Never push, merge, open a pull request or read or print a secret. Before your last commit run what the pull request workflows run, format check included. "
    "Nobody answers questions: take the safest default. End with one message: first a line `Title: <pull request title>`, then what changed and why, "
    "then `Closing summary:` with Done, Skipped, Defaults taken, Owner decisions, Blockers; a check you could not run starts Blockers: `local checks not run: <check>, <why>`.\n\n"
)
SCOPE_FOOTER = (
    "\nScope rule: implement and verify the declared repository change only. No standalone mockups, reports or ops. "
    "If there is no repo change or a required approval is missing, report it to the project bot. Make no edits and open no PR.\n"
)
SUMMARY_FOOTER = (
    "\nClosing summary rule: for an open PR, post a comment starting `Closing summary:` with Done, Skipped, Defaults taken, Owner decisions, Blockers. "
    "For in-scope work, open a ready PR, or a draft with that summary if you cannot finish. "
    "Whatever the brief says, the pull request body's first line is `Unit: <unit-id>`. "
    "Never ask on a technical or implementation question: copy the existing pattern or take the safest default, and list it with why under Defaults taken. "
    "Owner decisions is only for spending money or changing billing or limits, publishing or releasing to users or a store, an account or credential only the owner can give, "
    "deleting user data, a legal call, or a product scope change the owner did not ask for; name the choice and your default, else write `none`. "
    "A check you could not run starts Blockers: `local checks not run: <check>, <why>`.\n"
)
SUMMARY_RULE = SUMMARY_FOOTER.strip().removeprefix("Closing summary rule: ")
STATUS_FIELDS = "-d 'unit={unit}&launch={nonce}&key={key}&state=STATE' --data-urlencode \"note=ONE LINE\" --retry 9 --retry-delay 10"
STATUS_COMMAND = "curl -sS -m 20 --retry 3 '{url}' -H 'X-Gitlab-Token: {token}' " + STATUS_FIELDS
MAC_STATUS_COMMAND = 'curl -K "$HOME/.config/faker-kit/session-{bot}.curl" ' + STATUS_FIELDS
STATUS_FOOTER = (
    "\nStatus rule: run this to report, never print or commit its token: `{command}`. STATE: `working` when you start and before a long build, "
    "`blocked` only for a missing credential or service (note: which), never a question: take the safest default, "
    "`{done}, `failed` when you cannot deliver (note: why). If it fails, go on.\n"
)
DONE_PULL = "done` once the pull request is open or updated, your summary is posted and each check ran or is named as not run"
DONE_MOCKUP = "done` once your final message holds the HTML block"
STATUS_PLACEHOLDERS = {"token": "<token>", "nonce": "<launch>", "key": "<key>"}
UNIT_PLACEHOLDER = "<unit-id>"
ANY_UNIT = r"(?:<unit-id>|[a-z0-9][a-z0-9-]*)"
FAKER_FOOTER = (
    "\nFaker-mode rule: smallest change; no documentation file or code comment but a non-obvious why.\n"
)
FAKER_RULE = FAKER_FOOTER.strip().removeprefix("Faker-mode rule: ")


@dataclass(frozen=True)
class Part:
    name: str
    text: str
    held_by_brief: bool = False


def status_footer(url: str, unit: str, token: str, nonce: str, key: str, mockup: bool = False, mac_bot: str | None = None) -> str:
    command = (MAC_STATUS_COMMAND.format(bot=mac_bot, unit=unit, nonce=nonce, key=key) if mac_bot is not None
               else STATUS_COMMAND.format(url=url, unit=unit, token=token, nonce=nonce, key=key))
    return STATUS_FOOTER.format(command=command, done=DONE_MOCKUP if mockup else DONE_PULL)


def placeholder_status(url: str, unit: str, mockup: bool = False, mac_bot: str | None = None) -> str:
    return status_footer(url, unit, **STATUS_PLACEHOLDERS, mockup=mockup, mac_bot=mac_bot)


def parts_of(brief: str, repo: str, unit: str | None = None, previous: str | None = None, status: str = "", refs: str = "", mockup: bool = False, local: bool = False) -> list[Part]:
    def named(text: str) -> str:
        return text.replace(UNIT_PLACEHOLDER, unit) if unit else text

    if is_review_brief(brief):
        return [Part("brief", brief), *([Part("previous attempt", previous)] if previous else []), Part("review rule", REVIEW_FOOTER),
                *([Part("reference images", refs)] if refs else [])]
    footers = (("mockup rule", MOCKUP_RULE, MOCKUP_FOOTER),) if mockup else (
        ("closing summary", SUMMARY_RULE, SUMMARY_FOOTER),
        ("CI", CI_RULE, CI_FOOTER),
        ("faker-mode rule", FAKER_RULE, FAKER_FOOTER),
        ("coding rule", SESSION_CODING_RULE, SESSION_CODING_FOOTER),
    )
    asked = [Part("brief", brief), *([Part("previous attempt", previous)] if previous else [])]
    parts = ([Part("local session", LOCAL_RULE.format(repo=repo)), *asked] if local
             else [*asked, Part("andon", (MOCKUP_ANDON_FOOTER if mockup else ANDON_FOOTER).format(repo=repo))])
    if not mockup:
        parts.append(Part("scope", SCOPE_FOOTER))
    for name, rule, footer in footers[2:] if local else footers:
        held = re.search(re.escape(rule).replace(re.escape(UNIT_PLACEHOLDER), ANY_UNIT), brief) is not None
        parts.append(Part(name, "" if held else named(footer), held))
    if mockup:
        parts.append(Part("mockup surface", surface_footer(brief)))
    parts = [*parts, Part("reference images", refs)] if refs else parts
    return [*parts, Part("status", status)] if status else parts


def prompt_of(brief: str, repo: str, unit: str | None = None, previous: str | None = None, status: str = "", refs: str = "", mockup: bool = False, local: bool = False) -> str:
    return "".join(part.text for part in parts_of(brief, repo, unit, previous, status, refs, mockup, local))


def tokens_of(chars: int) -> int:
    return -(-chars // CHARS_PER_TOKEN)


def describe(brief: str, repo: str, unit: str | None = None, previous: str | None = None, status: str = "", refs: str = "", mockup: bool = False, local: bool = False) -> dict[str, object]:
    parts = parts_of(brief, repo, unit, previous, status, refs, mockup, local)
    total = sum(len(part.text) for part in parts)
    return {
        "prompt": "".join(part.text for part in parts),
        "components": [{"name": part.name, "chars": len(part.text), "tokens": tokens_of(len(part.text)), "held_by_brief": part.held_by_brief} for part in parts],
        "fixed_chars": total - len(brief),
        "total_chars": total,
        "total_tokens": tokens_of(total),
    }


def brief_notice(brief: str) -> str | None:
    return BRIEF_NOTICE.format(chars=len(brief)) if len(brief) > BRIEF_NOTICE_CHARS else None


def ci_wait_notice(brief: str) -> str | None:
    own = brief.replace(CI_RULE, "").replace(SUMMARY_RULE, "")
    for found in CI_WAIT.finditer(own):
        if not NEGATION.search(own[max(0, found.start() - NEGATION_REACH):found.start()]):
            return CI_WAIT_NOTICE
    return None
