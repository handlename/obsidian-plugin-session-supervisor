# 35. Collect fixed repository facts with state_tool observe

Date: 2026-12-25

## Status

Accepted

## Context

A core rule kept the supervisor from running git and gh itself, so that no repository content enters its context and no judgment mixes with observation. Every fact came from an observer subagent: a small model that ran a fixed list of commands and copied their output into a JSON file. In 14 days there were 221 such runs, each with a brief to write and two or three calls of the supervisor. When no subagent could be launched, the verification had to be deferred.

Only one purpose, `question`, needs a model. The others have fixed commands and fixed result fields.

Alternatives considered:

- Letting the supervisor type the commands. Rejected: it drops the core rule, and their raw output would enter its context.
- Keeping the subagent with a better model. Rejected: copying shas needs no model, and the cost would grow.

## Decision

- `state_tool.py observe --purpose <p>` runs the read-only git and gh commands of a purpose and writes the same result file as before.
- The core rule now says that the supervisor never types git or gh commands and never reads repository files: fixed facts come from `observe`, and questions and investigations from an observer subagent.
- `observe` has two new purposes for cloud workers, `verify-remote` and `git-identity`.
- `observe` has no free-form command, and it refuses values that git or gh would read as options.

## Consequences

- A verification happens in the turn that needs it, gives the same facts every time, and is no longer deferred for lack of a subagent. With that, `sv-watch` no longer names deferred verifications and approvals (ADR 33).
- The purpose of the core rule stays: the supervisor judges only from the fact file.
- `state_tool.py` runs read-only git and gh commands beyond `prepare-*` and `sv-watch`. A new purpose needs code and a test, not only text.
