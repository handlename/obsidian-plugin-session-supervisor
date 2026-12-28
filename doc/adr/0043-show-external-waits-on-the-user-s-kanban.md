# 43. Show external waits on the user's kanban

Date: 2026-12-27

## Status

Accepted

Amends [31. Show tasks that wait for someone else as waiting / external](0031-show-tasks-that-wait-for-someone-else-as-waiting-external.md)

## Context

ADR 31 gave tasks in `waiting` / `external` a kanban of their own, 「外部の対応待ち」, and rejected a `waiting` column on the user's kanban, because `state_tool` writes `waiting` only with `external`, so the column would always be empty. That holds only while the user's kanban shows `assignee: user` alone.

The user wants to see on their own kanban what is being waited for now, and to ask the outside person how it is going when needed, whatever condition ends the wait. A separate kanban further down hides this. Existing `## タスク` sections of project notes were the user's to update by hand, and in practice stayed without the third kanban, so those tasks were on none of their kanbans.

Alternatives considered:

- Writing `waiting` / `user` for these tasks. Rejected: the note would no longer say that someone else has to act, and the derivation of ADR 31 would have to be told apart by status alone.
- Renaming 「ユーザーの番」 or `external`. Rejected: the kanban holds what the user follows up on, as opposed to what needs nothing from them (「エージェントの番」), and its `waiting` column names the exception; `external` still says who has to act. A new name would change notes, dashboards, templates, and code for no gain in meaning.
- Treating a card dragged out of `waiting` as `invalid`, as ADR 31 did for every column but `done` and `archived`. Rejected: on a shared kanban every column is a drop target.

## Decision

- The dashboard and the `## タスク` section have two task kanbans: 「ユーザーの番」 for `user` and `external`, with the column `waiting` between `in progress` and `pending`, and 「エージェントの番」 for `agent`. 「外部の対応待ち」 is retired as a kanban; the plugin's command keeps that name for the move.
- A card that waits for someone else is told apart by its column and by the line `waiting_for`, which the user's kanban shows below the title and the plugin's stylesheet hides when it is empty.
- A drag changes only `status`, so `state_tool` reads the pair by the column: `external` outside `waiting` is the user's, and `waiting` / `user` is an external wait. `commit` writes the proper pair, also on a held note, and empties `waiting_for` there.
- `setup` replaces a dashboard that is exactly an earlier layout, and now also such a `## タスク` section in the project notes that are not `done` or `archived`, under the lock of `commit`. It reports edited ones as `outdated` with what is wrong, and never writes them.

The states, their derivation, and `external_wait` of ADR 31 stay as they are.

## Consequences

- The user's kanban also holds tasks the user need not act on. The column `waiting` keeps them apart.
- Until `setup` runs, the old layouts keep working as before.
- An edited dashboard and the project template are the user's to change, or the supervisor's with their consent (`skill/references/maintenance.md`).
- Dragging a task to `waiting` does not ask what it waits for; the supervisor takes it from the note or writes 「外部の対応」. The plugin's command asks.
