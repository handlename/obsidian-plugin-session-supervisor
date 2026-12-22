# 16. Record work branches outside the artifacts

Date: 2026-12-08

## Status

Accepted

Amended by [21. Record explainer pages as artifacts](0021-record-explainer-pages-as-artifacts.md)

## Context

`## 成果物` of a task note listed, for every git worker, a `branch` row followed by a `commit` row, next to the pull requests, CI runs, and files. The user wants artifacts to be only what a human reviews or reads: a pull request is reviewed, a Claude Artifact or an HTML report is read. A work branch is a means the agent prepared to produce them, and nobody looks at it. A commit is already covered by the pull request that contains it, so a commit row records the same thing twice.

The supervisor still needs what those rows carried: the verified head of each worker branch (the expected sha of a push worker, the original commit of a follow-up), whether that head was pushed (the push decision, the `push_pr` delivery check), and the branch of a finished task (the base of a serial queue, the original branch of a follow-up, a push after the task was archived).

## Decision

- A task in `state.json` gets `branches`: `[{ref: "<cwd>#<branch>", head, pushed}]`, one entry per worker branch, replaced in place when the worker reports again. A history stub carries the old stub's entries followed by the task's, like `artifacts`.
- Every check and procedure that read the `branch` / `commit` rows reads `branches` instead: the delivery and kept checks, the push-decision check, artifact quarantine, `serial-check`, the expected sha, and the original branch of a follow-up.
- `art_add` and `art_replace_group` refuse `branch` and `commit` items. Artifacts are `pr`, `ci`, and `file` rows.
- Notes written before stay as they are. `join_view` reads a `branch` row directly followed by a `commit` row as a `branches` entry (skipped when a stored entry has the same `ref`) and leaves both rows out of the view's `artifacts`; the next `commit` stores the entries in `state.json`. The note info view does not show those rows.

## Consequences

- `## 成果物` and the note info view show only pull requests, CI runs, and documents.
- The branch and head of a worker are visible in the note only through the log, the push-decision action, and the subtask lines (`st_set` commit); the user who wants the branch opens the pull request.
- Work branches live in `state.json`, so a stub that leaves the 20-stub window loses them, as it already lost its artifacts; the fallbacks of SKILL.md 6.3 step 7 (History stub) apply.
- Old `branch` / `commit` rows remain in existing notes; deleting them by hand changes nothing once a commit has stored their entries.
