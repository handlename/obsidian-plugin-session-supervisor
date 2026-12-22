# 23. Fix CI failures of tracked PRs without asking first

Date: 2026-12-23

## Status

Accepted

Amends [12. Track PR status through sv-watch and merge-ready rules in CLAUDE.md](0012-track-pr-status-through-sv-watch-and-merge-ready-rules-in-claude-md.md)

Amended by [29. Resolve merge conflicts of tracked PRs without asking first](0029-resolve-merge-conflicts-of-tracked-prs-without-asking-first.md)

## Context

`sv-watch` reads the CI state of every tracked PR (ADR 12), but a failure only changed the `pr` row and the `summary`; the user still had to notice it and ask for a fix. The user wants CI watched and failures handled automatically, and decided:

- a worker investigates and fixes a failure the PR causes, and re-runs a job once when the failure is temporary and unrelated;
- every PR of a live task is covered, the same range as the status tracking;
- the fix is pushed to the PR's own branch without approval, never with a force push, and after two fixes in a row that still fail the user is asked.

Alternatives considered:

- Approval in the note before each push, as for review comments (ADR 10). Not chosen by the user: a CI fix has a check that judges it, and waiting for an answer defeats the purpose.
- Acting on `ci=failure` of the `pr-status:` message. Rejected: it carries no head, so a second failure in a row looks the same as the first, and it is sent while other jobs still run, when GitHub refuses a re-run.
- Counting the fixes in the supervisor's session. Rejected: the count would not survive compaction or a new session.

## Decision

- `sv-watch` sends `pr-ci: T-xxxx <url> failed head=... at=... tries=... rerun=...` once per failure, after every check run has finished, from the same `gh pr view` read, and `pr-ci: ... passed` when CI succeeds after a recorded failure.
- The supervisor records the failure in `task.pr_ci` and sends it to the task's worker, or to a follow-up worker on the PR branch. The worker, not the supervisor, reads the logs, fixes, pushes, or re-runs.
- This is a standing exception to the rule that a push needs the user's words: it covers only fixes of the reported failure on the PR's own branch, and is not recorded as `push_consent`.
- `tries` counts the heads that failed in a row. From 2 the worker only investigates and asks with `needs_input`; the user's answer to go on resets it.

## Consequences

- No extra `gh` call is made, and no LLM runs until CI fails.
- A failing head that the user pushed also counts, so the user may be asked earlier than after two fixes by a worker, never later.
- A check run that never finishes holds the response back; the note still shows `CI 失敗`.
- A PR of another author is never pushed to; the worker asks instead.
