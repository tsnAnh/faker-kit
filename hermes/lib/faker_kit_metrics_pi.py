from __future__ import annotations

from collections import Counter

from faker_kit_metrics_core import Measure, count_measure, count_variant, number_measure, number_variant, percentile, ratio_measure, share, variant

PI = "pi"
CHIEF = "chief"
BOTS = "project bots"
SECONDS_PER_DAY = 86400
SLOW_ACK_SECONDS = 60
REDELEGATION_THRESHOLDS = (3, 5)


def part_counts(delegations: list[dict], method: str) -> Counter[int]:
    counts: Counter[int] = Counter()
    for call in delegations:
        weight = call["copies"] if method.endswith("raw_rows") else 1
        if method.startswith("primary"):
            if call["primary_part"] is not None:
                counts[call["primary_part"]] += weight
        else:
            for part in call["parts"]:
                counts[part] += weight
    return counts


def redelegation_measures(delegations: list[dict]) -> list[Measure]:
    methods = {"mentions_raw_rows": "mentions_raw_rows", "mentions_unique_calls": "mentions_unique_calls", "primary_unique_calls": "primary_unique_calls"}
    counts = {name: part_counts(delegations, method) for name, method in methods.items()}
    out = []
    for threshold in REDELEGATION_THRESHOLDS:
        headline = counts["mentions_unique_calls"]
        out.append(count_measure(
            f"redelegated_parts_{threshold}plus", f"Work items the chief sent to a bot {threshold} or more times", sum(1 for v in headline.values() if v >= threshold), len(headline),
            scope=CHIEF, source=PI,
            definition="message_agent calls in the chief's state.db, each counted once by call id, grouped by every 'part N' the message names. Variants: mentions_raw_rows counts a "
                       "call once per stored copy "
                       "(the grounding method; compaction keeps copies), primary_unique_calls groups by the first part named only.",
            variants={name: variant(sum(1 for v in c.values() if v >= threshold), len(c)) for name, c in counts.items()},
            detail={"most_sent": [{"part": part, "sent": sent} for part, sent in headline.most_common(5)]}))
    return out


def delegation_measures(chief: dict) -> list[Measure]:
    calls = chief["delegations"]
    unique = len(calls)
    raw = sum(c["copies"] for c in calls)
    total = unique + chief["local_chats"]
    hands_on = sum(chief["hands_on"].values())
    return [
        count_measure("chief_delegations", "Delegations the chief made", total, None, scope=CHIEF, source=PI,
                      definition="Unique message_agent calls (direct or inside tool_call batches) plus improvised local 'hermes -p <bot> chat -q' runs.",
                      variants={"message_agent": count_variant(unique), "message_agent_raw_rows": count_variant(raw), "local_chat": count_variant(chief["local_chats"])}),
        number_measure("chief_hands_on_per_delegation", "Hands-on tool calls the chief made per delegation", "number", hands_on / total if total else None, total, scope=CHIEF, source=PI,
                       definition="Unique terminal, device and execute_code calls in the chief's non-cron sessions (the owner's chat and its subagents) divided by delegations. "
                                  "The chief's own scheduled jobs are counted apart.",
                       variants={**{name: count_variant(value) for name, value in chief["hands_on"].items()},
                                 **{f"cron/{name}": count_variant(value) for name, value in chief["hands_on_cron"].items()}}),
        ratio_measure("chief_nudge_share", "Delegations that only nudge a running item", sum(1 for c in calls if c["nudge"]), unique, scope=CHIEF, source=PI,
                      definition="message_agent briefs whose first 400 characters match the frozen nudge phrases (nudge, ping, status check, any update, still running, duplicate, already running)."),
    ]


def owner_measures(chief: dict) -> list[Measure]:
    messages = chief["owner_messages"]
    n = len(messages)
    waits = [m["reply_after"] for m in messages if m["reply_after"] is not None]
    return [
        count_measure("owner_messages", "Messages the owner sent the chief", n, None, scope=CHIEF, source=PI,
                      definition="Owner turns in the chief's chat sessions, deduplicated by message uid, excluding machine-injected turns (cron prompts, process completions, compaction summaries)."),
        ratio_measure("owner_status_polls", "Owner messages that ask whether it is done", sum(1 for m in messages if m["label"] == "poll"), n, scope=CHIEF, source=PI,
                      definition="Owner messages of 120 characters or fewer matching the frozen vi/en poll list (xong chưa, sao rồi, tới đâu, done yet, status, any update, a bare "
                                 "chưa). Precision is unaudited."),
        ratio_measure("owner_complaints", "Owner messages that complain about follow-through", sum(1 for m in messages if m["label"] == "complaint"), n, scope=CHIEF, source=PI,
                      definition="Owner messages matching the frozen complaint list (not following, 'I already told you', never, forgot, missed, red CI, changes requested, swearing). A regex cannot "
                                 "reach the recall of a person reading the chat."),
        number_measure("ack_latency_seconds", "Seconds from an owner message to the first chief text reply", "seconds", percentile(waits, 0.5), len(waits), scope=CHIEF, source=PI,
                       definition="The first assistant message with text after the owner message in the same session; p50 is the value.",
                       variants={"p90": number_variant(percentile(waits, 0.9), len(waits)), "share_over_60s": variant(sum(1 for w in waits if w > SLOW_ACK_SECONDS), len(waits))}),
    ]


def context_measures(chief: dict) -> list[Measure]:
    usage = chief["usage"]
    calls = sum(u["calls"] for u in usage)
    tokens = sum(u["tokens"] for u in usage)
    longest = max(usage, key=lambda u: u["calls"], default=None)
    return [
        number_measure("chief_prompt_tokens_per_call", "Prompt tokens per chief API call", "tokens", tokens / calls if calls else None, calls, scope=CHIEF, source=PI,
                       definition="Input, cache-read and cache-write tokens over API calls, from session_model_usage rows of the chief's non-cron sessions that were active in the "
                                  "window. Counters are cumulative "
                                  "per session, so a session that began before the window contributes its whole life.",
                       variants={"busiest_session": number_variant((longest["tokens"] / longest["calls"]) if longest and longest["calls"] else None, longest["calls"] if longest else 0)}),
        count_measure("chief_compactions", "Context compactions in the chief's chat", len(chief["compactions"]), None, scope=CHIEF, source=PI,
                      definition="Distinct compaction summary turns in the window."),
    ]


def delivery_rates(bots: dict[str, dict], since: float, until: float) -> dict[str, tuple[int, float]]:
    rates = {}
    for name, bot in bots.items():
        record = bot.get("deliveries")
        if record and record["first_at"] is not None:
            rates[name] = (record["outcomes"].get("delivered", 0), (until - max(record["first_at"], since)) / SECONDS_PER_DAY)
    return rates


def bot_measures(bots: dict[str, dict], days: float, window: tuple[float, float]) -> list[Measure]:
    runs = {name: bot["babysit_runs"] for name, bot in bots.items()}
    total_runs = sum(len(r) for r in runs.values())
    idle = {name: sum(1 for r in rs if not r["acted"]) for name, rs in runs.items()}
    delivered = {name: sum(1 for r in rs if r["delivered"]) for name, rs in runs.items()}
    rates = delivery_rates(bots, *window)
    tokens = {name: sum(r["tokens"] for r in rs) for name, rs in runs.items()}
    launches = {name: Counter(launch["brief"] for launch in bot["launches"] if launch["brief"]) for name, bot in bots.items()}
    repeated = {name: sum(1 for v in c.values() if v > 1) for name, c in launches.items()}
    briefs = {name: len(c) for name, c in launches.items()}
    stored: dict[str, Counter[str]] = {name: Counter() for name in bots}
    for name, bot in bots.items():
        for launch in bot["launches"]:
            if launch["brief"]:
                stored[name][launch["brief"]] += launch["copies"]
    stored_repeated = {name: sum(1 for v in c.values() if v > 1) for name, c in stored.items()}
    return [
        ratio_measure("babysit_runs_without_action", "Babysit LLM runs that changed nothing", sum(idle.values()), total_runs, scope=BOTS, source=PI,
                      definition="Cron sessions that loaded the dispatch skill and made no state-changing call: a faker-kit launch, merge, steer, loop write, a gh pr write, a git push, "
                                 "a message or a file write.",
                      variants={name: variant(idle[name], len(runs[name])) for name in runs if runs[name]}),
        number_measure("owner_facing_messages_per_day", "Babysit outputs delivered to the owner per day, all bots", "per_day", sum(c / d for c, d in rates.values() if d) if rates else None,
                       sum(c for c, _ in rates.values()), scope=BOTS, source=PI,
                       definition="Executions of the babysit job whose delivery record says delivered, over the days the bot's execution history covers inside the window "
                                  "(the history is pruned, so it can be shorter). "
                                  "The non_silent variants count babysit sessions in state.db whose final reply is not [SILENT], over the whole window; some of those are suppressed before delivery.",
                       variants={**{name: number_variant(c / d if d else None, c) for name, (c, d) in rates.items()},
                                 **{f"non_silent/{name}": number_variant(delivered[name] / days, len(runs[name])) for name in runs if runs[name]}}),
        number_measure("babysit_prompt_tokens_per_run", "Prompt tokens per babysit run", "tokens", share(sum(tokens.values()), total_runs), total_runs, scope=BOTS, source=PI,
                       definition="Input, cache-read and cache-write tokens of each babysit session, averaged.",
                       variants={name: number_variant(share(tokens[name], len(runs[name])), len(runs[name])) for name in runs if runs[name]}),
        ratio_measure("duplicate_launches", "Briefs launched more than once", sum(repeated.values()), sum(briefs.values()), scope=BOTS, source=PI,
                      definition="'faker-kit launch --brief-file' commands in the project bots' chats, unique by call id, grouped by brief file name; a brief with more than one command counts. "
                                 "A refused launch is still a command. Briefs written through a shell variable cannot be resolved and are left out.",
                      variants={**{name: variant(repeated[name], briefs[name]) for name in launches if briefs[name]},
                                "raw_rows": variant(sum(stored_repeated.values()), sum(briefs.values())),
                                **{f"raw_rows/{name}": variant(stored_repeated[name], briefs[name]) for name in launches if briefs[name]}}),
    ]


def webhook_measure(webhooks: dict) -> Measure:
    triggers, refires = webhooks["triggers"], webhooks["already_firing"]
    routes = sorted(set(triggers) | set(refires))
    return ratio_measure(
        "webhook_duplicate_fires", "Webhook wakes dropped because the job was already being fired", sum(refires.values()), sum(triggers.values()), scope=BOTS, source=PI,
        definition="'already being fired' warnings over cron-trigger events in the gateway's rotated agent logs inside the window. The logs keep only the most recent rotation, so the "
                   "first covered instant is reported.",
        variants={route: variant(refires.get(route, 0), triggers.get(route, 0)) for route in routes if triggers.get(route)}, detail={"first_seen": webhooks["first_seen"]})


def lead_time_measure(parts: list[dict], project_repos: dict[str, str], merged_at: dict[tuple[str, int], float], since: float, until: float) -> Measure:
    spans = []
    for part in parts:
        repo = project_repos.get(part.get("project") or "")
        times = [merged_at[(repo, pr)] for pr in part.get("prs") or [] if repo and (repo, pr) in merged_at]
        if part.get("state") == "merged" and part.get("added") and since <= part["added"] < until and times:
            spans.append(max(times) - part["added"])
    hours = [s / 3600 for s in spans if s >= 0]
    return number_measure("lead_time_ask_to_merged_hours", "Hours from the chief's work card to the merge of its last PR", "hours", percentile(hours, 0.5), len(hours), scope=CHIEF, source="github+pi",
                          definition="Chief part cards added in the window and merged: the card's added time to the latest mergedAt of its pull requests. This approximates the owner's "
                                     "ask by the card's creation.",
                          variants={"p90": number_variant(percentile(hours, 0.9), len(hours))})


def compute_pi_measures(dump: dict, days: float) -> list[Measure]:
    out = [webhook_measure(dump["webhooks"])]
    if dump["chief"]:
        out = [*owner_measures(dump["chief"]), *redelegation_measures(dump["chief"]["delegations"]), *delegation_measures(dump["chief"]), *context_measures(dump["chief"]), *out]
    return [*out, *bot_measures(dump["bots"], days, (dump["window"]["since"], dump["window"]["until"]))]
