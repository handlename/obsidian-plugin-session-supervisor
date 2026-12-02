# 11. Rename the open by ID command to open note

Date: 2026-12-01

## Status

Accepted

Supersedes [9. Add a command to open a note by its ID](0009-add-a-command-to-open-a-note-by-its-id.md)

## Context

The open by ID command of ADR 9 narrows its picker by the title as well as by the ID, so the name "ID でノートを開く" and the command ID `open-by-id` describe less than it does.

## Decision

The command is named "ノートを開く" (open note) and its command ID is `open-note`. Its behavior is the one ADR 9 describes: it asks a root (skipped when there is one; the active note's root first), then offers the supervised notes of that root with a `task_id` or `project_id` in a picker narrowed as the user types. Each candidate shows its ID, title, status, and assignee. The chosen note opens in the current tab.

The old command ID `open-by-id` is not kept as an alias: Obsidian lists every registered command in the command palette, so an alias would show the same command twice.

## Consequences

- The command name matches what it searches by.
- A hotkey assigned to `session-supervisor:open-by-id` stops working and has to be assigned again to the new command.
