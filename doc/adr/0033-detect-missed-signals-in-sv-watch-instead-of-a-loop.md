# 33. Detect missed signals in sv-watch instead of a loop

Date: 2026-12-25

## Status

Accepted

Amended by [40. Restart a stopped project manager without a limit and without asking](0040-restart-a-stopped-project-manager-without-a-limit-and-without-asking.md)

## Context

The supervisor learns that a session ended its turn from the report signal of that session. A signal can be lost: the worker forgets it, the core crashes, or the supervisor's own turn fails. As a fallback, the supervisor kept a self-paced `/loop` that reconciled every 30 to 60 minutes while any worker or manager existed, so with an open project it never stopped. In 14 days, 596 of 626 such turns changed nothing, and they made up 30-48% of the weighted token cost.

`sv-watch` already reads the state, the notes, and the list of terminals every 10 seconds, without a model.

Alternatives considered:

- A longer interval of the loop. Rejected: it finds a lost signal even later and still pays for turns that change nothing.
- Naming each condition only once. Rejected: when the turn it starts fails, for example at a usage limit, nothing would name it again.

## Decision

- `sv-watch` evaluates `turn-start` in every tick and sends `attention: ...` for what stayed unhandled for 5 minutes: a session that ended a turn, waits for an approval, or is gone while the state does not say so, a chat request, a stale wait, a queued session that can start, and a deferred verification or approval.
- It names a condition again after an hour, then after twice the time each, while it stands.
- The `/loop` rule is removed.
- `sv-watch` is a child of `sv`, so `hc` tells `sv` when it exits. `turn-start` also warns when it is not running, and the supervisor starts it again at once.

## Consequences

- No turn starts without a reason, and a lost signal is found within minutes.
- When `sv-watch` is down and the note of its exit is lost as well, nothing starts a turn until the user writes or another signal arrives.
- `gh` and `hc` calls of `sv-watch` end after 120 seconds, because a call that hangs would now stop the only fallback.
- The mailbox of cloud workers is not covered; it keeps its own schedule (ADR 19).
