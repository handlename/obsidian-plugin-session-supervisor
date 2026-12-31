# 46. Run the operations of the supervisor's sessions from svctl alone

Date: 2026-12-31

## Status

Accepted

Amends [44. Rewrite the scripts of the skill in Go as one command](0044-rewrite-the-scripts-of-the-skill-in-go-as-one-command.md)

## Context

`svctl session` does the work of the former `sv.sh` (ADR 44), but the user, the plugin, and the instructions still ran `<dir>/sv.sh`. That file held a copy of the actions with their usage text, so an action was defined in two places. The user wants to run the operations from the Go binary and to have their definitions in one place.

Alternatives considered:

- A short name in the supervisor directory, such as a link `<dir>/sv`. Rejected: one more path to install, protect, and explain, only to save typing. A shell alias does the same for those who want it.
- Deleting `sv.sh` at once. Rejected: running sessions tell the user to run it, a plugin that is not updated yet runs it, and the user may have an alias for it.

## Decision

- The command is `<dir>/.supervisor/svctl session start|restart|stop|chat|advisor`, the same `svctl` that the hooks and the sessions call. Without `--dir` it works on the supervisor directory it is installed in.
- The actions and their usage text are defined only in `svctl`, which prints them for a wrong or missing action. The plugin runs `svctl session` itself, and all instructions name it.
- `setup` no longer creates `sv.sh`. It turns one that an earlier version made into a file that only passes its arguments to `svctl session`, and says how to repair an `svctl` that the shell cannot run.
- `sv.sh` goes away in the change that removes the Python version: at the earliest two weeks after the release with the switch, and once every supervisor directory in use was set up by it and its sessions were restarted. `setup` then deletes a `sv.sh` that is exactly this file. Nothing changes for `state_tool.py` and `acp_in_dir.py`: they stay, as ADR 44 says.

## Consequences

- The command is longer to type. The buttons of the plugin stay the same.
- Before `setup` has installed `svctl`, the buttons of an updated plugin ask for Run setup, where they ran the earlier `sv.sh` before.
- `sv-chat` cannot run `svctl session`, because its guard allows only a few subcommands of `svctl`. The guard never stopped it from running `sv.sh`, only its brief did; that remains until the file is gone.
- The way back to the Python version stays: its `setup` writes its own `sv.sh`, also in a directory without one.
