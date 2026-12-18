# Degraded modes

The full table of SKILL.md section 8 (Degraded modes): what to do when a command, a send, or a subagent fails. Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which keeps a summary of each section under the same number and names the reference that holds its full text.

| Situation | Fallback |
| :--- | :--- |
| `hc` unavailable (`hc get <name_prefix>sv --json` fails, or `hc run` errors) | Start nothing. Tell the user once with the error, and ask them to start herdr-core (Herdr.app) or run `hc server start`. Queued workers start in the next turn after it is back. Never fall back to starting `claude` another way. |
| `launch-plan` exits 1 | `max_workers` reached: wait (6.2 step 4). `... lacks these lines of ...`: the brief left out done criteria of the task note; add the named lines under "Done when:" of the prompt file and run it again. `... lacks these lines of ## 関連ノート ...` (or `## 関連資料`): add them to the related context block of the prompt file and run it again. Any other `error:` (no uuid `session_id`, missing `cwd`, empty prompt): fix the candidate and run it again; never run or edit its argv yourself. |
| `prepare-worktree` exits 1 | Do not start that worker. Tell the user its `error:` lines (for example an existing path that is not a worktree of the repository on that branch). |
| `prepare-dir` fails (exit 1) | Create no worker for that directory and tell the user its `error:` lines. Causes include authentication, the network, the timeout, an origin mismatch, a clone stopped halfway (no `HEAD`; the user decides whether to delete it, never the supervisor), and a `core.sshCommand` wrapper that does not accept `-o`. |
| The target cannot be resolved (6.1 step 1, rule 5) | Create no task and report "Cannot resolve the target of this request: ..." in one line. |
| `hc kill` blocked by the auto-mode classifier | When terminating (6.3 step 6, Terminate), add the user action "Please terminate w-xxxx" (the user runs `hc kill <terminal>`); reconciliation observes the finished terminal. |
| send does not reach the worker | Replace nudges and relays with the user action "Tell w-xxxx in Herdr: ..." (an answer to a report blocker stays in its guidance until the user answers in the worker session). |
| send does not reach the project manager | Replace the Review request with the project user action "Pass review R-NNNN to the P-xxxx project manager in its session: ..." (section 5). |
| A project worker cannot send to the project manager | The worker asks the user with `needs_input` instead ([worker-prompt.md](worker-prompt.md)); 6.3 step 4 applies as usual. |
| Latest message unreadable or the fence is mangled | Use the `hc read` fallback of section 2. If the block is still unreadable, ask the worker to resend the report as single-line JSON in the same fence. If that also fails, ask the user to paste the worker's final message. Never parse the text of a signal. |
| No `origin/HEAD` (the `base` observer reports no remote default branch) | Run `verify-git` with an empty `base_branch`; the observer then counts commits not on any remote (`commit_count_basis: not-remotes`), which must be 1 or more. |
| A cloud worker fails to start, its mailbox cannot be read, or `cloud-send` fails | See [cloud-workers.md](cloud-workers.md), Degraded modes. |
| Subagent cannot be launched | Do not verify and do not terminate; never observe yourself. Set `next_action` to `verify w-xxxx on the next user message` and verify in the next turn that carries the user's words. For `pr-state`, defer to the start of the next user turn, leave `next_action` unchanged, and do not tell the user. |
