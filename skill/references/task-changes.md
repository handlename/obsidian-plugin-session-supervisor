# Cancel, follow-ups, replacements, and corrections

The full text of SKILL.md 6.6 (Cancel), 6.7 (Follow-up requests), 6.8 (Replacement workers), and 6.9 (Corrections). Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which keeps a summary of each section under the same number and names the reference that holds its full text.

## 6.6 Cancel

When the user says a task should stop (e.g. "stop", "cancel", "やめて", "不要"), or sets its note to `archived` (6.13), which always cancels, also a task with no running worker (decision (g)). From a note, `reason` is 「Obsidian で archived」; remove `confirmed` if set.

1. `termination_consent` is required for any worker that is neither observed `terminated` nor `missing`. If it is null, ask for it first ([capability-check.md](capability-check.md) step 3); if the user declines, ask them to end the task's workers themselves (`hc kill <terminal>`) and cancel after reconciliation observes them finished (no consent is needed then).
2. In one candidate: set `task.cancel` to `{at, reason}` with the user's words as `reason`, empty `kept`, set `intended_state: terminated` on **every worker that was started** (it has an `observed_state` other than `none`) (whatever its current intended state, `missing` workers included), and remove the task's user actions. Leave never-started workers as they are; `commit` drops them. A started worker left at `queued` would not hold the task, so it would move to `history` at once with its terminal still alive. Run the state-change set; no artifacts or push decision are needed for a cancelled task.
3. Send each running worker "The user cancelled this task. Stop now; do not commit, push, or open pull requests.", then terminate each worker that is neither observed `terminated` nor `missing` (a `missing` session cannot be terminated; with `intended_state: terminated` it already counts as finished) with the branching of 6.3 step 6; `remove-worktree` keeps a worktree with uncommitted changes. Log the user's cancel and the recorded `termination_consent`.
4. Once no worker of the task is running or awaiting an observed termination (a `missing` worker intended `terminated` does not count), `commit` moves the task to `history` with `cancelled: true` and the reason. Tell the user which branches, and any worktrees kept for uncommitted changes, remain in which repositories.
5. Project task: cancel needs no review (the approval gate does not apply). After the commit of step 2, send the project manager Worker finished ([manager-prompt.md](manager-prompt.md)).

## 6.7 Follow-up requests

Decide from the content of each user message whether it continues an existing task (a task in `tasks` or a `history` stub):

- Not a follow-up, evaluated before the follow-up rules: a message that only answers the question of a worker with guidance (6.3 step 4), asking for no new work; send it to the worker as an answer (6.3 step 4, "Answers"). When a message mixes such an answer with new work, or you cannot tell, ask the user once whether to send it as a follow-up.
- Not a follow-up: an answer to a pending push-decision user action, and a message that only asks to push or open a PR for an existing branch (6.3 step 7).
- Not a follow-up: a message that asks an investigation task (one with `investigation`) for a change, a commit, a result file, or a PR, e.g. "Now that the cause is known, fix it". Make it a new task derived from the investigation (below), whether the task would be (a), (b), or (c). A message that only asks for more investigation or a question stays a follow-up of the same task.
- A follow-up: a fix, addition, review response, or redo of the same deliverable; a mention of its T-ID, PR, branch, or files; a request on the same subject in the same directory as the previous one.
- Undecidable: a new task (6.1).

**Interactive follow-up**: a follow-up is interactive when it asks to talk it over with the worker, or plainly needs many small exchanges (the criteria of 6.1 step 5); one that is merely unclear goes as a normal follow-up, and the worker asks in `blockers`. For (a), send the Interactive message ([worker-prompt.md](worker-prompt.md)) instead of the Follow-up message and set `interactive: true` on the worker in the same candidate; for (b) and (c), add the new worker with `interactive: true`. Either way the note shows `in progress` / `user` once the worker asks (6.3 step 4).

Record a follow-up from this chat as an agent action (section 5): `ua_add {ua: {kind: req, description: <short title>, body: <the whole message verbatim>}, reply: <what was started>}`. A follow-up from the note is the user's `### @agent` request, numbered with `ua_adopt` (6.13). The request's body is the `{followup.text}` of the Follow-up message. Never change `request`.

**Target directory**: add workers only for the directories the follow-up concerns (each a `cwd`, the absolute repo root for git). When a task spans several directories and you cannot tell which one the follow-up concerns, make it a new task (6.1).

**Original branch** (decided once, when the follow-up worker starts): for the target `cwd`, scan the `branches` of the task (of the stub in (c)) in array order and take the last entry whose `ref` starts with `<cwd>#`. Revived stubs keep "old, then new" order, so this is always the newest generation.

- Original commit: that entry's `head` (as for "Expected sha" in 6.3 step 7).
- Original PR: never read from the artifacts (`pr` artifacts are appended later and name no branch). Run `observe` (6.0, purpose `pr-state`, target `repo` = `cwd`, `branch` = the original branch).

Start of a follow-up worker in (b) and (c):

| `pr-state` for the original branch | `source_branch` (6.2 step 2) | `base_branch` (6.2 step 3) |
| :--- | :--- | :--- |
| `ok: true`, `state: OPEN` | The original branch | The original branch |
| `ok: true`, `state: MERGED` or `CLOSED` | Not passed (the default branch) | The default branch |
| `ok: true`, `state: null` (no PR) | The original branch when it exists locally (`branch_head` of a `base` observation), otherwise not passed | The original branch, or the default branch |
| `ok: false` (could not confirm) | Not passed (the default branch) | The default branch |

With no original branch for the target `cwd`, do not pass `source_branch`.

Route the follow-up by where the task is:

- **(a) A running worker** (observed `running`, `idle`, or `needs_input`) in the target directory: record the follow-up and send the Follow-up message ([worker-prompt.md](worker-prompt.md)). If the worker is `intended_state: terminated` and its termination is not yet observed, set it back to `intended_state: running` with `continues: 0` in the same candidate, and remove its push-decision and termination-refused user actions (as for "Reuse" in 6.3 step 7) and its `no_result` entry if any (`commit` rejects one left on a running worker). An existing PR of its branch is updated as it is. Its `model` stays as it is (nothing is started). If its purpose changes, retitle it (6.2.2); always do so when its title is `push <branch>`, also for a CI failure, merge conflict, or PR comments message (6.17, 6.19), because a worker with that title is not asked for the done criteria. For a kept worker (6.3 step 6), remove it from `kept` and remove its push-decision user action and its `no_result` entry in the same candidate; its next verified `done` keeps it again with its `branches` entry replaced in place. For a project worker, set its `approved` review to `superseded` there as well.
- **(b) The task is in `tasks` and its workers have finished**: add a worker to the same task with the target directory's `kind` and `cwd`, `delivery: commit` for git (even when the original was `push_pr`) or `files` for non-git, `intended_state: queued`, `observed_state: none`, and start it with the table above and the follow-up brief; 6.2.1 starts it on opus. Leave the task's remaining follow-up user actions (e.g. "Review repo-a#42") as they are.
- **(c) A history stub**: create a task with the same id and the stub's `uid` (the same note), with `art_from = last_artifact_number + 1` of the stub, so its artifacts start empty; `push_consent` null. Record the follow-up as above. When the stub has left the window but its note is followed up from Obsidian (a `former` `reopen` event, 6.13), create a new task id with the same `uid` and `art_from` from the event instead. `commit` clears the note's `completed_at` when it writes a status other than done. Add workers as in (b). Keep the stub; `commit` replaces it on the next move to `history`. Make a new task (6.1) instead for a cancelled stub, a stub without `request`, or a stub no longer in `history` (only the 20 newest are kept; a note followed up from Obsidian is the `former` case above). When such a request came from the note's `### @agent`, the old note keeps no live task, so in the same candidate `ua_adopt` it with `reply` naming the new T-id, then `ua_ack` it there and `log` the new T-id. When the stub's `project` names an open project, set `project_id` and copy `proposal`; otherwise revive it without `project_id`. Copy `investigation` when the stub has it.

**Derived from an investigation**: a new task (6.1) for a change requested of an investigation task.

- Record `derived_from: {task_id, context}` on it: `task_id` = the investigation task, `context` = its `request`, each `findings` `summary` with its `title`, and the body of its `## 完了報告`, copied when the task is created. Briefs (6.2, 6.8, after compaction) are rebuilt from this record alone, even after the original task or stub is gone. It is not copied to the stub.
- Target directory: when the message names no directory, take the `cwd` of the original task's workers before the rules of 6.1 step 1. When they have several `cwd`s and you cannot pick one, ask the user once. When the original `cwd` is a work directory of 6.1 rule 4 (not the repository investigated), do not take it and use 6.1 step 1; when that decides nothing, ask the user once.
- Branch: for git, pass no `source_branch` (start from the default branch). Pass the investigation worker's branch only when the user names it (6.2 step 2).
- Reply with the new T-id and the original T-id.

A follow-up that asks for work and also consents to push: do not record that consent when you record the follow-up. A running worker that receives it in the Follow-up message (6.7 (a)) may push on that wording itself; 6.3 step 6 then observes the push and adds no push decision. Otherwise 6.3 step 6 records it from the follow-up's agent action after verification (Consent from the action) and adds no push decision.

## 6.8 Replacement workers

A worker that went missing (6.4 "Not listed") or was terminated outside the supervisor without a verifiable result (6.4) is replaced without asking. A worker without `runtime: "herdr"` is never replaced (6.4). A worker that is not progressing is not (6.3 step 3), and neither is a worker whose result was already verified, i.e. a kept worker (6.4 "Kept worker") or one already intended `terminated` without `replaced_by` (its delivery artifacts are recorded, or its task was cancelled); `commit` rejects adding `replaced_by` to it.

1. Count `n` before marking the failed worker: the workers of the same task with the same `cwd` that have `replaced_by`, except those with `review.state: rejected` (replaced as a redo successor, 6.11).
2. `n` < 3: in one candidate,
   - set the old worker to `intended_state: terminated` with `replaced_by: <new worker id>`;
   - remove the old worker's guidance (6.3 step 4); the new worker asks again in its own report;
   - add a new worker with `intended_state: queued`, `observed_state: none`, copying from the old worker `kind`, `cwd`, `delivery`, `base_branch`, `title`, and its brief type (normal, push-only, or follow-up); a push-only worker also copies `branch` (the pushed branch) and `{commit}`. Do not copy `model`: 6.2.1 chooses it again from the inherited brief type when the worker is launched;
   - its `source_branch`, decided when it is launched (6.2): for a push-only worker as in 6.3 step 7, New push worker (the pushed branch, or the remote default branch and the brief for a commit only on origin); otherwise the old worker's branch when a `base` observation reports that it exists (`branch_head`), else the same start condition as the old worker;
   - its brief gets the same `{investigation only: ...}` rules and `{derived from an investigation only: ...}` block as the old worker's, from the task's `investigation` and `derived_from`, and it copies `interactive` from the old worker;
   - set the task's `next_action` to `start w-xxxx` and add no user action.

   Run the state-change set. Launch it with 6.2 in the same turn (6.4, last paragraph); it keeps the inherited `base_branch` (6.2 step 3).
   A redo successor (6.11 `reject_ok` for a worker observed `terminated` or `missing`, and 6.4) is added the same way: it inherits the old worker's `base_branch`, its `source_branch` is the old worker's branch, and it gets the redo brief. Since the old commits count in `commit_count`, a redo without changes still verifies, and its Review request says "No change since R-NNNN" (6.3 step 5).
3. `n` >= 3: add the user action "Replacement workers for w-xxxx in `<cwd>` went missing or unverified 3 times: start a new worker, record the result, or cancel task T-xxxx?". A worker started on the user's instruction is also added with `replaced_by` on the old worker; if it fails again, ask again.

## 6.9 Corrections

When the user corrects a delegation decision in this chat:

- **Replace a worker**: use `replaced_by` as in 6.8 (the new `cwd` may differ). Terminating the old worker needs `termination_consent`. Remove the old worker's guidance (6.3 step 4), and remove it from `kept`, in the same candidate. Tell the user that its branch and any unpushed commits remain. A replacement in the same `cwd` counts toward the limit of 6.8. A project worker under review needs no approval when replaced (`replaced_by` exempts it); a later verdict for its review id is ignored (`plan-actions` reports it as `stale_silent`).
- **Move a follow-up**: `ua_ack` its `req` item in one task's note, with a `log` naming the other task, and `ua_add` it with the same body to the other task. Tell the original worker with send that the request is withdrawn, and tell the user that commits already made remain.
- **Split a follow-up**: `ua_ack` its `req` item with a `log` naming the new task, and create a new task (6.1) whose `original` is its body.
