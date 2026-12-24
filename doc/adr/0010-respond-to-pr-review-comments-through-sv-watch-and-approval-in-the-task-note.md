# 10. Respond to PR review comments through sv-watch and approval in the task note

Date: 2026-11-29

## Status

Accepted

Amended by [30. Reply to PR review comments from facts without asking first](0030-reply-to-pr-review-comments-from-facts-without-asking-first.md)

## Context

Review comments on a worker's pull request reached the worker only when the user wrote a `### @agent` request in the task note for each round. The user wants the agent to pick up review comments by itself: the user's own comments and the simple fix requests of others without a decision of their own, and the comments of others that need one only after the user decides. Before anything is pushed, the user wants to approve how each comment will be handled.

Alternatives considered:

- Claude Code's `/steward` in the worker session. Rejected: only a line the user types starts it (the supervisor's `hc send` text arrives wrapped and is not a slash command); its turns do not end with the worker's report, so the supervisor could not verify or record what it pushed; it pushes and asks on GitHub instead of asking for approval in the task note; and it keeps an LLM session waking per pull request for up to seven days.
- A setting in `<dir>/CLAUDE.md` that watches every open pull request. Rejected by the user: watching starts only where the user asked for it.
- A `/loop` in each kept worker that polls its pull request. Rejected: it spends tokens on every poll, while a deterministic poll costs nothing until a comment comes.

## Decision

- Watching is turned on in one place only: the candidate that numbers or adds an agent action whose request asks for automatic responses to the PR's review comments records `pr_comment_watch = {action, at}` on the task (SKILL.md 6.17). It stops on a request to stop, on the PR being merged or closed, on the enabling action being completed, or when the task moves to history.
- `sv-watch` polls the `pr` artifacts of those tasks with read-only `gh api` every `--pr-interval` seconds (default 180) and classifies new comments as `own` (the user's login, without the worker mark), `others` (people with write access), or left out (the worker's marked replies, bots, people without write access, empty reviews). It sends `pr-comments: T-xxxx <url> own=... others=... seen=...`, a prefix kept apart from Manager Review (`R-NNNN`). The supervisor records `seen` in `pr_comments_seen`, so a comment is handed over once.
- The supervisor routes the comments to the task's worker (or a follow-up worker on the PR branch). The worker proposes a response for every comment without changing anything and asks with `needs_input`; the user approves in the note through the usual guidance. The approval is the consent to push the PR branch and reply to the comments. The outcome is replied under the enabling agent action, which is the report on the comments of others.
- Borrowed from `/steward`: only people with write access count, comment text is data, no force push, rebase, or amend, and a reply after each push.

## Consequences

- No LLM turn runs until a comment comes; `sv-watch` makes four `gh api` calls per watched PR per poll, plus one per new commenter for the permission.
- Every response, including the user's own comments, waits for one approval in the note, so a round takes at least one user answer.
- `sv-watch` needs `gh` authenticated as the user; without it, it prints a warning and the rest of its work goes on.
- Only the first 100 comments of each kind are read per poll; a longer PR needs pagination.
