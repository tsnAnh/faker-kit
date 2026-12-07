# The requirements packet

One JSON object that `faker-kit handoff --packet <file>` takes in place of the 600-character `--decisions` line. It carries what the owner decided, with where each decision came from, so a project bot never asks again what is answered. faker-kit defines this form; the Pal bot conforms to it and keeps the decision ledger. The code is `hermes/lib/faker_kit_packet.py` (`PACKET_VERSION`, `FORMS`).

## A change

```json
{
  "version": 1,
  "kind": "change",
  "goal": "Admins can export the catalog as CSV",
  "done_means": "The catalog page has an Export button that downloads a CSV",
  "summary": "CSV export on the catalog page for admins",
  "decisions": [
    {
      "id": "d1",
      "text": "Only admins see the Export button",
      "source": {
        "surface": "desktop",
        "message_id": "m42",
        "who": "owner"
      },
      "date": "2027-01-01"
    }
  ],
  "assumptions": [],
  "open_questions": [],
  "platforms": "web",
  "users": "admins",
  "failure_behaviour": "an error toast and no file"
}
```

## A bug fix

A bug fix with a one-line reproduction and an unambiguous expected behaviour needs no decision:

```json
{
  "version": 1,
  "kind": "bug-fix",
  "goal": "Sign in works after a password reset",
  "done_means": "A reset user signs in with the new password",
  "summary": "Fix sign in after a password reset",
  "reproduction": "Reset the password, then sign in with the new one: it says wrong password",
  "expected_behaviour": "The new password signs the user in"
}
```

## Fields

| Field | Rule |
|---|---|
| `version` | `1` |
| `kind` | `change` or `bug-fix` |
| `goal`, `done_means`, `summary` | One line each, at most 300 characters. `summary` is the line the card shows |
| `platforms`, `users`, `failure_behaviour` | One line each, required for a change (`n/a: <why>` when it does not apply) |
| `reproduction`, `expected_behaviour` | One line each, required for a bug fix |
| `decisions` | At least one for a change, at most 30. Each has `id`, `text`, `date` (`YYYY-MM-DD`), an optional `question` it answered, and a `source` |
| `decisions[].source` | `surface` (the chat surface), exactly one of `message_id` or `form_id`, and `who` |
| `assumptions` | At most 20 one-line texts |
| `open_questions` | Entries are `id`, `text`, `options` (2 to 6) and `recommended` (one of the options). A part is handed out only with the list empty: the owner answers through the `clarify` form, and the answer becomes a decision with the same `id` (`faker-kit packet --answer`) |

A refusal names every field that is wrong and prints the form it accepts. The packet is stored on the part card (or the loop entry before the Kanban cutover), the card keeps the packet in a hidden footer line and shows its decisions as bullets (decision, who, date) with the goal and what done means, and `faker-kit packet --part <id> --question "<text>"` tells a bot whether a question is already answered (same id or same words ignoring case and punctuation).
