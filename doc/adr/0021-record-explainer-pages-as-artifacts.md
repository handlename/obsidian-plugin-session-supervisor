# 21. Record explainer pages as artifacts

Date: 2026-12-22

## Status

Accepted

Amends [16. Record work branches outside the artifacts](0016-record-work-branches-outside-the-artifacts.md)

## Context

A worker writes an explainer page (a self-contained HTML page, or a Markdown one) for a long result, and `attach` copies it into the vault. The supervisor linked it only in the text written for that report: a log entry, the guidance of an action, or a reply. Once that action is done it is folded into the done callout, so the user has to search the note for the page. ADR 16 says artifacts are what a human reviews or reads, which such a page is.

A `file` row does not fit: its path must lie under the `cwd` of a worker, it is shown as plain text in the note, and it satisfies the `files` delivery, so a page that only explains a result would stand in for a missing deliverable.

## Decision

- Artifacts get the kind `explainer`: `{kind: explainer, path, label}`, with `path` the vault-relative path of the `.html` or `.md` page as `attach` printed it and `label` the page's title. Its `## 成果物` row is the wiki link `[[<path>|<label>]]`.
- The supervisor records each page in the candidate that records the report, whatever the report's status, without waiting for a project manager's review. A new version of a recorded page updates its row.
- An `explainer` row never satisfies a delivery.
- The note info view opens the row's link inside Obsidian. It reads the link before the row's data, because Obsidian updates the link when the user moves the page.

## Consequences

- The pages of a task stay listed in `## 成果物` and the note info view after the action that showed them is done.
- The links in logs, actions, and replies stay, next to the result they illustrate.
- Pages attached before this change are not added to `## 成果物`.
- Figures are still embedded only in the text; they are not artifacts.
