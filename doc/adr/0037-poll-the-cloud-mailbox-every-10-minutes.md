# 37. Poll the cloud mailbox every 10 minutes

Date: 2026-12-25

## Status

Accepted

Amends [19. Run git workers as Claude Code cloud sessions on request](0019-run-git-workers-as-claude-code-cloud-sessions-on-request.md)

## Context

The supervisor polls the mailbox of cloud workers every 3 minutes, and ADR 19 expected each poll to cost a few tokens. A poll is a whole turn that reads the context of the supervisor again. In 14 days one supervisor spent 385 turns on polls, about 12% of its cost.

Alternatives considered:

- Polling from `sv-watch`, which costs no tokens. Not possible: the mailbox is read with an MCP tool that only a Claude session has.
- An interval that grows while nothing arrives. Rejected: the supervisor would have to create the cron job again by rule, for little more than a longer fixed interval saves.

## Decision

- The cron job polls the mailbox every 10 minutes.
- The check for a cloud worker that has been silent for 20 minutes stays.

## Consequences

- About two thirds fewer turns for polls.
- A report reaches the note up to 10 minutes after the worker ended its turn, or earlier when the user starts a turn, because every user turn reads the mailbox too.
- A cloud worker that stopped without a report is noticed up to 30 minutes after its last sign, instead of 23.
