from __future__ import annotations

import re
from dataclasses import replace

from faker_kit_guard.policy import wrap_untrusted
from faker_kit_kanban import Card, Header

SECTION_TITLE = "Session summary (a claim, not proof):"
SECTION_END = "End of session summary."
STEER_TITLE = "Session steer:"
OWNER_HOLD_FIELD = "Owner-hold"
SUMMARY_BACK = "When this is done, post a new pull request comment that starts `Closing summary:` and covers this message, "
REPORT_BACK = SUMMARY_BACK + "run the status command from your first message again with `done` (or `failed`), and end with that full summary as your last message."
THREAD_BACK = SUMMARY_BACK + "and end with that full summary as your last message."
STORED = re.compile(re.escape(SECTION_TITLE) + r"\nRead at (\S+) at head (\S+)\n(.*?)\n" + re.escape(SECTION_END), re.S)
STEERED = re.compile(re.escape(STEER_TITLE) + r" asked session (\S+) at (\S+) for a closing summary\.")
FOLLOWUP_TITLE = "Conflict follow-up:"
FOLLOWUP = re.compile(r"(?m)^" + re.escape(FOLLOWUP_TITLE) + r" head ([0-9a-f]{40}) (\S+)$")
CI_FOLLOWUP_TITLE = "CI follow-up:"
CI_FOLLOWUP = re.compile(r"(?m)^" + re.escape(CI_FOLLOWUP_TITLE) + r" head ([0-9a-f]{40}) (\S+)$")
VERIFY_FOLLOWUP_TITLE = "Verification follow-up:"
VERIFY_FOLLOWUP = re.compile(r"(?m)^" + re.escape(VERIFY_FOLLOWUP_TITLE) + r" head ([0-9a-f]{40}) (\S+)$")

NOTE_LINE = re.compile(r"(?m)^Summary note \(([0-9a-f]{12})\): .*$")


def appended(text: str, section: str) -> str:
    return (text.rstrip("\n") + "\n\n" if text.strip() else "") + section


def carry_sections(old: str, new: str) -> str:
    for found in (STORED.search(old), STEERED.search(old), *FOLLOWUP.finditer(old), *CI_FOLLOWUP.finditer(old), *VERIFY_FOLLOWUP.finditer(old), *NOTE_LINE.finditer(old)):
        if found and found.group(0) not in new:
            new = appended(new, found.group(0))
    return new


def with_summary(header: Header, text: str, head: str, read_at: str) -> Header | None:
    held = STORED.search(header.text)
    if held and held.group(2) == head and held.group(3) == text:
        return None
    section = f"{SECTION_TITLE}\nRead at {read_at} at head {head}\n{text}\n{SECTION_END}"
    if held:
        return replace(header, text=header.text[:held.start()] + section + header.text[held.end():])
    return replace(header, text=appended(header.text, section))


def with_report_back(message: str, back: str = REPORT_BACK) -> str:
    return f"{message}\n\n{back}"


def owner_hold(header: Header, head: str) -> str:
    at, _, reason = header.fields.get(OWNER_HOLD_FIELD, "").partition(" ")
    return reason if at == head else ""


def with_owner_hold(header: Header, head: str, reason: str) -> Header:
    return header.with_fields({OWNER_HOLD_FIELD: f"{head} {reason}" if reason else None})


def mac_takeover_line(bot: str, card: Card, number: int, branch: str) -> str:
    again = f"{card.slug}-2"
    return (f"faker-kit loop land: #{number} (unit {card.slug}) is green, but the cloud checked it twice and did not approve it, and the cloud has no Mac, simulator or device. "
            f"Hand it to the owner's Mac once, now and without asking: write ~/.hermes/faker-kit/briefs/{bot}/{again}.md with the line `NEEDS-MAC-TEST: yes <what to run>` and the order to continue "
            f"pull request #{number} on its own branch {branch}, read its newest `Verification: changes needed` comment, run the changed feature for real "
            "with the project's verification skill, fix what is wrong, and post one comment with the screenshots and results and then a new closing summary, opening no second pull request. "
            f"Then run faker-kit loop close {card.slug} --as superseded --reason \"continued on the Mac by {again}\", faker-kit loop unit {again} --title \"<the unit's title>\" --pr {number}, "
            "and launch the brief (references/t3code.md). The kit checks the result and merges it. When T3 Code is not connected, tell the chief that the owner's Mac must be on")


def closing_line(bot: str, card: Card, event: str, text: str) -> str:
    return (f"faker-kit session: unit {card.slug} (card {card.id}) {event}. This is its full closing message. Check it against the brief and what you asked for. When something is missing, "
            f"or it asks what the card, the packet or the repository settles, write the text into ~/.hermes/faker-kit/briefs/{bot}/followup-{card.slug}.md and run "
            f"faker-kit session followup {card.slug} --text-file <that file>; when nothing is, do nothing about it.\n"
            + wrap_untrusted(f"session of unit {card.slug}", text))


def steered(header: Header) -> bool:
    return STEERED.search(header.text) is not None


def with_steer(header: Header, session: str, at: str) -> Header:
    return replace(header, text=appended(header.text, f"{STEER_TITLE} asked session {session} at {at} for a closing summary."))


def steered_at(header: Header) -> str | None:
    found = STEERED.search(header.text)
    return found.group(2) if found else None


def conflict_followups(header: Header) -> tuple[tuple[str, str], ...]:
    return tuple((found.group(1), found.group(2)) for found in FOLLOWUP.finditer(header.text))


def with_conflict_followup(header: Header, head: str, at: str) -> Header:
    return replace(header, text=appended(header.text, f"{FOLLOWUP_TITLE} head {head} {at}"))


def ci_followups(header: Header) -> tuple[tuple[str, str], ...]:
    return tuple((found.group(1), found.group(2)) for found in CI_FOLLOWUP.finditer(header.text))


def with_ci_followup(header: Header, head: str, at: str) -> Header:
    return replace(header, text=appended(header.text, f"{CI_FOLLOWUP_TITLE} head {head} {at}"))


def with_notes(header: Header, notes: list[tuple[str, str]]) -> Header | None:
    held = {found.group(1) for found in NOTE_LINE.finditer(header.text)}
    fresh = [(ident, quote) for ident, quote in notes if ident not in held]
    if not fresh:
        return None
    text = header.text
    for ident, quote in fresh:
        text = appended(text, f"Summary note ({ident}): {quote}")
    return replace(header, text=text)


def verify_followups(header: Header) -> tuple[tuple[str, str], ...]:
    return tuple((found.group(1), found.group(2)) for found in VERIFY_FOLLOWUP.finditer(header.text))


def with_verify_followup(header: Header, head: str, at: str) -> Header:
    return replace(header, text=appended(header.text, f"{VERIFY_FOLLOWUP_TITLE} head {head} {at}"))
