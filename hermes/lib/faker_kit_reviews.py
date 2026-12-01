from __future__ import annotations

import calendar
import time

from faker_kit_items import CHANGES_REQUESTED, COMMENT_OPEN, SOURCE_REVIEW, THREAD_UNRESOLVED, Item, is_automated, quoted, safe_ident

KIT_OWNED = True

FORMAL = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def instant(text: object) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(text), STAMP)))
    except ValueError:
        return None


def named(user: object) -> tuple[str, bool]:
    who = user if isinstance(user, dict) else {}
    return str(who.get("login") or "ghost")[:40], is_automated(who)


def changes_requested(pr: int, author: str, reviews: list[dict], now: float) -> list[Item]:
    latest: dict[str, dict] = {}
    for review in reviews:
        login = str((review.get("user") or {}).get("login") or "").lower()
        if login and login != author and review.get("state") in FORMAL:
            latest[login] = review
    items = []
    for review in latest.values():
        if review.get("state") != "CHANGES_REQUESTED":
            continue
        reviewer, automated = named(review.get("user"))
        items.append(Item(SOURCE_REVIEW, CHANGES_REQUESTED, f"cr-{safe_ident(review.get('id'))}", pr, reviewer, automated, "", quoted(str(review.get("body") or "")),
                          str(review.get("html_url") or "")[:300], instant(review.get("submitted_at")) or now))
    return items


def unresolved_threads(pr: int, author: str, threads: list[dict], now: float) -> tuple[list[Item], set[int]]:
    items: list[Item] = []
    known: set[int] = set()
    for thread in threads:
        roots = ((thread.get("comments") or {}).get("nodes") or [])
        root = roots[0] if roots and isinstance(roots[0], dict) else {}
        if isinstance(root.get("databaseId"), int):
            known.add(root["databaseId"])
        reviewer, automated = named(root.get("author"))
        if thread.get("isResolved") is not False or reviewer.lower() == author:
            continue
        place = f"{thread.get('path') or ''}:{thread['line']}" if thread.get("line") else str(thread.get("path") or "")
        items.append(Item(SOURCE_REVIEW, THREAD_UNRESOLVED, f"th-{safe_ident(thread.get('id'))}", pr, reviewer, automated, place, quoted(str(root.get("body") or "")),
                          str(root.get("url") or "")[:300], instant(root.get("createdAt")) or now))
    return items, known


def open_comments(pr: int, author: str, comments: list[dict], known: set[int], now: float) -> list[Item]:
    replied = {c.get("in_reply_to_id") for c in comments if str((c.get("user") or {}).get("login") or "").lower() == author}
    items = []
    for comment in comments:
        reviewer, automated = named(comment.get("user"))
        outdated = comment.get("line") is None and comment.get("original_line") is not None
        if comment.get("in_reply_to_id") or reviewer.lower() == author or comment.get("id") in known or comment.get("id") in replied or outdated:
            continue
        line = comment.get("line") or comment.get("original_line")
        place = f"{comment.get('path') or ''}:{line}" if line else str(comment.get("path") or "")
        items.append(Item(SOURCE_REVIEW, COMMENT_OPEN, f"rc-{safe_ident(comment.get('id'))}", pr, reviewer, automated, place, quoted(str(comment.get("body") or "")),
                          str(comment.get("html_url") or "")[:300], instant(comment.get("created_at")) or now))
    return items


def read_items(pr: int, author: str, reviews: list[dict], comments: list[dict], threads: list[dict], now: float) -> list[Item]:
    who = author.lower()
    from_threads, known = unresolved_threads(pr, who, threads, now)
    return [*changes_requested(pr, who, reviews, now), *from_threads, *open_comments(pr, who, comments, known, now)]
