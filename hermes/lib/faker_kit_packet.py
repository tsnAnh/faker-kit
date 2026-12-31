from __future__ import annotations

import datetime
import json
import re
from dataclasses import replace

from faker_kit_guard.t3code import SECRET_SHAPES
from faker_kit_kanban import Header
from faker_kit_loop import LINE_BREAKS

PACKET_VERSION = 1
KINDS = ("change", "bug-fix")
MAX_PACKET_CHARS = 12_000
MAX_LINE = 300
MAX_DECISIONS = 30
MAX_OPEN_QUESTIONS = 10
MAX_OPTIONS = 6
MAX_ASSUMPTIONS = 20
SOURCE_ID_CHARS = 120
SURFACE_CHARS = 40
IDENT = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,39}\Z")
DATE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
TOP_KEYS = ("version", "kind", "goal", "done_means", "summary", "reproduction", "expected_behaviour", "decisions", "assumptions", "open_questions",
            "platforms", "users", "failure_behaviour")
CHANGE_LINES = ("goal", "done_means", "summary", "platforms", "users", "failure_behaviour")
BUG_FIX_LINES = ("goal", "done_means", "summary", "reproduction", "expected_behaviour")
SECTION_TITLE = "Requirements packet:"
SECTION_END = "End of requirements packet."
STORED = re.compile(re.escape(SECTION_TITLE) + r"\n(.*?)\n" + re.escape(SECTION_END), re.S)

SOURCE_FORM = '{"surface": "<chat surface, e.g. desktop>", "message_id": "<the owner message id>" or "form_id": "<the clarify form id>", "who": "<who decided, e.g. owner>"}'
FORMS = {
    "version": f'"version": {PACKET_VERSION}',
    "kind": '"kind": "change" or "bug-fix"',
    "goal": f'"goal": "<what the owner wants, one line, at most {MAX_LINE} characters>"',
    "done_means": f'"done_means": "<what the owner can see or do when it is done, one line, at most {MAX_LINE} characters>"',
    "summary": f'"summary": "<the one line the card shows, at most {MAX_LINE} characters>"',
    "platforms": '"platforms": "<which platforms, one line, or n/a: <why>>"',
    "users": '"users": "<who may use it, one line, or n/a: <why>>"',
    "failure_behaviour": '"failure_behaviour": "<what happens when it fails, one line, or n/a: <why>>"',
    "reproduction": f'"reproduction": "<how to see the bug, one line, at most {MAX_LINE} characters>"',
    "expected_behaviour": f'"expected_behaviour": "<what should happen instead, one line, at most {MAX_LINE} characters>"',
    "decisions": f'"decisions": [{{"id": "d1", "text": "<what the owner decided>", "source": {SOURCE_FORM}, "date": "YYYY-MM-DD"}}], at most {MAX_DECISIONS}; a change needs at least one',
    "decisions.id": '"id": "<lowercase letters, digits, - or _, at most 40, unique, e.g. d1; not-on-his-mac when the owner keeps this work off his Mac>"',
    "decisions.text": f'"text": "<what the owner decided, one line, at most {MAX_LINE} characters>"',
    "decisions.question": f'"question": "<the question the owner answered, one line, at most {MAX_LINE} characters>" (optional)',
    "decisions.date": '"date": "YYYY-MM-DD"',
    "decisions.source": f'"source": {SOURCE_FORM}',
    "decisions.source.surface": f'"surface": "<chat surface, at most {SURFACE_CHARS} characters>"',
    "decisions.source.message_id": f'"message_id": "<the owner message id, at most {SOURCE_ID_CHARS} characters>" (or "form_id", exactly one of the two)',
    "decisions.source.form_id": f'"form_id": "<the clarify form id, at most {SOURCE_ID_CHARS} characters>" (or "message_id", exactly one of the two)',
    "decisions.source.who": '"who": "<who decided, e.g. owner>"',
    "assumptions": f'"assumptions": ["<one line, at most {MAX_LINE} characters>", ...], at most {MAX_ASSUMPTIONS}',
    "open_questions": '"open_questions": [] (an open question is answered by the owner first; the answer becomes a decision with the same id)',
    "open_questions.id": '"id": "<lowercase letters, digits, - or _, at most 40, unique>"',
    "open_questions.text": f'"text": "<the question, one line, at most {MAX_LINE} characters>"',
    "open_questions.options": f'"options": ["<option>", "<option>", ...], 2 to {MAX_OPTIONS} one-line options',
    "open_questions.recommended": '"recommended": "<one of the options, the same text>"',
}
EXAMPLE = {
    "version": PACKET_VERSION, "kind": "change", "goal": "Admins can export the catalog as CSV", "done_means": "The catalog page has an Export button that downloads a CSV",
    "summary": "CSV export on the catalog page for admins", "decisions": [{"id": "d1", "text": "Only admins see the Export button",
                                                                           "source": {"surface": "desktop", "message_id": "m42", "who": "owner"}, "date": "2027-01-01"}],
    "assumptions": [], "open_questions": [], "platforms": "web", "users": "admins", "failure_behaviour": "an error toast and no file",
}


OFF_MAC = re.compile(r"\bnot-on-(?:his-|her-|their-|the-|my-)?mac\b", re.IGNORECASE)


SOURCE_ONLY_DECISION = "t3-source-only"
SOURCE_ONLY_REFUSAL = (
    "unit {unit} is source-only by the owner's decision " + SOURCE_ONLY_DECISION + ", and nothing was launched, on T3 Code or in the cloud, "
    "because no launch can stop a T3 Code thread from running the project's code on the owner's Mac. Missing: a T3 launch option that removes the shell and every "
    "other executing tool; a block on commands that Claude allow rules already approve; a block on git and package hooks; and a block on the scripts and hooks T3 Code "
    "runs when it makes a worktree. Do not reword the brief, move the unit or pick another backend or account; tell the owner the unit waits for that enforcement"
)


class PacketError(ValueError):
    pass


def generic(path: str) -> str:
    return re.sub(r"\[\d+\]", "", path)


def form_for(path: str) -> str:
    return FORMS.get(generic(path)) or f"one of the fields {', '.join(TOP_KEYS)}"


def one_line(value: object, limit: int = MAX_LINE) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or len(text) > limit or not text.isprintable() or any(ch in LINE_BREAKS for ch in value):
        return None
    return None if SECRET_SHAPES.search(text) else text


class Problems:
    def __init__(self) -> None:
        self.found: list[str] = []

    def add(self, path: str, why: str) -> None:
        self.found.append(f"{path}: {why}; accepted: {form_for(path)}")

    def line(self, path: str, value: object, limit: int = MAX_LINE) -> str | None:
        if value is None:
            self.add(path, "missing")
            return None
        text = one_line(value, limit)
        if text is None:
            self.add(path, f"must be plain one-line text of at most {limit} characters with no token or key")
        return text


def check_source(problems: Problems, path: str, raw: object) -> dict | None:
    if not isinstance(raw, dict):
        problems.add(path, "missing" if raw is None else "must be an object")
        return None
    unknown = sorted(set(raw) - {"surface", "message_id", "form_id", "who"})
    for name in unknown:
        problems.add(f"{path}.{name}", "is not a known field")
    surface = problems.line(f"{path}.surface", raw.get("surface"), SURFACE_CHARS)
    who = problems.line(f"{path}.who", raw.get("who"), SURFACE_CHARS)
    given = [name for name in ("message_id", "form_id") if raw.get(name) is not None]
    if len(given) != 1:
        problems.add(f"{path}.message_id", "needs exactly one of message_id and form_id" + (" (found both)" if given else " (found neither)"))
        return None
    found = problems.line(f"{path}.{given[0]}", raw[given[0]], SOURCE_ID_CHARS)
    return {"surface": surface, given[0]: found, "who": who} if surface and found and who else None


def check_decision(problems: Problems, path: str, raw: object) -> dict | None:
    if not isinstance(raw, dict):
        problems.add(path, "must be an object")
        return None
    for name in sorted(set(raw) - {"id", "text", "question", "source", "date"}):
        problems.add(f"{path}.{name}", "is not a known field")
    ident = raw.get("id")
    if not isinstance(ident, str) or not IDENT.match(ident):
        problems.add(f"{path}.id", "missing" if ident is None else "is not a valid id")
        ident = None
    text = problems.line(f"{path}.text", raw.get("text"))
    question = None if raw.get("question") is None else problems.line(f"{path}.question", raw["question"])
    date = raw.get("date")
    if not isinstance(date, str) or not DATE.match(date):
        problems.add(f"{path}.date", "missing" if date is None else "is not a YYYY-MM-DD date")
        date = None
    else:
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            problems.add(f"{path}.date", "is not a real date")
            date = None
    source = check_source(problems, f"{path}.source", raw.get("source"))
    if not (ident and text and date and source) or (raw.get("question") is not None and question is None):
        return None
    return {"id": ident, "text": text, **({"question": question} if question else {}), "source": source, "date": date}


def check_question(problems: Problems, path: str, raw: object) -> dict | None:
    if not isinstance(raw, dict):
        problems.add(path, "must be an object")
        return None
    for name in sorted(set(raw) - {"id", "text", "options", "recommended"}):
        problems.add(f"{path}.{name}", "is not a known field")
    ident = raw.get("id")
    if not isinstance(ident, str) or not IDENT.match(ident):
        problems.add(f"{path}.id", "missing" if ident is None else "is not a valid id")
        ident = None
    text = problems.line(f"{path}.text", raw.get("text"))
    options = raw.get("options")
    clean: list[str] = []
    if not isinstance(options, list) or not 2 <= len(options) <= MAX_OPTIONS:
        problems.add(f"{path}.options", "missing" if options is None else f"must be a list of 2 to {MAX_OPTIONS} options")
    else:
        for at, option in enumerate(options):
            line = problems.line(f"{path}.options[{at}]", option)
            if line:
                clean.append(line)
    recommended = problems.line(f"{path}.recommended", raw.get("recommended"))
    if recommended is not None and clean and recommended not in clean:
        problems.add(f"{path}.recommended", "is not one of the options")
        recommended = None
    if not (ident and text and recommended) or not isinstance(options, list) or len(clean) != len(options):
        return None
    return {"id": ident, "text": text, "options": clean, "recommended": recommended}


def unresolved(question: dict, path: str) -> str:
    return (f"{path} (id {question['id']}): the owner has not answered \"{question['text']}\"; ask the owner through the clarify form "
            f"(options: {' | '.join(question['options'])}; recommended: {question['recommended']}), store the answer as a decision with the id {question['id']}, "
            f"and hand out the packet with open_questions empty")


def check_packet(raw: object) -> dict:
    problems = Problems()
    if not isinstance(raw, dict):
        raise PacketError(f"the requirements packet must be one JSON object; accepted: {json.dumps(EXAMPLE, ensure_ascii=False)}")
    for name in sorted(set(raw) - set(TOP_KEYS)):
        problems.add(name, "is not a known field")
    if raw.get("version") != PACKET_VERSION or isinstance(raw.get("version"), bool):
        problems.add("version", "missing" if raw.get("version") is None else f"is not the supported version {PACKET_VERSION}")
    kind = raw.get("kind")
    if kind not in KINDS:
        problems.add("kind", "missing" if kind is None else "is not a known kind")
    packet: dict[str, object] = {"version": PACKET_VERSION, "kind": kind}
    required = BUG_FIX_LINES if kind == "bug-fix" else CHANGE_LINES
    optional = [name for name in ("reproduction", "expected_behaviour", "platforms", "users", "failure_behaviour") if name not in required and raw.get(name) is not None]
    for name in (*required, *optional):
        value = problems.line(name, raw.get(name))
        if value is not None:
            packet[name] = value
    decisions: list[dict] = []
    raw_decisions = raw.get("decisions", [])
    if not isinstance(raw_decisions, list) or len(raw_decisions) > MAX_DECISIONS:
        problems.add("decisions", f"must be a list of at most {MAX_DECISIONS} decisions")
    else:
        for at, item in enumerate(raw_decisions):
            decision = check_decision(problems, f"decisions[{at}]", item)
            if decision:
                decisions.append(decision)
        ids = [d["id"] for d in decisions]
        for ident in sorted({i for i in ids if ids.count(i) > 1}):
            problems.add("decisions", f"id {ident} is used twice")
        if kind == "change" and not raw_decisions:
            problems.add("decisions", "a change needs the owner's decisions, and the list is empty")
    packet["decisions"] = decisions
    assumptions = raw.get("assumptions", [])
    clean_assumptions: list[str] = []
    if not isinstance(assumptions, list) or len(assumptions) > MAX_ASSUMPTIONS:
        problems.add("assumptions", f"must be a list of at most {MAX_ASSUMPTIONS} one-line texts")
    else:
        for at, item in enumerate(assumptions):
            line = problems.line(f"assumptions[{at}]", item)
            if line:
                clean_assumptions.append(line)
    packet["assumptions"] = clean_assumptions
    questions = raw.get("open_questions", [])
    clean_questions: list[dict] = []
    if not isinstance(questions, list) or len(questions) > MAX_OPEN_QUESTIONS:
        problems.add("open_questions", f"must be a list of at most {MAX_OPEN_QUESTIONS} questions")
    else:
        for at, item in enumerate(questions):
            question = check_question(problems, f"open_questions[{at}]", item)
            if question:
                clean_questions.append(question)
                problems.found.append(unresolved(question, f"open_questions[{at}]"))
    packet["open_questions"] = clean_questions
    if problems.found:
        raise PacketError("the requirements packet is refused:\n" + "\n".join(f"- {line}" for line in problems.found))
    ordered = {name: packet[name] for name in TOP_KEYS if name in packet}
    if len(json.dumps(ordered, ensure_ascii=False, separators=(",", ":"))) > MAX_PACKET_CHARS:
        raise PacketError(f"the requirements packet is longer than {MAX_PACKET_CHARS} characters; shorten the texts, one line each")
    return ordered


def parse_packet(text: str) -> dict:
    if len(text) > MAX_PACKET_CHARS * 2:
        raise PacketError(f"the packet file is longer than {MAX_PACKET_CHARS * 2} characters; it is one JSON object of one-line texts")
    try:
        raw = json.loads(text)
    except ValueError as err:
        raise PacketError(f"the packet file is not valid JSON ({err}); accepted: one JSON object, for example {json.dumps(EXAMPLE, ensure_ascii=False)}") from None
    return check_packet(raw)


def compact(packet: dict) -> str:
    return json.dumps(packet, ensure_ascii=False, separators=(",", ":"))


def source_text(source: dict) -> str:
    place = f"{source['surface']}:{source['message_id']}" if "message_id" in source else f"{source['surface']}:form:{source['form_id']}"
    return f"{place} by {source['who']}"


def owner_decisions_line(packet: dict) -> str:
    entries = [f"{d['id']}: {d['text']} ({source_text(d['source'])}, {d['date']})" for d in packet["decisions"]]
    if packet["kind"] == "bug-fix":
        entries.append(f"bug fix, expected behaviour: {packet['expected_behaviour']} (reproduction: {packet['reproduction']})")
        return "; ".join(entries) if packet["decisions"] else f"none: {entries[0]}"
    return "; ".join(entries)


def decision_bullets(packet: dict) -> list[str]:
    lines = [f"- {d['text']} ({d['source']['who']}, {d['date']})" for d in packet["decisions"]]
    plain = (("Goal", "goal"), ("Done means", "done_means"), ("Expected behaviour", "expected_behaviour"), ("Reproduction", "reproduction"),
             ("Platforms", "platforms"), ("Failure behaviour", "failure_behaviour"))
    return [*lines, *(f"{label}: {packet[key]}" for label, key in plain if packet.get(key))]


def normalised(text: str) -> str:
    return " ".join(text.casefold().split()).rstrip("?.! ")


def answered(packet: dict, ident: str | None, question: str | None) -> dict | None:
    wanted = normalised(question) if question else None
    for decision in packet["decisions"]:
        if ident and decision["id"] == ident:
            return decision
        if wanted and wanted in (normalised(decision["text"]), normalised(decision.get("question") or "")):
            return decision
    return None


def with_answer(packet: dict, ident: str, question: str, answer: str, source: dict, today: str) -> dict:
    held = answered(packet, ident, question)
    if held is not None:
        raise PacketError(f"the packet already holds this answer as decision {held['id']}: {held['text']} ({source_text(held['source'])}, {held['date']}); do not ask the owner again")
    raw = {**packet, "decisions": [*packet["decisions"], {"id": ident, "text": answer, "question": question, "source": source, "date": today}]}
    return check_packet(raw)


def hidden_json(packet: dict) -> str:
    return compact(packet).replace("--", "\\u002d\\u002d")


def parse_stored(text: str) -> dict | None:
    try:
        raw = json.loads(text)
    except ValueError:
        return None
    return raw if isinstance(raw, dict) else None


def keeps_off_mac(*headers: Header | None) -> bool:
    for header in headers:
        if header is None:
            continue
        packet = packet_of(header)
        if any(OFF_MAC.search(str(d.get("id"))) for d in (packet or {}).get("decisions", ())) or OFF_MAC.search(header.fields.get("Decisions", "")):
            return True
    return False


def source_only(header: Header) -> bool:
    decisions = (packet_of(header) or {}).get("decisions", ())
    return any(d.get("id") == SOURCE_ONLY_DECISION and str(d["source"]["who"]).lower() == "owner" for d in decisions)


def packet_of(header: Header) -> dict | None:
    found = STORED.search(header.text)
    return parse_stored(header.packet) if header.packet else parse_stored(found.group(1)) if found else None


def with_packet(header: Header, packet: dict) -> Header:
    return replace(header, packet=hidden_json(packet), text=STORED.sub("", header.text).strip("\n"))
