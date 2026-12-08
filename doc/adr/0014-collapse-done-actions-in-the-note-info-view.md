# 14. Collapse done actions in the note info view

Date: 2026-12-07

## Status

Accepted

Amends [13. Show the active note's information in a side panel view](0013-show-the-active-note-s-information-in-a-side-panel-view.md)

## Context

ADR 13's view listed the note's properties as a label/value list and the actions as plain lines `[UA-NNNN] @user title`, with done actions muted among the open ones. The ID, the assignee, and the title of an action ran together, and on a long task the done actions buried the open ones.

## Decision

The view keeps what ADR 13 shows and its parsing, and changes the layout:

- A header shows the Item ID (monospace), the title, `status` as a chip (accented while `in progress`), the `assignee`, and the summary.
- `## 成果物` and `## アクション` are sections with a count (the open actions for `アクション`); an empty section says "なし".
- Each action is a row: its ID (monospace) and assignee on a line above its title. The whole row is the link that jumps to the action.
- Done actions go under a "完了 (N)" disclosure, closed by default, each marked with a check and its title struck through.

The styles use Obsidian's CSS variables only, so the view follows the theme.

## Consequences

- An action's ID, assignee, and title read apart at a glance, and the open actions lead the list.
- The disclosure state is not kept: it closes again on each refresh of the view (opening another note, or a change of the note).
