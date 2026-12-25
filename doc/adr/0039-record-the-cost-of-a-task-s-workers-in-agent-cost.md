# 39. Record the cost of a task's workers in agent_cost

Date: 2026-12-25

## Status

Accepted

## Context

The user asked for a note property `agent_cost` with what it cost to carry out a task.

Claude Code writes the running total of a session (USD, subagents included) into its transcript when the session exits. A session that crashed has no such line, and the transcript of a cloud session is not on this machine. The transcript also has the token usage of each response. In 107 local sessions that had both, the cost computed from the usage was 87% to 100% of the recorded total (median 97%), because some requests leave no message in the transcript.

The supervisor and the project managers serve several tasks at once, and their sessions stay open after a task ends.

Alternatives considered:

- Adding a share of the supervisor and the project manager. The user chose the workers only. A share would be a guess, and the supervisor alone cost more than twice as much as all workers in the sessions examined.
- Leaving the property empty for every session without a recorded total. The user chose an estimate that is marked as one.
- Always estimating from the token usage. Rejected: the recorded total is more exact and needs no price table.
- Marking an estimate in the value itself (`"~1.93"`). Rejected: Obsidian could no longer sort or sum the property.
- Updating the value while the task runs. Rejected: a running session has no recorded total.

## Decision

- `commit` writes `agent_cost`, a plain number in USD, when it moves a task to `history`. It is the sum over the sessions of the task's workers.
- A session counts with the total Claude Code recorded. Without one that covers the whole session, `commit` estimates it from the token usage and a price table in `state_tool.py`, and also writes `agent_cost_estimated: true`.
- When the cost of a session is unknown (a cloud worker, a missing transcript, a model without a known price), the property stays empty and the log of the note gives the reason.
- A reopened task adds the cost of its new workers to the value of the note. Tasks finished before this decision get no value, also when they are reopened later.

## Consequences

- The value is computed from list prices. It is not the bill, and under a subscription it is not money spent.
- The price table has to be updated for a new model. Until then only the sessions without a recorded total are affected.
- The format of the transcripts is internal to Claude Code. If it changes, the property stays empty with the reason; `commit` does not fail.
- Tasks with a cloud worker have no `agent_cost` until a cloud worker can report its own usage.
