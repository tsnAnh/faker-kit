from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from guard_scenario import Host
from t3code_scenario import LAUNCH, SHOP_PROJECT, dispatch, prepare, records

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

CATALOG_TOOL = "mcp__t3code__orchestrator_capabilities"
MAIN, SECOND = "claudeAgent", "claudeAgent_2"


def provider(instance: str, slugs: list[str], driver: str = "claudeAgent") -> dict:
    models = [{"id": slug, "label": slug.replace("-", " ").title(), **({"favorite": True} if index == 0 else {})} for index, slug in enumerate(slugs)]
    return {"providerInstanceId": instance, "driverKind": driver, "models": models, "omittedModels": 10}


def hermes_result(*providers: dict) -> str:
    return json.dumps({"result": json.dumps({"inheritedProviderInstanceId": SECOND, "providers": list(providers)})})


FIRST = hermes_result(
    provider(MAIN, ["claude-sonnet-4-6", "claude-opus-5-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-sonnet-5", "claude-opus-5-6", "claude-fable-5-2",
                    "claude-haiku-5-5", "claude-sonnet-7-preview"]),
    provider(SECOND, ["claude-sonnet-5-5", "claude-opus-5-5"]),
    provider("codex", ["gpt-6.3-astra"], "codex"),
)
LATER = hermes_result(
    provider(MAIN, ["claude-sonnet-5-9", "claude-sonnet-5-10", "claude-sonnet-5-6", "claude-opus-5-6", "claude-opus-6", "claude-fable-9", "claude-sonnet-6-preview"]),
    provider(SECOND, ["claude-sonnet-5-7", "claude-opus-5-5"]),
)


def t3_latest_scenario(run: Run, bot: str) -> None:
    run.clock = time.time()
    host = Host(run.root, run.step, run.verdicts.append)
    host.policy()
    host.skills(False)
    host.load()
    dispatch(run, {"t3code": {"project": SHOP_PROJECT}})
    units = 0

    def seen(result: str, **args: object) -> None:
        host.result(CATALOG_TOOL, args, result, profile=bot)
        run.clock = time.time()

    def launch(*flags: str, name: str = "") -> tuple[int, dict, str]:
        nonlocal units
        units += not name
        unit = name or f"latest-{units}"
        return prepare(run, f"{unit}.md", f"/faker-mode\n\nGOAL: unit {unit}.\n", bot, *flags)

    def picked(*flags: str) -> str:
        code, printed, err = launch(*flags)
        selection = printed.get("call", {}).get("args", {}).get("modelSelection", {})
        return f"{selection.get('instanceId')}/{selection.get('model')}" if code == 0 else err

    def refused(needle: str, *flags: str) -> tuple[bool, str]:
        kept = len(records(run, bot))
        code, _, err = launch(*flags)
        return code == 1 and needle in err and len(records(run, bot)) == kept, err[:200]

    none = refused("no T3 model catalog")
    run.step("t3 latest: with no model catalog an unset model is explained and refused, and nothing is prepared", *none)

    seen(FIRST)
    first = [picked(), picked("--model", "sonnet"), picked("--model", "opus"), picked("--instance", SECOND)]
    run.step("t3 latest: an unset model and the sonnet and opus aliases take the newest stable release of the selected instance, ignoring favorites, previews and other families",
             first == ["claudeAgent/claude-sonnet-5-6", "claudeAgent/claude-sonnet-5-6", "claudeAgent/claude-opus-5-6", "claudeAgent_2/claude-sonnet-5-5"], json.dumps(first))

    code, held, err = launch(name="latest-held")
    seen(LATER)
    second = [picked(), picked("--model", "opus"), picked("--instance", SECOND, "--model", "sonnet")]
    run.step("t3 latest: a later catalog is picked up with no code change, and 5-10 is newer than 5-9",
             second == ["claudeAgent/claude-sonnet-5-10", "claudeAgent/claude-opus-6", "claudeAgent_2/claude-sonnet-5-7"], json.dumps(second))

    again_code, again, again_err = launch(name="latest-held")
    args = again.get("call", {}).get("args", {})
    run.step("t3 latest: a retry of a prepared launch that was not made yet prints the same model after a newer release appeared",
             code == 0 and again_code == 0 and args == held["call"]["args"] and "same call again" in again.get("notice", ""), again_err or err or json.dumps(again)[:300])
    thread = {"thread": {"providerInstanceId": MAIN, "model": "claude-sonnet-5-6"}, "recentRuns": [{"ordinal": 1, "executedModel": "claude-sonnet-5-6"}]}
    sent = host.tool(LAUNCH, args, bot, host.sid(), "t1", "the resolved launch as printed")
    checked = run.kit("session", "verify", "latest-held", bot=bot, stdin=json.dumps(thread).encode())
    drifted = run.kit("session", "verify", "latest-held", bot=bot, stdin=json.dumps(thread).replace("5-6", "5-10").encode())
    run.step("t3 latest: the guard passes the resolved call and session verify checks the thread against the resolved instance and model",
             sent is None and checked[0] == 0 and '"verified"' in checked[1] and drifted[0] == 1 and "FAILED" in drifted[2], f"{sent} {checked[1][:200]} {drifted[2][:200]}")

    pinned = picked("--model", "claude-sonnet-4-6")
    effort_code, effort, effort_err = launch("--model", "opus", "--effort", "max")
    run.step("t3 latest: a full model name is kept as given and an effort stays on the resolved alias",
             pinned == "claudeAgent/claude-sonnet-4-6" and effort_code == 0 and effort["call"]["args"]["modelSelection"].get("options") == {"effort": "max"}, pinned + effort_err)

    seen(FIRST, search="sonnet-5-6")
    seen(FIRST, environmentId="other-machine")
    seen(json.dumps({"error": "T3 Code is not reachable"}))
    kept = picked()
    run.step("t3 latest: a searched catalog, another machine's catalog and a failed call do not replace the held catalog", kept == "claudeAgent/claude-sonnet-5-10", kept)

    seen(hermes_result({"providerInstanceId": MAIN, "driverKind": "claudeAgent"}, provider(SECOND, []), provider("claudeAgent_3", ["claude-fable-5-2"]),
                       provider("codex", ["claude-sonnet-9"], "codex")))
    bad = {
        "models left out": refused("lists no models"),
        "models empty": refused("lists no models", "--instance", SECOND),
        "no release of the family": refused("no stable opus release", "--instance", "claudeAgent_3", "--model", "opus"),
        "not a Claude instance": refused("no Claude instance", "--instance", "codex"),
        "unknown instance": refused("no Claude instance", "--instance", "claudeAgent_9"),
    }
    run.step("t3 latest: a catalog with no models, no release of the family, or no such Claude instance is explained and refused with nothing prepared and no other model",
             all(good for good, _ in bad.values()), json.dumps(bad))
    still = picked("--model", "claude-sonnet-4-6")
    run.step("t3 latest: a full model name needs no catalog entry", still == "claudeAgent/claude-sonnet-4-6", still)

    seen(LATER)
    run.clock += 3601
    stale = refused("from the last 60 minutes")
    run.step("t3 latest: a catalog older than an hour is stale and refused", *stale)
