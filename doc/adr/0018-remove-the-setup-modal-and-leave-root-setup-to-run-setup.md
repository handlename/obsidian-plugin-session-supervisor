# 18. Remove the setup modal and leave root setup to Run setup

Date: 2026-12-17

## Status

Accepted

Supersedes [6. Keep no setting values in the plugin](0006-keep-no-setting-values-in-the-plugin.md)

Amended by [38. Leave dashboards to setup and remove Re-run](0038-leave-dashboards-to-setup-and-remove-re-run.md)

## Context

ADR 6 made a Setup button the only item of the settings tab: a Modal asking for root, templates, and dashboard, which creates the root folder and the dashboard when it is missing. Since then the settings tab gained **Supervisor directory** (Run setup, which runs `state_tool.py setup`), **Supervisor sessions** (`sv.sh`), and the **Roots** list with Re-run and per-root folders. `state_tool.py setup` also creates the root folder and the dashboard of `## Locations`, and Re-run does the same for each root the vault holds. The Setup button stayed beside them without saying which root it acts on, and the user could not tell it from Run setup.

## Decision

- Remove the Setup button and its Modal. A new root is set up with **Run setup** of its supervisor directory; the root folder and the dashboard of an existing root are created again with **Roots → Re-run**.
- Under the supervisor directory field, show the `root` and `name_prefix` of its `CLAUDE.md`, so that the user sees which root Run setup and the sessions act on.
- Give **Supervisor sessions** its own heading, stating that it acts on that directory and needs the Herdr app, one row per `sv.sh` command with its own description, and a row for `sv.sh advisor` when `## Locations` sets `advisor`.
- The plugin still keeps no value of `## Locations` (the decision of ADR 6 that stays): it reads `CLAUDE.md` to show them.

## Consequences

- A root is set up only from a desktop with the supervisor directory; a mobile device has no button to create one, and needs none, since the supervisor runs on the desktop.
- A second supervisor directory sharing the vault is set up by entering it in the field and selecting Run setup.
