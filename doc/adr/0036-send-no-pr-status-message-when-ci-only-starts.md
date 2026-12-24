# 36. Send no pr-status message when CI only starts

Date: 2026-12-25

## Status

Accepted

Amends [12. Track PR status through sv-watch and merge-ready rules in CLAUDE.md](0012-track-pr-status-through-sv-watch-and-merge-ready-rules-in-claude-md.md)

## Context

`sv-watch` sends a `pr-status:` message whenever the status of a PR differs from its row (ADR 12), and each message costs a supervisor turn with a commit. In the life of a typical PR, one of about eight says only that CI runs again after a push. The user has nothing to do then, and the result follows in a message of its own.

Alternatives considered:

- Sending every change. Rejected: the turn costs as much as one that matters.
- Collecting several changes in one message. Rejected: it delays the changes the user waits for.

## Decision

- `sv-watch` sends no `pr-status:` message when the only change is that `ci` became `pending` and `ready` stays the same.
- A PR that was ready to merge and no longer is because CI runs again still gets its message, so that the `pr_ready` action is acked.

## Consequences

- Fewer supervisor turns for each push to a PR.
- The row and the `summary` show the previous CI result while CI runs again. The page of the PR shows the current one.
- A task that waits for a review stays `waiting` / `external` while CI runs again.
