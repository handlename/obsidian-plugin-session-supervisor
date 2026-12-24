# 32. Record the actual start of work in started_at

Date: 2026-12-24

## Status

Accepted

## Context

A note records when its work was completed (`completed_at`), but not when it started. `start_date` is the date the user plans to start, so it cannot hold the actual one. The user asked for `started_at`.

`completed_at` follows the note status `done`. No note status marks the start: `commit` writes `in progress` at the pickup, while a task of a serial queue may still wait hours for its first worker.

Alternatives considered:

- The first `in progress`. Rejected: it is the time of the pickup, not of the start.
- A `started` line in `## Note props`. Rejected: nobody asked to configure it, and `now_format` already gives the time the vault's format.
- Filling old notes from `created_at` or the log. Rejected: those are not start times.

## Decision

- `commit` writes `started_at` in the commit that first records a started session: a worker of the task, or the project's manager. It uses `now_format` of `## Note props`.
- The first start is kept. `commit` never overwrites or clears the property: not at a follow-up, a reopening, or a move back to `backlog`, and not when the user wrote the value by hand.
- Work that started before this decision gets no value, also when it is reopened later.
- `start_date` keeps its meaning, and `commit` does not derive one from the other.

## Consequences

- `completed_at` minus `started_at` includes the pauses and the time between a completion and its follow-up.
- A task without workers, such as a batch confirmation task, has no `started_at`.
- Templates need no change for the property to be recorded: `commit` adds it to a note without it. A template with `started_at: null` shows it from the start.
