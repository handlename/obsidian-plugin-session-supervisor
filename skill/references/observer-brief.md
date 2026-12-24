# Observer Brief

The supervisor never types git / gh commands and never reads target files itself (SKILL.md 6.0). `state_tool.py observe` collects the fixed facts: every purpose below except `question`. A `question` goes to a subagent with the brief below. Both write their facts to a result file; the supervisor reads it and applies the rules of the calling procedure. A result holds facts, never verdicts.

```bash
python3 "<dir>/.supervisor/state_tool.py" observe --state "<dir>/state.json" --purpose verify-git --id w-0004 --target worktree=/abs/worktree --target branch=claude/fix-readme-1a2b3c --target base_branch=origin/main
```

Give each target field of the purpose as `--target <name>=<value>`; leave out a field that may be empty. `dirs`, `names`, and `files` are JSON arrays (`--target 'files=["/abs/dir/result.md"]'`), and every path is absolute. The command prints the result file, so it needs no second read.

When the installed `state_tool.py` is older than this text and has no `observe`, do step 5 of the Capability check ([capability-check.md](capability-check.md)), which installs the new one. Never type the commands yourself instead.

## Brief (`question`)

Fill every `{...}` field before running the subagent, and run it on model `haiku` (without a model when the subagent capability takes none).

````markdown
You are an observer subagent of a session supervisor. Collect read-only facts and write them to a file. Do not judge them.

Purpose: question
Question: {question}
Paths: {paths}
Result file: {result path}

Rules:
- Never modify anything. The only file you write is the result file. A PreToolUse hook blocks edits outside the supervisor directory and mutating git / jj / gh commands; if it blocks a command, say so in the result instead of working around it.
- Use git, never jj, in target repositories: in jj-colocated repositories jj imports and exports refs.
- Run each command in its own Bash call, on one line. No heredocs, and no command substitution around git or gh.
- Read files with the Read, Grep, and Glob tools, and use read-only git commands (`git -C "<repo>" log`, `show`, `diff`, `status`) when history matters.

Write the answer as Markdown to the result file with the Write tool: `# Answer` with the answer in a few sentences, then `## Sources` with one bullet per file and lines, or command. Your final message is the result file path and nothing else.
````

## Result files

- Path: `<dir>/.supervisor/observations/<purpose>-<id>.json`, where `<id>` is the worker id (the task id for `kind` and `locate`). For `pr-state`, it is the worker being started or the worker that pushes. Each run overwrites the file.
- User questions: `<dir>/.supervisor/observations/question-<UTC timestamp>.md`, e.g. `question-20261020T091500Z.md`.
- Every JSON result has `purpose`, `target` (the target fields as given; `kind` has the list `targets` instead), `observed_at` (ISO 8601 with offset), and `errors` (a list of strings, empty when every command worked), plus the facts of its purpose. A field that says "`null` when" something does not exist is a fact; a `null` with an entry in `errors` was not observed (6.0).

## Purposes

The commands of each purpose are what `observe` runs, each for at most 60 seconds.

### kind

Used by intake-launch.md 6.1. Target: `dirs`, the absolute directories of the task. For each directory:

```bash
ls -d "<cwd>"
git -C "<cwd>" rev-parse --show-toplevel
ls -d "<cwd>/.jj"
```

It also checks each ancestor of `<cwd>` for a `.jj` directory. When `<cwd>` does not exist, it skips the rest for that directory.

```json
{"purpose": "kind", "targets": [{"cwd": "/abs/dir", "exists": true, "kind": "git", "repo_root": "/abs/repo", "has_jj": false}], "observed_at": "2026-10-17T10:35:00+09:00", "errors": []}
```

- `exists`: `ls -d "<cwd>"` succeeded. When `false`, `kind` and `repo_root` are `null` and `has_jj` is `false`.
- `kind`: `git` when `rev-parse` succeeds; otherwise `jj-only` when `has_jj`; otherwise `non-git`.
- `repo_root`: the `rev-parse` output, or `null`.
- `has_jj`: `<cwd>` or one of its ancestors contains `.jj`.

### locate

Used by intake-launch.md 6.1 when the request names a repository only by name. Target: `clone_root` (the absolute path printed by `prepare-dir --show`), `names` (the repository names as a one-line JSON array), and `owner` (when known; otherwise empty). For each name:

```bash
ls -d "<clone_root>"/*/*/"<name>"
gh repo view "<owner>/<name>" --json url,sshUrl
gh config get git_protocol
```

Without `owner`, `gh repo view` gets `<name>` alone (gh then uses the authenticated user).

```json
{"purpose": "locate", "git_protocol": "https", "names": [{"name": "repo-a", "local": ["/Users/me/src/github.com/org/repo-a"], "remote": {"url": "https://github.com/org/repo-a", "sshUrl": "git@github.com:org/repo-a.git"}}]}
```

- `local`: every directory matched by `ls -d`, sorted; empty when none matched.
- `remote`: `{url, sshUrl}` from `gh repo view`, or `null` when it failed; the error goes into `errors`.
- `git_protocol`: the output of `gh config get git_protocol`, or `null` when it failed.

### base

Used by intake-launch.md 6.2, 6.3 step 7, 6.7, and 6.8. Target: `repo`, and `branch` when the supervisor needs that branch's tip.

```bash
git -C "<repo>" symbolic-ref --short refs/remotes/origin/HEAD
git -C "<repo>" rev-parse --verify "refs/heads/<branch>"
```

```json
{"purpose": "base", "base_branch": "origin/main", "branch_head": "3f2a9c1e0d..."}
```

- `base_branch`: the remote default branch, or `null` when `origin/HEAD` is not set. Never use the `HEAD` symbolic ref.
- `branch_head`: the sha of `refs/heads/<branch>`, or `null` (no `branch` given, or the branch does not exist).

### verify-git

Used by turn-end.md 6.3 step 5 for every git worker, including push workers, and by 6.4 for a worker terminated outside the supervisor whose latest report is `done` while its worktree remains. Target: `worktree`, `branch`, `base_branch` (may be empty), `pr` (the reported PR URL, may be empty), `expected_sha` (push workers only).

```bash
git -C "<worktree>" status --porcelain
git -C "<worktree>" rev-parse HEAD
git -C "<worktree>" rev-list --count "<base_branch>..HEAD"
git -C "<worktree>" ls-remote origin "refs/heads/<branch>"
git -C "<worktree>" remote get-url origin
gh repo view "<owner/name>" --json url -q .url
gh pr view "<pr>" --json url,headRefOid,state
```

With an empty `base_branch`, it counts with `git -C "<worktree>" rev-list --count HEAD --not --remotes` instead. `gh pr view` runs only when `pr` is given. `<owner/name>` comes from the origin URL.

```json
{"purpose": "verify-git", "porcelain_empty": true, "head": "3f2a9c1e0d...", "expected_sha": null, "commit_count": 1, "commit_count_basis": "base", "remote_sha": null, "pr": null, "web_url": "https://github.com/org/repo-a"}
```

- `porcelain_empty`: the `status --porcelain` output is empty (untracked files included); `null` when `git status` failed, for example because the worktree is gone.
- `head`: the `rev-parse HEAD` output. `expected_sha`: copied from the target, or `null`.
- `commit_count`: the count as an integer; `commit_count_basis`: `base` or `not-remotes`.
- `remote_sha`: the sha from `ls-remote`, or `null` when the remote branch, or an `origin`, does not exist.
- `pr`: `{url, headRefOid, state}` from `gh pr view`, or `null`.
- `web_url`: the web URL of the `origin` repository from `gh repo view`, or `null` when it failed (error in `errors`).

### verify-files

Used by turn-end.md 6.3 step 5 and 6.4 for non-git workers. Target: `cwd` and `files` (absolute paths). For each file:

```bash
ls -ld "<file>"
```

```json
{"purpose": "verify-files", "files_exist": {"/abs/dir/result.md": true}}
```

- `files_exist`: one entry per target file, `true` when it exists.

### repo-side

Used by reconciliation.md 6.4 when the worktree may be gone (a worker terminated outside the supervisor, a missing worker that reappeared) and by the Verification checklist. Target: `repo`, `branch`, `base_branch`, `pr` (may be empty).

```bash
git -C "<repo>" rev-parse --verify "refs/heads/<branch>"
git -C "<repo>" rev-list --count "<base_branch>..<branch>"
git -C "<repo>" ls-remote origin "refs/heads/<branch>"
git -C "<repo>" remote get-url origin
gh repo view "<owner/name>" --json url -q .url
gh pr view "<pr>" --json url,headRefOid,state
gh pr list --repo "<owner/name>" --head "<branch>" --state all --json url,headRefOid,state --limit 1
```

`gh pr view` runs when `pr` is given, otherwise `gh pr list`, with `<owner/name>` from the origin URL.

```json
{"purpose": "repo-side", "branch_exists": true, "branch_head": "3f2a9c1e0d...", "commit_count": 1, "commit_count_basis": "base", "remote_sha": "3f2a9c1e0d...", "pr": {"url": "https://github.com/org/repo-a/pull/42", "headRefOid": "3f2a9c1e0d...", "state": "MERGED"}, "web_url": "https://github.com/org/repo-a"}
```

- `branch_exists` / `branch_head`: from `rev-parse --verify`; `branch_head` is `null` when the branch is gone.
- `commit_count` / `commit_count_basis`: as in `verify-git`, or `null` when the branch is gone.
- `remote_sha`, `pr`, and `web_url`: as in `verify-git`.

### pr-state

Used by task-changes.md 6.7 (the original branch of a follow-up, when its worker starts) and 6.3 step 7 (the `base_branch` of the worker that pushes). Target: `repo` (the `cwd`, an absolute repo root) and `branch` (a branch name without `origin/`). Result file: `<dir>/.supervisor/observations/pr-state-<worker id>.json`. One command runs in `<repo>`:

```bash
cd "<repo>" && gh pr view "<branch>" --json state,url,headRefName
```

```json
{"purpose": "pr-state", "ok": true, "state": "OPEN", "url": "https://github.com/org/repo-a/pull/42", "head_ref_name": "fix-readme"}
```

- `ok: true` with `state` `OPEN`, `MERGED`, or `CLOSED`, and `url` / `head_ref_name` from the output, when the command succeeded.
- `ok: true` with `state`, `url`, and `head_ref_name` `null` only when `gh pr view` failed with "no pull requests found".
- `ok: false` with `state` `null` for any other failure (authentication, a base repository that cannot be determined, and so on); the error goes into `errors`. Never report such a failure as "no PR": the supervisor would open a duplicate PR against the default branch while an open one exists.

### verify-remote

Used by [cloud-workers.md](cloud-workers.md), Verification: the commits of a cloud worker are on `origin`, not in a worktree. Target: `repo`, `branch`, `base_branch` (with or without `origin/`).

```bash
git -C "<repo>" remote get-url origin
git -C "<repo>" ls-remote origin "refs/heads/<branch>"
gh api "repos/<owner/name>/compare/<base_branch>...<branch>"
```

```json
{"purpose": "verify-remote", "remote_sha": "3f2a9c1e0d...", "ahead_by": 1, "files": ["README.md"]}
```

- `remote_sha`: the head of the branch on `origin`, or `null` when it does not exist; then `ahead_by` and `files` are `null` too.
- `ahead_by`: the number of commits the branch has and the base does not. `files`: the changed paths (GitHub lists at most 300).

### git-identity

Used by [cloud-workers.md](cloud-workers.md), Brief. Target: `repo`.

```bash
git -C "<repo>" config user.name
git -C "<repo>" config user.email
```

```json
{"purpose": "git-identity", "name": "A U Thor", "email": "author@example.com"}
```

### question

Used for the user's questions and investigations about repositories or files (SKILL.md 6.0). Target: `question` (the user's words verbatim) and `paths` (the repositories or directories concerned).

The only purpose for a subagent; its result file looks like this:

```markdown
# Answer

The answer to the question, in a few sentences.

## Sources

- /abs/path/file.go:42-58
- git -C /abs/repo log -1 --format=%H
```
