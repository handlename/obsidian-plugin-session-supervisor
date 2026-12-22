# 24. Take push consent from the done criteria and subtasks of the task

Date: 2026-12-22

## Status

Accepted

## Context

A `push_pr` worker needs `push_consent`, a verbatim quote of the user's permission. It could be quoted from the task's request, the project's `## 概要`, an agent action, or a later message, but not from the task's `## 完了条件` or `## サブタスク`. A task whose done criteria said that its pull requests are open therefore had no recordable consent: its worker pushed and opened the pull request, but could not be moved to `kept`, and the note stayed `in progress` / `agent` although the next step was the user's.

A subtask line does not show who wrote it. Workers report the steps of their work as `subtasks_plan`, and the supervisor writes them into the same section.

## Decision

- A done criterion the user wrote or agreed to, or a subtask the user wrote or accepted, that explicitly asks for a push or a pull request is push consent. No push decision is added for it.
- It is recorded as `{text, at, done_when: true}` or `{text, at, subtask: "ST-NNNN"}`, with `text` the exact phrase. `done_when` is a flag rather than a copy of the section, like `project`, which names its source without copying it. A consent names at most one of `message`, `project`, `done_when`, and `subtask`.
- `commit` checks, when the consent is set or changed, that `text` is in `## 完了条件`, or in the text of that numbered `@agent` subtask. It rejects an `@user` subtask, which is work the user does.
- A step of a worker's plan is never consent, since a worker would then permit its own push. `commit` cannot tell such a line from the user's, so this is a rule of the procedure: when the author is unclear, there is no consent.
- A criterion that asks for a pull request includes the push of its branch. None permits a merge.

## Consequences

- A worker whose push is permitted this way is verified and kept like any other `push_pr` worker, and the note moves to `in progress` / `user`.
- Editing the criteria or the subtask later does not invalidate a consent already recorded.
- As for the other sources, `commit` checks that the phrase is quoted, not that it means consent; the supervisor judges the wording.
