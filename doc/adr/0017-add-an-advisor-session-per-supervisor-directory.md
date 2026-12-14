# 17. Add an advisor session per supervisor directory

Date: 2026-12-15

## Status

Accepted

## Context

A project manager knows only its own project: its context document, its `## 知見`, and its workers. The user wants one session per workspace (supervisor directory) that holds knowledge across projects, and that managers can ask for an opinion. It does no work by default, but the directory it runs in may tell it to, for example an agent that maintains an LLM Wiki and updates it from the questions it receives. The supervisor must stay the only writer of `state.json` and the notes, and sessions must start only through `launch-plan` or `sv.sh`.

## Decision

- The user configures the advisor with `advisor: <directory>` in `## Locations` of `<dir>/CLAUDE.md` (an absolute path or `~`, outside `<dir>`).
- `sv.sh` starts it as `<name_prefix>sv-advisor` in that directory, like `sv-chat`: `start` when it does not exist, `advisor` to restart it, `stop` to end it, and `restart` leaves it alone. Each start is a new conversation; what it keeps belongs in its directory.
- Its brief comes from `state_tool.py advisor-brief` and is passed with `--append-system-prompt`, so that it survives compaction. It answers the terminal that asked with `hc send`, reads its directory and the supervisor's notes read-only (`digest`, `note-show`), works only when its directory's `AGENTS.md` / `CLAUDE.md` says so and only inside that directory, and never writes the state, the notes, or task repositories, nor starts or ends sessions.
- Only project managers ask it. A manager's brief names it when `advisor` is set (`launch-plan` refuses one that does not); the manager decides what to escalate and receives the answer as a later turn. Workers never ask it directly, so no new report status is needed.
- It is not tracked in `state.json`, has no guard hook (its directory is the user's), and its answers are not recorded in the notes; a manager returns what later tasks need as `knowledge`.

## Consequences

- Cross-project knowledge reaches a project only through its manager, which keeps one gate for what workers are told.
- A manager started before `advisor` was set does not know the advisor until it is started again.
- The rules of the advisor rest on its brief alone; the user's own directory settings decide its permissions.
