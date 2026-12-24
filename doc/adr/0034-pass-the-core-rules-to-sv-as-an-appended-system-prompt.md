# 34. Pass the core rules to sv as an appended system prompt

Date: 2026-12-25

## Status

Accepted

## Context

The core rules say what the supervisor may do itself and what counts as the user's words. They were section 1 of `SKILL.md`, a file of nearly 60,000 characters. After a compaction only the thin skill comes back by itself, so the supervisor has the rules only when it reads the file again. In 5 of 7 observed compactions it read little or nothing of it.

`sv-advisor` already gets its brief as an appended system prompt for this reason (ADR 17).

Alternatives considered:

- Printing the rules from a subcommand of `state_tool.py`. Rejected: an installed copy older than the skill has no such subcommand, while a file can always be read.
- Shortening `SKILL.md` to a small core. Rejected: it would reword rules the user relies on.
- Printing the rules from the SessionStart hook. Rejected: the digest already uses the limit of a hook's output.

## Decision

- The core rules live in `references/core-rules.md`. Section 1 of `SKILL.md` points to it.
- `setup` copies the file to `<dir>/.supervisor/core-rules.md`, and `sv.sh` starts `sv` with it as an appended system prompt. The guard protects the copy.
- The digest names the copy, and a supervisor without the rules in its system prompt reads the file.
- A test keeps the file within 10,000 characters.

## Consequences

- The core rules are in the context after every compaction without reading a file.
- A change of the rules reaches a running `sv` only when it is restarted. The Capability check asks for that when `setup` updates the file.
- `SKILL.md` has room again under its limit of 60,000 characters.
