# Task intake and launch

The full text of SKILL.md 6.1 (Task intake), 6.2 (Launch), 6.2.1 (Worker model), and 6.2.2 (Worker title). Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which keeps a summary of each section under the same number and names the reference that holds its full text.

## 6.1 Task intake

0. First decide with 6.7 whether the message continues an existing task, and handle a continuation there. A message that only asks to push or open a PR for an existing branch goes to 6.3 step 7. Continue here only for a new task; a task created by 6.3 step 7 ("Archived stub") skips this step.

   Several tasks to run one after another (「順に実行して」): also follow 6.15. Several tasks delegated in one message: also follow 6.16.

   Project: from this chat, when the user names a P-id or a project name of an open project, give the `create` op `parent` = that project's uid so the note links it (its `pickup` event then carries the `project_id`), and set `project_id` on a task created at once (a serial queue or a derived task, below). When the request also asks to create a new project for the task (`sv-chat` proposes one, 6.14), create it with 6.10 in the same candidate (reserve the project's and the task's notes in one `new-note --count 2` call) and link the task to it the same way; when 6.10 must ask for its context document, ask in the reply and create neither until the answer. From a note, take the event's `project_id` (resolved from the note's `parent`, which the plugin's project command writes, [setup.md](setup.md)) and nothing else: a note without it is a task outside any project, even when its text mentions one. When you cannot tell, set none (the task behaves as before).

   Two sources of a new task, each a task with a `uid`:
   - **From this chat**: reserve a note with `new-note --kind task --state "<dir>/state.json"` (it prints `{uid, path}` and writes nothing; with `--count N` it prints a list of N distinct uids: reserve every note of one candidate in one call, because two calls in the same second return the same uid), and add the `create` op (`status: backlog`, `assignee: user`, `request` = the formatted text of section 1, `original` = the message verbatim). When the message clearly states done criteria for the task (a list headed 完了条件 / 完了の定義 / "Done when", or a criterion the user agreed to in `sv-chat`, 6.14 step 5), add `done_when_set` with them, formatted as a list without adding anything, and leave them out of `request`. Add no task to the state and start nothing: the note waits in `backlog` / `user` until the user delegates it (`backlog` / `agent`), and is then a task "From a note" (`pickup`), whose steps 1-5 decide the directory and start the worker. Reply with the note's title and path and that it starts once the user sets it to `backlog` / `agent`. Several new tasks of one message become several such notes and form no batch (6.16). `commit` rejects a task note created without a task in any other status. Two kinds of new task from this chat are still created as a task and started in the same turn: the new tasks of a serial queue (6.15, the order to run them is the delegation) and a task derived from an investigation (6.7, which records `derived_from` when it is created).
   - **From a note** (`pickup`, 6.13): the note's `title`, `## 概要`, and its unnumbered `### @agent` requests (`ua_adopt` each) are the request; copy the event's `ack` into `note_seen` and, for a note without `uid`, add `assign_uid` with the event's `proposed_uid` and `path`. Add a `log` op saying it was received and started. A note whose event has `project_id` belongs to that project; when the event also has `proposed_by` (a proposal note, 6.11), set `proposal = {from: <P-id>, message_ref: "note:<uid>"}`, whose title and text come from the note. When the note has an open agreement ask (`Agree to the proposed done criteria`, 6.11), resolve it in the same candidate from `note-show`: a checked agreement option or `完了にする` → `done_when_set` with its body; criteria the user wrote in its thread instead → `done_when_set` with the user's text; criteria the user wrote into `## 完了条件` themselves → keep them. In each case `ua_answer` (from `agent`) saying what was written into `## 完了条件`, then `ua_ack`. With no answer, add the task without workers so the ask stays open (as in step 2), and start it once the user has answered and handed the note back (`resume`, 6.13). A note with `follows` is a follow-up of that task (6.7 (b) or (c)).
1. Decide each target directory yourself and tell the user the chosen directory in one line; never ask them to confirm it. Get the expanded roots first (read-only):

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" prepare-dir --claude-md "<dir>/CLAUDE.md" --show
   ```

   It prints `clone_root: <abs>` and `work_root: <abs>` (`(default)` when the key is missing). A task with `derived_from` first tries the `cwd` of the original task's workers (6.7, "Derived from an investigation"). Then take the first rule that applies:

   1. An explicit absolute path: use it when it exists (run the `kind` observer of step 4 for it now and read `exists`). When it does not exist and the request asks to create something new, use a work directory (rule 4). Otherwise go to rule 5.
   2. A URL or `owner/repo`: `<clone_root>/<host>/<owner>/<repo>` (host `github.com` for `owner/repo`). Clone it when it is not there.
   3. A repository name only: run one observer (6.0, purpose `locate`, target `clone_root` from `--show`, `names`, and `owner` when known) and pick from its candidates. With several, prefer the one that appears most recently in the `cwd` of a worker in `tasks` or in the `ref` (`<repo>#<branch>`) of a stub's `branches` entry; then one under `<clone_root>/github.com/`. With none, clone the URL that `gh repo view` reported: `sshUrl` when `git_protocol` is `ssh`, otherwise `url`.
   4. A request to create something new or to investigate that names no repository: a work directory `<work_root>/T-NNNN-<slug>` (the new task id and a short lowercase slug). It becomes a `non-git` worker with `files` delivery, checked with `check-cwd` before the start (6.2 step 1). It is only where the worker runs: a document that explains something to the user goes into the Explainers folder, not there (state-change-details.md, Explainer pages), so never tell the worker to write one in the work directory.
   5. Terminal: a repository name for which no URL was found, a non-existent absolute path when the request is not to create something new, or a request to change existing files that names no path, URL, or repository (「設定ファイル名をそろえたい」). For a chat request, create no task, record nothing in the state, and report "Cannot resolve the target of this request: ..." in one line. For a picked-up note, see step 2.

   Clone or create with `prepare-dir`, the only write outside `<dir>` (section 1). Run `--clone` with a Bash timeout of 360000 ms, longer than its internal 300 seconds, so that the script cleans up a failed clone itself. It prints `exists:` when the destination is already a clone of the same origin. On exit 1, report its `error:` lines and see Degraded modes.

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" prepare-dir --claude-md "<dir>/CLAUDE.md" --clone "https://github.com/org/repo-a"
   python3 "<dir>/.supervisor/state_tool.py" prepare-dir --claude-md "<dir>/CLAUDE.md" --work "T-0007-release-notes"
   ```

2. The request is in the note (the `依頼の原文` callout of `create` for a chat task; the user's own `## 概要` for a picked-up note). When a picked-up request names no directory you can resolve (rule 5), do not drop it and do not ask in this chat: in the same commit, add a task without workers (the note becomes in progress / user) and an `ask answer` user action asking where to work, then tell the user in one line that the question is in the note. Run step 1 again with the answer once the note is back to `agent`.
3. Split it by directory: one task, one worker per directory. When one message both continues tasks and asks for something new, record the same verbatim message as a follow-up of each continued task (6.7) and make the new part a new task whose `original` is that message.
4. Determine the kind of each directory with one observer (6.0, purpose `kind`, all directories of the task), after `prepare-dir` has created them. For each directory it reports `kind` and `repo_root`: `git` means the worker is `git` and `cwd` becomes `repo_root`; `jj-only` (`.jj` present, `git rev-parse` fails) means a non-colocated jj repo: out of scope, tell the user; `non-git` means a `non-git` worker.
5. Set `investigation: true` on the task when the request only asks to look into, check, compare, or explain something, and asks for no change, commit, result file, or PR. When you cannot tell, do not set it. It is set only here and never changes while the task lives:
   - "Find out why the retry does not work" → set
   - "Find the cause and fix it" → not set
   - "Make a comparison table and leave it there" → not set

   **Interactive**: set `interactive: true` on each worker of the task only when the request asks to work it out with the agent in the session (「対話で進めたい」「相談しながら」「一緒に決めたい」, "interactively"), or plainly needs many small back-and-forth exchanges with the user. An unclear request (several plausible readings, an unstated goal, scope, or done criterion, or a design choice only the user can make) does not set it by itself: every worker asks its concrete questions with options in `blockers` instead of guessing ([worker-prompt.md](worker-prompt.md)), and the user answers them in the note. An interactive worker starts at once and asks its questions in its first turn (`needs_input`), in `blockers` too where it can, and asks for a conversation in its session only when that is really needed; its guidance (6.3 step 4) shows the note as `in progress` / `user`. An `investigation` task may be interactive too. Examples:
   - "uploader のリトライを直して" with the issue and the log → not set
   - "認証まわりをいい感じに整理したい" → not set (the worker asks about goal and scope in `blockers`)
   - "対話しながら設計を詰めたい" → set
6. Record push consent only when the request contains explicit wording, copying the exact phrase into `push_consent.text` (it must be a substring of `request`). For a task of a project, the project note's `## 概要` (`overview` of the project in the view, or `sections` of `note-show` for the project's uid) counts too: when it permits push / PR in advance with explicit wording and the request does not, record `push_consent = {text, at, project}` with `project` = the task's `project_id` and `text` the phrase in that `## 概要` (`commit` checks it is a substring there). The task's own note counts the same way when its `request` has no such wording, before the project's `## 概要`: a done criterion in `## 完了条件` that explicitly asks for a push or a pull request gives `push_consent = {text, at, done_when: true}`, and an `@agent` subtask that does gives `{text, at, subtask: "ST-NNNN"}` (`st_adopt` an unnumbered line in the same candidate), with `text` the phrase in that section or line (`commit` checks it there). Only criteria the user wrote or agreed to and subtasks the user wrote or accepted count: a line that came from a worker's `subtasks_plan` is the worker's own text and never consent, and when you cannot tell who wrote a line (`## ログ`), it is no consent. An `@user` subtask is the user's own work and is no consent. A criterion that asks only for a push permits no pull request, one that asks for a pull request includes the push of its branch, and none permits a merge. When any of these sources forbids the push or the pull request, do not record consent from another one. A phrase that only describes or asks for work (「lint を直して」「main に取り込む」) is no advance permission. A negated phrase is not consent even though it contains the words:
   - "README を直して。push して PR を作ってよい" → consent, text `push して PR を作ってよい`, delivery `push_pr`
   - "Fix the typo and open a PR" → consent, text `open a PR`, delivery `push_pr`
   - "Fix the typo. Do not open a PR" → no consent, delivery `commit`
   - "LICENSE の年を直して" → no consent, delivery `commit` (push becomes a user action later)
   - "LICENSE の年を直して" in a project whose `## 概要` says "push と PR 作成は事前に許可する" → consent, text `push と PR 作成は事前に許可する`, `project` set, delivery `push_pr`
   - "LICENSE の年を直して" with `- PR が作成されている` in `## 完了条件` → consent, text `PR が作成されている`, `done_when: true`, delivery `push_pr`
   - "LICENSE の年を直して" with `- PR がマージされている` in `## 完了条件` → no consent, delivery `commit` (it asks for a merge, which is the user's, not for a pull request)
7. Set `delivery` per worker: `push_pr` (git with consent), `commit` (git without), `files` (non-git).
8. Add the task and its workers with `intended_state: queued`, `observed_state: none`. Run the state-change set.
9. Launch (6.2) in the same turn.

## 6.2 Launch

Start in any turn: the user's chat, a signal, a `sv-watch` message, or a `/loop` turn. Start only what the rules of SKILL.md and its references put at `queued`, never a worker of a queued task whose predecessor has not finished its work (6.15), and never a worker or manager of a task or project with `user_hold` (paused, or invalid values) or `artifacts_quarantine`; `commit` offers no waiting-start action for them either.

0. Git: run `worker-runtime` for the task and the repository ([cloud-workers.md](cloud-workers.md), Choosing the runtime). When it prints `cloud` for a worker that may run in the cloud, follow cloud-workers.md, Start, instead of steps 3 to 5 below (step 2 still creates the worktree).
1. Non-git: check the directory first. It is busy when an occupying worker's `cwd` is the same directory, an ancestor, or a descendant. If it prints busy, do not start; the task derives as `waiting`.

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" check-cwd --state "<dir>/state.json" --cwd "<cwd>"
   ```

2. Git: create the worktree. `--base` is `source_branch` when SKILL.md or its references pass one (a queued task by the `base` of `serial-check` (6.15), the user named a branch, a push-only worker (6.3 step 7) with the pushed branch, a follow-up worker (6.7) by its start table, a replacement worker (6.8) as 6.8 decides); otherwise the remote default branch (`origin/<name>`) from a `base` observer (6.0, purpose `base`, target the repository). `--branch` is `claude/<slug>-<6 random hex digits>`, with a slug from the task:

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" prepare-worktree --claude-md "<dir>/CLAUDE.md" --repo "<repo root>" --branch "claude/t0003-uploader-retry-4f2a9c" --base "origin/main"
   ```

   It prints `{status, path, repo, branch, base, head, mise_trusted, mise_untrusted}`. On exit 1, report its `error:` lines and do not start. It runs `mise trust` on each mise config file at the worktree root (for example a `.mise.local.toml` that a post-checkout hook copied from the main clone), because mise trusts per path and a worker cannot commit when a hook runs a tool through an untrusted config. A non-empty `mise_untrusted` (mise not on PATH, or `mise trust` failed) does not stop the start: mention its `warning:` lines in the task's log.
3. In one candidate set on the worker: `runtime: "herdr"`, `handle` = its id (`w-NNNN`), `session_id` = a new lowercase uuid4, `model` (6.2.1), `title` (6.2.2), and for git `worktree_path` = `path` and `branch` = `branch` (`cwd` stays the repository root; `launch-plan` starts a git worker in its `worktree_path`, and a worker of a project task under its live manager's terminal, [capability-check.md](capability-check.md), Facts). Set `base_branch`: the `--base` you passed, except that a push-only worker (6.3 step 7) and a replacement worker (6.8) keep the `base_branch` inherited from the worker they continue, so that `commit_count` still counts the original commits; a push worker of the "History stub" path of 6.3 step 7 uses the observer's remote default branch. Set `started_by: "sv"` and `intended_state: running`, `observed_state: none`. Run the state-change set.
4. Build `prompt` and `background` from [worker-prompt.md](worker-prompt.md) (`{supervisor_terminal}` is `<name_prefix>sv`, `{worker.terminal}` is `<name_prefix><worker id>`, and `{manager.terminal}` is the manager's `terminal` in `digest`), join them into one prompt file `<dir>/.supervisor/prompt-<id>.md` (the `prompt`, a blank line, then the `background`), and start it. For a worker of a project task, fill the project, proposal, and redo fields as well. A worker of a task with `investigation` gets the `{investigation only: ...}` rules, except a push-only worker. A worker of a task with `derived_from` gets the `{derived from an investigation only: ...}` block. A worker with `interactive` gets the `{interactive only: ...}` parts. For a task whose note has a non-empty `## 完了条件`, read it with `note-show --uid <task uid>` while writing this brief (also for a follow-up, replacement, or push-only worker, and when you adapt an earlier prompt file) and copy its body under "Done when:"; `launch-plan` reads the note itself and refuses a prompt file that lacks any of its non-blank lines. In the same way, copy the bodies of `## 関連ノート` and `## 関連資料` of the task note into the related context block (`{task.related}`, with the paths of `related` of `note-show`), and of the project note into a manager's brief (`{project.related}`, 6.10): they are context the user gave, and `launch-plan` refuses a brief that lacks any of their non-blank lines.

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" launch-plan --state "<dir>/state.json" --claude-md "<dir>/CLAUDE.md" --worker w-0004 --prompt-file "<dir>/.supervisor/prompt-w-0004.md" --run
   ```

   `--run` runs the `hc run` argv itself and exits with its status, so the prompt never becomes Bash text for the guard to scan (without `--run` it only prints the argv, for inspection). For a worker it also creates the worker's figures folder `<dir>/.supervisor/figures/<worker id>/` and passes it with `claude --add-dir`, so the worker writes its figures there without a permission prompt (section 4, Figures). Never build or type `hc run` yourself. Exit 1 with `max_workers ... reached`: set the task's `next_action` to `start w-xxxx after a worker finishes` (state-change set) and start it in the reconciliation after the next termination (6.4, last paragraph).
5. Read the result with `hc get <terminal> --json` (`<name_prefix>w-NNNN`) after a few seconds of other work. `state: live` and `status.state` `working` mean started; record `observed_state: running` and `observed_at`. When its screen (`hc read --lines 0 <terminal>`) shows the trust dialog of Claude Code ("Is this a project you created or one you trust?"), never answer it: `hc kill` and `hc rm` the terminal, set the worker back to `intended_state: queued` and `session_id` to a new uuid4, add the user action "Open repo `<path>` once with `claude` and trust it, then set this note back to `agent`", and start again after the user's answer.
6. For a worker of a project task, send the project manager a Roster update ([manager-prompt.md](manager-prompt.md)) in the same turn.
7. If periodic reconciliation is not running, start it (6.4).

## 6.2.1 Worker model

Choose the family from the brief type of the worker being started. Every worker starts on opus, whatever its work looks like at the start, because work that looks simple can grow complex as the worker digs into it. The only exception is the push-only worker, whose work stays routine.

| Family | Worker |
| :--- | :--- |
| `opus` | Every worker except push-only: normal, follow-up (6.7), and replacement (6.8) workers whose inherited brief type is not push-only |
| `haiku` | Push-only worker (6.3 step 7), including a replacement (6.8) of one |

Set `model` to the family name (`opus` or `haiku`) in the candidate of 6.2 step 3; `launch-plan` passes it as `claude --model <family>`.

## 6.2.2 Worker title

- **Setting it**: every worker gets a `title` in the candidate that adds it, whichever section adds it (for example 6.1 step 8, 6.3 step 7, 6.7 (b) and (c), 6.8, 6.9): a short phrase of 52 characters or fewer saying what this worker does, e.g. `uploader retry (repo-a)`. A push-only worker uses `push <branch>`, shortening the branch part if needed. A replacement worker (6.8) copies the old worker's `title`. If a worker has no `title` when 6.2 launches it, set one in a state-change set before the start.
- **Session name**: `launch-plan` passes the title as the Claude session name (`-n`). Herdr shows the terminal by its handle (`w-NNNN`), a project worker under its manager's terminal; the labels `task=T-NNNN` and `sv=worker` tie it to its task. Refer to a worker in replies as `w-NNNN (T-NNNN <title>)`.
- **Retitle on reuse**: when an existing worker gets new work without a new start, update its `title` in state only when the title no longer describes that work (6.3 step 7 Reuse: `push <branch>`; 6.7 (a): only for a different deliverable). The running session keeps its old name; there is no rename.
