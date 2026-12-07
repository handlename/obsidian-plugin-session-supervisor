# 15. Show the PR title on pr rows

Date: 2026-12-07

## Status

Accepted

Amends [12. Track PR status through sv-watch and merge-ready rules in CLAUDE.md](0012-track-pr-status-through-sv-watch-and-merge-ready-rules-in-claude-md.md)

## Context

A `pr` row of `## 成果物` shows `pr org/repo#N` and the status of ADR 12, but not what the PR is about. The user wants the PR title next to the repository and number, in the note and in the note info view (ADR 13).

## Decision

- `sv-watch` asks `gh pr view` for `title` in the call it already makes for the status. A merged or closed row is still skipped, but only once it has its title.
- `pr-status:` gains a trailing `title=<PR title>` (whitespace folded to single spaces), sent also when only the title changed.
- `state_tool.py pr-status` sets the row's new sv-art key `title` (`art_set` `fields.title`, only on a `pr` row) with its `status`; the row is rendered `[pr org/repo#N <title>](<url>) <status>`. The `summary` and the `pr_ready` labels stay `org/repo#N`, to keep them short.
- The plugin reads the title from the note like the rest of the row; it makes no network call of its own.

## Consequences

- A PR title appears within one `--pr-interval` of the row being added, and follows a renamed PR.
- A row added while `sv-watch` cannot reach GitHub shows no title until it can.
