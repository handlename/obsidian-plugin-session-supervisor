# 31. Show tasks that wait for someone else as waiting / external

Date: 2026-12-24

## Status

Accepted

Amended by [43. Show external waits on the user's kanban](0043-show-external-waits-on-the-user-s-kanban.md)

Amends [12. Track PR status through sv-watch and merge-ready rules in CLAUDE.md](0012-track-pr-status-through-sv-watch-and-merge-ready-rules-in-claude-md.md)

## Context

A finished task whose pull request waits for a review showed `in progress` / `user`, like a task that needs an answer, although the user could do nothing. The same held for a task that waits for another team's reply. The user asked for a way to express that a task waits for someone who is neither the user nor an agent, and chose `assignee: external` with `status: waiting`.

Alternatives considered:

- `in progress` / `external`, keeping the statuses as they are. Rejected by the user's done criteria, which name `waiting`.
- `pending` for it. Rejected: `pending` / `user` is the user's own hold (`user_hold`), which stops the task until the user resumes it; a wait for a review must end by itself.
- A new user action per wait. Rejected: a user action makes the task the user's turn, which is what this state is not.
- What is waited for only in `summary`. Rejected: every `pr-status` and every report rewrites it.
- A `waiting` column on the kanbans of the user and the agent. Rejected: `state_tool` writes `waiting` only with `external`, so those columns would always be empty.

## Decision

- Only task notes get `waiting` / `external`, and `commit` writes the two values only together. It derives them, before the rows for `in progress` / `user`, in two cases:
  - the task has `external_wait = {at, for}` in `state.json` and no worker is at work;
  - the task's work is finished, nothing is open but the completion ask or an action that ends with the PR, and an open PR of its `## 成果物` waits for a review while none is a draft or has changes requested.
- The supervisor sets `external_wait` only on the user's word: the note event `wait` (the user set the note to `waiting`) or a message. A user action added later ends it, and so does handing the note to the agent, taking it over, or putting it on hold.
- The wait for a review is never recorded: it starts and ends with the PR status `sv-watch` reports.
- A new note property `waiting_for` says what is waited for. `commit` writes it with `waiting` / `external` and empties it afterwards. The plugin's command asks for it and writes it, so the user's text reaches the supervisor.
- The dashboard and the `## タスク` section of project notes get a third task kanban for `external`, with the columns `waiting`, `done`, and `archived`. `setup` replaces a dashboard that is exactly the previous layout, and reports an edited one as `outdated` without writing it.

## Consequences

- The user's kanban holds only what the user can act on. The completion ask of a task under review stays open in its note, and the user can still confirm the task from `waiting` / `external`.
- Until an edited dashboard or an existing `## タスク` section gets the third kanban, tasks in `waiting` / `external` are on none of its kanbans.
- A batch member under review keeps `done` / `agent`, because its confirmation goes through the batch confirmation task.
- In a repository without required reviews, a PR waits for a review only under a `review: approved` rule of `## Merge-ready`; otherwise it is ready to merge at once, which is the user's turn.
- The task status `waiting` of `state.json` (only unstarted workers) keeps its name; it is a different value from the note status.
