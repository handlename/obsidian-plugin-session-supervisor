# 45. Stop the calls the guard covers when it cannot judge them

Date: 2026-12-30

## Status

Accepted

Amends [44. Rewrite the scripts of the skill in Go as one command](0044-rewrite-the-scripts-of-the-skill-in-go-as-one-command.md)

## Context

The guard hook let a call through whenever the guard did not answer: the script was missing, it crashed, or it could not read its input. A broken guard should not stop the supervisor. With `svctl` (ADR 44) there are more ways to have no guard: a binary for another platform, or one without its executable bit. Nobody notices such a guard, because everything goes on as if it allowed the calls.

The user decided that everything the guard covers stops while `svctl` cannot run. The cases of an abnormal exit and of an input it cannot judge follow the same rule.

Alternatives considered:

- Letting the calls through with a warning, as before. Rejected: the protection ends without anyone deciding so.
- Taking the exit code 0 as "allowed". Rejected: a shell runs an empty file as an empty script, which ends with 0.
- Stopping only the calls that change something. Rejected: telling them apart is the work of the guard.

## Decision

- The hook runs `svctl guard ... --hook` and lets a call through only on the exit code 10. On 3 it blocks with the reason that the guard printed. On anything else (`svctl` is missing, empty, not executable, for another platform, crashed, or was killed) it blocks, and says that the user repairs it with **Run setup** in the plugin.
- A call that the guard cannot judge is blocked with 3 and its reason: input that is no JSON object, a recovered crash, or a `CLAUDE.md` that is not UTF-8. For the last one the message tells the user to repair that file. Settings in `## Locations` that are invalid but have a safe default are handled as before, and tools and calls that the guard does not cover pass.
- `setup` writes this hook for `sv`, `sv-chat`, and the managers of open projects, and `prepare-dir --project` for one project. They replace only a hook that is exactly what an earlier `setup` wrote. What `setup` cannot update, it reports as `NOT UPDATED` and goes on.
- `<dir>/.supervisor/state_tool.py`, which the hooks of running sessions call, runs `svctl` as a child process for `guard` and answers 3 to everything but "allowed", so that these hooks block too.
- `svctl restore-hooks` puts the earlier hooks back, for the way back to the Python version.

## Consequences

- With a working guard, the same calls are allowed and refused as before.
- While `svctl` does not work, `sv`, `sv-chat`, and the managers can run no Bash command and edit no file, so `sv` cannot repair it. Run setup works, because the plugin runs it outside every session.
- Calls still pass without a check when Claude Code ends the hook at its time limit, when someone removes the hook, and, for sessions that still have the earlier hook, when `python3` or `state_tool.py` is missing.
- The earlier plugin version does not know the new hook and leaves it in place. Going back needs `restore-hooks` before `svctl` is deleted.
