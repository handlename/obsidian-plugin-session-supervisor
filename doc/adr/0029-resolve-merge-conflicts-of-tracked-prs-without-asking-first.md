# 29. Resolve merge conflicts of tracked PRs without asking first

Date: 2026-12-23

## Status

Accepted

Amends [23. Fix CI failures of tracked PRs without asking first](0023-fix-ci-failures-of-tracked-prs-without-asking-first.md)

## Context

`sv-watch` reads `mergeable` of every tracked PR (ADR 12), but a conflict only made the PR not ready to merge; the note did not say so and nobody was told. The user asked for conflicts to be handled automatically, as CI failures are (ADR 23).

Alternatives considered:

- Acting on `ready=no` of the `pr-status:` message. Rejected: it does not tell a conflict from a missing review, and it carries no head, so a second conflict looks the same as the first.
- Rebasing the PR branch. Rejected: it needs a force push, which breaks reviews in progress.
- A limit on tries, as for CI fixes. Not needed: a pushed merge ends the conflict, and only a later change of the base brings a new one.

## Decision

- `sv-watch` sends `pr-conflict: T-xxxx <url> head=... base=...` once per head and base branch while GitHub reports the PR as `CONFLICTING`, from the same `gh pr view` read. While a PR conflicts, no `pr-ci:` message is sent for it.
- The supervisor records it in `task.pr_conflict` and sends it to the task's worker, or to a follow-up worker on the PR branch. The worker merges the base branch, resolves the conflict, runs the checks, and pushes a merge commit.
- The standing exception of ADR 23 to the rule that a push needs the user's words also covers this merge, on the PR's own branch only.
- When the two sides exclude each other, the worker aborts the merge and asks with `needs_input`.

## Consequences

- No extra `gh` call is made, and no LLM runs until a PR conflicts.
- When several PRs change the same lines, each merge into the base can start one resolution per remaining PR.
- A push may dismiss an approval, depending on the repository's settings, so the PR may need another review.
- A conflict that goes away and comes back with the same head and base is not sent again.
- A CI failure of a conflicting PR waits until the conflict is resolved.
