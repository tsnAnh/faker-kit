from __future__ import annotations

from typing import TypeAlias

EventRule: TypeAlias = dict[str, object]

EVERY_EVENT = "*"
FAILED_CONCLUSIONS = ("failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale")
PULL_REQUEST_ACTIONS = ("opened", "reopened", "closed", "synchronize", "ready_for_review", "converted_to_draft", "labeled", "unlabeled", "dequeued")

EVENT_TEXT: dict[str, str] = {
    "pull_request": "Pull request #{number} {action} by {sender.login} (state {pull_request.state}, merged {pull_request.merged}, "
                    "head {pull_request.head.sha}) {pull_request.html_url}",
    "pull_request_review": "Review {action} on pull request #{pull_request.number} by {review.user.login}: {review.state} {review.html_url}",
    "pull_request_review_comment": "Review comment {action} on pull request #{pull_request.number} by {comment.user.login} {comment.html_url}",
    "pull_request_review_thread": "Review thread {action} on pull request #{pull_request.number} by {sender.login}",
    "check_suite": "Checks of {check_suite.app.name} {action} on branch {check_suite.head_branch} at {check_suite.head_sha}: {check_suite.conclusion}",
    "check_run": "Check {check_run.name} {action} on branch {check_run.check_suite.head_branch} at {check_run.head_sha}: {check_run.conclusion} {check_run.html_url}",
    "workflow_run": "Workflow {workflow_run.name} {action} on branch {workflow_run.head_branch} at {workflow_run.head_sha}: {workflow_run.conclusion} "
                    "{workflow_run.html_url}",
    "status": "Commit status {context} at {sha}: {state} {target_url}",
    "issue_comment": "Comment {action} on #{issue.number} by {comment.user.login} {comment.html_url}",
    "push": "Push to {ref} by {sender.login}: {before} -> {after}",
}
PR_EVENTS = tuple(EVENT_TEXT)


def rule(event: str, *facts: EventRule) -> EventRule:
    return {"all": [{"field": "event_type", "equals": event}, *facts]}


def one_of(field: str, *values: str) -> EventRule:
    return {"field": field, "in": [*values]}


WAKING_EVENTS: EventRule = {"any": [
    rule("pull_request", one_of("action", *PULL_REQUEST_ACTIONS)),
    rule("pull_request_review", one_of("action", "submitted", "dismissed")),
    rule("pull_request_review_comment", one_of("action", "created")),
    rule("pull_request_review_thread", one_of("action", "resolved", "unresolved")),
    rule("check_suite", one_of("action", "completed")),
    rule("check_run", one_of("action", "completed"), one_of("check_run.conclusion", *FAILED_CONCLUSIONS)),
    rule("workflow_run", one_of("action", "completed"), one_of("workflow_run.conclusion", *FAILED_CONCLUSIONS)),
    rule("status", {"field": "state", "not_equals": "pending"}),
    rule("issue_comment", one_of("action", "created"), {"field": "issue.pull_request", "exists": True}),
    rule("push", {"field": "ref", "regex": "^refs/heads/"}),
]}
