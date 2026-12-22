# Reconciliation

The full text of SKILL.md 6.4 (Reconciliation), run at the start of every supervisor turn. Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which keeps a summary of each section under the same number and names the reference that holds its full text.

## 6.4 Reconciliation

When: at the start of every supervisor turn (the user's chat, a signal, a `sv-watch` message, a `/loop` turn), and right after the hook digest is injected.

First, in every one of these turns, read the user's note changes and handle each event with 6.13 (a `sv-watch` `notes: <uid> ...` message only says that `notes-scan` has events; the uids are a hint):

```bash
python3 "<dir>/.supervisor/state_tool.py" notes-scan --state "<dir>/state.json"
```

`sv-watch` wakes `sv` for note changes, so no `/loop` is needed for notes.

A `sv-watch` `pr-comments: T-xxxx ...` message is handled by 6.17 step 4 after this reconciliation, a `pr-status: T-xxxx ...` message by 6.18 step 2, and a `pr-ci: T-xxxx ...` or `pr-conflict: T-xxxx ...` message by 6.19.

Then handle the chat requests that `chat-inbox` prints (6.14), in every one of these turns too: a `chat: C-NNNN` signal that came while `sv` was down, or during a turn that ended before reading it, is never sent again.

Periodic reconciliation is a fallback for signals that never arrived (a crash of the core, a worker that ended its turn without `hc send <name_prefix>sv`): while at least one worker or manager is `running`, `idle`, or `needs_input`, keep a self-paced `/loop` about every 30 minutes that runs this procedure. Start it after a launch (6.2). Stop it once no such session remains: end the turn without scheduling the next one. A kept worker does not count (its next turn starts from a follow-up or the user's words in its session and ends with `hc send <name_prefix>sv`). When a turn cannot launch a subagent and defers that verification (section 8), the next turn that can handles it.

A turn started only by the `exited` note (or the `sv-watch` message `worker: <name> finished`) of a session this supervisor terminated (its `intended_state` is `terminated`) records nothing more than reconciliation finds.

List the sessions:

```bash
python3 "<dir>/.supervisor/state_tool.py" observe-hc --state "<dir>/state.json"
```

It prints one row per herdr worker and manager, matched by its terminal name (`<name_prefix><handle>`, the row's `terminal`; its `id` is the unprefixed `handle`). In the rules below, "listed as active" means `observed_state` `running`, `idle`, or `needs_input`; "listed as terminated" means `terminated` (finished while intended `terminated`) or, for a worker not intended `terminated`, a finished terminal (`observed_state: missing` with an `exit_code` or `reason`); "not listed" means `missing` without them. Cloud workers (`runtime: "cloud"`) are never in its output either; the mailbox poll observes them ([cloud-workers.md](cloud-workers.md)). Workers and managers without a `runtime` (started in the desktop app by an earlier version) are never in its output. They are not "not listed": leave them as they are, never mark them `missing`, never replace them with 6.8, and never `hc kill` them. The user finishes or terminates them in the app (section 7); when the user says one is done or terminated, record it in one candidate as `observed_state: terminated` with `intended_state: terminated` (no `termination_consent` is needed), after verifying its result as for "Listed as terminated" below when its task still needs one. Evaluate the first rule before "Listed as active":

- Replaced worker listed as active (it has `replaced_by`, 6.8):
  - Successor still `queued`: in one candidate, remove the successor, remove `replaced_by` from the old worker, set it to `intended_state: running`, remove its `no_result` entry if any, and update its observed state from the list. In the same candidate, read its latest message again and run `parse-report` on it; if it reports `needs_input`, `blocked`, or `failed`, add its guidance again (6.3 step 4), because 6.3 step 1 stops on the unchanged `message_ref`. From then on handle it as a live worker.
  - Successor already started: send the old worker "You were replaced by w-xxxx. Stop now; do not commit, push, or open pull requests.", then terminate it (6.3 step 6). On success record `observed_state: terminated`.
  - A non-git old worker keeps its observed state until that termination succeeds, because two running workers would occupy the same directory. If `hc kill` fails, retry by this rule in every reconciliation.
  - A git old worker occupies nothing, so update its observed state as usual.
- Listed as active: update `observed_state` and `observed_at` from the row. A row with `observed_state: needs_input` (`hc` status `blocked`) waits for approval: add the user action "Answer the pending approval of w-xxxx in Herdr: `<blocked_msg>`" (never answer it yourself; the guard blocks `hc keys`). Hand a worker that is not `running` to 6.3.
- `intended_state: terminated`, not yet observed `terminated`, and not running: terminate it again with the branching of 6.3 step 6. Do this regardless of `message_ref`, since a worker can finish background work without a new message.
  - Project worker with `review.state: approved`: first read its latest message (section 2). When its `message_ref` equals `review.message_ref`, terminate it as above. Otherwise (it ended a new turn after the approval) do not terminate; roll back in one candidate and hand the new report to 6.3:
    - set `intended_state: running`, `continues: 0`, and `review.state: superseded` (a new `done` becomes a new `requested` review in the same candidate, 6.3 step 5);
    - remove the push decision and the `no_result` entry added at the approval (as in 6.7 (a)); keep the `branches` entry, which the next review request replaces in place;
    - when no subagent can be launched in this turn, commit only the rollback and the `last_report`, and set `next_action` to `verify w-xxxx on the next user message`; the new review id is allocated in that verification candidate.
  - Without this rollback in the same candidate, `commit` rejects the new report (approval gate).
  - Apply the same check when an approved project worker with `intended_state: terminated` is listed as terminated: if the `message_ref` of its latest message differs from `review.message_ref`, roll back in the candidate that records `observed_state: terminated` and hand the new report to 6.3 (verify with `repo-side`).
- Kept worker (in its task's `kept`, 6.3 step 6) listed as terminated, or not listed and still not found by `hc get`: the user closed it or it vanished. Read its latest message (section 2). When its `message_ref` equals `last_report.message_ref`, or it cannot be read, in one candidate remove it from `kept` and set `observed_state` `terminated` or `missing` and `intended_state: terminated` (no `termination_consent` is needed), and run `hc rm` (listed) and `remove-worktree` (git). Do not verify again and never replace it with 6.8. Otherwise (an unprocessed report), remove it from `kept` with its push decision and `no_result` entry (6.3 step 1) in the candidate of "Listed as terminated while `intended_state` is not `terminated`" below (or of "Not listed") and follow that rule. This rule comes before those two.
- Listed as terminated while `intended_state` is not `terminated` (the user ended it, e.g. after a PR merge): set `observed_state: terminated`, remove its guidance (6.3 step 4), and run `hc rm` on its terminal; the task derives `needs_user`. First, when its latest message (section 2) holds a report not yet processed (its message id differs from `last_report.message_ref`) whose `parse-report` status is `done`, and for git its `worktree_path` still exists (the `verify-git` observer finds it), handle the worker with 6.3 steps 1-6 instead (pass `expected_sha` for a push worker), without `hc kill` and without `termination_consent`: in one candidate record `last_report`, remove its failed-verification user actions and guidance, record the No result or the artifacts, and set `intended_state: terminated`. This keeps a user who closed the session right after declaring the work complete from getting a replacement. Otherwise (no such report, the worktree is gone, or step 5 finds neither a verified result nor a No result), verify the result on the repo side through an observer (6.0, purpose `repo-side` in `cwd`, since the worktree may be gone; non-git: `verify-files`). A merged PR whose head equals the recorded `branches` head is enough (6.3 step 5, "Merged PR"). Otherwise `branch_exists` is true, `commit_count` (`base_branch..branch`) is 1 or more, and the PR / remote rules of 6.3 step 5 hold for `branch_head`; non-git: the reported files exist. If verified, record the work branch and the artifacts (for `commit` delivery: when `remote_sha` or `pr.headRefOid` equals `branch_head`, the `branches` entry with `head` = `branch_head` and `pushed: true`, any `pr` artifact appended, and no push decision; when `web_url` is null, treat it as not pushed; otherwise the push-decision user action) and set `intended_state: terminated` in one candidate; `termination_consent` is not needed for a worker already observed `terminated`. Otherwise replace the worker with 6.8. When the user said in this chat that the work should stop, follow 6.6 or 6.9 instead.
  - Project worker: first compare the `message_ref` of its latest message with `last_report.message_ref`, and hand an unprocessed report to 6.3 in the candidate that records the external termination (`requested` and not `done`: `superseded`; `done`: verify with `repo-side` and request a new review).
  - With `review.state` `requested`, `superseded`, or `rejected`: record `observed_state: terminated`, remove its guidance, and keep the review going; do not verify again and do not replace it with 6.8. The task stays `needs_user`. When `rejected` and the worker has no `replaced_by` yet, add the redo successor as for `reject_ok` (6.11), once.
  - Without `review`: verify as above, but when verified, request a review (6.3 step 5) instead of setting `intended_state: terminated`. Its `review.message_ref` is `last_report.message_ref`, or `external:<observed_at>` only when `last_report` is null. When not verified, replace it with 6.8 as above.
- Follow-ups with `close_on: pr_closed`: **only in the 6.4 at the start of a turn that begins with the user's message**, after matching the list, and only when at least one such user action exists. Never try this in a turn started by a signal, `sv-watch`, or `/loop`.
  - If `<dir>/.supervisor/observations/pr-state-follow-ups.json` has an `observed_at` within about 5 minutes and its `target.urls` is the same set as the current `pr_closed` follow-up urls, use it as is. Otherwise run one observer (6.0, purpose `pr-state`, target `urls` = all those urls).
  - Apply the result only to urls that are in its `target.urls` and still belong to a `pr_closed` follow-up; a different set alone is not a target mismatch and does not trigger a rerun. Remove every follow-up reported `MERGED` or `CLOSED` in one candidate.
  - `auth_ok: false`: tell the user once in this conversation that `gh` is not authenticated, and do not repeat it in later turns (nothing is recorded in the state).
  - A url whose `state` is `null` for another reason: mention it in one line of this turn's reply.
  - A missing or malformed result: follow 6.0 step 3 and its `pr-state` exception.
- Not listed: a worker already intended `terminated` without `replaced_by` has its result verified and its artifacts recorded (or its task was cancelled): set `missing` only if it is not observed `terminated`, and never replace it (`commit` rejects `replaced_by` on it). Otherwise call `hc get` for its handle. If still not found, set `missing`, remove its guidance (6.3 step 4), and replace the worker with 6.8 in the same candidate (when the user said in this chat that the work should stop, follow 6.6 or 6.9 instead). Never treat it as done. A `missing` worker still intended `running` keeps its task active; 6.8 sets it to `intended_state: terminated`, which counts it as finished (no `hc kill`, no `termination_consent` needed); for cancel, see 6.6. If a worker you gave up as `missing` (intended `terminated`) shows up as active again, do not just update its observed state: either set it back to `intended_state: running` (removing its `no_result` entry if any, and re-adding its guidance as in "Successor still queued" above when its latest message reports `needs_input`, `blocked`, or `failed`) and handle it as a live worker, or verify its deliverables through an observer (`repo-side` or `verify-files`) and terminate it as in 6.3 step 6. A worker that has `replaced_by` follows the first rule above instead.
  - Project worker with `review.state` `requested`, `superseded`, or `rejected`: set `missing` and do not replace it with 6.8. When `rejected` without `replaced_by`, add the redo successor as above.
- Project managers: for each project, when its `observe-hc` row is not `running`, read the manager's latest message (section 2, `--id p-NNNN`) for its `message_ref`. Then run (it reads `hc ls --all --json` itself; omit `--last-message-ref` while the manager is running or when no message could be read):

  ```bash
  python3 "<dir>/.supervisor/state_tool.py" manager-reconcile --state "<dir>/state.json" --project P-0001 --last-message-ref "<message_ref>"
  ```

  Act on each decision it prints:
  - `update`: record the manager's `observed_state` and `observed_at`.
  - `handle_turn`: handle the manager's turn with 6.11.
  - `pending_approval`: add "Approve the pending tool request of the P-xxxx project manager in its session"; remove it once this decision is no longer printed.
  - `resume` (call `hc get` for its handle first; act only if it is still not found): the manager's terminal is gone (a machine or Herdr restart) and its conversation can be resumed; resume it with 6.12 "Resume", which does not count as a replacement.
  - `resumed`: the resumed manager came up; remove `resumed_at` in the candidate that records its `update`, then send it a Roster update.
  - `missing` (call `hc get` for its handle first; act only if it is still not found) / `external_archive`: replace the manager with 6.12 (for a closed project, record the observed state only). After a resume (`resumed_at` set) this means the resume did not come up.
  - `stale_previous`: an id in `previous_session_ids` is still active; add "Please terminate the previous P-xxxx manager session in Herdr".
  - `foreign_session`: the manager started a terminal (the project's workers, which `launch-plan` starts under it, never count); add "Session `<name>` was started by the P-xxxx project manager; check it in Herdr".
  - Never process a turn or a report of a session in `previous_session_ids`.
- Stale waits: run this every time and add, for each entry, the Hub wait (kind `hub`) or Review wait (kind `review`) user action of section 5 to the worker's task. With no entry, change nothing.

  ```bash
  python3 "<dir>/.supervisor/state_tool.py" stale-waits --state "<dir>/state.json"
  ```

- Send the project manager a Roster update after a candidate in which one of its project's workers became `terminated` or `missing`, or was replaced (6.8, 6.9).

Run the state-change set only when something differs.

In every turn, after reconciliation, start every `queued` project manager (6.12), then launch every startable `queued` worker with 6.2, replacement workers first, up to `max_workers`. Skip the tasks and projects with `user_hold` or `artifacts_quarantine`, and the queued tasks that `serial-check` prints as not `ready` (6.15).
