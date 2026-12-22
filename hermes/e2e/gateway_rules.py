from __future__ import annotations

import re

MISSING = object()


def field_of(name: str, payload: dict, event: str | None) -> object:
    if name == "event_type":
        return event
    found: object = payload
    for part in name.split("."):
        found = found.get(part, MISSING) if isinstance(found, dict) else MISSING
    return found


def holds(spec: dict, payload: dict, event: str | None) -> bool:
    if "all" in spec:
        return all(holds(item, payload, event) for item in spec["all"])
    if "any" in spec:
        return any(holds(item, payload, event) for item in spec["any"])
    found = field_of(spec["field"], payload, event)
    if "exists" in spec:
        return (found is not MISSING) is bool(spec["exists"])
    if "equals" in spec:
        return found == spec["equals"]
    if "not_equals" in spec:
        return found != spec["not_equals"]
    if "in" in spec:
        return found in spec["in"]
    return found is not MISSING and re.search(spec["regex"], str(found)) is not None


def filters_pass(route: dict, payload: dict, event: str | None) -> bool:
    return all(holds(spec, payload, event) for spec in route.get("filters") or [])


def accepts(route: dict, event: str | None) -> bool:
    return "*" in route["events"] or event in route["events"]


def wakes(route: dict, payload: dict, event: str | None) -> bool:
    return not route.get("wake") or holds(route["wake"], payload, event)


def text_of(route: dict, payload: dict, event: str) -> str:
    def shown(match: re.Match[str]) -> str:
        found = field_of(match[1], payload, event)
        return match[0] if found is MISSING else str(found)

    return re.sub(r"\{([a-zA-Z0-9_.]+)\}", shown, (route.get("prompts") or {}).get(event, route["prompt"]))
