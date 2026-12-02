# 9. Add a command to open a note by its ID

Date: 2026-11-29

## Status

Superseded

Supersedes [7. Limit the plugin commands to status and title and project](0007-limit-the-plugin-commands-to-status-and-title-and-project.md)

Superseded by [11. Rename the open by ID command to open note](0011-rename-the-open-by-id-command-to-open-note.md)

## Context

In the supervisor chat, projects and tasks are named by their IDs (P-NNNN / T-NNNN). Finding the note of an ID took a vault search, which also matches notes of other roots and notes that only mention the ID.

## Decision

The plugin provides three commands: change status and set title and project from ADR 7, and open by ID. Open by ID asks a root (skipped when there is one; the active note's root first), then offers the supervised notes of that root with a `task_id` or `project_id` in a picker narrowed as the user types. Each candidate shows its ID, title, status, and assignee. The chosen note opens in the current tab.

## Consequences

- A note named in the chat opens without a vault search.
- Only tracked notes are candidates: a note the supervisor has not picked up yet has no ID to search by.
- New-note commands remain a follow-up, as ADR 7 left them.
