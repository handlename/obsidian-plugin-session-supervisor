# Maintenance

Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which names the reference that holds each section's full text.

## Dashboard and kanbans from earlier versions

Section 6.5. `setup` brings an unedited dashboard from an earlier version up to date. An edited one keeps its old layout: when the user asks, tell them to add `summary` after `formula.title` in the `order:` line of the task kanbans, to add the filter line `- '!file.hasTag("project")'` under `and:` in both task kanbans, and to copy the `## プロジェクト` section from a dashboard that `setup` creates in an empty directory (`setup --dir <tmp>`), or that the plugin's setup creates in an empty vault. A project note created before session-supervisor 0.57.0, or from a template without it, has no `## タスク` kanban; `commit` never adds one, because the sections below `## 概要` that no note op writes are the user's. When the user asks, tell them to paste the `## タスク` section of a project note `svctl` creates right after `## 概要` of the note, and of their project template. A `## タスク` kanban written before 0.73.0 lists the cards of a column in no set order; to sort it by the last change, add these lines under `order:` of its view (the user's section, so `commit` never adds them):

```yaml
    sort:
      - property: file.mtime
        direction: DESC
```

A `## タスク` kanban written before 0.79.0 shows all of the project's tasks on one kanban; to split it by `assignee` like the dashboard, replace the section with the `## タスク` section of a project note `svctl` creates, in the note and in the project template (the user's section, so `commit` never rewrites it; `setup` reports the template as `outdated` until then, and itself replaces only a note's section that an earlier version generated, last paragraph below). Task kanbans written before 0.82.0 (the `## タスク` sections, and an edited dashboard) ignore `priority`; to sort them by it, replace the `## タスク` section the same way, and in each task kanban of an edited dashboard add the `priority_rank` line under `formulas:`, replace its `sort:` lines (or add them under `order:`) with the ones below, and add `priority` after `summary` in its `order:` line:

```yaml
formulas:
  title: link(file.name, title)
  priority_rank: 'if(priority == "A", 1, if(priority == "C", 3, 2))'
```

```yaml
    sort:
      - property: formula.priority_rank
        direction: ASC
      - property: file.mtime
        direction: DESC
```

The task kanbans of an earlier dashboard show the bare `project_id` on each card. To show the project as the titled link of the task note's `parent` instead, replace `project_id` with `parent` in the `order:` line of each task kanban of an edited dashboard (an unedited one, `setup` brings up to date); keep `project_id` in the `## プロジェクト` kanban, where it is the project's own id.

The tasks in `waiting` / `external` (6.20) belong on the kanban `ユーザーの番`. Earlier versions showed them on a kanban of their own, `外部の対応待ち`, or on none. `setup` replaces a dashboard, and the `## タスク` section of a project note that is not `done` or `archived`, when it is exactly one of these two layouts, and reports an edited one as `outdated` with what is wrong (a `## タスク` section with a single kanban, from before 0.79.0, is not reported in a note). Then tell the user, and with their consent make these changes to the dashboard or the section (vault files outside `commit`: when the guard blocks the edit, give the user the lines to paste):

- In the `ユーザーの番` kanban, replace the filter line `- 'assignee == "user"'` with `- assignee.containsAny("user", "external")`, add `waiting` after `in progress` in `groupOrder:`, and add `waiting_for` after `formula.title` in `order:`.
- Delete the `外部の対応待ち` section, its heading and its block, when there is one.

`setup` reports a project template with an earlier `## タスク` section as `outdated` too; replace the section as described above. The notes and `state.json` need no migration.

## Uninstall

1. Confirm no worker or manager is `running`, `idle`, or `needs_input` (reconcile first), and end `sv-watch` (`hc kill <name_prefix>sv-watch`, `hc rm <name_prefix>sv-watch`). Ask the user to end `sv-chat` themselves, or `sv` and `sv-chat` together with `<dir>/.supervisor/svctl session stop` once this turn is over.
2. Ask the user to delete the supervisor directory themselves. The agent never deletes it.
3. Leftover worktrees (kept for uncommitted changes, or from desktop-app workers of earlier versions) can be listed and removed by the user:

   ```bash
   git -C "<repo>" worktree list
   git -C "<repo>" worktree remove "<worktree>"
   ```

   Branches stay in each repository.

## Moving from the desktop app to Herdr

Moving a supervisor from the desktop app to Herdr needs no state migration: run `setup` again and start `sv` and `sv-watch` in Herdr (`<dir>/.supervisor/svctl session start`, [setup.md](setup.md), Starting the supervisor). The supervisor cannot take over workers and managers that still run in the app, and `commit` refuses a candidate that has one ([state-schema.md](state-schema.md), Removed forms): ask the user to finish or terminate them there, then record each as `intended_state: terminated` and `observed_state: terminated` (no `termination_consent` is needed), after verifying its result when its task still needs one.
