# 12. Track PR status through sv-watch and merge-ready rules in CLAUDE.md

Date: 2026-12-02

## Status

Accepted

Amended by [15. Show the PR title on pr rows](0015-show-the-pr-title-on-pr-rows.md)

Amended by [23. Fix CI failures of tracked PRs without asking first](0023-fix-ci-failures-of-tracked-prs-without-asking-first.md)

Amended by [30. Reply to PR review comments from facts without asking first](0030-reply-to-pr-review-comments-from-facts-without-asking-first.md)

Amended by [31. Show tasks that wait for someone else as waiting / external](0031-show-tasks-that-wait-for-someone-else-as-waiting-external.md)

Amended by [36. Send no pr-status message when CI only starts](0036-send-no-pr-status-message-when-ci-only-starts.md)

## Context

The user wants each `pr` row of a task's `## 成果物` to show the PR's review state, CI state, and merge status (Draft / Open / Closed / Merged), the note's `summary` to repeat it, a way to define per repository when a PR is ready to merge, and the task to move to `in progress` / `user` once its PRs are ready.

The supervisor never runs `gh` itself, and only `commit` writes notes. Until now PR state was read only by `pr-state` observers at the start of a user turn (to close `pr_closed` follow-ups), and by `sv-watch` for tasks with `pr_comment_watch` (ADR 0010).

Alternatives considered:

- The Obsidian plugin reads the PR status. Rejected: the plugin keeps no settings or tokens (ADR 0006), would need network access from Obsidian, and could not change the task's status, which belongs to `commit`.
- A `pr-state` observer per reconciliation. Rejected: an LLM subagent per poll costs tokens even when nothing changed, and runs only when the supervisor has a turn.
- `sv-watch` writes the note itself. Rejected: `sv-watch` writes nothing of the supervisor, and a second writer would race with `commit`.

## Decision

- `sv-watch` reads every `pr` row of every live task with read-only `gh pr view --json state,isDraft,reviewDecision,mergeable,statusCheckRollup` every `--pr-interval` seconds (default 180), skipping rows already merged or closed. When the status differs from the row's it sends `pr-status: T-xxxx <url> state=... review=... ci=... ready=yes|no` once.
- Readiness is judged by `## Merge-ready` in `<dir>/CLAUDE.md`, next to `## Follow-ups`: a `### <owner>/<repo>` or `### *` heading with `review` (`required` by default, `approved`, `any`) and `ci` (`success` by default, `any`). A PR must also be open, not a draft, and without a merge conflict.
- The supervisor turns the message into note ops with `state_tool.py pr-status` (deterministic): `art_set` of the row's new `status` field (kept in the `sv-art` metadata and shown after the link), a `summary` naming every PR of the task, and the user action `auto=pr_ready` while every open PR of the task is ready, acked when that no longer holds.
- The `pr_ready` user action makes the task `needs_user` (the note `in progress` / `user`), also while a worker runs.

## Consequences

- Every recorded PR is tracked with no opt-in, at one `gh` call per open PR per poll; nothing runs in an LLM until a status changes.
- A status change takes one supervisor turn to reach the note.
- Without `gh` authentication, `sv-watch` prints a warning per PR and the rows keep their last status.
- The status labels are written in Japanese whatever the note language; the `pr_ready` heading follows the note language.
