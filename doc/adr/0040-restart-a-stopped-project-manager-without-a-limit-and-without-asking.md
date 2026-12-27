# 40. Restart a stopped project manager without a limit and without asking

Date: 2026-12-27

## Status

Accepted

Amends [33. Detect missed signals in sv-watch instead of a loop](0033-detect-missed-signals-in-sv-watch-instead-of-a-loop.md)

## Context

The supervisor resumed or replaced a project manager that was gone, but from the third replacement on it asked the user whether to start another one or to close the project. No ADR recorded this limit; it was a rule of the skill. The count never went down, so in a project that lives for weeks every later loss of the manager led to the question. Meanwhile reviews waited for hours, `sv-watch` kept naming the manager, and a user action for the late review was added on top. The user decided that a manager is always restarted while its project is open.

The limit also stopped a manager that ends right after each start, for example because of a broken setup. Something else has to do that now.

Alternatives considered:

- Resetting the count once a manager was up for a while. Rejected: the question would remain.
- A fixed interval between two starts. Rejected: it delays the common case, a manager that ran for hours and was killed once.
- Restarting from `sv-watch`, without a turn of the supervisor. Rejected: the supervisor is the only writer of `state.json`, and a new manager needs a brief.
- Always starting a new session. Rejected: it loses what the manager knows, although the conversation usually remains.

## Decision

- While a project is open and not on hold, the supervisor starts its stopped manager again without asking, whether or not something waits for it. `replacements` stays as a count without a limit.
- `state_tool.py` decides how. It resumes the conversation once when the transcript has a message, also when the terminal finished instead of vanishing. It starts a new session when there is nothing to resume, the resume failed, or the manager is gone again within two hours of the last automatic start.
- `commit` records the automatic starts in a row, each within two hours of the one before, in `manager.restarts`. The first two starts come at once, so that a failed resume is replaced immediately. After that the next start comes 10, 30, and then 60 minutes after the last one at the earliest.
- While a start waits, a user action on the project note asks the user to check why the manager keeps stopping. It asks for no decision, and the manager's next report removes it.
- `sv-watch` does not name a manager whose next start waits, once that is recorded (this amends ADR 33). A wait for a manager that is being restarted gives no Hub wait or Review wait user action, and counts anew from the restart. `sv.sh` cannot write `state.json`, so it records the time of its own resumes in a file.
- `turn-start` names the open questions of the earlier rule, so that the supervisor acks them.

## Consequences

- A lost manager costs the user nothing, and a manager that cannot run costs at most one start an hour.
- A manager that stayed up for more than two hours is restarted at once, however often that happened before.
- A manager that the supervisor started again and that is lost within two hours loses its conversation, even when it could have been resumed again.
- The user can stop a manager only by closing the project or putting it on hold; ending its terminal starts it again.
- The limit of three replacements for workers stays.
