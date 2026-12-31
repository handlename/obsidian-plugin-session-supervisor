# Session Supervisor Skill

This skill turns one Claude Code session into a **supervisor** that delegates work to other Claude Code sessions (**workers**) and tracks it to completion. The supervisor runs in a [Herdr](https://herdr.dev) terminal named `sv` and starts each worker as an `hc` (herdr-core) child: a git worktree per worker in a git repository, or one worker per non-git directory.

Every task and project is a note in an Obsidian vault. You delegate a task by setting its note to `backlog` / `agent`, answer the agent's questions inside the note, and follow progress on a kanban dashboard note (`Supervisor.md`), where a task with the note property `priority: A` (of `A`, `B`, `C`) stays at the top of its column even when nothing changed in it. The supervisor's runtime data lives in a validated `state.json` that survives context compaction, resume, `/clear`, and re-creation of the supervisor.

The supervisor itself never edits, commits, or pushes. Changes go to workers, investigations go to subagents, and a PreToolUse guard installed by `setup` blocks out-of-directory edits and mutating git / jj / gh commands. When the guard itself cannot run, it stops every command and edit until you select **Run setup** in the plugin. A push or pull request happens only when you consent to it, and always by a worker.

---

## 1. Requirements

*   **Claude Code** (`claude`), running inside **Herdr** with `hc` (herdr-core) installed.
*   Access to GitHub when `setup` runs, which downloads `svctl`, the tool of the skill, for macOS or Linux (arm64, amd64). Without it, or on another platform, **Go** to build `svctl` from the source in the skill.
*   **Python 3** (standard library only) only after the switch from a version with the Python scripts, for sessions and Agent Client registrations that still name them.
*   **Obsidian** with the core **Bases** plugin for the kanban dashboard, and the [Session Supervisor](https://github.com/handlename/obsidian-plugin-session-supervisor) plugin (installed with BRAT) for the status and project commands and the kanban styles.

---

## 2. Setup

Run the skill from any Claude Code session outside a git repository and ask it to set up a supervisor:

```text
/session-supervisor 監督セッションとして動いて
```

The session asks for the supervisor directory (default `~/supervisor`), runs `setup`, and then walks you through the vault interview (vault location, dashboard note, note templates, and the properties a done or cancelled note gets). `setup` is idempotent and can be run directly, or from the plugin's settings tab (**Supervisor directory → Run setup**, which passes the current vault as `--vault`):

```bash
bash "<vault>/.obsidian/plugins/session-supervisor/skill/scripts/setup.sh" --dir "$HOME/supervisor"
```

It creates, among others:

| Path | Purpose |
| :--- | :--- |
| `<dir>/state.json` | Runtime state, written only through `svctl commit`. |
| `<dir>/CLAUDE.md` | `## Locations` (`clone_root`, `work_root`, `worktree_root`, `vault`, `root`, `reference`, `attachments`, `name_prefix`, `herdr_space`, ...) and `## Herdr` (`max_workers`, `worker_path`). |
| `<dir>/.claude/settings.json` | The SessionStart hook (re-injects a digest after compaction) and the PreToolUse guard. |
| `<dir>/.supervisor/svctl` | The command of the skill. You use `svctl session`, which starts, restarts, and stops the supervisor's sessions. |
| `<dir>/chat/` | The directory of `sv-chat`, the conversational front end. |
| `<vault>/Supervisor.md` | The kanban dashboard note (`<vault>/<root>/Supervisor.md` when `root` sets the notes folder in a shared vault). |

Before the first worker in a git repository, open that repository once with `claude` and answer the trust dialog. The supervisor never answers it.

---

## 3. Starting and Stopping

From any Herdr terminal other than `sv`:

```bash
~/supervisor/.supervisor/svctl session start
```

| Subcommand | What it does |
| :--- | :--- |
| `start` | Starts `sv`, `sv-watch`, `sv-chat`, and `sv-advisor` (when `advisor` is set), and gives each live project manager a pane. |
| `restart` | Restarts `sv` and `sv-watch` (for example after updating the skill and re-running `setup`, or after a machine restart), and gives each live project manager a pane. |
| `stop` | Stops `sv`, `sv-watch`, `sv-chat`, and `sv-advisor`. Workers and managers keep running; the next `sv` takes them over. |
| `chat` | Restarts `sv-chat`. |
| `advisor` | Restarts `sv-advisor`. |

The settings tab of the plugin has the same operations (**Supervisor sessions**). When the shell cannot run `svctl` (`no such file`, `permission denied`, `exec format error`), select **Run setup** there, or run `setup.sh` again. A directory from an earlier version also has `sv.sh`, which only calls `svctl session`; it goes away in a later version.

After Herdr restarts (a machine restart, for example), every terminal with a pane is kept, but its program is replaced by a login shell. `start` and `restart` end such a project manager terminal and resume the manager's conversation in a new one under `sv` (`launch-plan --resume`: `claude --resume <session_id>`, no new prompt). When a manager's terminal is gone altogether (Herdr did not keep it), `start` and `restart` resume its conversation in a new terminal under `sv` the same way; the supervisor does so too when it finds such a manager while running (references/projects.md 6.12). While a project is open, the supervisor starts a stopped manager again by itself, without asking: it resumes the conversation, or starts a new manager when that is not possible. A manager that keeps ending right after its start is started less and less often, down to once an hour, and the project note says so. The manager of a project that is closed or on hold stays stopped. Workers are not resumed: they end, and the supervisor replaces them as usual.

The sessions it starts:

*   **`sv`**: the supervisor. It is the single writer of `state.json` and the notes.
*   **`sv-watch`**: scans the vault every 10 seconds and wakes `sv` when a note changes.
*   **`sv-chat`**: where you talk in ordinary conversation. It hands your words verbatim to `sv` and shows its answer. Write long instructions here or in notes, not in `sv`, whose input box is shared with `hc` signals.
*   **`sv-advisor`** (optional): the advisor (ご意見番), started only when `## Locations` sets `advisor: <directory>`. It runs in that directory, holds knowledge across projects, and answers the project managers' questions. It does no work unless the `AGENTS.md` / `CLAUDE.md` of its directory tells it to (for example to keep a wiki up to date from the questions).
*   **`w-NNNN`** (workers) and **`p-NNNN`** (project managers): started by `sv`.

To run a second supervisor in the same Herdr, set it up in another directory and give it a `name_prefix` in `## Locations` (for example `work-`): all of its terminal names then carry it (`work-sv`, `work-w-0001`, ...), and each supervisor sees and messages only its own terminals. With `herdr_space`, `svctl session` gives `sv`, `sv-chat`, and the project managers their panes in that Herdr space; a terminal that already has a pane stays where it is until `svctl session restart` or `svctl session chat` starts it again.

---

## 4. Core Workflow

![Core workflow: a delegated note is picked up by sv, which starts a worker; the worker's questions go to the note, and a verified worker is kept until you confirm the task complete](core-workflow.svg)

[//]: # "Source of core-workflow.svg. Kept as a link reference definition because the --> arrows would end an HTML comment.
graph TD
    A[Note set to backlog / agent, also one sv-chat made] --> B[sv picks up the task]
    B --> C[sv starts a worker per directory]
    C --> D[Worker reports with a supervisor-report block]
    D -->|needs_input| E[Question copied into the note]
    E -->|You answer in the note| C
    D -->|done| F[sv verifies the branch or files with svctl observe]
    F --> G[Worker kept for follow-ups]
    G -->|You confirm the task complete| H[Workers terminated]
"

1. **Delegate**: set a task note (tagged `supervised`) to `status: backlog`, `assignee: agent`. The note's `## 概要` is the request. A new task you ask `sv-chat` for gets such a note in `backlog` / `user`; it starts once you set it to `backlog` / `agent`.
2. **Dispatch**: `sv` picks the target directory (cloning a repository or creating a work directory when needed) and starts one worker per directory. Write the task's done criteria under `## 完了条件` of the note: `launch-plan` refuses to start a worker whose brief leaves out any of its lines, and a worker's `done` goes back to it until it reports a result (met, or needs your check) with evidence for each of them. `## 完了報告` lists them.
3. **Answer**: a worker's questions appear as user actions under `## アクション` of the note. The agents resolve what they can themselves and ask you only for your decisions and for what no session may do (a trust dialog, a tool approval, a sign-in). Answer there; results and answers are written into the note too. A worker asks you to talk in its terminal only when a conversation is really needed. Write further requests to the agent as `### @agent` headings; on a running task, `sv` reads one after you leave the note for a minute and hands it to the worker when its current turn ends, without pausing it. Check `- [ ] 完了にする` under an action to tell `sv` it is done; `sv` moves it to 完了 right away, even while you hold the note.
4. **Verify**: when a worker reports `done`, `sv` checks its commit or result files with `svctl observe` and records what you review or read (pull requests, files) under `## 成果物` and the result under `## 完了報告`; the work branch and its verified head stay in `state.json`. A result that fails the check goes back to the worker to fix; it reaches you only when the worker cannot fix it.
   A task that waits for someone else shows `status: waiting`, `assignee: external` in the `waiting` column of your kanban (`ユーザーの番`), with what it waits for in `waiting_for`, so that you can ask that person how it is going: `sv` sets it while a finished task's pull request is under review, and you set it yourself with **状態を変える → 外部の対応待ちにする**.
5. **Complete**: the worker stays open for follow-ups. Once you confirm the task complete in the note (or cancel it), `sv` terminates its workers.

Push and pull request creation happen only when the request or a later message explicitly allows it.

**Cloud workers**: a git worker of a repository on github.com can run as a Claude Code cloud session instead of a Herdr terminal. Set the note property `worker_runtime: cloud` on the task note (or on its project note), or `default_runtime: cloud` under `## Cloud` of the supervisor's `CLAUDE.md`; the task note wins over the project note, which wins over the default. The cloud worker pushes its work branch (choosing the cloud allows that push) and leaves each report in a private claude.ai artifact (`mailbox` of `## Cloud`), which `sv` checks every few minutes; everything else, the notes included, stays local. Cloud sessions need a claude.ai sign-in of Claude Code and count against your plan's usage. Details: [references/cloud-workers.md](references/cloud-workers.md).

---

## 5. Projects

Tasks can be grouped into a **project**: a context document (a GitHub issue or a Notion page), a project directory under `work_root`, and a read-only **project manager** session (`p-NNNN`). The manager reviews each project worker's verified result against the task's done criteria, the purpose of the request, and leftovers such as outdated descriptions (the worker is terminated only after its approval), answers workers' questions, and proposes redo work and new tasks. A proposed task starts only after you approve it. A question about one task appears only in that task's note (asked by its worker, or by the manager when the task has no running worker); the project note gets only project-level questions and the knowledge (`## 知見`) learned from the tasks. When you edit the project note (for example `## 概要` or `## 知見`) and leave it for a minute, the manager is told to read the changed sections again. The project note shows its own tasks on a kanban split by assignee.

---

## 6. Development

The deterministic parts (validated atomic commits, status derivation, note writing, report parsing) live in `svctl/` (Go). Run its tests in that directory, and those of `setup`, the documents, and the switch from the former Python version from the repository root:

```bash
(cd skill/svctl && go test ./...)
python3 -m pytest skill/tests -q
```

See [SKILL.md](SKILL.md) for the core procedure and [references/](references/) for the detailed procedures it points to (intake, turn-end handling, reconciliation, projects, note events, and the rest of its sections 4 to 8), the state schema, and the worker, manager, and observer briefs.
