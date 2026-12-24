# 19. Run git workers as Claude Code cloud sessions on request

Date: 2026-12-18

## Status

Accepted

Amended by [20. Keep Claude as the committer of cloud worker commits and credit the user in a trailer](0020-keep-claude-as-the-committer-of-cloud-worker-commits-and-credit-the-user-in-a-trailer.md)

Amended by [37. Poll the cloud mailbox every 10 minutes](0037-poll-the-cloud-mailbox-every-10-minutes.md)

## Context

Workers run as local Claude Code sessions in Herdr terminals, each in a git worktree. Claude Code can also run a session on Anthropic's infrastructure (`claude --cloud`), which keeps running while the computer sleeps and does not use the computer's resources. The tasks and their records must stay in the Obsidian vault, which only the local supervisor writes.

What a cloud session offers, checked against the documentation and a probe on 2026-12-18 (Claude Code 2.1.352):

- `claude --cloud "<prompt>" -n <name>` creates a session that clones the repository from GitHub at the current branch (or at its commit when the branch is not on GitHub) and prints its `session_...` id and URL, but only on a terminal; `claude -p "<message>" --cloud <id> --output-format json` queues a message into it.
- A cloud session cannot reach the computer: it cannot run `hc send`, and it cannot answer a cross-session message. It can write to a claude.ai artifact's database (its ArtifactData tool), which the supervisor reads with the artifact tools.
- A session in the default permission mode stopped at a permission prompt for its second database write; one started with `--permission-mode auto` did not.
- It does not load `~/.claude`, so the user's global rules and skills are absent; commits are not signed with the user's key.
- Other options do not fit: Claude Projects keeps its state on claude.ai only, Managed Agents bills through the API and needs a harness of its own, and self-hosted environments need Team or Enterprise.

## Decision

- Only git workers of repositories on github.com may run in the cloud, and only when asked: the `worker_runtime` property (`local` or `cloud`) of the task note wins, then that of its project note, then `default_runtime` of a new `## Cloud` section of the supervisor's `CLAUDE.md`; without any, workers run in Herdr as before. The default lives in `CLAUDE.md`, not in the plugin's settings, as ADR 6 and ADR 18 keep `## Locations` values out of the plugin.
- The supervisor, the project managers, the observers, `sv-chat`, and the vault stay local.
- A cloud worker is a worker with `runtime: "cloud"` and a `session_...` `session_id`. `launch-plan` starts it from its worktree on a pseudo-terminal in auto mode; `cloud-send` sends it messages; `worker-runtime` decides where a worker runs.
- A cloud worker ends every turn by writing its whole last message to the mailbox artifact (`mailbox` of `## Cloud`, collection `reports`), instead of a draft pull request, because many tasks open no pull request. The supervisor polls the mailbox every 3 minutes with a session cron job while a cloud worker runs, and reads a session's log (RemoteTrigger `get_run_log`) when a worker has been silent for 20 minutes.
- Choosing the cloud is the user's consent to push the work branch; commits carry the user as author, `Co-Authored-By: Claude`, and no signature.

## Consequences

- Workers can run while the computer sleeps and without its resources, at the cost of the plan's usage limits.
- Reports arrive up to the poll interval late, and each poll costs a few tokens of the supervisor even when there is nothing new.
- Cloud work depends on features that change often (cloud sessions, the artifact database, the session log); a change there breaks only cloud workers, and setting `worker_runtime: local` returns to Herdr.
- Commits from the cloud are unverified on GitHub; a repository that requires signed commits cannot take them.
