# 20. Keep Claude as the committer of cloud worker commits and credit the user in a trailer

Date: 2026-12-19

## Status

Accepted

Amends [19. Run git workers as Claude Code cloud sessions on request](0019-run-git-workers-as-claude-code-cloud-sessions-on-request.md)

## Context

ADR 19 had a cloud worker set the commit author to the user with `git config user.name` / `user.email`, add `Co-Authored-By: Claude`, and leave its commits unsigned. The cloud environment sets Claude (`noreply@anthropic.com`) as author and committer and signs commits with Anthropic's key. GitHub shows a signed commit as Verified only when the signing key belongs to the committer's email, so rewriting the identity to the user's left every cloud commit Unverified.

## Decision

- A cloud worker does not change `git config` (identity or signing): its commits keep Claude as author and committer, as the cloud environment sets them.
- Every commit message ends with the trailer `Co-authored-by: <the user's git name> <<the user's git email>>`, so that GitHub still credits the user.
- The supervisor fills the name and email into the brief from `git config user.name` / `user.email` read by an observer in the repository, as ADR 19 did for the author, so a repository-level identity wins over the global one.

## Consequences

- Cloud commits can show as Verified on GitHub, and a repository that requires signed commits can take them.
- The user is a co-author, not the author, of cloud commits: GitHub lists them with Claude as the author and the user as a co-author.
- If the cloud environment stops signing commits, they become Unverified again; the worker still does not stop for that.
