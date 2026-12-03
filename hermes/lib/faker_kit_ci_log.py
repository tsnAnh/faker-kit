from __future__ import annotations

import re
from dataclasses import dataclass

from faker_kit_guard.policy import wrap_untrusted
from faker_kit_guard.t3code import SECRET_SHAPES
from faker_kit_incidents import fence, redact

KIT_OWNED = True

READ_BYTES = 400_000
READ_SECONDS = 20
MAX_NAMES = 8
NAME_CHARS = 120
EXCERPT_CHARS = 1400
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
STAMP = re.compile(r"\A\d{4}-\d{2}-\d{2}T[0-9:.]+Z ")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
JOB_ID = re.compile(r"/actions/runs/\d+/job/(\d+)")
SUMMARY_COUNT = re.compile(r"(\d+) (failed|passed|skipped|errors?|xfailed|xpassed)\b")
JEST = re.compile(r"Tests:\s+(?:.*?)(\d+) failed.*?(\d+) total")
VITEST = re.compile(r"Tests\s+(\d+) failed.*?\((\d+)\)")
FLUTTER = re.compile(r"\A\d{2}:\d{2} \+(\d+) (?:~\d+ )?-(\d+): Some tests failed")
GRADLE = re.compile(r"(\d+) tests completed, (\d+) failed")
XCTEST = re.compile(r"Executed (\d+) tests?, with (\d+) failures?")
NAME_LINES = (
    re.compile(r"\A(?:FAILED|ERROR) (\S.*?)(?: - .*)?\Z"),
    re.compile(r"\AFAIL (\S.*)\Z"),
    re.compile(r"\A[\u2715\u2717\u00d7] (\S.*?)(?: \(\d+ ?m?s\))?\Z"),
    re.compile(r"\A● (\S.*)\Z"),
    re.compile(r"\A--- FAIL: (\S+)"),
    re.compile(r"\ATest Case '(.+)' failed"),
    re.compile(r"\A(\S.* > \S.*) FAILED\Z"),
)


@dataclass(frozen=True)
class Excerpt:
    counts: str | None
    names: tuple[str, ...]

    def lines(self) -> list[str]:
        return [*([self.counts] if self.counts else []), *self.names]


def clean(line: str) -> str:
    return CONTROL.sub("", STAMP.sub("", ANSI.sub("", line))).strip()


def job_of(run: dict) -> int | None:
    found = JOB_ID.search(str(run.get("details_url") or ""))
    return int(found.group(1)) if found else None


COUNTERS = (
    (JEST, lambda found: (int(found[1]), int(found[2]))),
    (VITEST, lambda found: (int(found[1]), int(found[2]))),
    (FLUTTER, lambda found: (int(found[2]), int(found[1]) + int(found[2]))),
    (GRADLE, lambda found: (int(found[2]), int(found[1]))),
    (XCTEST, lambda found: (int(found[2]), int(found[1]))),
)


def told_counts(failed: int, total: int) -> str | None:
    return f"{failed} of {total} tests failed" if 0 < failed <= total else None


def counted(line: str) -> str | None:
    for pattern, read in COUNTERS:
        found = pattern.search(line)
        if found:
            return told_counts(*read(found))
    tally = {kind.rstrip("s"): int(number) for number, kind in SUMMARY_COUNT.findall(line)}
    if "passed" not in tally:
        return None
    return told_counts(tally.get("failed", 0), sum(tally.get(kind, 0) for kind in ("failed", "passed", "skipped", "error", "xfailed", "xpassed")))


def excerpt(text: str) -> Excerpt:
    lines = [clean(line) for line in text.splitlines()]
    counts = next((tally for line in reversed(lines) if line and (tally := counted(line))), None)
    names: list[str] = []
    for line in lines:
        for pattern in NAME_LINES:
            found = pattern.match(line)
            if found:
                name = fence(found.group(1), NAME_CHARS)
                if name and name not in names:
                    names.append(name)
                break
        if len(names) == MAX_NAMES:
            break
    return Excerpt(counts, tuple(names))


def fenced(source: str, found: Excerpt) -> str | None:
    lines = found.lines()
    if not lines:
        return None
    body = redact("\n".join(lines), (), SECRET_SHAPES)[:EXCERPT_CHARS]
    return wrap_untrusted(source, body)
