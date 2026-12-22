# 28. Add commands that create task and project notes through Templater

Date: 2026-12-23

## Status

Accepted

## Context

ADR 7 left new-note commands as a follow-up. The vault now creates task and project notes from Templater templates (`<templates>/supervisor/task.md` and `project.md`), whose `tp.hooks.on_all_templates_executed` runs set title and project. To create one, the user runs "Templater: Create new note from template" and picks the template by hand every time.

## Decision

The plugin adds two commands, "タスクノートを作る" (`create-task-note`) and "プロジェクトノートを作る" (`create-project-note`). Each looks in Templater's template folder for the supervisor templates of its kind: notes tagged `supervised`, and also `project` for a project (a task template has no `project` tag). With one template it uses it; with several it asks which. It then calls Templater's `create_new_note_from_template` with it, the same function "Templater: Create new note from template" uses, so the template's hook still opens the set title and project dialog. Without Templater enabled, or without a matching template, the command shows a notice and creates nothing.

The plugin keeps no setting for the templates: the template folder comes from Templater's settings, and the kind from the tags the templates already have.

## Consequences

- Creating a task or project note takes one command; hotkeys can be assigned to it.
- The commands depend on Templater and on an internal API of it (`templater.create_new_note_from_template`), which may change with a Templater release.
- Where the new note is created and how it is titled and moved is unchanged: Templater creates it where it creates any new note, and set title and project moves it to `<root>/YYYY/MM`.
