# 13. Show the active note's information in a side panel view

Date: 2026-12-07

## Status

Accepted

Amended by [14. Collapse done actions in the note info view](0014-collapse-done-actions-in-the-note-info-view.md)

## Context

A task note is long: its ID, status, and assignee sit in the properties block at the top, while `## アクション` and `## 成果物` are further down, under the request, the subtasks, and the threads of the actions. Reading where a task stands, or opening its PR, took scrolling through the note.

## Decision

The plugin registers a view `session-supervisor-info` ("ノートの情報") and the command "ノートの情報をサイドパネルに表示" (`show-note-info`), which opens it in the right sidebar. The view follows the active note. For a note tagged `supervised` it shows `task_id` or `project_id`, `title`, `summary`, `status`, and `assignee` from the frontmatter. For a task note (not tagged `project`) it also lists:

- the rows of `## 成果物`, with their child lines; a row with a URL (the `url` of its `sv-art` data, else a link or URL in its text) is a link that opens in the browser,
- the items of `## アクション`, open ones (`### ...`) and done ones (rows of the `[!done]` callout, shown muted); selecting one opens the note at that line, in the tab that already shows the note if there is one.

The view only reads the note; the parsing is the pure functions of `src/note-info.ts`, tested with vitest.

## Consequences

- A task's state, its PR, and its open actions are visible while the note scrolls elsewhere.
- The view parses the note formats `state_tool` writes (`sv-art` rows, `### [UA-NNNN] @user` headings, the `[!done]` callout); a change of those formats needs the parser changed too.
