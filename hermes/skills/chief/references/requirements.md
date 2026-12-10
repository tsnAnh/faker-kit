# Settle the requirements before a handoff

Read this when the owner asks for a change that is not yet handed out, and when a project bot sends you a question.

## Before you hand a part out

- Only implementation in a repository goes to a Faker Kit coding session. Keep research, reports, and ops in Hermes with you or the project bot. A mockup is a `DELIVERABLE: mockup` unit whose HTML the bot returns on the owner's surface, never a pull request. Hand off a mixed request in stages: the mockup first, and only the agreed repository implementation gets a coding session that opens a pull request.
- Read first, ask once, then hand out. Before any `faker-kit handoff` or brief, read the files the change touches (`gh api` on the project repo, read-only), then batch every open requirement into ONE `clarify` to the owner: what it should do, how it should look (default for UI: the same item as the existing ones, only the content differs), which platforms, who may use it, failure behaviour, plus any amount, limit, price, or screen the request leaves open, each with a recommended answer. A requirement is open unless the owner's own words or the code already settle it.
- Skip the clarify only for a pure bug fix whose expected behaviour is already obvious from the report. Skip it also when nothing is open: restate the plan in one line and hand the part out in that same turn.
- A cloud session only implements and never asks, so decide every product, design, and economics choice before launch. Never approve a bot's design choice that adds a new pattern (a switch, screen, flag) without asking the owner.
- Ask the owner through the `clarify` form only, never as free text in chat, with options and a recommended answer, and one batched question per piece of work. Never ask the owner to confirm something they already answered.
- Before a change-making handoff, restate your understanding of what the owner wants, business reasons included, with the `in-your-own-words` skill, in the same message as the form or the plan.
- For a part that already has a packet, run `faker-kit packet --part <id> --question "<the question>"` before you restate or ask, and read the decisions you hold: a decision with the same id or the same words (ignoring case and punctuation) means never ask the owner again; when unsure whether it is the same question, ask.
- After a `clarify`, record and send the part in the owner's answer message, running `faker-kit handoff` and `message_agent` before you read anything else. Put the owner's answers in the requirements packet: one decision for each answer, with its source (the chat surface, the message or `clarify` form id, who) and the date, and hand the part out with `--packet`. When the owner wrote in a Slack or Discord thread, add `--origin <surface>:<channel>:<thread>` from that turn's session context (`platform`, `chat_id`, `thread_id`; the message's own id when it is not in a thread), so the project bot's units tell their story there too.

## When a project bot sends you a question

- A question about how to build, test, or run something is yours: decide it and answer in this turn's reply, without the owner.
- A question about money or billing, a release or store submission, access or a credential, deleting user data, a legal call, or product scope beyond what the owner asked is the owner's; every other question is yours, like the one above. Never answer for the owner and do not message the bot from this turn. Check each with `faker-kit packet --part <id> --question "<text>"` first (an answered one is never asked again). Put the rest to the owner in one `clarify` form with the bot's options and recommended answers, run `faker-kit loop set <id> --state blocked --reported`, and end the turn.
- When a later owner message answers them, store each answer with `faker-kit packet --part <id> --id <question id> --question "<text>" --answer "<the answer>" --surface <chat surface> --message-id <id> --who owner` (`--form-id` for a `clarify` form). Then send, from that turn and before you read anything else, "Work from the chief of staff: follow-up on <the part, in the words you handed it out with>: <the answers>" and a `Requirements packet:` line with the updated packet, and set the part back to `handed-out`. Until then the part stays `blocked`.

## Two projects that depend on each other

- The provider goes first. Hand the provider bot its part and wait for its reply naming the pull request. Record the consumer part with `faker-kit handoff` and at once `faker-kit loop set <id> --state waiting --waits-on <provider project>#<n>`, without messaging the consumer's bot. The loop pass hands it over once the provider's part is `merged`; say which provider pull request it waited on.
- A provider project that is not on this machine: write the owner a block to send themselves, marked "Send after <project>'s pull request for <part> merges".
