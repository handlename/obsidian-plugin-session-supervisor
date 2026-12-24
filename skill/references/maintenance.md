# Maintenance

Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which names the reference that holds each section's full text.

## Dashboard and kanbans from earlier versions

Section 6.5. `setup` brings an unedited dashboard from an earlier version up to date. An edited one keeps its old layout: when the user asks, tell them to add `summary` after `formula.title` in the `order:` line of the task kanbans, to add the filter line `- '!file.hasTag("project")'` under `and:` in both task kanbans, and to copy the `## プロジェクト` section from a dashboard that `setup` creates in an empty directory (`setup --dir <tmp>`), or that the plugin's setup creates in an empty vault. A project note created before session-supervisor 0.57.0, or from a template without it, has no `## タスク` kanban; `commit` never adds one, because the sections below `## 概要` that no note op writes are the user's. When the user asks, tell them to paste the `## タスク` section of a project note `state_tool` creates right after `## 概要` of the note, and of their project template. A `## タスク` kanban written before 0.73.0 lists the cards of a column in no set order; to sort it by the last change, add these lines under `order:` of its view (the user's section, so `commit` never adds them):

```yaml
    sort:
      - property: file.mtime
        direction: DESC
```

A `## タスク` kanban written before 0.79.0 shows all of the project's tasks on one kanban; to split it by `assignee` like the dashboard, replace the section with the `## タスク` section of a project note `state_tool` creates, in the note and in the project template (the user's section, so `commit` never rewrites it; until then `setup` reports the template as `outdated`). Task kanbans written before 0.82.0 (the `## タスク` sections, and an edited dashboard) ignore `priority`; to sort them by it, replace the `## タスク` section the same way, and in each task kanban of an edited dashboard add the `priority_rank` line under `formulas:`, replace its `sort:` lines (or add them under `order:`) with the ones below, and add `priority` after `summary` in its `order:` line:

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

A dashboard or `## タスク` section from before external waits (6.20) has no kanban for `assignee: external`, so tasks in `waiting` / `external` are on none of its kanbans. `setup` replaces a dashboard that is exactly the previous layout and reports an edited one as `outdated`. Then tell the user, and with their consent add the section `## 外部の対応待ち` of a newly created dashboard (as above) between `## エージェントの番` and `## プロジェクト`, with the `file.inFolder` filter lines of the other kanbans (the dashboard is a vault file outside `commit`: when the guard blocks the edit, give the user the section to paste). For project notes, replace the `## タスク` section as described above, in each open project's note and in the project template. The notes and `state.json` need no migration: `commit` writes the new values when it next writes a task's props.

## Uninstall

1. Confirm no worker or manager is `running`, `idle`, or `needs_input` (reconcile first), and end `sv-watch` (`hc kill <name_prefix>sv-watch`, `hc rm <name_prefix>sv-watch`). Ask the user to end `sv-chat` themselves, or `sv` and `sv-chat` together with `<dir>/sv.sh stop` once this turn is over.
2. Ask the user to delete the supervisor directory themselves. The agent never deletes it.
3. Leftover worktrees (kept for uncommitted changes, or from desktop-app workers of earlier versions) can be listed and removed by the user:

   ```bash
   git -C "<repo>" worktree list
   git -C "<repo>" worktree remove "<worktree>"
   ```

   Branches stay in each repository.

## Moving from the desktop app to Herdr

Moving a supervisor from the desktop app to Herdr needs no state migration: run `setup` again and start `sv` and `sv-watch` in Herdr (`<dir>/sv.sh start`, [setup.md](setup.md), Starting the supervisor). The supervisor cannot take over workers and managers that still run in the app, and `commit` refuses a candidate that has one ([state-schema.md](state-schema.md), Removed forms): ask the user to finish or terminate them there, then record each as `intended_state: terminated` and `observed_state: terminated` (no `termination_consent` is needed), after verifying its result when its task still needs one.
