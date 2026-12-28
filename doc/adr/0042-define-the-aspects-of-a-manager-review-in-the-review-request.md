# 42. Define the aspects of a manager review in the review request

Date: 2026-12-27

## Status

Accepted

## Context

A project manager was told only to read a result and to return `approve` or `reject`. The Review request held the worker's summary and the branch, commit, and pull request, but not the done criteria of the task. What a review covered was up to the manager, and nothing asked it to look for what CI cannot find: a sound fix to code that nothing uses any more, or a description that still states the old behavior.

A manager gets its brief only when it starts. It then runs for weeks and is resumed with its conversation, so a rule that is only in the brief does not reach the managers that run already.

Alternatives considered:

- Writing the aspects only into the brief. Rejected: running and resumed managers would not follow them.
- Sending the running managers one message with the new rules. Rejected: it needs a record of who got it, and a long conversation may lose it.
- Generating the whole Review request in `state_tool.py`. Rejected for now: the supervisor writes every message from a template, and a check is enough to keep the criteria complete, as for a worker's brief.

## Decision

- A review has three aspects: the done criteria, which the manager checks itself; the purpose of the request (the approach is sound, and what was changed is still needed); and leftovers (outdated descriptions and callers).
- Every Review request carries the aspects, the done criteria of the task, and the path of the task note. The brief states the aspects too.
- When the worker's `last_report.criteria` holds its result and evidence per criterion, the request carries them as the worker's own claim; without the field it leaves them out.
- `send` refuses a Review request that lacks a line of `## 完了条件`. For a task without done criteria, the request says so and names what the user asked for in the note as the measure.
- A finding beyond the request is a proposal of a new task, not a rejection. When the user decided that a project takes no such proposals, the finding is only named in the comment.
- A criterion that waits for the user, such as a merge, is no reason to reject.
- The comment of a verdict says what was checked for each aspect, about one line each, and the supervisor puts it in the log of the task note.
- The roster no longer counts as a request. After a manager was started again, the supervisor sends a Review request for each open review.

## Consequences

- Running managers follow the aspects from their next Review request, without a restart.
- Reviews take longer and each request is longer by about 15 lines.
- `send` checks that the criteria are in the request, not that the manager checked them; the comment shows what it says it did.
- Tasks outside a project have no manager and so no such review.
