# 41. Report the result and evidence of each done criterion

Date: 2026-12-27

## Status

Accepted

## Context

`launch-plan` makes sure that a worker's brief holds every line of the task's `## 完了条件`, but nothing checked them at the end. The verification of a `done` covers the commit, the push, the pull request, and the files, so a `done` that missed a criterion passed, and the user found the gap, if at all, when confirming the task.

Some criteria are not the worker's to meet, such as "the pull request is merged". The user can edit the criteria while the worker runs. A task can have several workers, or a worker that gets its subtasks one by one, so one `done` does not always cover every criterion.

Alternatives considered:

- Matching by a number or an id per criterion. Rejected: the numbers shift when the user edits the list, and ids would add marks to a section the user owns.
- Checking against the criteria as they were at the start. Rejected: the user confirms the task against the note as it is.
- Making a missing criterion a parse error. Rejected: a parse error asks once for the block again and then goes to the user, while the worker can fix a missing criterion itself.
- Exempting workers started before this decision. Rejected: it needs a mark of the version in the state, and the message that returns the work can teach the format.
- A fourth result "another worker's part". Rejected: the user set three results. Leaving the criterion out says the same.

## Decision

- A `supervisor-report` with status `done` carries `criteria`, a list of `{text, result, evidence}`. `result` is `met`, `not_met`, or `user_check`, the last for what the worker cannot meet or check itself.
- `parse-report --state` compares it with `## 完了条件` of the note as it is at that moment. A criterion is a list item of any level, or another line of text. Texts match when they differ only in list marks, spaces, line breaks, or full-width and half-width forms.
- A criterion that is missing, has no evidence, or is `not_met` is a failed check, and the work returns with the existing Verification failed message, its limit of 3 included. `user_check` passes.
- A task without done criteria and a push-only worker are not checked and do not get the rule in their brief.
- A worker may leave out a criterion while another worker of the task, or a later subtask, is still open. The verified results of the task's other workers count, and the last `done` fails for what nobody reported.
- The verified `criteria` are kept in `last_report`. The completion report gives each criterion once, with its result and evidence, and marks evidence the supervisor did not check as the worker's report. `commit` refuses the completion report of a finished task when it lacks a criterion.

## Consequences

- A forgotten criterion returns to the worker before the user sees the task.
- The evidence is the worker's own claim. The check shows that there is some, not that it is right.
- A criterion edited while the worker runs, and a worker started before this decision, cost one more turn of the worker.
- Every later `done` of a kept worker, such as one after a CI fix, repeats the list.
- A push-only worker is recognized by its title `push <branch>`, so a worker that gets other work after a push needs a new title.
