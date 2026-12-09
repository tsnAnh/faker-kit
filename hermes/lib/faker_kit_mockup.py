from __future__ import annotations

import re

from faker_kit_routing import CHANGES_LINE, REPOSITORY_CHANGE

DELIVERABLE_MOCKUP = re.compile(r"^DELIVERABLE:[ \t]*mockup\b.*$", re.M | re.I)
SURFACE_LINE = re.compile(r"^SURFACE:[ \t]*(\S.*?)[ \t]*$", re.M)
DEFAULT_SURFACE = "the surface the owner asked on (Slack thread, Desktop chat or other)"
SURFACE_NOTICE = (
    "the mockup brief had no SURFACE: line; the kit added `SURFACE: " + DEFAULT_SURFACE + "`; "
    "name the exact surface the owner asked on (for example `SURFACE: Slack thread C123/1700000000.1`) so the result goes back there"
)
MAX_INLINE_CHARS = 40_000
NONE_WORD = re.compile(r"none\b", re.I)
MOCKUP_FOOTER = (
    "\nMockup rule: this unit's deliverable is one mockup, not a pull request. Build it as a single self-contained HTML file: inline CSS and JS, no network, no build step. "
    "Do NOT open a pull request, push a branch for review or post a pull request comment. "
    "End by writing the full HTML in your final message inside one fenced ```html block, then one sentence on what it shows. "
    f"The HTML must fit in {MAX_INLINE_CHARS:,} characters: trim the mockup rather than commit a file. "
    "Never print a secret value.\n"
)
MOCKUP_RULE = MOCKUP_FOOTER.strip().removeprefix("Mockup rule: ")
SURFACE_FOOTER = "\nSurface: {surface}. The project bot returns your mockup there as viewable files, so your final message must carry the whole HTML.\n"
MOCKUP_WITH_PR = (
    "a mockup unit opens no pull request and is returned as one HTML file, so change the brief's line to `CHANGES: none: a mockup returned as one HTML file`, "
    "or delete `DELIVERABLE: mockup` if the unit really changes the repository"
)
MOCKUP_HANDOFF = (
    "mockup unit: when its session ends, read its final message at the `session` link launch printed and copy its one ```html block to a file <unit>.html in your working directory; "
    "send the chief that file's path and the brief's SURFACE line with message_agent so it displays the mockup inline (the chief renders HTML previews), "
    "return the file on that surface (Slack: upload it and a browser screenshot of it to the thread), then close the unit with "
    "printf '%s' \"<its final message>\" | faker-kit loop close <unit> --as verified --evidence -; "
    "never ask the owner to open a pull request for a mockup"
)
NO_HTML = (
    "the final message holds no complete ```html block, so the mockup is not delivered and nothing was changed; the session must write the full HTML in one fenced ```html block "
    f"of at most {MAX_INLINE_CHARS:,} characters in its final message"
)
TOO_LONG = (
    f"the html block is {{chars}} characters, over the {MAX_INLINE_CHARS:,} the mockup may take, so the mockup is not delivered and nothing was changed; "
    "ask the session to trim it and end with the full HTML again"
)
HTML_BLOCK = re.compile(r"^```html[ \t]*\n(<.*?)\n```[ \t]*$", re.I | re.M | re.S)


def is_mockup_brief(text: str) -> bool:
    return DELIVERABLE_MOCKUP.search(text) is not None


def with_surface(text: str) -> tuple[str, str | None]:
    if SURFACE_LINE.search(text) is not None:
        return text, None
    return DELIVERABLE_MOCKUP.sub(lambda found: f"{found.group(0)}\nSURFACE: {DEFAULT_SURFACE}", text, count=1), SURFACE_NOTICE


def surface_footer(brief: str) -> str:
    found = SURFACE_LINE.search(brief)
    return SURFACE_FOOTER.format(surface=found.group(1) if found else DEFAULT_SURFACE)


def mockup_problem(text: str) -> str | None:
    declared = CHANGES_LINE.search(text)
    return MOCKUP_WITH_PR if declared is not None and REPOSITORY_CHANGE.match(declared.group(1)) else None


def changes_notice(text: str) -> str | None:
    declared = CHANGES_LINE.search(text)
    if declared is not None and NONE_WORD.match(declared.group(1)):
        return None
    seen = re.sub(r"[\x00-\x1f\x7f]", " ", declared.group(0))[:80] if declared else "no CHANGES: line"
    return f"found: {seen}; launched as a mockup, which opens no pull request; the line to use: `CHANGES: none: a mockup returned as one HTML file`"


def delivered(message: str) -> str:
    block = HTML_BLOCK.search(message)
    if block is None:
        raise ValueError(NO_HTML)
    if len(block.group(1)) > MAX_INLINE_CHARS:
        raise ValueError(TOO_LONG.format(chars=len(block.group(1))))
    return f"mockup-delivered: {len(block.group(1))} characters of HTML"
