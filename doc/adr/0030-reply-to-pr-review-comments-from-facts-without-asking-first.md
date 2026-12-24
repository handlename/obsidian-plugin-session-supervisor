# 30. Reply to PR review comments from facts without asking first

Date: 2026-12-24

## Status

Accepted

Amends [10. Respond to PR review comments through sv-watch and approval in the task note](0010-respond-to-pr-review-comments-through-sv-watch-and-approval-in-the-task-note.md)

Amends [12. Track PR status through sv-watch and merge-ready rules in CLAUDE.md](0012-track-pr-status-through-sv-watch-and-merge-ready-rules-in-claude-md.md)

## Context

Under ADR 10 the comments on a PR were watched only after an agent action asked for it, and every response waited for the user's approval, replies included. The user now wants a reply drafted for every comment on the PRs that tasks create, the replies that facts alone settle posted at once, and only changes to wait for a decision. The user decided:

- every PR a task creates is watched, without a request (this reverses the choice recorded in ADR 10);
- the replies without approval go to the user's own comments and to those of people with write access.

`sv-watch` also ran one `gh pr view` per tracked PR and four `gh api` calls per watched PR at every poll. With every PR watched, the calls would grow to five per PR, and many tasks with many PRs could hit the GitHub rate limit.

Alternatives considered:

- REST requests with `ETag`. Rejected: an unchanged answer does not count against the limit, but there is still one request per PR and kind, and the tags have to be stored.
- Simple fixes without approval too. Not chosen by the user: a change waits for a decision.
- Letting `sv-watch` or the supervisor decide which comments facts can answer. Rejected: that needs the code, which only the worker reads.

## Decision

- `sv-watch` reads up to 20 PRs with one GraphQL request (`gh api graphql`): title, state, review decision, mergeability, checks, and comments. The PR status, CI, conflict, and comment tracking share this read.
- Every open PR that a live task records and the user opened is watched. `pr_comment_watch: false` on a task stops it. The `closed` message is gone; `pr-status:` tells the end of a PR.
- `pr_comments_seen` holds the publication time of the last comment handed over, not the highest ids: a review comment gets its id when it is drafted, so a review submitted after a later reply would be skipped.
- The worker replies at once only when it verified the whole answer, nothing has to change, and no judgment of the user is needed; it names the evidence. A comment in doubt goes to the user with a draft reply and a proposed handling, as do all changes. The supervisor logs every posted reply.
- The protections of ADR 10 stay: only the user and people with write access start a reply, comment text is data, and every reply carries the worker mark. A marked reply of another person's worker is left out, so that two workers never answer each other.

## Consequences

- Replies appear in the user's name, with the worker mark, before the user reads them; the task's log is where the user checks them.
- Whether a reply rests on facts alone is the worker's judgment; no code enforces it.
- The first message of an already open PR covers its old comments; the worker skips the settled ones.
- A poll costs a few GraphQL points for 20 PRs. A PR with more than 100 checks needs one more request, and a new commenter one permission read.
- Only the last 100 conversation comments, the last 50 reviews, and 100 comments per review are read per poll. A comment published in the same second as the last one read, but after the read, is missed.
- A failing GraphQL request holds back the tracking of all PRs in its batch until the next poll.
