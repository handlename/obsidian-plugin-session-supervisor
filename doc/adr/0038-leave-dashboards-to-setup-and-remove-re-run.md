# 38. Leave dashboards to setup and remove Re-run

Date: 2026-12-25

## Status

Accepted

Supersedes [5. Keep dashboard generation in both Python and TypeScript](0005-keep-dashboard-generation-in-both-python-and-typescript.md)

Amends [18. Remove the setup modal and leave root setup to Run setup](0018-remove-the-setup-modal-and-leave-root-setup-to-run-setup.md)

## Context

**Roots → Re-run** creates the root folder and the dashboard of a root when they are missing (ADR 18). When the dashboard exists, which is the normal case, the button does nothing. When it is missing, the plugin does not know the `## Locations` of that root and uses the default template folder and dashboard path, so a root with other values gets a wrong note. **Run setup** does the same job from the real values.

The button needs a second implementation of the dashboard format in TypeScript (ADR 5), which has to follow every change of the Python one. To list the roots, the settings tab reads every note that has a code block each time it opens.

Alternatives considered:

- Reading `## Locations` for Re-run. Rejected: it would be a second Run setup.
- Keeping the button and only reading fewer notes. Rejected: the second implementation stays for a button that normally does nothing.

## Decision

- Only `state_tool.py setup`, which **Run setup** runs, creates dashboards. The Re-run buttons and the TypeScript generator are removed.
- The settings tab lists the roots of tracked notes from Obsidian's metadata cache, and the roots with a folder already set. **Figures** and **Explainers** of each root stay.
- The dashboard fixtures stay as a check of the Python output.

## Consequences

- A missing dashboard can no longer be created on mobile, or without the supervisor directory of its root. On the desktop, enter that directory and select **Run setup**.
- A root without tracked notes is not listed, so its folders can be set only after its first tracked note.
- The settings tab no longer shows the template folder and the dashboard path of a root.
- One part less has to agree between Python and TypeScript.
