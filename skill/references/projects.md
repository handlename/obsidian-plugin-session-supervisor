# Projects

The full text of SKILL.md 6.10 (Projects), 6.11 (Manager turn-end handling), and 6.12 (Manager replacement). Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which keeps a summary of each section under the same number and names the reference that holds its full text.

## 6.10 Projects

**Create** when the user asks for a project, naming it and its context document (a GitHub issue or a Notion page URL); without a URL, ask for it once. From a project note (`pickup`), the name is its title and the context document is the first URL in `## 概要` or `## 関連資料`; without one, add the project with `context_doc_url` absent and an `ask answer` user action, and start the manager after the answer. A chat project reserves its note with `new-note --kind project` and a `create` op.

1. Take `P-NNNN` = `supervisor.last_project_number` + 1 and a short lowercase slug, and create the project directory:

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" prepare-dir --claude-md "<dir>/CLAUDE.md" --project "P-0001-uploader-reliability"
   ```

2. In one candidate, raise `last_project_number` and add the project: `id`, `name`, `context_doc_url`, `dir`, `created_at`, `last_review_number: 0`, `user_actions: []`, and `manager` with `intended_state: queued`, `observed_state: none`, `runtime: "herdr"`, `handle` `p-NNNN` (lowercase, the form `hc` terminal names allow), `title` `P-NNNN <name>` (the project id and its name, e.g. `P-0001 Work MCP`), `previous_session_ids: []`, `replacements: 0`. Run the state-change set.
3. In the same turn, start the manager like a worker (6.2 steps 3-5, without a worktree): in one candidate set `session_id` = a new uuid4, `model: opus`, `started_by: "sv"`, and `intended_state: running`, and run the state-change set; write `prompt` and `background` from [manager-prompt.md](manager-prompt.md) (with the `roster` output) into `<dir>/.supervisor/prompt-p-NNNN.md`; run `launch-plan --worker p-NNNN --run` (its `cwd` is the project `dir`); then record `observed_state` and `observed_at` from `hc get <name_prefix>p-NNNN --json`. Fill `{supervisor_terminal}` with `<name_prefix>sv` and `{manager.terminal}` with `<name_prefix>p-NNNN`; workers' terminals are in the roster. The roster for the brief (and for every Roster update) comes from:

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" roster --state "<dir>/state.json" --project P-0001
   ```

**Project knowledge**: `## 知見` of the project note holds what the project's tasks taught that later tasks need: the user's decisions, conventions, constraints, pitfalls, and how a change is applied, one line per entry, not progress or results (those are in `## ログ` and `## 成果物`). The manager proposes entries in the `knowledge` of its `project-report` (an approved review or a finished task is the usual moment), and the supervisor writes them with `kn_set` (6.11 step 3), so the supervisor stays the only writer of notes. An entry is `- <text> ^sv-kn-<key>`: the manager returns the same `key` to replace an entry and an empty `text` to remove it. The user corrects an entry by editing its text (keeping the `^sv-kn-<key>`), removes it by deleting the line, and adds their own lines without a block id; the manager reads the section before proposing, so a correction is kept and a removed entry is not added again. The section reaches the manager in its brief (`{project.knowledge}` and the note path, [manager-prompt.md](manager-prompt.md)) and every later worker of the project in its brief ([worker-prompt.md](worker-prompt.md)), both read with `note-show` of the project note (`sections["知見"]`) at brief time.

**Advisor**: with `advisor` in `## Locations` (Capability check step 9 checks that `<name_prefix>sv-advisor` runs), fill the `{advisor configured only: ...}` parts of every manager brief (`launch-plan` refuses a manager brief without the advisor's terminal while `advisor` is set). Only managers ask the advisor, and its answers reach them directly; `sv` never sends to it, starts it, or records its answers ([setup.md](setup.md), Advisor). A manager started before the advisor was set learns of it only when it is started again.

**Talk to the manager**: the user talks to it in its own terminal `<name_prefix>p-NNNN` (its tab in Herdr, or `hc attach <name_prefix>p-NNNN`). When a reply points the user there, name it as `p-NNNN (P-NNNN <name>)`.

**Done from the note**: the user's `done` / `user` on a project note is `confirm` (6.13): record `confirmed`. With no live task left, `commit` closes the project in the same commit; otherwise add the `auto=children_closed` user action of section 5, and `commit` closes it once its last task finishes. A project note set to `archived` closes it (cancelling its live tasks with 6.6).

**Close** when the user says so in this chat. If a task still has its `project_id`, ask whether to cancel those tasks (6.6) or wait for them. Otherwise, in one candidate set `close = {at, reason}` with the user's words as `reason`, set `manager.intended_state: terminated`, and remove the project's user actions; then terminate the manager with a `reason` quoting the user's words. `commit` removes the project once the manager is finished and no task references it; its P-id is never reused.

## 6.11 Manager turn-end handling

Called from 6.4 (`handle_turn`) for a project's current manager; never for a session in `previous_session_ids`. The manager ends every turn with `hc send <name_prefix>sv "report: p-NNNN"` ([manager-prompt.md](manager-prompt.md)), which only starts a turn of `sv`; the report is read from its session.

1. Read the manager's latest message (section 2, `--id p-NNNN`) into `<dir>/.supervisor/last-message.txt`. If its `message_ref` equals `manager.last_report.message_ref`, stop.
2. Parse it:

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" parse-project-report --file "<dir>/.supervisor/last-message.txt" --expect-project P-0001
   ```

   On failure, record `manager.last_report = {message_ref, status: "unparsed", error, at}`. If the previous status was not `unparsed`, send the manager the Resubmit message once; if it was, summarize the message for the user in this turn's reply. Stop here.
3. Call `hc get` for every worker named by a verdict in `reviews`, then map the report to actions, passing each worker whose `status.state` is `working`:

   ```bash
   python3 "<dir>/.supervisor/state_tool.py" plan-actions --state "<dir>/state.json" --project P-0001 --file "<dir>/.supervisor/last-message.txt" --running w-0009
   ```

   Carry out each action it prints:
   - `approve_ok`: set `review.state: approved`, remove the worker's Review wait user action, and do 6.3 step 6 (its project branch) in the same candidate, which keeps the worker. Send a Roster update afterwards.
   - `reject_ok`: set `review.state: rejected` (`at` = now), remove its Review wait user action, and append `{text: <redo>, at, from: <P-id>, review_id}` to the task's `redos`. A live worker gets the Redo message after the commit. A worker observed `terminated` or `missing`: in the same candidate, unless it already has `replaced_by`, set it `intended_state: terminated` with `replaced_by` and add a redo successor with `intended_state: queued` (6.8, not counted toward its limit); set `next_action` to `start w-xxxx` and add no user action; it starts in this turn (6.4, last paragraph).
   - `stale_notify`: record `review.stale_notified = review.message_ref` and send Stale verdict after the commit.
   - `stale_silent`, `redo_foreign`, `redo_dup`, `proposal_dup`: do nothing and send nothing.
   - `redo_send`: append the redo to `redos` and send the Redo message to the worker it names. When that worker is kept, handle it as a follow-up to a kept worker (6.7 (a)).
   - `redo_ambiguous` / `redo_archived`: send the manager the matching Resubmit message.
   - `redo_start`: append the redo to `redos` and add a worker with the redo brief as in 6.7 (b), `intended_state: queued`; set `next_action` to `start w-xxxx` and add no user action; it starts in this turn (6.4, last paragraph).
   - `proposal_note`: reserve one uid per `proposal_note` action with a single `new-note --kind task --count N`, and add a `create` op for each new task note: `kind: task`, `status: backlog`, `assignee: user`, `parent` = the project's uid (printed), `proposed_by` = the project's P-id, `title`, `request` = the proposal text. When the action has `done_when` (the manager's done criteria), also add to that note's ops the agreement ask (section 5, Agreement): `ua_add {ua: {kind: ask, answer_required: true, description: <the reserved heading "Agree to the proposed done criteria" in the note's language>, body: <done_when>}, options: ["この完了条件で合意する"]}` (option `Agree to these done criteria` in English). Never write them into `## 概要` or `## 完了条件` yet. The user approves the task by setting the note to `backlog` / `agent` (6.1 "From a note", which resolves the agreement ask); duplicates of a backlog/user child note with the same title come back as `proposal_dup`.
   - `knowledge`: add `kn_set {key, text}` to the ops of the project note (`uid` of the action) in the same candidate, and name the changed keys in the `log` of that note. A project without a note gets no `knowledge` action.
   - `question`: a question for the user, handled in step 4.
   - `project_done`: record `done_proposed = {at, summary}` and `ua_add` an `ask` "Confirm that the project is done: <summary> ..." (Reserved headings, section 5); `commit` shows the project note `in progress` / `user`. The user confirms with `done` / `user` (6.13 `confirm`) or rejects with `in progress` / `agent` (6.13 `reject_done`); either acks that user action.
4. Build "Answer the P-xxxx project manager: `<question>`" for each `question` action (none for `status: idle`) and put it on the note its `uid` names: a question with a `task_id` (the manager's `{task_id, text}` entry for a task of this project) goes to that task (`tasks[].user_actions`, its note), every other question to the project (`projects[].user_actions`, its note), so a question about one task is never written on the project note. Update the user actions of that form of this P-id on the project and on its tasks by difference, as in 6.3 step 4, so an `idle` report removes them all. In the reply, name the task (`T-xxxx <title>`) for a task question and link the manager as in 6.10.
   - Answers: the user answers in the item's thread in the note, in this chat, or in the manager's terminal. Relay the first two to the manager (a note answer at `resume`, 6.13, as for any answer in a note) with the Answer message ([manager-prompt.md](manager-prompt.md)), verbatim, and ack each answered item in that candidate (`ua_answer` first for a chat answer). An answer in the manager's terminal reaches it directly; its next report drops the question.
5. Record `manager.last_report = {message_ref, status, summary, at}`. Ack an open "Check why the P-xxxx project manager stops right after it starts" (6.12). Steps 3-5 form one candidate: run the state-change set, then send the messages.

## 6.12 Manager replacement

Called from 6.4 when the manager of an open project is gone: its terminal is not listed, or it finished (a crash, `hc kill`, a machine or Herdr restart). While the project is open, the supervisor always starts it again, however often it was lost and whether or not a review or a question waits for it, and never asks the user whether to. `manager-reconcile` decides how, so do what it prints:

- **`resume`**: the conversation remains, so the same session continues. With `terminal: "finished"`, first run `hc rm <name_prefix><handle>`. In one candidate set `resumed_at` to now (the session, handle, and `replacements` stay). Then run `launch-plan --worker <handle> --resume --run` (`claude --resume <session_id>` in a new terminal under `sv`, no new prompt). When `launch-plan` exits non-zero, replace the manager in the same turn. `manager-reconcile` prints `resumed` once it is live, and `replace` when the resume did not come up. `sv.sh start` / `restart` resume the managers whose terminal is gone before the supervisor sees them ([README.md](../README.md)), without `resumed_at`.
- **`replace`**: there is no conversation to resume, its resume failed, or it is gone again within two hours of the last automatic start. In one candidate append the old `session_id` to `previous_session_ids`, set `manager.session_id: null`, `intended_state: queued`, `observed_state: none`, remove `resumed_at`, raise `replacements` by 1 (a count only, without a limit), and set `handle` to `p-NNNN`. Run `hc rm <name_prefix><old handle>` when its finished terminal is still listed (the new one takes the name `<name_prefix>p-NNNN`). Start it in the same turn, as in 6.10 step 3, with the current `roster` output (open reviews included). The project's live workers keep running (`--outlive-parent`) but, with the old terminal removed, Herdr no longer shows them under a manager; workers started after the replacement go under the new one. After the start, send every live worker of the project the Manager changed message; the open reviews are in the roster, so send no Review request for them.
- **`restart_wait`**: the manager keeps ending soon after its start, so the next start waits until `until`. `commit` records each resume and each replacement's start in `manager.restarts`, as long as each comes within two hours of the one before; after the second in a row the next one comes 10 minutes after the last start at the earliest, after the third 30 minutes, then an hour. A manager that stayed up for more than two hours is started again at once. Start nothing now. In one candidate record the `update` that comes with it and, unless it is open, add the user action "Check why the P-xxxx project manager stops right after it starts" (section 5) with what you observed in the body: the `reason` and `exit_code` of its terminal, the last lines of `hc read` when it is still listed, `until`, and that the supervisor keeps starting it by itself. It asks for no decision: the user has a cause to fix, such as a broken setup or a sign-in. `sv-watch` wakes the supervisor when the next start is due. When the user says that the cause is fixed, start it at once, as for `replace`. Ack the action in the candidate that processes the manager's next report (6.11).

Never started again: the manager of a closed project (`intended_state: terminated`), and that of a project with `user_hold` or `artifacts_quarantine`, for which only the `update` is printed and `launch-plan` refuses the start; once the project is off hold, the next reconciliation starts it. While the supervisor is stopped (`sv.sh stop`), nothing starts managers.

**`old_question`** (printed by `turn-start` only): an earlier version asked "Project manager of P-xxxx disappeared 3 times: start another one or close the project?" (「3 回消えました」). Ack the action `id` in the candidate that starts the manager, or in the next one when it is live, and say in the `log` that the supervisor now restarts it by itself. Only when the user's answer in it asks to close the project, close it instead (6.10). Never add this question again.
