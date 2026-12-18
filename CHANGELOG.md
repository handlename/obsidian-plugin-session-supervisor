# Changelog

## [0.3.1](https://github.com/handlename/obsidian-plugin-session-supervisor/compare/0.3.0...0.3.1) - 2026-12-18
- feat: run git workers as Claude Code cloud sessions on request by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/56
- fix: keep Claude as committer of cloud worker commits by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/58

## [0.3.0](https://github.com/handlename/obsidian-plugin-session-supervisor/compare/0.2.0...0.3.0) - 2026-12-16
- fix: skip skill extraction when the plugin folder is a checkout by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/12
- feat: pick a root for a note outside every root in set title and project by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/14
- feat: keep action outcomes in their threads and done criteria in 完了条件 by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/15
- feat: order task note sections as 概要, 完了条件, サブタスク, アクション, 成果物, 完了報告, 関連ノート, 関連資料, ログ by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/17
- feat: pick a root for a project note in set title and project by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/16
- feat: show the project as the parent link instead of project_id on task kanban cards by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/18
- feat: ask the title once and after the root and project in set title and project by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/19
- feat: list the roots of the vault in the settings tab and re-run setup from it by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/21
- feat: let workers report the plan of their work as subtasks by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/22
- fix: keep the Enter that submits the title out of the note by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/20
- feat: ask the root, project, and title of a note in one dialog by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/23
- refactor!: unify domain glossary and schema v3 by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/24
- feat: set the figures folder per root in the plugin settings and define figure rules for workers by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/25
- feat: open a project or task note by its ID by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/26
- feat: let workers write explainer pages and show them in Obsidian by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/27
- feat!: keep the user's interaction with agents in the task note by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/28
- feat: read a request written on a running task without pausing it by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/29
- feat!: start a task asked for in sv-chat as a backlog / user note by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/30
- feat: resume project managers that a Herdr restart left as a shell by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/31
- feat: watch PR review comments and respond after approval in the task note by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/32
- feat!: rename "ID でノートを開く" to "ノートを開く" (open-note) by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/33
- feat(skill): treat push/PR permitted in a task or project ## 概要 as consent by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/34
- feat(skill): track the status of task PRs and move merge-ready tasks to the user by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/35
- feat(skill): give agents the related notes and materials of their note by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/36
- fix(skill): keep a resumed manager's terminal so its workers stay under it by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/37
- fix(skill): read the skill body in parts of at most 100 lines by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/38
- feat: show the active note's information in a side panel view by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/39
- feat: brush up the note info view and show PR titles on pr rows by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/40
- feat!: record work branches outside the artifacts by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/41
- fix(skill): keep one open completion ask per note by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/42
- docs: describe opening sv-chat in Obsidian with Agent Client by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/43
- docs: correct how chat-send fails without hc on PATH by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/44
- feat(skill): resume project managers whose terminal disappeared by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/45
- feat: run setup from the plugin's settings tab by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/46
- feat(skill): record URL-only documents as doc artifacts by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/47
- feat: open artifact rows from the side panel by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/48
- feat: drop the sticky properties style of supervised notes by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/50
- feat: run sv.sh from the plugin's settings tab by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/51
- refactor(skill): move situational procedures out of SKILL.md by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/52
- fix: keep a task with the agent while its worker has unfinished work by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/53
- feat(skill): add an advisor session per supervisor directory by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/49
- feat: reorganize the settings tab around the supervisor directory by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/54
- docs: note in README that the plugin is an alpha built for personal use by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/55

## [0.2.0](https://github.com/handlename/obsidian-plugin-session-supervisor/compare/0.1.0...0.2.0) - 2026-11-21
- Distribute the thin session-supervisor skill from this repository by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/10

## [0.1.0](https://github.com/handlename/obsidian-plugin-session-supervisor/commits/0.1.0) - 2026-11-21
- TASK-A1: import the skill and set up the plugin repository by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/2
- TASK-A2: share the transition table, fixtures, and pure functions by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/3
- TASK-A3: the plugin itself (extraction, setup, commands) by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/4
- TASK-A4: drop the Templater assets and update the skill text and state_tool by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/5
- TASK-A5: CI for the plugin and the skill by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/6
- Start the plugin version at 0.1.0 by @handlename in https://github.com/handlename/obsidian-plugin-session-supervisor/pull/8
