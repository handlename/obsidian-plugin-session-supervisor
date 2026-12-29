#!/usr/bin/env python3
"""State tool for the session-supervisor skill.

Functional core: validate, next_state, digest, parse_report, cwd_busy, serialize,
parse_project_report, plan_actions, roster, waits, manager_reconcile,
guard_decision (bash_violations, path_violation), parse_follow_ups, new_pr_urls, follow_up_actions,
parse_locations, default_locations, add_missing_locations, clone_url_parts,
parse_herdr, default_herdr, add_missing_herdr, launch_argv, observe_hc, watch_messages,
parse_frontmatter, set_props, new_note_text, parse_sections, parse_user_actions, ua_open, render_ua_block,
apply_note_ops, parse_artifacts, render_artifact_line, artifacts_view, art_sha,
join_view, split_view, note_props, user_transition, artifact_needs, note_values, journal_reflected, number_note_ops,
proposal_titles.
Imperative shell: the argparse subcommands at the bottom of this file.
"""

import argparse
import copy
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA_VERSION = 3
HISTORY_KEEP = 20
DIGEST_LIMIT = 10000
DIGEST_OMITTED_IDS = 100
HERE = Path(__file__).resolve().parent

KINDS = ("git", "non-git")
DELIVERIES = ("push_pr", "commit", "files")
INTENDED_STATES = ("queued", "running", "terminated")
OBSERVED_STATES = ("none", "running", "idle", "needs_input", "terminated", "missing")
MODELS = ("opus", "sonnet", "haiku")
SUPERVISOR_MODEL = "opus"
# Settings of sv only, not of sv-chat. The claude.ai connectors (Slack, Notion, ...) are tools sv must not use, and their
# names alone fill its context; claude-artifacts, which holds the mailbox of cloud workers, is not one of them.
# Every call reads the whole context again, so sv compacts earlier than the default; the digest restores what it needs.
SUPERVISOR_SETTINGS = {"model": SUPERVISOR_MODEL, "disableClaudeAiConnectors": True, "autoCompactWindow": 300_000}
ACTIVE_OBSERVED = ("running", "idle", "needs_input", "missing")
TASK_STATUSES = ("needs_user", "running", "waiting", "done")
# doc: a document that has only a URL, such as a Claude Artifact on claude.ai.
# explainer: an HTML or Markdown page a worker wrote to explain its result, by the vault path `attach` copied it to. Never a delivery.
ARTIFACT_KINDS = ("branch", "commit", "pr", "ci", "file", "doc", "explainer")
# Rows of these kinds are read from notes written before work branches moved to task.branches; never written again.
LEGACY_ARTIFACT_KINDS = ("branch", "commit")
REPORT_STATUSES = ("done", "in_progress", "needs_input", "blocked", "failed", "awaiting_manager")
REVIEW_STATES = ("requested", "superseded", "rejected", "approved", "waived")
MANAGER_REPORT_STATUSES = ("idle", "needs_input")
HUB_WAIT_MINUTES = 30
REVIEW_WAIT_MINUTES = 120
# Minutes from the last automatic start of a project manager to the next one, by the number of its starts in a row: a
# failed resume is replaced at once, and a manager that keeps ending is started at most once an hour (references/projects.md 6.12).
RESTART_DELAYS = (0, 0, 10, 30, 60)
# A start this long after the one before it begins a new row: the manager stayed up. Longer than the longest delay and
# the time until sv acts on it, so that an hourly start never looks like that.
RESTART_ROW_MINUTES = 120
# Touched by sv.sh when it resumed a manager, which it cannot record in state.json.
MANAGERS_RESUMED = ".supervisor/managers-resumed"
# The question that earlier versions asked instead of a fourth replacement: acked when found, never asked again.
OLD_REPLACEMENT_QUESTION_RE = re.compile(r"disappeared 3 times|3 ?(?:回|度)(?:も|続けて|連続で)?(?:消|失|いなく|見つから|停止|止ま|終了)")
PROJECT_ID_RE = re.compile(r"^P-(\d{4,})$")
TASK_ID_RE = re.compile(r"^T-(\d{4,})$")
REVIEW_ID_RE = re.compile(r"^R-(\d{4,})$")
# The first line of a Review request to a manager (references/manager-prompt.md).
REVIEW_REQUEST_RE = re.compile(r"\s*From the supervisor: Review request (R-\d{4,}) for worker (w-\d{4,})\b")
PROJECT_REPORT_RE = re.compile(r"```project-report[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.S)
REPORT_FIELDS = ("task_id", "worker_id", "status", "summary", "artifacts", "blockers", "next_action")
REPORT_ARTIFACT_KEYS = ("branch", "commit", "pr", "ci")
# The results a worker reports per done criterion; a `done` with `not_met` fails verification.
CRITERION_RESULTS = ("met", "not_met", "user_check")

REPORT_RE = re.compile(r"```supervisor-report[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.S)
UA_ID_RE = re.compile(r"^(?:UA|AA)-(\d+)$")
# Reserved user action prefixes, in English and in Japanese (a note's actions are written in its language, note_lang).
HUB_WAIT_PREFIXES = ("Hub wait {wid} (", "マネージャーの回答待ち {wid} (")
REVIEW_WAIT_PREFIXES = ("Review wait {wid} (", "レビュー待ち {wid} (")
READ_ACTION_PREFIX = "Read the result of w-"
FINDING_KEYS = ("worker_id", "session_id", "title", "summary", "message_ref", "at")

FOLLOW_UP_HEADING = "## Follow-ups"
FOLLOW_UP_RULE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
FOLLOW_UP_KEYS = ("on", "text", "close_on")
FOLLOW_UP_ON = ("pr",)
FOLLOW_UP_CLOSE_ON = ("pr_closed", "manual")
FOLLOW_UP_PLACEHOLDERS = ("{label}", "{url}")
FOLLOW_UP_TEXT_MAX = 200
PR_URL_RE = re.compile(r"^https?://[^/]+/([^/]+)/([^/]+)/pull/(\d+)/?$", re.I)
# PR comment watch (references/queues-batches-prs.md 6.17): the three kinds of GitHub comments, and the mark the worker's own replies start with.
PR_COMMENT_KINDS = ("inline", "issue", "review")
PR_SEEN_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
WORKER_MARK = "<sub>🤖 by session-supervisor worker</sub>"
# sv-watch reads every PR it tracks in one GraphQL request per PR_BATCH PRs (fetch_prs). An inline comment is read
# through its review: each reply on a line makes a review of its own, so the last reviews hold the last comments.
PR_BATCH = 20
PR_FRAGMENT = """fragment pr on PullRequest {
 title state isDraft author { __typename login } reviewDecision mergeable headRefOid baseRefName
 commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { pageInfo { hasNextPage } nodes { __typename
  ... on CheckRun { status conclusion startedAt completedAt } ... on StatusContext { context state createdAt } } } } } } }
 comments(last: 100) { nodes { fullDatabaseId publishedAt body author { __typename login } } }
 reviews(last: 50) { nodes { fullDatabaseId submittedAt body author { __typename login }
  comments(first: 100) { nodes { fullDatabaseId body } } } }
}"""
# PR status tracking (references/queues-batches-prs.md 6.18): the status sv-watch reads (fetch_prs), kept on the pr row as `status`.
PR_STATUS_FIELDS = ("state", "review", "ci")
PR_STATUS_VALUES = {"state": ("draft", "open", "merged", "closed"),
                    "review": ("approved", "changes_requested", "review_required", "none"),
                    "ci": ("success", "failure", "pending", "none")}
PR_STATUS_TEXT = {"state": {"draft": "Draft", "open": "Open", "merged": "Merged", "closed": "Closed"},
                  "review": {"approved": "承認済み", "changes_requested": "修正依頼", "review_required": "レビュー待ち",
                             "none": "レビューなし"},
                  "ci": {"success": "CI 成功", "failure": "CI 失敗", "pending": "CI 実行中", "none": "CI なし"}}
PR_READY_TEXT = "マージ可能"
PR_READY_ASK = {"ja": "PR がマージ可能です: {labels}", "en": "PRs are ready to merge: {labels}"}
MERGE_READY_HEADING = "## Merge-ready"
# Per repository: review is `approved` (an approving review decision), `required` (GitHub's required reviews do not
# block: approved or no review decision) or `any`; ci is `success` (no failing or pending check) or `any`.
MERGE_READY_VALUES = {"review": ("approved", "required", "any"), "ci": ("success", "any")}
MERGE_READY_DEFAULT = {"review": "required", "ci": "success"}

NOTE_STATUSES = ("backlog", "in progress", "waiting", "pending", "done", "archived")
ASSIGNEES = ("user", "agent")
# A task note alone may also be assigned to someone who is neither the user nor an agent (external_wait).
NOTE_ASSIGNEES = ASSIGNEES + ("external",)
EXTERNAL_PAIR = ("waiting", "external")
REVIEW_WAIT_TEXT = {"ja": "PR のレビュー: {labels}", "en": "Review of {labels}"}
NOTE_KEYS = ("uid", "title", "para", "aliases", "created_at", "archived_at", "tags", "start_date", "due_date",
             "pending_until", "started_at", "completed_at", "agent_cost", "agent_cost_estimated", "status", "assignee", "waiting_for", "summary", "subtasks", "task_id", "project_id", "parent", "proposed_by",
             "follows")
NOTE_RAW_KEYS = ("created_at", "archived_at")
NOTE_SUMMARY_MAX = 80
NOTE_SECTIONS = ("概要", "完了条件", "知見", "サブタスク", "アクション", "成果物", "完了報告", "関連ノート", "関連資料", "ログ")
UA_SECTION = "アクション"
ST_SECTION = "サブタスク"
ART_SECTION = "成果物"
LOG_SECTION = "ログ"
NOTE_SHOW_LOG_LINES = 10
KN_SECTION = "知見"
REPORT_SECTION = "完了報告"
DONE_WHEN_SECTION = "完了条件"
# The user's context for a task or project (references/worker-prompt.md, manager-prompt.md): every launch brief carries them.
RELATED_SECTIONS = ("関連ノート", "関連資料")
WIKILINK_RE = re.compile(r"\[\[([^\]|#^]+)[^\]]*\]\]")
# A project note gets these sections only when something is written into them (_ensure_section).
PROJECT_OMITTED_SECTIONS = (REPORT_SECTION, DONE_WHEN_SECTION, ST_SECTION, UA_SECTION, ART_SECTION)
KN_KEY_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
UA_KINDS = ("ask", "auto", "req")
UA_DETECTORS = ("worker_report", "worker_started", "archived_observed", "approval_cleared", "pr_closed",
                "review_state", "start_possible", "manager_report", "foreign_session_gone", "children_closed",
                "task_done", "pr_ready")
UA_META_KEYS = ("rule", "url", "since")
HOLD_REASONS = ("pause", "invalid")
SEEN_KEYS = ("status", "assignee", "ua_sha", "art_sha", "doc_shas")
# Sections of a project note that only the supervisor writes (or that are a fixed kanban), and the reason the user puts it
# on hold for: editing them is no project_edit.
DOC_SKIP_SECTIONS = (UA_SECTION, ART_SECTION, LOG_SECTION, "タスク", "保留理由")
# A project note must stay unchanged this long before its edit is reported, so the manager never reads a half-written note.
PROJECT_EDIT_SETTLE = 60  # also holds back a running task's request (row 27)
NOTE_MOVED_KEYS = {
    "tasks": ("title", "request", "status", "user_actions", "agent_actions", "artifacts", "subtasks", "done_when",
              "review_prs"),
    "projects": ("name", "context_doc_url", "overview", "user_actions"),
    "history": ("title", "request", "artifacts"),
}
CONSENT_QUOTE_ERROR = ("{prefix}: push_pr requires push_consent.text quoted from push_consent.message when present, "
                       "else from the ## 概要 of the project named by push_consent.project, the ## 完了条件 of the task with "
                       "push_consent.done_when, the @agent subtask named by push_consent.subtask, else from the task request")
AUTO_CLOSE_REASON = "done/user で完了"
ART_KEYS = ("n", "g", "kind", "ref", "url", "path", "label", "title", "status", "r")
ART_FIELDS = ("kind", "ref", "url", "path", "label")
FM_KEY_RE = re.compile(r"^([A-Za-z_][\w-]*):(?:[ \t]+(.*?))?[ \t]*$")
FM_ITEM_RE = re.compile(r"^[ \t]*-(?:[ \t]+(.*?))?[ \t]*$")
UA_HEAD_RE = re.compile(r"^### \[((?:UA|AA)-\d+)\] @(?:user|agent) (.+?)[ \t]*$")
UA_REQ_RE = re.compile(r"^### @agent (.+?)[ \t]*$")
UA_META_RE = re.compile(r"^<!-- sv (.*?) -->[ \t]*$")
UA_DONE_RE = re.compile(r"^> - \[((?:UA|AA)-\d+)\] @(?:user|agent) (.*?) <!-- sv (.*?) -->[ \t]*$")
UA_CALLOUT_RE = re.compile(r"^> \[!done\]- 完了 \((\d+)\)[ \t]*$")
# The thread of an action is under `#### やりとり`: the supervisor's messages are
# `> [!sv-agent] <time>` callouts, the user's are the plain text between them.
UA_ANSWER_RE = re.compile(r"^#### やりとり[ \t]*$")
UA_THREAD_HEAD = "#### やりとり"
UA_AGENT_RE = re.compile(r"^> \[!sv-agent\][ \t]*(.*?)[ \t]*$")
UA_OPTION_OPEN_RE = re.compile(r"^[ \t]*[-*+] \[ \] ")
# The option the supervisor puts under every item that waits for the user; checking it is the user's explicit "done".
UA_DONE_OPTION = "完了にする"
UA_DONE_MARK_RE = re.compile(r"^[ \t]*[-*+] \[[xX]\] " + UA_DONE_OPTION + r"[ \t]*$")
UA_ANSWER_DETECTORS = ("worker_report", "pr_closed", "manager_report")
ST_ID_RE = re.compile(r"^ST-(\d+)$")
# A subtask is a top-level checklist line of `## サブタスク`: `- [ ] [ST-NNNN] @agent|@user text (w-NNNN sha)`. The id,
# the assignee and the trailing worker mark are optional; state_tool writes the id and the mark.
ST_LINE_RE = re.compile(r"^- \[([ xX])\] (?:\[(ST-\d+)\] )?(?:@(agent|user)(?: |$))?(.*?)"
                        r"(?: \((w-\d+)(?: ([0-9a-f]{7,40}))?\))?[ \t]*$")
QUOTE_HEAD = "> [!quote]- 依頼の原文"
ART_COMMENT_RE = re.compile(r"<!--[ \t]*sv-art[ \t]+(.*?)[ \t]*-->")

LOCATIONS_HEADING = "## Locations"
LOCATION_KEYS = ("clone_root", "work_root", "worktree_root")
# Optional keys that setup never adds: the vault and the reference file (absolute or ~) and, relative to the vault, the
# dashboard note, the template folder, the folder of the images embedded in notes, and the root folder of the notes.
VAULT_REL_KEYS = ("dashboard", "templates", "attachments", "root")
# Optional keys for running several supervisors side by side: the prefix of every Herdr terminal name of this supervisor
# (2-24 characters, ending in - or _) and the Herdr space for sv.sh.
HERDR_NAME_KEYS = ("name_prefix", "herdr_space")
# Optional: the directory of the advisor session sv-advisor that sv.sh starts (absolute or ~).
ADVISOR_KEY = "advisor"
NAME_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,22}[-_]$")
LOCATIONS_NOTE = ("`python3 .supervisor/state_tool.py prepare-dir` and `prepare-worktree` are the only commands that write outside "
                  "this directory: they clone repositories into `clone_root/<host>/<owner>/<repo>`, create work directories "
                  "and project directories (with a guard hook) under `work_root`, and add worker worktrees under "
                  "`worktree_root/<repo>/<slug>`. A missing key uses its default.")
RUNTIMES = ("herdr", "cloud")
CLOUD_SESSION_RE = re.compile(r"^session_[A-Za-z0-9]+$")
CLOUD_HEADING = "## Cloud"
CLOUD_KEYS = ("default_runtime", "mailbox")
WORKER_RUNTIMES = ("local", "cloud")
WORKER_RUNTIME_PROP = "worker_runtime"
MAILBOX_RE = re.compile(r"^https://claude\.ai/(?:code/)?artifact/[A-Za-z0-9-]+$")
CLOUD_VIEW_RE = re.compile(r"View: (https://claude\.ai/code/(session_[A-Za-z0-9]+))")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
HERDR_HEADING = "## Herdr"
HERDR_KEYS = ("max_workers", "worker_path")
HERDR_NOTE = ("Settings for workers started with `hc run` (Herdr). `max_workers`: how many herdr workers may run at once. "
              "`worker_path`: the PATH workers start with, because hc does not run them through an interactive shell. "
              "A missing key uses its default (8; the core's PATH).")
DEFAULT_MAX_WORKERS = 8
MISE_SHIMS = "~/.local/share/mise/shims"
CLONE_URL_RES = (
    re.compile(r"^https://([^/]+)/([^/]+)/([^/]+?)(?:\.git)?/?$"),
    re.compile(r"^git@([^:/]+):([^/]+)/([^/]+?)(?:\.git)?$"),
)
CLONE_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CLONE_TIMEOUT = 300
WORK_NAME_RE = re.compile(r"^T-\d{4,}-[a-z0-9-]{1,40}$")
PROJECT_NAME_RE = re.compile(r"^P-\d{4,}-[a-z0-9-]{1,40}$")

GUARD_MATCHER = "Edit|MultiEdit|Write|NotebookEdit|Bash"
GUARD_INPUT_KEYS = {"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path", "Bash": "command"}
CORE_RULES = ".supervisor/core-rules.md"
GUARD_PROTECTED = (".claude", "state.json", ".supervisor/state_tool.py", ".supervisor/svctl", CORE_RULES, "sv.sh")
GUARD_SEPARATOR_CHARS = frozenset(";&|()\n")
GUARD_SHELLS = ("sh", "bash", "zsh")
GUARD_WORD_RE = re.compile(r"(?<![\w./-])(git|jj|gh|hc)(?![\w.-])")
HC_DENY = frozenset({"keys", "exec", "attach", "server", "update", "machine", "file", "put", "connect"})
# Catches the denied hc subcommands also where tokens cannot see them, e.g. a Python list ['hc', 'keys', ...].
HC_DENY_RE = re.compile(r"(?<![\w./-])hc(?![\w.-])['\"]?\s*,?\s*['\"]?(" + "|".join(sorted(HC_DENY)) + r")(?![\w-])")
# Terminal names (after the name_prefix) that the supervisor may kill / rm, and that it may send to.
HC_KILL_NAMES = r"w-\d+|p-\d+|sv-watch"
HC_SEND_NAMES = r"sv|sv-watch|sv-chat|w-\d+|p-\d+"
MANAGED_NAME_RE = re.compile(f"^(?:{HC_SEND_NAMES})$")
# The chat session (role chat) only reads hc and state; its requests reach sv through state_tool chat-send.
CHAT_HC_ALLOW = frozenset({"ls", "get", "read", "events", "wait"})
# The names this tool runs under: svctl is its Go version (ADR 44).
STATE_TOOLS = ("state_tool.py", "svctl")
CHAT_TOOL_ALLOW = frozenset({"chat-send", "chat-wait", "digest", "note-show", "version"})
CHAT_DIR = "chat"
CHAT_INBOX = ".supervisor/chat"
CHAT_ID_RE = re.compile(r"^C-(\d{4,})$")
GUARD_VALUE_OPTIONS = {
    "git": ("-C", "-c", "--git-dir", "--work-tree", "--namespace"),
    "jj": ("-R", "--repository", "--at-op", "--at-operation", "--color", "--config", "--config-file"),
    "gh": ("-R", "--repo"),
    "hc": (),
}
GIT_DENY = frozenset({
    "commit", "push", "pull", "fetch", "merge", "rebase", "reset", "add", "rm", "mv", "cherry-pick", "revert",
    "checkout", "switch", "restore", "clean", "apply", "am", "format-patch", "update-ref", "gc", "prune",
    "filter-branch", "init", "clone",
})
GIT_DENY_ACTIONS = {
    "worktree": frozenset({"add", "remove", "move", "prune", "repair", "lock", "unlock"}),
    "remote": frozenset({"add", "remove", "rm", "rename", "set-url", "set-head", "set-branches", "prune", "update"}),
    "reflog": frozenset({"expire", "delete"}),
}
GIT_ALLOW_ACTIONS = {
    "stash": frozenset({"list", "show"}),
    "notes": frozenset({"list", "show"}),
    "submodule": frozenset({"status", "summary"}),
}
GIT_TAG_FLAGS = ("-d", "-a", "-s", "-f", "-m")
GIT_TAG_LIST_FLAGS = ("--list", "-l", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at")
GIT_BRANCH_FLAGS = ("-d", "-D", "--delete", "-m", "-M", "--move", "-c", "-C", "--copy", "-f", "--force", "-u",
                    "--set-upstream-to", "--unset-upstream", "--edit-description")
# With a name after the format, `git branch --format` creates that branch: it is no list flag.
GIT_BRANCH_VALUE_OPTIONS = ("--format", "--sort")
GIT_BRANCH_LIST_FLAGS = ("--list", "-l", "--contains", "--merged", "--no-merged", "--points-at")
GIT_CONFIG_WRITE_FLAGS = ("--unset", "--unset-all", "--add", "--replace-all", "--rename-section", "--remove-section", "-e", "--edit")
JJ_DENY = frozenset({
    "commit", "ci", "describe", "desc", "new", "edit", "squash", "split", "abandon", "rebase", "restore", "resolve",
    "duplicate", "backout", "revert", "absorb", "diffedit", "fix", "sign", "unsign", "parallelize",
    "simplify-parents", "metaedit", "undo", "redo", "init", "git",
})
JJ_DENY_ACTIONS = {
    "file": frozenset({"chmod", "track", "untrack"}),
    "config": frozenset({"set", "unset", "edit"}),
}
JJ_ALLOW_ACTIONS = {
    "bookmark": frozenset({"list"}),
    "b": frozenset({"list"}),
    "branch": frozenset({"list"}),
    "tag": frozenset({"list"}),
    "op": frozenset({"log", "show", "diff"}),
    "operation": frozenset({"log", "show", "diff"}),
    "workspace": frozenset({"list", "root"}),
}
GH_DENY_ACTIONS = {
    "pr": frozenset({"create", "new", "merge", "edit", "close", "reopen", "comment", "review", "ready", "lock", "unlock", "checkout", "update-branch"}),
    "issue": frozenset({"create", "new", "edit", "close", "reopen", "comment", "delete", "transfer", "pin", "unpin", "lock", "unlock", "develop"}),
    "repo": frozenset({"create", "new", "edit", "delete", "fork", "clone", "rename", "archive", "unarchive", "sync", "set-default"}),
    "release": frozenset({"create", "new", "edit", "delete", "upload", "delete-asset"}),
    "label": frozenset({"create", "edit", "delete", "clone"}),
    "secret": frozenset({"set", "delete"}),
    "variable": frozenset({"set", "delete"}),
    "workflow": frozenset({"run", "enable", "disable"}),
    "run": frozenset({"rerun", "cancel", "delete"}),
    "gist": frozenset({"create", "edit", "delete"}),
}
GH_API_FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")


class StateError(Exception):
    def __init__(self, errors):
        self.errors = errors if isinstance(errors, list) else [errors]
        super().__init__("; ".join(self.errors))


# ---------------------------------------------------------------- functional core


def serialize(state):
    return json.dumps(state, sort_keys=True, ensure_ascii=False, indent=2) + "\n"


def empty_state(supervisor_dir):
    return {
        "schema_version": SCHEMA_VERSION,
        "rev": 0,
        "updated_at": None,
        "supervisor": {
            "dir": supervisor_dir,
            "session_ids": [],
            "termination_consent": None,
            "last_project_number": 0,
            "last_action_number": 0,
            "note_warnings": {},
            "note_journal": None,
        },
        "tasks": [],
        "workers": [],
        "history": [],
        "projects": [],
    }


def _real(path):
    return os.path.realpath(os.path.expanduser(path))


def _is_http_url(value):
    return isinstance(value, str) and re.match(r"^https?://", value, re.I) is not None


def _under(path, root):
    path, root = _real(path), _real(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _finished(worker):
    # A vanished session cannot be terminated, so a missing worker the supervisor gave up on counts as finished.
    return worker.get("intended_state") == "terminated" and worker.get("observed_state") in ("terminated", "missing")


def _occupies(worker):
    # A worker holds its session (and a non-git worker its cwd) from start until its
    # termination is observed, so a termination request that was refused still counts.
    intended = worker.get("intended_state")
    return intended == "running" or (intended == "terminated" and not _finished(worker))


def _occupies_cwd(worker):
    return worker.get("kind") == "non-git" and _occupies(worker)


def _cwds_overlap(a, b):
    return _under(a, b) or _under(b, a)


def _projects(state):
    projects = state.get("projects")
    return projects if isinstance(projects, list) else []


def _project_dirs(state):
    return [p["dir"] for p in _projects(state) if isinstance(p, dict) and isinstance(p.get("dir"), str)]


def cwd_busy(state, cwd):
    # A project directory belongs to its manager session for the project's whole life.
    if any(_cwds_overlap(d, cwd) for d in _project_dirs(state)):
        return True
    return any(_occupies_cwd(w) and _cwds_overlap(w["cwd"], cwd) for w in state.get("workers", []))


def _ua_ids(state):
    """Every UA-/AA- action id; user and agent actions of tasks and projects share one numbering."""
    owners = list(state.get("tasks", [])) + _projects(state)
    return [ua.get("id") for o in owners if isinstance(o, dict) for key in ("user_actions", "agent_actions")
            if isinstance(o.get(key, []), list) for ua in o.get(key, []) if isinstance(ua, dict)]


def _next_ua_number(state):
    """Numbers are never reused: the counter covers user actions already acked in the notes."""
    used = [int(m.group(1)) for i in _ua_ids(state) if isinstance(i, str) and (m := UA_ID_RE.match(i))]
    return max(used + [(state.get("supervisor") or {}).get("last_action_number", 0)]) + 1


def _id_number(regex, value):
    m = regex.match(value) if isinstance(value, str) else None
    return int(m.group(1)) if m else None


def _shell_tokens(command):
    lex = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def _segments(tokens):
    # shlex groups adjacent punctuation (`&&\n`, `;;`), so any token made only of separator characters separates.
    segments, current = [], []
    for tok in tokens:
        if tok and set(tok) <= GUARD_SEPARATOR_CHARS:
            segments.append(current)
            current = []
        else:
            current.append(tok)
    segments.append(current)
    return [s for s in segments if s]


def _strip_redirections(segment):
    words, i = [], 0
    while i < len(segment):
        tok = segment[i]
        if tok and set(tok) <= set("<>&|") and ("<" in tok or ">" in tok):
            if words and words[-1].isdigit():
                words.pop()
            i += 2
            continue
        words.append(tok)
        i += 1
    return words


def _positionals(args, value_options=()):
    """The arguments that are neither options nor the separate value of one of value_options."""
    return [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in value_options)]


def _has_flag(args, flags):
    return any(a.split("=", 1)[0] in flags if a.startswith("--") else a in flags for a in args)


def _action_violation(sub, first, deny_actions, allow_actions):
    if first in deny_actions.get(sub, ()) or (sub in allow_actions and first not in allow_actions[sub]):
        return f"{sub} {first} (mutating command)" if first else f"{sub} (mutating command)"
    return None


def _git_config_writes(args, pos):
    if pos and pos[0] in ("get", "list"):
        return False
    if pos and pos[0] in ("set", "unset", "rename-section", "remove-section", "edit"):
        return True
    return _has_flag(args, GIT_CONFIG_WRITE_FLAGS) or len(pos) >= 2


def _git_violation(sub, args):
    pos = _positionals(args)
    if any(a == "--output" or a.startswith("--output=") for a in args):
        return f"{sub} --output (writes a file)"
    if sub in GIT_DENY:
        return f"{sub} (mutating command)"
    found = _action_violation(sub, pos[0] if pos else None, GIT_DENY_ACTIONS, GIT_ALLOW_ACTIONS)
    if found:
        return found
    if sub == "tag" and (_has_flag(args, GIT_TAG_FLAGS) or (pos and not _has_flag(args, GIT_TAG_LIST_FLAGS))):
        return "tag (creates or deletes a tag)"
    if sub == "branch" and (_has_flag(args, GIT_BRANCH_FLAGS) or (_positionals(args, GIT_BRANCH_VALUE_OPTIONS)
                                                                  and not _has_flag(args, GIT_BRANCH_LIST_FLAGS))):
        return "branch (creates, renames or deletes a branch)"
    if sub == "config" and _git_config_writes(args, pos):
        return "config (writes configuration)"
    if sub == "symbolic-ref" and (_has_flag(args, ("-d", "--delete")) or len(pos) >= 2):
        return "symbolic-ref (changes a ref)"
    return None


def _jj_violation(sub, args):
    if sub in JJ_DENY:
        return f"{sub} (mutating command)"
    pos = _positionals(args)
    return _action_violation(sub, pos[0] if pos else None, JJ_DENY_ACTIONS, JJ_ALLOW_ACTIONS)


def _gh_violation(sub, args):
    if sub == "api":
        words = []
        for a in args:
            # -XPOST, -X=POST, --method=POST, -fK=V and -iXPOST (-i takes no value) as two words.
            a = re.sub(r"^(--method=|-i+X)", "-X", re.sub(r"^-i+(?=[fF])", "-", a))
            words += [a[:2], a[2:].lstrip("=")] if a[:2] in ("-X", "-f", "-F") and len(a) > 2 else [a]
        args = words
        methods = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-X", "--method")]
        if methods:
            method = next((m for m in methods if m != "GET"), None)
            return f"api -X {method} (non-GET request)" if method else None
        return "api (fields without -X GET make gh send POST)" if _has_flag(args, GH_API_FIELD_FLAGS) else None
    pos = _positionals(args, GUARD_VALUE_OPTIONS["gh"])
    return _action_violation(sub, pos[0] if pos else None, GH_DENY_ACTIONS, {})


def _hc_labels(args):
    labels = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--label"]
    return labels + [a.split("=", 1)[1] for a in args if a.startswith("--label=")]


def _hc_violation(sub, args, role=None, prefix=None):
    """prefix: the name_prefix whose terminals the supervisor (role None) may send to, kill and rm; None checks no send
    target (a manager or chat guard), False denies them all (`## Locations` is unreadable)."""
    if sub in HC_DENY:
        return f"{sub} (the supervisor never types into, attaches to or manages terminals directly)"
    if role == "chat" and sub not in CHAT_HC_ALLOW:
        return f"{sub} (the chat session only reads terminals; requests go to sv through state_tool chat-send)"
    if sub == "run" and not any(label.startswith("sv=") for label in _hc_labels(args)):
        return "run without --label sv=... (start sessions only with the argv from launch-plan)"
    if sub in ("kill", "rm", "send") and prefix is False:
        return f"{sub} (the ## Locations of CLAUDE.md is unreadable, so its name_prefix is unknown; fix it first)"
    pos = _positionals(args)
    target = pos[0] if pos else ""
    p = prefix or ""
    if sub in ("kill", "rm") and not re.fullmatch(f"{re.escape(p)}(?:{HC_KILL_NAMES})", target):
        return f"{sub} {target} (only terminals named {p}w-NNNN, {p}p-NNNN or {p}sv-watch)".replace("  ", " ")
    if sub == "send" and prefix is not None and not (re.fullmatch(f"{re.escape(p)}(?:{HC_SEND_NAMES})", target)
                                                     or re.fullmatch(r"t\d+", target)):
        return (f"send {target} (only this supervisor's terminals {p}sv, {p}sv-watch, {p}sv-chat, {p}w-NNNN, {p}p-NNNN, "
                f"or an address tN)").replace("send  (", "send (")
    if sub == "send" and _has_flag(args, ("--force",)):
        return "send --force (never answer a blocked dialog for the user)"
    return None


GUARD_CHECKS = {"git": _git_violation, "jj": _jj_violation, "gh": _gh_violation, "hc": _hc_violation}


def _split_subcommand(tool, args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in GUARD_VALUE_OPTIONS[tool] else 1
    return (args[i], args[i + 1:]) if i < len(args) else (None, [])


def _tool_violations(words, role=None, prefix=None):
    for i, tok in enumerate(words):
        tool = os.path.basename(tok)
        if role == "chat" and tool in STATE_TOOLS:
            sub = words[i + 1] if i + 1 < len(words) else None
            if sub not in CHAT_TOOL_ALLOW:
                return [f"{tool} {sub or ''} (the chat session runs only {', '.join(sorted(CHAT_TOOL_ALLOW))})"]
        if tool in GUARD_CHECKS:
            sub, args = _split_subcommand(tool, words[i + 1:])
            check = GUARD_CHECKS[tool]
            found = (check(sub, args, role, prefix) if tool == "hc" else check(sub, args)) if sub else None
            return [f"{tool} {found}"] if found else []
    return []


def _shell_c_violations(words, role=None, prefix=None):
    for i, tok in enumerate(words):
        if os.path.basename(tok) not in GUARD_SHELLS:
            continue
        has_c = False
        for opt in words[i + 1:]:
            if not opt.startswith("-"):
                return bash_violations(opt, role, prefix) if has_c else []
            has_c = has_c or (not opt.startswith("--") and "c" in opt[1:])
        return []
    return []


def _quoted_send_text(words, command):
    """The text arguments of an `hc send` written in single quotes: literal data the shell never runs."""
    if not words or os.path.basename(words[0]) != "hc":
        return []
    sub, args = _split_subcommand("hc", words[1:])
    texts = _positionals(args)[1:] if sub == "send" else []
    return texts if all(f"'{t}'" in command for t in texts) else []


def bash_violations(command, role=None, prefix=None):
    """Deny-list matches of git / jj / gh / hc in a Bash command. A guardrail, not a security boundary. prefix: see
    _hc_violation."""
    command = command.replace("\\\n", "")
    try:
        tokens = _shell_tokens(command)
    except ValueError:
        if GUARD_WORD_RE.search(command):
            return ["unparsable command (could not parse; quote the command correctly or split it)"]
        return []
    violations, scanned = [], command
    for segment in _segments(tokens):
        words = _strip_redirections(segment)
        literal = _quoted_send_text(words, command)
        for t in literal:
            scanned = scanned.replace(f"'{t}'", "", 1)
        text = " ".join(t for t in segment if t not in literal)
        if ("`" in text or "$(" in text) and GUARD_WORD_RE.search(text):
            violations.append("command substitution (split the command; command substitution around git/jj/gh/hc is not inspected)")
            continue
        violations += _shell_c_violations(words, role, prefix) + _tool_violations(words, role, prefix)
    hidden = {m.group(1) for m in HC_DENY_RE.finditer(scanned)}
    named = " ".join(violations)
    violations += [f"hc {sub} (the supervisor never types into, attaches to or manages terminals directly)"
                   for sub in sorted(hidden) if f"hc {sub} " not in named]
    return violations


def path_violation(path, cwd, supervisor_dir, config_dir, tmp_dirs, allow_reference=False):
    full = _real(os.path.join(_real(cwd), os.path.expanduser(path)))
    try:
        notes_dir, _, reference = notes_root(supervisor_dir)
    except (StateError, OSError):
        reference = None
        try:
            notes_dir = vault_locations(supervisor_dir)[0]
        except (StateError, OSError):
            notes_dir = os.path.join(supervisor_dir, VAULT_DIR)
    if _under(full, notes_dir):
        return f"{full} (vault notes are written only by state_tool commit)"
    if _under(full, supervisor_dir):
        if any(_under(full, os.path.join(supervisor_dir, rel)) for rel in GUARD_PROTECTED):
            return f"{full} (written only by setup or commit)"
        return None
    if _under(full, config_dir):
        parts = Path(os.path.relpath(full, _real(config_dir))).parts
        if len(parts) >= 4 and parts[0] == "projects" and parts[2] == "memory":
            return None
        return f"{full} (inside Claude's configuration directory)"
    if any(_under(full, d) for d in tmp_dirs):
        return None
    # Last, so that a reference pointing at a protected file, Claude's configuration or a note stays blocked above.
    if allow_reference and reference and full == reference:
        return None
    return f"{full} (outside the supervisor directory)"


GUARD_TAILS = {
    None: "The supervisor does not change repositories: send it to a worker session, or read fixed facts with state_tool.py observe.",
    "manager": "The project manager only reads: answer or forward through send_message, or return a plan in your project-report.",
    "chat": "The chat session changes nothing itself: hand the user's request to sv with state_tool.py chat-send.",
}


def guard_decision(payload, supervisor_dir, env, role=None):
    """Return the block message for a PreToolUse payload, or None to allow it."""
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    key = GUARD_INPUT_KEYS.get(tool)
    value = tool_input.get(key) if key and isinstance(tool_input, dict) else None
    if not isinstance(value, str) or not value:
        return None
    if tool == "Bash":
        prefix = None
        if role is None:
            try:
                prefix = dir_name_prefix(supervisor_dir)
            except (StateError, OSError):
                prefix = False
        violations = bash_violations(value, role, prefix)
    else:
        config_dir = env.get("CLAUDE_CONFIG_DIR") or "~/.claude"
        tmp_dirs = [d for d in (env.get("TMPDIR"), "/tmp") if d]
        found = path_violation(value, payload.get("cwd") or supervisor_dir, supervisor_dir, config_dir, tmp_dirs, role is None)
        violations = [f"{tool} {found}"] if found else []
    if not violations:
        return None
    return f"[session-supervisor guard] blocked: {'; '.join(violations)}. {GUARD_TAILS[role]}"


def _archived_externally(worker):
    return worker.get("observed_state") == "terminated" and worker.get("intended_state") != "terminated"


def _waits_on_pr(ua):
    return bool(ua.get("follow_up")) or ua.get("detector") == "pr_closed"


def derive_status(task, workers_by_id):
    workers = [workers_by_id[wid] for wid in task.get("worker_ids", []) if wid in workers_by_id]
    if task.get("cancel") and not any(_occupies(w) for w in workers):
        return "done"
    kept = set(task.get("kept", []))
    # While a worker has work it has not finished (intended running, not kept), a follow-up or PR-close wait is the
    # user's to do later, not a stop: a worker just sent a follow-up is still observed idle.
    working = any(w.get("intended_state") == "running" and w["id"] not in kept for w in workers)
    blocking = [ua for ua in task.get("user_actions", []) if not (working and _waits_on_pr(ua))]
    # A termination the supervisor did not request must be verified before the task can finish.
    if blocking or any(_archived_externally(w) for w in workers):
        return "needs_user"
    # A kept worker's verified result is recorded; its session only waits for follow-ups, so it counts as finished.
    observed = ["terminated" if _finished(w) or w["id"] in kept else w.get("observed_state") for w in workers]
    if any(o in ACTIVE_OBSERVED for o in observed):
        return "running"
    if any(o == "none" for o in observed):
        return "waiting"
    # A numbered subtask left unchecked when the workers are done (a @user one, or one the user reopened) is the user's
    # turn: the user checks it, or hands the note back to the agent with it unchecked to have it done.
    if any(not st.get("done") for st in task.get("subtasks", [])):
        return "needs_user"
    # A batch confirmation task (references/queues-batches-prs.md 6.16) has no work of its own: it only waits for the user's confirmation.
    if not workers and task.get("confirms"):
        return "done"
    # Workers given up as missing deliver nothing, and a replaced worker was never verified;
    # without one verified termination the task needs a replacement or a cancel. An investigation
    # worker that went missing after its findings were recorded counts as finished.
    finding_ids = {f.get("worker_id") for f in task.get("findings", [])}
    if not any((w.get("observed_state") == "terminated" or w["id"] in kept
                or (w.get("observed_state") == "missing" and w.get("intended_state") == "terminated" and w["id"] in finding_ids))
               and not w.get("replaced_by") for w in workers):
        return "needs_user"
    return "done"


def _work_finished(task, workers_by_id):
    """Every worker of a live task has a verified result: kept, or intended terminated after it was recorded."""
    done = set(task.get("kept", []))
    workers = [workers_by_id.get(wid, {}) for wid in task.get("worker_ids", [])]
    return bool(workers) and all(w.get("id") in done or w.get("intended_state") == "terminated" for w in workers)


def serial_status(state, task_id, cwd=None):
    """{task, ready, waiting_for, base} of a task of a serial queue (`after`, references/queues-batches-prs.md 6.15). It is ready once its
    nearest predecessor that is not cancelled has finished its work (or is in history or gone); `base` is the branch of
    the nearest finished predecessor with a work branch (task_branches) in the repository cwd, from which its git worker starts."""
    tasks = {t.get("id"): t for t in state.get("tasks", [])}
    stubs = {s.get("id"): s for s in state.get("history", [])}
    workers_by_id = {w.get("id"): w for w in state.get("workers", [])}
    if task_id not in tasks:
        raise StateError(f"no live task {task_id}")
    out = {"task": task_id, "ready": True, "waiting_for": None, "base": None}
    checked, seen, pred = False, {task_id}, tasks[task_id].get("after")
    while pred and pred not in seen:
        seen.add(pred)
        item = tasks.get(pred) or stubs.get(pred)
        if item is None:
            break
        if not (item.get("cancel") or item.get("cancelled")):
            if not checked and pred in tasks and not _work_finished(item, workers_by_id):
                out.update(ready=False, waiting_for=pred)
                return out
            checked = True
            refs = [b.get("ref") for b in task_branches(item)]
            mine = [r for r in refs if cwd and isinstance(r, str) and "#" in r and _real(r.split("#", 1)[0]) == _real(cwd)]
            if mine:
                out["base"] = mine[-1].split("#", 1)[1]
                return out
        pred = item.get("after")
    return out


def _awaiting_review(task):
    """A batch member (references/queues-batches-prs.md 6.16) whose only open user action is its completion ask: its work is finished and
    waits for the user's confirmation through the batch's review task."""
    actions = task.get("user_actions", [])
    return bool(task.get("batch") and actions) and all(ua.get("detector") == "task_done" for ua in actions)


def external_wait(task, workers_by_id):
    """What a task of the view waits for from someone other than the user and the agents, or None: the recorded
    external_wait while no worker is at work, or the review of its open PRs (review_prs) when nothing else is open but
    the completion ask or an action that ends with the PR (references/queues-batches-prs.md 6.20)."""
    if derive_status(task, workers_by_id) != "needs_user":
        return None
    if task.get("external_wait"):
        return note_summary(task["external_wait"]["for"])
    labels, actions = task.get("review_prs"), task.get("user_actions", [])
    if (not labels or _awaiting_review(task) or any(ua.get("detector") not in ("task_done", "pr_closed") for ua in actions)
            or derive_status(dict(task, user_actions=[]), workers_by_id) != "done"):
        return None
    return note_summary(REVIEW_WAIT_TEXT[note_lang(task.get("request"))].format(labels=", ".join(labels)))


def _batch_errors(state):
    errors = []
    tasks = {t["id"]: t for t in state["tasks"]}
    for t in state["tasks"]:
        if t.get("batch") is not None and not (isinstance(t["batch"], str) and TASK_ID_RE.match(t["batch"])):
            errors.append(f"task {t['id']}: batch must be the T-id of the first task of the batch")
        confirms = t.get("confirms")
        if confirms is not None and not (isinstance(confirms, list) and confirms and len(set(confirms)) == len(confirms)
                                         and all(isinstance(r, str) and TASK_ID_RE.match(r) and r != t["id"] for r in confirms)):
            errors.append(f"task {t['id']}: confirms must be a non-empty list of distinct T-ids of other tasks")
        elif confirms and t.get("batch"):
            errors.append(f"task {t['id']}: a batch confirmation task has no batch")
        elif confirms and any(tasks.get(r, {}).get("confirms") for r in confirms):
            errors.append(f"task {t['id']}: confirms must not name a batch confirmation task")
    return errors


def _batch_review_errors(current, state):
    """Once every live member of a batch waits for confirmation, a batch confirmation task must cover them (step 3 of 6.16),
    and the user's confirmation of a batch confirmation task confirms the members it covers that still wait (step 5)."""
    errors = []
    was_confirmed = {t["id"] for t in current["tasks"] if t.get("confirmed")}
    tasks = {t["id"]: t for t in state["tasks"]}
    for t in state["tasks"]:
        if t.get("confirms") and t.get("confirmed") and t["id"] not in was_confirmed:
            left = [r for r in t["confirms"] if r in tasks and not tasks[r].get("confirmed")
                    and not tasks[r].get("cancel") and _awaiting_review(tasks[r])]
            if left:
                errors.append(f"the user confirmed batch confirmation task {t['id']}: record confirmed on {', '.join(left)} too")
    confirmed_by_batch = {r for t in state["tasks"] if t.get("confirms") and not t.get("confirmed") and not t.get("cancel")
                          for r in t["confirms"]}
    batches = {}
    for t in state["tasks"]:
        if t.get("batch") and not t.get("confirmed") and not t.get("cancel"):
            batches.setdefault(t["batch"], []).append(t)
    for key, members in batches.items():
        missing = [t["id"] for t in members if t["id"] not in confirmed_by_batch]
        if all(_awaiting_review(t) for t in members) and missing:
            errors.append(f"batch {key} is finished: create its batch confirmation task (a task of a new note with confirms "
                          f"{missing}, no workers, and report_set with their results)")
    return errors


def _after_errors(state):
    errors = []
    tasks = {t["id"]: t for t in state["tasks"]}
    for t in state["tasks"]:
        after = t.get("after")
        if after is None:
            continue
        if not (isinstance(after, str) and TASK_ID_RE.match(after)) or after == t["id"]:
            errors.append(f"task {t['id']}: after must be the T-id of another task")
            continue
        seen, cur = {t["id"]}, after
        while cur in tasks and cur not in seen:
            seen.add(cur)
            cur = tasks[cur].get("after")
        if cur == t["id"]:
            errors.append(f"task {t['id']}: after must not form a cycle")
    return errors


def _after_change_errors(current, candidate):
    """A task joins or moves in a serial queue only while none of its workers has started."""
    cur = {t["id"]: t.get("after") for t in current["tasks"]}
    workers = {w["id"]: w for w in candidate["workers"]}
    return [f"task {t['id']}: after may change only while no worker of the task has started"
            for t in candidate["tasks"]
            if t.get("after") and t["id"] in cur and t.get("after") != cur[t["id"]]
            and any(workers.get(wid, {}).get("observed_state") != "none" for wid in t.get("worker_ids", []))]


# Characters a wiki link cannot hold in its path.
WIKI_LINK_BAD_RE = re.compile(r"[\[\]|#^<>%\\:\x00-\x1f]")


def _validate_artifact(prefix, artifact, cwds):
    errors = []
    kind = artifact.get("kind")
    if kind not in ARTIFACT_KINDS:
        return [f"{prefix}: unknown kind {kind!r}"]
    url = artifact.get("url")
    if kind in ("pr", "ci", "doc") and not _is_http_url(url):
        errors.append(f"{prefix}: {kind} requires an http(s) url")
    if kind == "doc" and "path" in artifact:
        errors.append(f"{prefix}: doc must not have path")
    if kind in ("branch", "commit"):
        if not artifact.get("ref"):
            errors.append(f"{prefix}: {kind} requires ref")
        if url is not None and not _is_http_url(url):
            errors.append(f"{prefix}: url must be http(s)")
    if kind == "explainer":
        path = artifact.get("path")
        if "url" in artifact:
            errors.append(f"{prefix}: explainer must not have url")
        if not isinstance(path, str) or not _vault_relative(path) or not path.lower().endswith(PAGE_EXTS) or WIKI_LINK_BAD_RE.search(path):
            errors.append(f"{prefix}: explainer requires the vault-relative path of an explainer page ({', '.join(PAGE_EXTS)})")
        if re.search(r"[\[\]|<>\x00-\x1f]", str(artifact.get("label") or "")):
            errors.append(f"{prefix}: explainer label must not contain [ ] | < > or control characters")
    if kind == "file":
        path = artifact.get("path")
        if "url" in artifact:
            errors.append(f"{prefix}: file must not have url")
        if not isinstance(path, str) or not os.path.isabs(path):
            errors.append(f"{prefix}: file requires an absolute path")
        elif cwds is not None and not any(_under(path, c) for c in cwds):
            errors.append(f"{prefix}: file path is outside the worker cwd")
    return errors


def _validate_last_report(prefix, report):
    if report is None:
        return []
    if not isinstance(report, dict):
        return [f"{prefix}: last_report must be an object or null"]
    errors = []
    if not report.get("message_ref"):
        errors.append(f"{prefix}: last_report requires message_ref")
    status = report.get("status")
    if status == "unparsed":
        for key in ("error", "at"):
            if not report.get(key):
                errors.append(f"{prefix}: unparsed last_report requires {key}")
    elif status in REPORT_STATUSES:
        for key in ("summary", "next_action"):
            if not isinstance(report.get(key), str):
                errors.append(f"{prefix}: last_report requires {key}")
    else:
        errors.append(f"{prefix}: last_report has invalid status {status!r}")
    criteria = report.get("criteria", [])
    if not isinstance(criteria, list) or any(_criterion_problem(c) for c in criteria):
        errors.append(f"{prefix}: last_report.criteria must be a list of {{text, result, evidence}} of a verified done "
                      "(result met or user_check, no empty text or evidence)")
    return errors


def _criterion_problem(entry):
    """Why an entry of `criteria` does not settle its done criterion, or None."""
    if not isinstance(entry, dict) or not isinstance(entry.get("text"), str) or not entry["text"].strip():
        return "has no text"
    if entry.get("result") not in CRITERION_RESULTS:
        return f"has the result {entry.get('result')!r}, not one of {', '.join(CRITERION_RESULTS)}"
    if entry["result"] == "not_met":
        return "is reported as not_met"
    if not isinstance(entry.get("evidence"), str) or not entry["evidence"].strip():
        return "has no evidence"
    return None


def _kept_errors(prefix, task, workers_by_id):
    """A kept worker is a live session whose latest done is verified and recorded, kept for follow-ups until the
    task is confirmed (references/turn-end.md 6.3 step 6)."""
    kept = task.get("kept", [])
    if not isinstance(kept, list):
        return [f"{prefix}: kept must be a list of worker ids"]
    errors = []
    for i, wid in enumerate(kept):
        w = workers_by_id.get(wid) or {}
        report = w.get("last_report") or {}
        review = w.get("review") or {}
        review_ok = not task.get("project_id") or review.get("state") == "waived" or (
            review.get("state") == "approved" and review.get("message_ref") == report.get("message_ref"))
        recorded = wid in _no_result_ids(task) or _delivery_artifacts_ok(w.get("delivery"), task)
        if (wid in kept[:i] or w.get("task_id") != task.get("id") or w.get("intended_state") != "running"
                or w.get("observed_state") not in ("running", "idle", "needs_input") or w.get("replaced_by")
                or report.get("status") != "done" or not recorded or not review_ok):
            errors.append(f"{prefix}: kept {wid} needs a live worker of the task whose latest report is a "
                          "recorded done (artifacts or no_result; an approved or waived review on a project task), once")
    return errors


def _no_result_ids(task):
    return {n["worker_id"] for n in task.get("no_result", [])}


def task_branches(task):
    """The work branches of a task or stub, oldest first: {ref: "<cwd>#<branch>", head, pushed}. Work branches are no
    artifacts; they live in task.branches. A note written before that may still hold a `branch` row directly followed
    by a `commit` row: such a pair reads as one entry ahead of task.branches (no new rows of those kinds are written)."""
    arts = task.get("artifacts") or []
    legacy = []
    for i, a in enumerate(arts):
        nxt = arts[i + 1] if i + 1 < len(arts) else {}
        if a.get("kind") == "branch" and nxt.get("kind") == "commit":
            url = nxt.get("url")
            pushed = bool(a.get("url")) or (isinstance(url, str) and bool(nxt.get("ref")) and url.endswith(f"/commit/{nxt['ref']}"))
            legacy.append({"ref": a.get("ref"), "head": nxt.get("ref"), "pushed": pushed})
    branches = task.get("branches")
    return legacy + (list(branches) if isinstance(branches, list) else [])


def _worker_branch(task, worker):
    """The newest work branch entry of a git worker (its `<cwd>#<branch>`), or None."""
    ref = f"{worker.get('cwd')}#{worker.get('branch')}"
    return next((b for b in reversed(task_branches(task)) if b.get("ref") == ref), None)


def _branches_errors(prefix, task):
    branches = task.get("branches")
    if branches is None:
        return []
    if not isinstance(branches, list):
        return [f"{prefix}: branches must be a list"]
    errors = []
    for i, b in enumerate(branches):
        ok = (isinstance(b, dict) and set(b) <= {"ref", "head", "pushed"} and isinstance(b.get("ref"), str)
              and "#" in b["ref"] and os.path.isabs(os.path.expanduser(b["ref"].split("#", 1)[0])) and b["ref"].split("#", 1)[1]
              and _str(b.get("head")) and isinstance(b.get("pushed", False), bool))
        if not ok:
            errors.append(f"{prefix}: branches[{i}] must be {{ref: <absolute cwd>#<branch>, head: <sha>, pushed?: bool}}")
    return errors


def _fold_legacy_branches(item, rows):
    """Sets the view's artifacts and branches of a task or stub from its ## 成果物 rows (artifacts_view): the branch /
    commit rows of an older note become branches entries ahead of the stored ones (skipped when a stored entry has the
    same ref, which is newer), so the view's artifacts hold only what a human reviews or reads."""
    stored = item.get("branches") or []
    refs = {b.get("ref") for b in stored if isinstance(b, dict)}
    legacy = [b for b in task_branches({"artifacts": rows}) if b["ref"] not in refs]
    item["artifacts"] = [a for a in rows if a.get("kind") not in LEGACY_ARTIFACT_KINDS]
    if legacy or "branches" in item:
        item["branches"] = legacy + list(stored)


def _delivery_artifacts_ok(delivery, task):
    """Whether the task holds what a finished worker of this delivery leaves: a file or doc artifact for `files`, a work
    branch for `commit`, and for `push_pr` also a pr artifact or a branch observed pushed."""
    kinds = [a.get("kind") for a in task.get("artifacts") or []]
    if delivery == "files":
        return "file" in kinds or "doc" in kinds
    branches = task_branches(task)
    if not branches:
        return False
    if delivery == "push_pr":
        return "pr" in kinds or any(b.get("pushed") for b in branches)
    return True


def _shape_errors(state):
    """Type checks that let the remaining validation index fields safely."""
    errors = []
    sup = state["supervisor"]
    for key in ("termination_consent",):
        if sup.get(key) is not None and not isinstance(sup.get(key), dict):
            errors.append(f"supervisor.{key} must be an object or null")
    for key in ("tasks", "workers", "history"):
        for i, item in enumerate(state[key]):
            if not isinstance(item, dict):
                errors.append(f"{key}[{i}] must be an object")
            elif not isinstance(item.get("id"), str):
                errors.append(f"{key}[{i}].id must be a string")
    if errors:
        return errors
    nested = [(f"task {t['id']}", t, ("user_actions", "artifacts")) for t in state["tasks"]]
    nested += [(f"history {s['id']}", s, ("artifacts",)) for s in state["history"]]
    for prefix, owner, keys in nested:
        for key in keys:
            items = owner.get(key, [])
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                errors.append(f"{prefix}: {key} must be a list of objects")
        if "followups" in owner:
            errors.append(f"{prefix}: followups was removed in schema_version {SCHEMA_VERSION}; use agent_actions (AA-NNNN)")
        no_result = owner.get("no_result", [])
        if not isinstance(no_result, list) or not all(
                isinstance(n, dict) and all(isinstance(n.get(k), str) and n.get(k) for k in ("worker_id", "summary", "at")) for n in no_result):
            errors.append(f"{prefix}: no_result must be a list of {{worker_id, summary, at}} with non-empty strings")
        findings = owner.get("findings", [])
        if not isinstance(findings, list) or not all(
                isinstance(f, dict) and all(isinstance(f.get(k), str) and f.get(k) for k in FINDING_KEYS) for f in findings):
            errors.append(f"{prefix}: findings must be a list of {{{', '.join(FINDING_KEYS)}}} with non-empty strings")
        if "investigation" in owner and owner["investigation"] is not True:
            errors.append(f"{prefix}: investigation must be true when present")
    for s in state["history"]:
        if s.get("request") is not None and not isinstance(s["request"], str):
            errors.append(f"history {s['id']}: request must be a string")
    for t in state["tasks"]:
        if not isinstance(t.get("worker_ids", []), list) or not all(isinstance(i, str) for i in t.get("worker_ids", [])):
            errors.append(f"task {t['id']}: worker_ids must be a list of strings")
        consent = t.get("push_consent")
        if consent is not None and not isinstance(consent, dict):
            errors.append(f"task {t['id']}: push_consent must be an object or null")
        elif consent is not None and "message" in consent and not (isinstance(consent["message"], str) and consent["message"]):
            errors.append(f"task {t['id']}: push_consent.message must be a non-empty string when present")
        elif consent is not None and "action" in consent and not (
                isinstance(consent["action"], str) and consent["action"].startswith("AA-") and UA_ID_RE.match(consent["action"])
                and "message" in consent):
            errors.append(f"task {t['id']}: push_consent.action must be an AA-NNNN id, with message")
        elif consent is not None and "project" in consent and (
                not _str(consent["project"]) or consent["project"] != t.get("project_id") or "message" in consent):
            errors.append(f"task {t['id']}: push_consent.project must be the task's project_id, without message")
        elif consent is not None and "done_when" in consent and (
                consent["done_when"] is not True or {"message", "project", "subtask"} & set(consent)):
            errors.append(f"task {t['id']}: push_consent.done_when must be true, without message, project, or subtask")
        elif consent is not None and "subtask" in consent and (
                not (_str(consent["subtask"]) and ST_ID_RE.match(consent["subtask"])) or {"message", "project"} & set(consent)):
            errors.append(f"task {t['id']}: push_consent.subtask must be an ST-NNNN id, without message or project")
        cancel = t.get("cancel")
        if cancel is not None and not (isinstance(cancel, dict) and all(isinstance(cancel.get(k), str) and cancel.get(k) for k in ("at", "reason"))):
            errors.append(f"task {t['id']}: cancel must be null or {{at, reason}} with non-empty strings")
        derived = t.get("derived_from")
        if derived is not None and not (isinstance(derived, dict) and all(_str(derived.get(k)) for k in ("task_id", "context"))):
            errors.append(f"task {t['id']}: derived_from must be {{task_id, context}} with non-empty strings")
        errors += _pr_comment_watch_errors(t)
        errors += _pr_ci_errors(t)
        errors += _pr_conflict_errors(t)
    errors += _after_errors(state) + _batch_errors(state)
    for w in state["workers"]:
        for key in ("task_id", "cwd"):
            if not isinstance(w.get(key), str):
                errors.append(f"worker {w['id']}: {key} must be a string")
        if w.get("replaced_by") is not None and not isinstance(w["replaced_by"], str):
            errors.append(f"worker {w['id']}: replaced_by must be a string")
        if w.get("model") is not None and w["model"] not in MODELS:
            errors.append(f"worker {w['id']}: model must be one of {', '.join(MODELS)}")
        continues = w.get("continues", 0)
        if not isinstance(continues, int) or isinstance(continues, bool) or continues < 0:
            errors.append(f"worker {w['id']}: continues must be a non-negative integer")
    errors += _project_shape_errors(state)
    if not errors:
        if not all(isinstance(i, str) for i in _ua_ids(state)):
            errors.append("user_action ids must be strings")
        for t in state["tasks"]:
            for ua in t.get("user_actions", []):
                if ua.get("follow_up") is not None and not isinstance(ua["follow_up"], dict):
                    errors.append(f"task {t['id']}: user_action {ua.get('id')} follow_up must be an object or absent")
                if "proposal" in ua:
                    errors.append(f"task {t['id']}: user_action {ua.get('id')} proposal belongs to a project user action")
    return errors


def _pr_comment_watch_errors(task):
    errors, prefix = [], f"task {task['id']}"
    if task.get("pr_comment_watch") not in (None, False):
        errors.append(f"{prefix}: pr_comment_watch must be false or absent")
    seen = task.get("pr_comments_seen")
    if seen is not None and not (isinstance(seen, dict) and all(
            PR_URL_RE.match(url) and isinstance(mark, str) and PR_SEEN_RE.match(mark) for url, mark in seen.items())):
        errors.append(f"{prefix}: pr_comments_seen must map PR urls to a time YYYY-MM-DDTHH:MM:SSZ")
    return errors


def _pr_ci_errors(task):
    ci = task.get("pr_ci")
    if ci is None or (isinstance(ci, dict) and all(
            PR_URL_RE.match(url) and _fields_ok(rec, ("head", "at")) and _nonneg_int(rec.get("tries"))
            for url, rec in ci.items())):
        return []
    return [f"task {task['id']}: pr_ci must map PR urls to {{head, at, tries}} with tries a non-negative integer"]


def _pr_conflict_errors(task):
    conflicts = task.get("pr_conflict")
    if conflicts is None or (isinstance(conflicts, dict) and all(
            PR_URL_RE.match(url) and _fields_ok(rec, ("head", "base")) for url, rec in conflicts.items())):
        return []
    return [f"task {task['id']}: pr_conflict must map PR urls to {{head, base}}"]


def _str(value):
    return isinstance(value, str) and bool(value)


def _nonneg_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _fields_ok(obj, keys):
    return isinstance(obj, dict) and all(_str(obj.get(k)) for k in keys)


def _redos_ok(redos):
    return isinstance(redos, list) and all(
        _fields_ok(r, ("text", "at", "from")) and (r.get("review_id") is None or _str(r.get("review_id"))) for r in redos)


def _review_shape_errors(prefix, review):
    if not isinstance(review, dict):
        return [f"{prefix}: review must be an object"]
    errors = []
    state = review.get("state")
    if _id_number(REVIEW_ID_RE, review.get("id")) is None:
        errors.append(f"{prefix}: review.id must be R-NNNN")
    if state not in REVIEW_STATES:
        errors.append(f"{prefix}: review.state must be one of {list(REVIEW_STATES)}")
    if not _str(review.get("at")):
        errors.append(f"{prefix}: review.at must be a non-empty string")
    if state in ("requested", "superseded", "rejected", "approved") and not _str(review.get("message_ref")):
        errors.append(f"{prefix}: {state} review requires message_ref")
    if state == "waived" and not _str(review.get("reason")):
        errors.append(f"{prefix}: waived review requires reason")
    for key in ("message_ref", "ref", "reason", "stale_notified"):
        if review.get(key) is not None and not isinstance(review[key], str):
            errors.append(f"{prefix}: review.{key} must be a string")
    pending = review.get("pending_verdict")
    if pending is not None:
        if not (_fields_ok(pending, ("message_ref", "at")) and pending.get("verdict") == "approve"):
            errors.append(f"{prefix}: review.pending_verdict must be {{verdict: approve, message_ref, at}}")
        elif state != "requested" or pending["message_ref"] != review.get("message_ref"):
            errors.append(f"{prefix}: review.pending_verdict is allowed only on a requested review with the same message_ref")
    return errors


def manager_handle(project):
    """The hc terminal name of the project's manager: p-0006 for P-0006 (lowercase)."""
    return str(project.get("id")).lower()


def _runtime_errors(prefix, obj, handle):
    """A herdr session is the hc terminal named `handle` running claude with the uuid `session_id`."""
    runtime = obj.get("runtime")
    if runtime is None:
        return []
    if runtime not in RUNTIMES:
        return [f"{prefix}: runtime must be one of {list(RUNTIMES)}, got {runtime!r}"]
    errors = []
    sid = obj.get("session_id")
    if runtime == "cloud":
        if sid is not None and not (isinstance(sid, str) and CLOUD_SESSION_RE.match(sid)):
            errors.append(f"{prefix}: a cloud session_id must be session_<id> or null, got {sid!r}")
    elif sid is not None and not (isinstance(sid, str) and UUID_RE.match(sid)):
        errors.append(f"{prefix}: a herdr session_id must be a lowercase uuid or null, got {sid!r}")
    if obj.get("handle") != handle:
        errors.append(f"{prefix}: a {runtime} handle must be {handle!r}, got {obj.get('handle')!r}")
    return errors


def _manager_shape_errors(prefix, m, project_id=None):
    errors = _runtime_errors(f"{prefix}: manager", m, manager_handle({"id": project_id, "manager": m}))
    if m.get("runtime") == "cloud":
        errors.append(f"{prefix}: manager: a manager runs only in Herdr (runtime 'herdr')")
    for key in ("session_id", "started_by", "handle", "observed_at", "resumed_at"):
        if m.get(key) is not None and not isinstance(m[key], str):
            errors.append(f"{prefix}: manager.{key} must be a string or null")
    if not _str(m.get("title")):
        errors.append(f"{prefix}: manager.title must be a non-empty string")
    if m.get("intended_state") not in INTENDED_STATES:
        errors.append(f"{prefix}: manager has invalid intended_state {m.get('intended_state')!r}")
    if m.get("observed_state") not in OBSERVED_STATES:
        errors.append(f"{prefix}: manager has invalid observed_state {m.get('observed_state')!r}")
    if m.get("model") is not None and m["model"] not in MODELS:
        errors.append(f"{prefix}: manager.model must be one of {', '.join(MODELS)}")
    prev = m.get("previous_session_ids", [])
    if not isinstance(prev, list) or not all(_str(i) for i in prev):
        errors.append(f"{prefix}: manager.previous_session_ids must be a list of strings")
    if not _nonneg_int(m.get("replacements", 0)):
        errors.append(f"{prefix}: manager.replacements must be a non-negative integer")
    restarts = m.get("restarts", [])
    if not isinstance(restarts, list) or not all(_parse_time(t) for t in restarts):
        errors.append(f"{prefix}: manager.restarts must be a list of ISO times")
    report = m.get("last_report")
    if report is not None:
        status = report.get("status") if isinstance(report, dict) else None
        if status == "unparsed":
            ok = _fields_ok(report, ("message_ref", "error", "at"))
        else:
            ok = (status in MANAGER_REPORT_STATUSES and _fields_ok(report, ("message_ref", "at"))
                  and isinstance(report.get("summary"), str))
        if not ok:
            errors.append(f"{prefix}: manager.last_report must be null, {{message_ref, status (idle | needs_input), summary, at}} "
                          "or {message_ref, status: unparsed, error, at}")
    return errors


def _project_shape_errors(state):
    errors = []
    if not _nonneg_int(state["supervisor"].get("last_project_number", 0)):
        errors.append("supervisor.last_project_number must be a non-negative integer")
    projects = state.get("projects", [])
    if not isinstance(projects, list):
        return errors + ["projects must be a list"]
    for i, p in enumerate(projects):
        if not isinstance(p, dict) or _id_number(PROJECT_ID_RE, p.get("id")) is None:
            errors.append(f"projects[{i}] must be an object with an id P-NNNN")
            continue
        prefix = f"project {p['id']}"
        if not _str(p.get("name")):
            errors.append(f"{prefix}: name must be a non-empty string")
        uas = p.get("user_actions", [])
        # A project delegated from a note without a context document waits for the user's answer (ask answer).
        asking = isinstance(uas, list) and any(isinstance(ua, dict) and ua.get("needs_answer") for ua in uas)
        if not _is_http_url(p.get("context_doc_url")) and not (p.get("context_doc_url") is None and asking):
            errors.append(f"{prefix}: context_doc_url must be http(s)")
        if not isinstance(p.get("dir"), str) or not os.path.isabs(p["dir"]):
            errors.append(f"{prefix}: dir must be an absolute path")
        if not _str(p.get("created_at")):
            errors.append(f"{prefix}: created_at must be a non-empty string")
        if not _nonneg_int(p.get("last_review_number")):
            errors.append(f"{prefix}: last_review_number must be a non-negative integer")
        if p.get("close") is not None and not _fields_ok(p["close"], ("at", "reason")):
            errors.append(f"{prefix}: close must be null or {{at, reason}} with non-empty strings")
        if not isinstance(uas, list) or not all(isinstance(ua, dict) for ua in uas):
            errors.append(f"{prefix}: user_actions must be a list of objects")
        else:
            for ua in uas:
                if not _str(ua.get("id")) or not _str(ua.get("description")):
                    errors.append(f"{prefix}: user_action requires id and a description string")
                if "proposal" in ua and not _fields_ok(ua["proposal"], ("title", "text", "message_ref")):
                    errors.append(f"{prefix}: user_action {ua.get('id')} proposal must be {{title, text, message_ref}} with non-empty strings")
                if "follow_up" in ua:
                    errors.append(f"{prefix}: user_action {ua.get('id')} follow_up belongs to a task user action")
        if not isinstance(p.get("manager"), dict):
            errors.append(f"{prefix}: manager must be an object")
        else:
            errors += _manager_shape_errors(prefix, p["manager"], p.get("id"))
    owners = [(f"task {t['id']}", t) for t in state["tasks"]] + [(f"history {s['id']}", s) for s in state["history"]]
    for prefix, owner in owners:
        if owner.get("project_id") is not None and not isinstance(owner["project_id"], str):
            errors.append(f"{prefix}: project_id must be a string")
        if "proposal" in owner and not _fields_ok(owner["proposal"], ("title", "text", "from", "message_ref")):
            errors.append(f"{prefix}: proposal must be {{title, text, from, message_ref}} with non-empty strings")
        if "redos" in owner and not _redos_ok(owner["redos"]):
            errors.append(f"{prefix}: redos must be a list of {{text, at, from, review_id?}} with non-empty strings")
    for s in state["history"]:
        if "project" in s and not _fields_ok(s["project"], ("id", "name")):
            errors.append(f"history {s['id']}: project must be {{id, name}}")
    for w in state["workers"]:
        if "review" in w:
            errors += _review_shape_errors(f"worker {w['id']}", w["review"])
        if w.get("awaiting_since") is not None and not _str(w["awaiting_since"]):
            errors.append(f"worker {w['id']}: awaiting_since must be a non-empty string")
    return errors


def _follow_up_errors(prefix, task, relieved=()):
    errors, seen = [], set()
    pr_urls = set(_pr_urls(task))
    for ua in task.get("user_actions", []):
        fu = ua.get("follow_up")
        if fu is None:
            continue
        where = f"{prefix}: user_action {ua.get('id')} follow_up"
        rule, url, close_on = fu.get("rule"), fu.get("url"), fu.get("close_on")
        if not isinstance(rule, str) or not FOLLOW_UP_RULE_RE.match(rule):
            errors.append(f"{where}.rule must be a rule id (lowercase letters, digits and '-', up to 32 characters)")
        if close_on not in FOLLOW_UP_CLOSE_ON:
            errors.append(f"{where}.close_on must be one of {list(FOLLOW_UP_CLOSE_ON)}")
        if not _is_http_url(url):
            errors.append(f"{where}.url must be http(s)")
        elif url not in pr_urls and ua.get("id") not in relieved:
            errors.append(f"{where}.url {url} is not a pr artifact of the task (remove the follow-up when its pr artifact is replaced)")
        if not isinstance(ua.get("since"), str) or not ua["since"]:
            errors.append(f"{where} requires a non-empty since")
        key = (rule, url)
        if isinstance(rule, str) and isinstance(url, str) and key in seen:
            errors.append(f"{where} duplicates rule {rule!r} for {url}")
        seen.add(key)
    return errors


def validate(state, relief=None):
    """Check the single-state invariants of a joined domain view. Returns a list of error strings.
    relief ({workers, user_actions}) skips the delivery and follow-up url checks of a quarantined task (3.9)."""
    if not isinstance(state, dict):
        return ["state must be an object"]
    relief = relief or {"workers": set(), "user_actions": set()}
    errors = []
    if state.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(state.get("rev"), int) or state.get("rev") < 0:
        errors.append("rev must be a non-negative integer")
    for key in ("tasks", "workers", "history"):
        if not isinstance(state.get(key), list):
            errors.append(f"{key} must be a list")
    sup = state.get("supervisor")
    if not isinstance(sup, dict) or not isinstance(sup.get("session_ids"), list):
        errors.append("supervisor.session_ids must be a list")
    if errors:
        return errors
    errors = _shape_errors(state)
    if errors:
        return errors

    tasks, workers = state["tasks"], state["workers"]
    task_ids = [t.get("id") for t in tasks]
    worker_ids = [w.get("id") for w in workers]
    ua_ids = _ua_ids(state)
    for label, ids in (("task", task_ids), ("worker", worker_ids), ("user_action", ua_ids)):
        dupes = sorted({i for i in ids if ids.count(i) > 1}, key=str)
        if dupes:
            errors.append(f"duplicate {label} ids: {dupes}")
    tasks_by_id = {t.get("id"): t for t in tasks}
    workers_by_id = {w.get("id"): w for w in workers}
    stubs_by_id = {s["id"]: s for s in state["history"]}

    for task in tasks:
        tid = task.get("id")
        prefix = f"task {tid}"
        if task.get("status") is not None and task.get("status") not in TASK_STATUSES:
            errors.append(f"{prefix}: invalid status {task.get('status')!r}")
        # A task waiting for the user's answer to where it should run has no worker yet.
        # A cancelled one may have none left: commit records it in history. A batch confirmation task (6.16) has no work of its own.
        if (not task.get("worker_ids") and not task.get("cancel") and not task.get("confirms")
                and not any(ua.get("needs_answer") for ua in task.get("user_actions", []))):
            errors.append(f"{prefix}: worker_ids must not be empty")
        for wid in task.get("worker_ids", []):
            w = workers_by_id.get(wid)
            if w is None or w.get("task_id") != tid:
                errors.append(f"{prefix}: worker {wid} does not point back to the task")
        for ua in task.get("user_actions", []):
            if not ua.get("id") or not isinstance(ua.get("description"), str) or not ua["description"]:
                errors.append(f"{prefix}: user_action requires id and a description string")
            elif ua["description"].startswith(READ_ACTION_PREFIX):
                errors.append(f"{prefix}: user_action {ua['id']} asks to read a held worker's result, which was removed after "
                              "version 0.3.0; ack it, and put the worker in kept")
        errors += _follow_up_errors(prefix, task, relief["user_actions"])
        if task.get("cancel"):
            for wid in task.get("worker_ids", []):
                if workers_by_id.get(wid, {}).get("intended_state") == "running":
                    errors.append(f"{prefix}: cancelled but worker {wid} is still intended running")
        # A no_result entry exempts its worker from delivery artifacts, so it must stay tied to that finished or kept worker.
        kept = task.get("kept", [])
        seen = set()
        for entry in task.get("no_result", []):
            wid = entry["worker_id"]
            w = workers_by_id.get(wid)
            if (wid in seen or w is None or w.get("task_id") != tid
                    or (w.get("intended_state") != "terminated" and wid not in kept) or w.get("replaced_by")):
                errors.append(f"{prefix}: no_result {wid} must name a terminated, non-replaced worker of the task once")
            seen.add(wid)
        seen = set()
        for entry in task.get("findings", []):
            wid = entry["worker_id"]
            w = workers_by_id.get(wid)
            if (wid in seen or not task.get("investigation") or w is None or w.get("task_id") != tid
                    or w.get("session_id") != entry["session_id"]):
                errors.append(f"{prefix}: findings {wid} must name a worker of an investigation task by its session_id, once")
            seen.add(wid)
        errors += _kept_errors(prefix, task, workers_by_id)
        cwds = [w["cwd"] for w in workers if w.get("task_id") == tid and w.get("cwd")]
        for i, artifact in enumerate(task.get("artifacts", [])):
            errors += _validate_artifact(f"{prefix} artifact[{i}]", artifact, cwds)
        errors += _branches_errors(prefix, task)
        stub = stubs_by_id.get(tid)
        if stub is not None and (stub.get("cancelled") or stub.get("uid") != task.get("uid")):
            errors.append(f"{prefix}: id is a history stub; revive only a non-cancelled stub with the same uid")

    occupants = []
    for w in workers:
        wid = w.get("id")
        prefix = f"worker {wid}"
        task = tasks_by_id.get(w.get("task_id"))
        if task is None or wid not in task.get("worker_ids", []):
            errors.append(f"{prefix}: task {w.get('task_id')} does not list it")
        errors += _runtime_errors(prefix, w, wid)
        for key, allowed in (
            ("kind", KINDS),
            ("delivery", DELIVERIES),
            ("intended_state", INTENDED_STATES),
            ("observed_state", OBSERVED_STATES),
        ):
            if w.get(key) not in allowed:
                errors.append(f"{prefix}: invalid {key} {w.get(key)!r}")
        if "interactive" in w and w["interactive"] is not True:
            errors.append(f"{prefix}: interactive must be true when present")
        if w.get("runtime") == "cloud" and (w.get("kind") != "git" or w.get("interactive")):
            errors.append(f"{prefix}: a cloud worker must be a git worker and not interactive")
        if not w.get("cwd") or not os.path.isabs(os.path.expanduser(w["cwd"])):
            errors.append(f"{prefix}: cwd must be an absolute path")
            continue
        delivery = w.get("delivery")
        if (delivery == "files") != (w.get("kind") == "non-git"):
            errors.append(f"{prefix}: delivery {delivery!r} does not match kind {w.get('kind')!r}")
        if delivery == "push_pr" and task is not None:
            consent = task.get("push_consent") or {}
            text = consent.get("text") or ""
            # Quoting from the request is checked only when the consent changes (_consent_request_errors):
            # the request comes from the note, which the user may edit later.
            if not text or ("message" in consent and text not in (consent["message"] or "")):
                errors.append(CONSENT_QUOTE_ERROR.format(prefix=prefix))
        # A vanished session produces no deliverables, so giving it up requires none; nor does handing a worker to its replacement.
        exempt = (task is None or task.get("cancel") or w.get("observed_state") == "missing" or w.get("replaced_by")
                  or wid in _no_result_ids(task))
        if w.get("intended_state") == "terminated" and not exempt and wid not in relief["workers"]:
            if not _delivery_artifacts_ok(delivery, task):
                errors.append(f"{prefix}: termination requested but task lacks {delivery} artifacts")
        errors += _validate_last_report(prefix, w.get("last_report"))
        if _occupies_cwd(w):
            occupants.append((_real(w["cwd"]), wid))
    for i, (cwd_a, wid_a) in enumerate(occupants):
        for cwd_b, wid_b in occupants[i + 1:]:
            if _cwds_overlap(cwd_a, cwd_b):
                where = cwd_a if cwd_a == cwd_b else f"{cwd_a} / {cwd_b} (nested)"
                errors.append(f"non-git cwd {where} is held by more than one worker: {[wid_a, wid_b]}")
    for w in workers:
        target = w.get("replaced_by")
        if target is None:
            continue
        prefix = f"worker {w.get('id')}"
        successor = workers_by_id.get(target)
        if successor is None or target == w.get("id") or successor.get("task_id") != w.get("task_id"):
            errors.append(f"{prefix}: replaced_by {target} must name another worker of the same task")
        if w.get("intended_state") != "terminated":
            errors.append(f"{prefix}: replaced_by requires intended_state terminated")
        seen, cur = {w.get("id")}, successor
        while cur is not None and cur.get("replaced_by") is not None:
            if cur.get("id") in seen:
                errors.append(f"{prefix}: replaced_by chain loops")
                break
            seen.add(cur.get("id"))
            cur = workers_by_id.get(cur["replaced_by"])

    for stub in state["history"]:
        for i, artifact in enumerate(stub.get("artifacts", [])):
            errors += _validate_artifact(f"history {stub.get('id')} artifact[{i}]", artifact, None)
        errors += _branches_errors(f"history {stub.get('id')}", stub)
    errors += _project_errors(state, tasks_by_id)
    return errors


def _project_errors(state, tasks_by_id):
    errors = []
    projects = _projects(state)
    projects_by_id = {p["id"]: p for p in projects}
    last = state["supervisor"].get("last_project_number", 0)
    ids = [p["id"] for p in projects]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        errors.append(f"duplicate project ids: {dupes}")
    for p in projects:
        if _id_number(PROJECT_ID_RE, p["id"]) > last:
            errors.append(f"project {p['id']}: number exceeds supervisor.last_project_number {last}")
        if p.get("close") and p["manager"].get("intended_state") != "terminated":
            errors.append(f"project {p['id']}: a closed project's manager must be intended terminated")
    for t in state["tasks"]:
        pid = t.get("project_id")
        if pid is not None and (pid not in projects_by_id or projects_by_id[pid].get("close")):
            errors.append(f"task {t['id']}: project_id {pid} must name an open project")
        if "proposal" in t and t["proposal"].get("from") != pid:
            errors.append(f"task {t['id']}: proposal.from must equal project_id")
        if t.get("redos") and pid is None:
            errors.append(f"task {t['id']}: redos belong to a project task")

    seen_reviews = {}
    for w in state["workers"]:
        prefix = f"worker {w['id']}"
        task = tasks_by_id.get(w.get("task_id")) or {}
        pid = task.get("project_id")
        review = w.get("review")
        if review is not None:
            if pid is None:
                errors.append(f"{prefix}: review belongs to a project task worker")
            elif pid in projects_by_id:
                key = (pid, review["id"])
                if key in seen_reviews:
                    errors.append(f"{prefix}: review id {review['id']} is also used by {seen_reviews[key]} in {pid}")
                seen_reviews[key] = w["id"]
                limit = projects_by_id[pid].get("last_review_number", 0)
                if _id_number(REVIEW_ID_RE, review["id"]) > limit:
                    errors.append(f"{prefix}: review id {review['id']} exceeds last_review_number {limit} of {pid}")
        # The approval gate is a state invariant, so a candidate that records a newer report while
        # keeping an approved worker intended archived is refused until the archive is rolled back.
        report = w.get("last_report") if isinstance(w.get("last_report"), dict) else None
        if (pid is not None and w.get("intended_state") == "terminated" and not w.get("replaced_by")
                and not task.get("cancel")):
            state_ = (review or {}).get("state")
            ok = state_ == "waived" or (state_ == "approved" and (
                report is None or report.get("message_ref") == review.get("message_ref")))
            if not ok:
                errors.append(f"{prefix}: terminated project worker needs an approved review of its latest report "
                              "(or waived / cancel / replaced_by)")
        awaiting = (report or {}).get("status") == "awaiting_manager"
        if awaiting and pid is None:
            errors.append(f"{prefix}: awaiting_manager is reported only by project task workers")
        if awaiting != (w.get("awaiting_since") is not None):
            errors.append(f"{prefix}: awaiting_since is required exactly while last_report.status is awaiting_manager")
        if w.get("kind") == "non-git" and isinstance(w.get("cwd"), str):
            for p in projects:
                if isinstance(p.get("dir"), str) and _cwds_overlap(w["cwd"], p["dir"]):
                    errors.append(f"{prefix}: cwd overlaps the directory of project {p['id']}")
    return errors


def _is_push_decision(user_action, worker):
    if user_action.get("follow_up") is not None:
        return False
    desc = user_action.get("description", "")
    branch = worker.get("branch")
    return "push" in desc.lower() and (not isinstance(branch, str) or not branch or branch in desc)


def _pushed_at_head(task, worker):
    """True when the worker's newest work branch entry is recorded as pushed at its verified head."""
    entry = _worker_branch(task, worker)
    return bool(entry and entry.get("pushed"))


def _deletion_errors(current, candidate):
    errors = []
    cand_tasks = {t["id"] for t in candidate["tasks"]}
    for task in current["tasks"]:
        if task["id"] not in cand_tasks:
            errors.append(f"task {task['id']} was removed; tasks leave only by being archived by commit")
    cand_workers = {w["id"] for w in candidate["workers"]}
    for w in current["workers"]:
        if w.get("session_id") and w["id"] not in cand_workers:
            errors.append(f"worker {w['id']} has a session_id and was removed")
    cand_projects = {p["id"]: p for p in _projects(candidate)}
    for p in _projects(current):
        if p["id"] not in cand_projects:
            errors.append(f"project {p['id']} was removed; projects leave only by being closed")
        elif cand_projects[p["id"]].get("last_review_number", 0) < p.get("last_review_number", 0):
            errors.append(f"project {p['id']}: last_review_number must not decrease")
    if candidate["supervisor"].get("last_project_number", 0) < current["supervisor"].get("last_project_number", 0):
        errors.append("supervisor.last_project_number must not decrease")
    return errors


def _needs_push_decision(task, w, workers=()):
    # A push worker of the same task and branch carries the push the decision would decide (consent from an action).
    pushing = any(x["id"] != w["id"] and x.get("task_id") == task.get("id") and x.get("delivery") == "push_pr"
                  and x.get("branch") == w.get("branch") and x.get("intended_state") != "terminated" for x in workers)
    return (w["delivery"] == "commit" and not task.get("cancel") and w["observed_state"] != "missing"
            and not w.get("replaced_by") and w["id"] not in _no_result_ids(task) and not _pushed_at_head(task, w)
            and not pushing and not any(_is_push_decision(ua, w) for ua in task.get("user_actions", [])))


def _transition_errors(current, candidate):
    errors = []
    cur_workers = {w["id"]: w for w in current["workers"]}
    tasks = {t["id"]: t for t in candidate["tasks"]}
    cur_kept = {wid for t in current["tasks"] for wid in t.get("kept", [])}
    for t in candidate["tasks"]:
        for wid in t.get("kept", []):
            w = next((x for x in candidate["workers"] if x["id"] == wid), None)
            if wid not in cur_kept and w is not None and _needs_push_decision(t, w, candidate["workers"]):
                errors.append(f"worker {wid}: keeping a commit delivery worker requires a push-decision user_action")
    for w in candidate["workers"]:
        if w["intended_state"] != "terminated":
            continue
        cur = cur_workers.get(w["id"], {})
        if cur.get("intended_state") == "terminated":
            # Already finished with its result recorded (or cancelled): never replaced afterwards.
            if not cur.get("replaced_by") and w.get("replaced_by"):
                errors.append(f"worker {w['id']}: replaced_by cannot be added to a worker already intended terminated")
            continue
        # Consent covers terminations the supervisor performs; a terminated or vanished session needs none.
        if w["observed_state"] not in ("terminated", "missing") and not candidate["supervisor"].get("termination_consent"):
            errors.append(f"worker {w['id']}: termination requested without supervisor.termination_consent")
        task = tasks.get(w["task_id"], {})
        # A kept worker got its push decision when it was kept; the user may have resolved it since.
        if w["id"] not in cur_kept and _needs_push_decision(task, w, candidate["workers"]):
            errors.append(f"worker {w['id']}: commit delivery termination requires a push-decision user_action")
    return errors + _project_transition_errors(current, candidate)


def _project_transition_errors(current, candidate):
    """Numbers are issued once: a new P-id or R-id must be above the counter of the current state."""
    errors = []
    cur_projects = {p["id"]: p for p in _projects(current)}
    cur_last = current["supervisor"].get("last_project_number", 0)
    for p in _projects(candidate):
        cur = cur_projects.get(p["id"])
        if cur is None and _id_number(PROJECT_ID_RE, p["id"]) <= cur_last:
            errors.append(f"project {p['id']}: a new project id must be above last_project_number {cur_last}")
        manager, cur_manager = p["manager"], (cur or {}).get("manager", {})
        if (manager.get("intended_state") == "terminated" and cur_manager.get("intended_state") != "terminated"
                and not p.get("close") and manager.get("observed_state") not in ("terminated", "missing")):
            errors.append(f"project {p['id']}: the manager is terminated only when the project is closed or the session is gone")
    tasks = {t["id"]: t for t in candidate["tasks"]}
    for t in current["tasks"]:
        if t["id"] in tasks and tasks[t["id"]].get("project_id") != t.get("project_id"):
            errors.append(f"task {t['id']}: project_id must not change")
    cur_workers = {w["id"]: w for w in current["workers"]}
    for w in candidate["workers"]:
        rid = (w.get("review") or {}).get("id")
        if rid is None or rid == (cur_workers.get(w["id"], {}).get("review") or {}).get("id"):
            continue
        pid = tasks.get(w["task_id"], {}).get("project_id")
        limit = cur_projects.get(pid, {}).get("last_review_number", 0)
        if _id_number(REVIEW_ID_RE, rid) <= limit:
            errors.append(f"worker {w['id']}: a new review id must be above last_review_number {limit} of {pid}")
    return errors


def _consent_source(task, consent, overviews):
    """The user's text a consent without message quotes."""
    if "project" in consent:
        return overviews.get(consent["project"])
    if consent.get("done_when"):
        return task.get("done_when")
    if "subtask" in consent:
        # An @user subtask is work the user does, so it lets no worker push.
        return next((s["text"] for s in task.get("subtasks", [])
                     if s["id"] == consent["subtask"] and s["assignee"] == "agent"), None)
    return task.get("request")


def _consent_request_errors(current, candidate):
    """A consent without message must quote its source (_consent_source) when given or changed."""
    errors = []
    cur_tasks = {t["id"]: t for t in current["tasks"]}
    overviews = {p["id"]: p.get("overview") for p in _projects(candidate)}
    for w in candidate["workers"]:
        task = next((t for t in candidate["tasks"] if t["id"] == w["task_id"]), {})
        consent = task.get("push_consent") or {}
        if (w.get("delivery") != "push_pr" or "message" in consent or not consent.get("text")
                or consent == (cur_tasks.get(task.get("id"), {}).get("push_consent") or {})):
            continue
        if consent["text"] not in (_consent_source(task, consent, overviews) or ""):
            errors.append(CONSENT_QUOTE_ERROR.format(prefix=f"worker {w['id']}"))
    return errors


def _consent_message_errors(current, candidate):
    # A consent given after intake is accepted only while it resolves a pending push decision, or when it is the
    # user's own text of an agent action of the task (its request or a follow-up in its thread).
    errors = []
    cur_tasks = {t["id"]: t for t in current["tasks"]}
    cur_workers = {w["id"]: w for w in current["workers"]}
    for task in candidate["tasks"]:
        consent = task.get("push_consent") or {}
        message = consent.get("message")
        cur = cur_tasks.get(task["id"], {})
        if message is None or message == (cur.get("push_consent") or {}).get("message"):
            continue
        if cur and any(aa.get("id") == consent.get("action") and message in aa.get("texts", [])
                       for aa in task.get("agent_actions", []) + cur.get("agent_actions", [])):
            continue
        git_workers = [cur_workers[wid] for wid in cur.get("worker_ids", []) if cur_workers.get(wid, {}).get("kind") == "git"]
        pending = {ua["id"] for ua in cur.get("user_actions", []) if any(_is_push_decision(ua, w) for w in git_workers)}
        if not pending - {ua["id"] for ua in task.get("user_actions", [])}:
            errors.append(f"task {task['id']}: push_consent.message may be set only while resolving a pending push decision")
    return errors


WAITING_START = {"en": "Waiting task {task_id} can start now: send any message to the supervisor to start it.",
                 "ja": "待機中のタスク {task_id} を開始できます: supervisor に何かメッセージを送ると開始します。"}


COMPLETION_ASK = {"en": "The work is done: check the grounds in 完了報告 and the results, then set this note to done / user",
                  "ja": "作業が完了しました。完了報告の根拠と結果を確認して done / user にしてください"}
# The completion ask of a batch confirmation task (references/queues-batches-prs.md 6.16); {ids} are the batch members it covers.
BATCH_CONFIRM_ASK = {"en": "Check the results of {ids} in 完了報告, then set this note to done / user: those tasks become done / user with it",
                     "ja": "{ids} の成果を完了報告で確認して done / user にしてください。これらのタスクもまとめて done / user になります"}


def note_lang(text):
    """ja when the text has Japanese characters, otherwise en: the language of the user actions of a note (section 5)."""
    return "ja" if re.search(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]", text or "") else "en"


def waiting_start_description(task_id, lang="en"):
    return WAITING_START[lang].format(task_id=task_id)


def _is_waiting_start(ua, task_id):
    return ua.get("detector") == "start_possible" or ua.get("description") in {
        waiting_start_description(task_id, lang) for lang in WAITING_START}


def _drop_waiting_start_actions(state):
    # Earlier versions asked the user for a message when a waiting task could start; every turn starts it now.
    for task in state["tasks"]:
        task["user_actions"] = [ua for ua in task.get("user_actions", []) if not _is_waiting_start(ua, task["id"])]


def _sync_completion_actions(state, now):
    # Completion is the user's to confirm: a task whose work is finished keeps an automatic completion ask
    # (auto=task_done), which makes it needs_user (the note in progress / user) until the user confirms it (confirmed)
    # or more work starts. A task owns its note, so one open ask per task is one per note: extra asks (left by an
    # older version, see _restore_displaced_meta) are acked.
    next_num = _next_ua_number(state)
    workers_by_id = {w["id"]: w for w in state["workers"]}
    for task in state["tasks"]:
        actions = task.setdefault("user_actions", [])
        rest = [ua for ua in actions if ua.get("detector") != "task_done"]
        asks = [ua for ua in actions if ua.get("detector") == "task_done"]
        finished = (not task.get("cancel") and not task.get("confirmed")
                    and derive_status(dict(task, user_actions=rest), workers_by_id) == "done")
        if not finished:
            task["user_actions"] = rest
        elif len(asks) > 1:
            task["user_actions"] = [ua for ua in actions if ua not in asks[1:]]
        elif not asks:
            lang = note_lang(task.get("request"))
            desc = BATCH_CONFIRM_ASK[lang].format(ids=", ".join(task["confirms"])) if task.get("confirms") else COMPLETION_ASK[lang]
            actions.append({"id": f"UA-{next_num:04d}", "description": desc,
                            "since": now, "detector": "task_done"})
            next_num += 1


def _end_external_waits(current, state):
    """A user action added while a task waits for someone else is the user's turn: it ends the recorded wait. The
    completion ask and an action that ends with a PR do not."""
    before = {t["id"]: t for t in current["tasks"]}
    for task in state["tasks"]:
        old = before.get(task["id"], {})
        if not task.get("external_wait") or old.get("external_wait") != task["external_wait"]:
            continue
        known = {ua["id"] for ua in old.get("user_actions", [])}
        if any(ua["id"] not in known and ua.get("detector") not in ("task_done", "pr_closed") for ua in task.get("user_actions", [])):
            del task["external_wait"]


def _record_restarts(current, state, now):
    """`manager.restarts` is written only here: the automatic starts (a resume, a replacement's session) in a row."""
    before = {p["id"]: p.get("manager") or {} for p in _projects(current)}
    for p in _projects(state):
        m, old = p["manager"], before.get(p["id"], {})
        resumed = m.get("resumed_at") and m["resumed_at"] != old.get("resumed_at")
        replaced = m.get("session_id") and m["session_id"] != old.get("session_id") and m.get("previous_session_ids")
        restarts = list(old.get("restarts", []))
        if resumed or replaced:
            restarts = _restart_row(old, _parse_time(now)) + [now]
        m.pop("restarts", None)
        if restarts:
            m["restarts"] = restarts


def next_state(current, candidate, now):
    """Return the state to write for `candidate`, or raise StateError."""
    if not isinstance(candidate, dict) or candidate.get("rev") != current.get("rev"):
        raise StateError(f"candidate rev {candidate.get('rev') if isinstance(candidate, dict) else None!r} does not match current rev {current.get('rev')!r}")
    state = copy.deepcopy(candidate)
    if isinstance(state.get("supervisor"), dict):
        # The Artifact dashboard was removed; a state.json from an older version still carries its record.
        state["supervisor"].pop("dashboard", None)
    relief = _quarantine_relief(current, state)
    errors = validate(state, relief)
    if errors:
        raise StateError(errors)
    errors = (_deletion_errors(current, state) + _transition_errors(current, state) + _consent_request_errors(current, state)
              + _consent_message_errors(current, state) + _after_change_errors(current, state))
    if errors:
        raise StateError(errors)

    _drop_waiting_start_actions(state)
    _sync_completion_actions(state, now)
    _end_external_waits(current, state)
    _record_restarts(current, state, now)
    errors = _batch_review_errors(current, state)
    if errors:
        raise StateError(errors)
    workers_by_id = {w["id"]: w for w in state["workers"]}
    for task in state["tasks"]:
        task["status"] = derive_status(task, workers_by_id)

    done = [t for t in state["tasks"] if t["status"] == "done"]
    done_ids = {t["id"] for t in done}
    old_stubs = {s["id"]: s for s in state["history"]}
    projects_by_id = {p["id"]: p for p in _projects(state)}
    stubs = []
    for t in done:
        # A revived task replaces its old stub; keeping the order makes the last group the newest generation.
        artifacts = old_stubs.get(t["id"], {}).get("artifacts", []) + t.get("artifacts", [])
        stub = {"id": t["id"], "title": t.get("title"), "request": t.get("request"), "artifacts": artifacts, "archived_at": now}
        branches = (old_stubs.get(t["id"], {}).get("branches") or []) + (t.get("branches") or [])
        if branches:
            stub["branches"] = branches
        no_result = old_stubs.get(t["id"], {}).get("no_result", []) + t.get("no_result", [])
        if no_result:
            stub["no_result"] = no_result
        findings = old_stubs.get(t["id"], {}).get("findings", []) + t.get("findings", [])
        if findings:
            stub["findings"] = findings
        if t.get("investigation"):
            stub["investigation"] = True
        if t.get("cancel"):
            stub.update(cancelled=True, reason=t["cancel"]["reason"])
        project = projects_by_id.get(t.get("project_id"))
        if project is not None:
            stub["project"] = {"id": project["id"], "name": project["name"]}
        for key in ("proposal", "redos", "uid", "last_artifact_number", "after"):
            if t.get(key):
                stub[key] = t[key]
        stubs.append(stub)
    state["history"] = (list(reversed(stubs)) + [s for s in state["history"] if s["id"] not in done_ids])[:HISTORY_KEEP]
    state["tasks"] = [t for t in state["tasks"] if t["id"] not in done_ids]
    state["workers"] = [w for w in state["workers"] if w["task_id"] not in done_ids]
    if "projects" in state:
        # The P-id stays used through last_project_number, so dropping a finished project never frees it.
        referenced = {t.get("project_id") for t in state["tasks"]}
        state["projects"] = [p for p in state["projects"]
                             if not (p.get("close") and _finished(p["manager"]) and p["id"] not in referenced)]
        _auto_close_projects(state, referenced, now)
        # Re-check what commit itself changed: waiting-start actions and automatic closes.
        errors = validate(state, relief)
        if errors:
            raise StateError(errors)

    state["rev"] = current["rev"] + 1
    state["updated_at"] = now
    return state


def _quarantine_relief(current, candidate):
    """What validate skips for quarantined tasks: the delivery check of workers already intended terminated in current,
    and the url check of follow-up user actions current already has. New terminations are checked in full."""
    ids = {t["id"] for t in candidate.get("tasks", []) if t.get("artifacts_quarantine")}
    workers = {w["id"] for w in current.get("workers", []) if w.get("task_id") in ids and w.get("intended_state") == "terminated"}
    actions = {ua.get("id") for t in current.get("tasks", []) if t.get("id") in ids
               for ua in t.get("user_actions", []) if ua.get("follow_up") is not None}
    return {"workers": workers, "user_actions": actions}


def _auto_close_projects(state, referenced, now):
    """A project the user confirmed as done closes once no live task belongs to it (D-8)."""
    for p in state["projects"]:
        if p.get("confirmed") and not p.get("close") and p["id"] not in referenced:
            p["close"] = {"at": now, "reason": AUTO_CLOSE_REASON}
            p["manager"]["intended_state"] = "terminated"
            p["user_actions"] = [ua for ua in p.get("user_actions", []) if ua.get("detector") != "children_closed"]


def _digest_follow_up(ua):
    fu = ua.get("follow_up")
    if not isinstance(fu, dict):
        return ""
    url = fu.get("url")
    tail = f" {url}" if url and url not in (ua.get("description") or "") else ""
    return f" [follow-up {fu.get('rule')} {fu.get('close_on')}]{tail}"


def digest(state, state_path, limit=DIGEST_LIMIT, reference=None, prefix=""):
    """prefix: the name_prefix of the hc terminal names shown for herdr sessions; None leaves them out."""
    sup = state.get("supervisor", {})
    workers_by_id = {w.get("id"): w for w in state.get("workers", [])}
    rules = os.path.join(os.path.dirname(os.path.abspath(state_path)), CORE_RULES)
    lines = [
        f"[session-supervisor] state rev {state.get('rev')} (updated {state.get('updated_at')})",
        "Before acting: use the session-supervisor skill, run its capability check, then reconcile workers with the live session list.",
        f"state: {state_path}",
    ]
    if prefix is None:
        lines.append("warning: the ## Locations of CLAUDE.md is unreadable; hc terminal names are left out")
    if reference:
        lines.append(f"reference: {reference} " + ("(read it at session start; you may append what you learn)" if os.path.exists(reference)
                                                   else "(missing: create it when there is something to record)"))
    lines += [
        f"supervisor session_ids: {', '.join(sup.get('session_ids', [])) or '(none)'}",
        f"termination_consent: {'recorded' if sup.get('termination_consent') else 'missing (ask the user once)'}",
        *([f"core rules: {rules} (read it unless it is in your system prompt)"] if os.path.exists(rules) else []),
        f"history tasks: {len(state.get('history', []))}",
        "user actions:",
    ]
    projects = [p for p in _projects(state) if isinstance(p, dict)]
    actions = [f"- {p.get('id')} {ua.get('id')}: {ua.get('description')}" for p in projects for ua in p.get("user_actions", [])]
    actions += [f"- {t.get('id')} {ua.get('id')}: {ua.get('description')}{_digest_follow_up(ua)}"
                for t in state.get("tasks", []) for ua in t.get("user_actions", [])]
    lines += actions or ["- (none)"]
    holds = [f"- {o.get('id')} note {o.get('uid')} ({o.get('note')}): status/assignee outside the transition table; "
             "ask the user to set listed values" for o in projects + state.get("tasks", [])
             if isinstance(o, dict) and (o.get("user_hold") or {}).get("reason") == "invalid"]
    if holds:
        lines += ["notes on hold (invalid values):"] + holds
    if projects:
        lines.append("projects:")
        for p in projects:
            m = p.get("manager") or {}
            pid = p.get("id")
            mine = [t for t in state.get("tasks", []) if t.get("project_id") == pid]
            reviews = [(w.get("review") or {}).get("id") for w in state.get("workers", [])
                       if any(w.get("task_id") == t.get("id") for t in mine) and (w.get("review") or {}).get("state") == "requested"]
            closed = " | closed" if p.get("close") else ""
            terminal = f" | terminal {prefix}{manager_handle(p)}" if prefix is not None and m.get("runtime") == "herdr" else ""
            lines.append(f"- {pid} {p.get('name')} | manager {m.get('session_id')} {m.get('observed_state')} | doc {p.get('context_doc_url')}"
                         f" | open reviews: {', '.join(reviews) or '(none)'} | tasks: {', '.join(t.get('id') for t in mine) or '(none)'}{closed}{terminal}")
    lines.append("tasks:")
    task_lines = []
    for t in state.get("tasks", []):
        ws = "; ".join(
            f"{wid} {workers_by_id.get(wid, {}).get('observed_state')}"
            + (f" terminal {prefix}{workers_by_id[wid]['handle']}" if prefix is not None and workers_by_id.get(wid, {}).get("handle")
               and workers_by_id[wid].get("runtime") != "cloud" else "")
            for wid in t.get("worker_ids", [])
        )
        project = f"[{t['project_id']}] " if t.get("project_id") else ""
        after = f" | after {t['after']}" if t.get("after") else ""
        after += f" | batch {t['batch']}" if t.get("batch") else ""
        after += f" | confirms {', '.join(t['confirms'])}" if t.get("confirms") else ""
        after += f" | external wait: {t['external_wait'].get('for')}" if isinstance(t.get("external_wait"), dict) else ""
        task_lines.append(f"- {project}{t.get('id')} [{t.get('status')}] {t.get('title')} | next: {t.get('next_action')}{after} | workers: {ws}")
    lines += task_lines or ["- (none)"]
    text = "\n".join(lines)
    if len(text) <= limit:
        return text
    ids, kept = [t.get("id") for t in state.get("tasks", [])], len(lines)
    while kept and len(text) > limit:
        kept -= 1
        omitted = ids[max(len(ids) - (len(lines) - kept), 0):]
        names = ", ".join(omitted[:DIGEST_OMITTED_IDS]) + (", ..." if len(omitted) > DIGEST_OMITTED_IDS else "")
        text = "\n".join(lines[:kept] + [f"... (truncated{f'; tasks not shown: {names}' if names else ''}; read {state_path})"])
    return text


def parse_report(text, expect_task=None, expect_worker=None, allow_awaiting_manager=False):
    blocks = REPORT_RE.findall(text)
    if not blocks:
        return {"ok": False, "error": "no supervisor-report block found"}
    try:
        report = json.loads(blocks[-1])
    except json.JSONDecodeError as e:
        return {"ok": False, "error": f"invalid JSON in supervisor-report block: {e}"}
    if not isinstance(report, dict):
        return {"ok": False, "error": "supervisor-report must be a JSON object"}
    missing = [f for f in REPORT_FIELDS if f not in report]
    if missing:
        return {"ok": False, "error": f"missing fields: {missing}"}
    if (not isinstance(report["status"], str) or report["status"] not in REPORT_STATUSES
            or (report["status"] == "awaiting_manager" and not allow_awaiting_manager)):
        return {"ok": False, "error": f"invalid status {report['status']!r}"}
    for key in ("task_id", "worker_id", "summary", "next_action"):
        if not isinstance(report[key], str):
            return {"ok": False, "error": f"{key} must be a string"}
    if not isinstance(report["blockers"], list) or not all(isinstance(b, str) for b in report["blockers"]):
        return {"ok": False, "error": "blockers must be a list of strings"}
    artifacts = report["artifacts"]
    if not isinstance(artifacts, dict):
        return {"ok": False, "error": "artifacts must be an object"}
    for key in REPORT_ARTIFACT_KEYS:
        if not isinstance(artifacts.get(key, ""), str):
            return {"ok": False, "error": f"artifacts.{key} must be a string"}
    files = artifacts.get("files", [])
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        return {"ok": False, "error": "artifacts.files must be a list of strings"}
    docs = artifacts.get("docs", [])
    if not isinstance(docs, list) or not all(_is_http_url(d) for d in docs):
        return {"ok": False, "error": "artifacts.docs must be a list of http(s) urls"}
    if report["status"] in ("needs_input", "blocked", "awaiting_manager") and not report["blockers"]:
        return {"ok": False, "error": f"status {report['status']} requires at least one blocker"}
    answered = report.get("answered", [])
    if not isinstance(answered, list) or not all(
            isinstance(a, dict) and all(isinstance(a.get(k), str) and a[k].strip() for k in ("question", "answer")) for a in answered):
        return {"ok": False, "error": "answered must be a list of {question, answer} with non-empty strings"}
    figures = report.get("figures", [])
    if not isinstance(figures, list) or not all(isinstance(f, str) and os.path.isabs(f) for f in figures):
        return {"ok": False, "error": "figures must be a list of absolute paths"}
    if not isinstance(report.get("result", ""), str):
        return {"ok": False, "error": "result must be a string"}
    explainers = report.get("explainers", [])
    if not isinstance(explainers, list) or not all(isinstance(f, str) and os.path.isabs(f) for f in explainers):
        return {"ok": False, "error": "explainers must be a list of absolute paths"}
    done_sts = report.get("subtasks_done", [])
    if not isinstance(done_sts, list) or not all(isinstance(i, str) and ST_ID_RE.match(i) for i in done_sts):
        return {"ok": False, "error": "subtasks_done must be a list of ST-NNNN ids"}
    plan = report.get("subtasks_plan", [])
    if not isinstance(plan, list) or not all(
            isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"].strip() and "\n" not in p["text"]
            and isinstance(p.get("done", False), bool) for p in plan):
        return {"ok": False, "error": "subtasks_plan must be a list of {text, done?} with one-line texts"}
    criteria = report.get("criteria", [])
    if not isinstance(criteria, list) or not all(isinstance(c, dict) for c in criteria):
        return {"ok": False, "error": "criteria must be a list of {text, result, evidence}"}
    if expect_task is not None and report["task_id"] != expect_task:
        return {"ok": False, "error": f"task_id {report['task_id']!r} does not match {expect_task!r}"}
    if expect_worker is not None and report["worker_id"] != expect_worker:
        return {"ok": False, "error": f"worker_id {report['worker_id']!r} does not match {expect_worker!r}"}
    return {"ok": True, "report": report}


# A code span of one line, or the start of an HTML comment outside of one.
_CODE_SPAN_OR_COMMENT_RE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|<!--")


def _strip_ignored(lines):
    """Blank out fenced blocks and HTML comments, keeping line numbers. `<!--` in a code span opens no comment. A
    comment opened on a quoted (`>`) line ends with that line, as an HTML block ends with its block quote: quoted
    outside text cannot hide the headings after it."""
    out, fence, in_comment = [], None, False
    for line in lines:
        if fence is None and not in_comment:
            m = re.match(r"^\s*(`{3,}|~{3,})", line)
            if m:
                fence = m.group(1)
                out.append("")
                continue
        elif fence is not None:
            if line.strip().startswith(fence) and not line.strip()[len(fence):].strip():
                fence = None
            out.append("")
            continue
        kept, rest = "", line
        while rest:
            if in_comment:
                end = rest.find("-->")
                if end < 0:
                    rest = ""
                else:
                    rest, in_comment = rest[end + 3:], False
            else:
                m = _CODE_SPAN_OR_COMMENT_RE.search(rest)
                if not m:
                    kept, rest = kept + rest, ""
                elif m.group(1):
                    kept, rest = kept + rest[:m.end()], rest[m.end():]
                else:
                    kept, rest, in_comment = kept + rest[:m.start()], rest[m.end():], True
        if in_comment and line.lstrip().startswith(">"):
            in_comment = False
        out.append(kept)
    return out


def _follow_up_value_problem(key, value):
    if key == "on" and value not in FOLLOW_UP_ON:
        return f"on must be one of {list(FOLLOW_UP_ON)}, got {value!r}"
    if key == "close_on" and value not in FOLLOW_UP_CLOSE_ON:
        return f"close_on must be one of {list(FOLLOW_UP_CLOSE_ON)}, got {value!r}"
    if key == "text":
        if not value:
            return "text must not be empty"
        if len(value) > FOLLOW_UP_TEXT_MAX:
            return f"text must be at most {FOLLOW_UP_TEXT_MAX} characters"
        unknown = [p for p in re.findall(r"\{[^{}]*\}", value) if p not in FOLLOW_UP_PLACEHOLDERS]
        if unknown:
            return f"text may use only {{label}} and {{url}}, got {unknown}"
    return None


def parse_follow_ups(text):
    """Parse the `## Follow-ups` section of CLAUDE.md. Returns (rules, errors); errors read `CLAUDE.md:<line>: <message>`.
    Any error makes the rule list empty."""
    lines = _strip_ignored(text.splitlines())
    heads = [i for i, line in enumerate(lines) if line.rstrip() == FOLLOW_UP_HEADING]
    if not heads:
        return [], []
    if len(heads) > 1:
        return [], [f"CLAUDE.md:{i + 1}: duplicate '{FOLLOW_UP_HEADING}' heading" for i in heads[1:]]
    errors, rules, current, seen = [], [], None, set()

    def err(n, message):
        errors.append(f"CLAUDE.md:{n}: {message}")

    def finish(rule):
        if rule is None or rule.get("_skip"):
            return
        for key in FOLLOW_UP_KEYS:
            if key not in rule["lines"]:
                err(rule["line"], f"rule {rule['id']!r} is missing '{key}'")
        rules.append({"id": rule["id"], **{k: rule.get(k) for k in FOLLOW_UP_KEYS}})

    for i in range(heads[0] + 1, len(lines)):
        n, line = i + 1, lines[i].rstrip()
        if re.match(r"^#{1,2} ", line):
            break
        if not line.strip():
            continue
        if line.startswith("### "):
            finish(current)
            rid = line[4:].strip()
            current = {"id": rid, "line": n, "lines": {}}
            if not FOLLOW_UP_RULE_RE.match(rid):
                err(n, f"invalid rule id {rid!r} (use lowercase letters, digits and '-', up to 32 characters)")
            elif rid in seen:
                err(n, f"duplicate rule id {rid!r}")
            seen.add(rid)
            continue
        if current is None:
            err(n, f"the first entry under '{FOLLOW_UP_HEADING}' must be a '### <rule-id>' heading")
            current = {"_skip": True}
            continue
        if current.get("_skip"):
            continue
        m = re.match(r"^- ([a-z_]+):(.*)$", line)
        if not m:
            err(n, f"expected '- <key>: <value>', got {line.strip()!r}")
            continue
        key, value = m.group(1), m.group(2).strip()
        if key not in FOLLOW_UP_KEYS:
            err(n, f"unknown key {key!r}")
            continue
        if key in current["lines"]:
            err(n, f"duplicate key {key!r}")
            continue
        current["lines"][key] = n
        problem = _follow_up_value_problem(key, value)
        if problem:
            err(n, problem)
        current[key] = value
    finish(current)
    if errors:
        return [], errors
    return rules, []


def parse_merge_ready(text):
    """Parse the `## Merge-ready` section of CLAUDE.md: ({repo: {review, ci}}, errors). repo is `owner/name` in lower
    case or `*`; a key a heading leaves out keeps MERGE_READY_DEFAULT. Any error makes the result empty."""
    lines = _strip_ignored(text.splitlines())
    heads = [i for i, line in enumerate(lines) if line.rstrip() == MERGE_READY_HEADING]
    if not heads:
        return {}, []
    if len(heads) > 1:
        return {}, [f"CLAUDE.md:{i + 1}: duplicate '{MERGE_READY_HEADING}' heading" for i in heads[1:]]
    rules, errors, repo = {}, [], None
    for i in range(heads[0] + 1, len(lines)):
        n, line = i + 1, lines[i].rstrip()
        if re.match(r"^#{1,2} ", line):
            break
        if not line.strip():
            continue
        if line.startswith("### "):
            repo = line[4:].strip().lower()
            if repo != "*" and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                errors.append(f"CLAUDE.md:{n}: expected '### <owner>/<repo>' or '### *', got {line.strip()!r}")
            elif repo in rules:
                errors.append(f"CLAUDE.md:{n}: duplicate repository {repo!r}")
            rules[repo] = dict(MERGE_READY_DEFAULT)
            continue
        m = re.match(r"^- ([a-z_]+):(.*)$", line)
        if repo is None or not m:
            errors.append(f"CLAUDE.md:{n}: expected a '### <owner>/<repo>' heading and '- <key>: <value>' lines, "
                          f"got {line.strip()!r}")
            continue
        key, value = m.group(1), m.group(2).strip()
        if key not in MERGE_READY_VALUES:
            errors.append(f"CLAUDE.md:{n}: unknown key {key!r} (use {list(MERGE_READY_VALUES)})")
        elif value not in MERGE_READY_VALUES[key]:
            errors.append(f"CLAUDE.md:{n}: {key} must be one of {list(MERGE_READY_VALUES[key])}, got {value!r}")
        else:
            rules[repo][key] = value
    return ({}, errors) if errors else (rules, [])


def merge_ready_rule(rules, url):
    """The merge-ready rule of the PR's repository: its own heading, else `*`, else MERGE_READY_DEFAULT."""
    m = PR_URL_RE.match(url)
    repo = f"{m.group(1)}/{m.group(2)}".lower() if m else None
    return rules.get(repo) or rules.get("*") or MERGE_READY_DEFAULT


def _is_status_context(check):
    return check.get("__typename") == "StatusContext" or "context" in check


def _check_failed(check):
    if _is_status_context(check):
        return check.get("state") in ("FAILURE", "ERROR")
    return check.get("conclusion") in ("FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE")


def _check_pending(check):
    if _is_status_context(check):
        return check.get("state") in ("PENDING", "EXPECTED")
    return check.get("status") != "COMPLETED"


def pr_status(pr, rule):
    """The status of a pr row from a PR of fetch_prs."""
    state = (pr.get("state") or "").lower()
    if state == "open" and pr.get("isDraft"):
        state = "draft"
    review = (pr.get("reviewDecision") or "none").lower()
    checks = pr.get("statusCheckRollup") or []
    ci = ("failure" if any(map(_check_failed, checks)) else "pending" if any(map(_check_pending, checks))
          else "success" if checks else "none")
    ready = (state == "open" and pr.get("mergeable") != "CONFLICTING"
             and {"approved": review == "approved", "required": review in ("approved", "none"), "any": True}[rule["review"]]
             and (rule["ci"] == "any" or ci in ("success", "none")))
    return {"state": state, "review": review, "ci": ci, "ready": ready}


def _section_heads(lines, heading):
    return [i for i, line in enumerate(lines) if line.rstrip() == heading]


def _section_end(lines, head):
    return next((i for i in range(head + 1, len(lines)) if re.match(r"^#{1,2} ", lines[i].rstrip())), len(lines))


def _vault_relative(value):
    """Whether value is a path relative to the vault without '..' (nor '.', an empty part, or a leading / or ~)."""
    return bool(value) and not value.startswith(("/", "~")) and all(p not in ("", ".", "..") for p in value.split("/"))


def parse_locations(text):
    """Parse the `## Locations` section of CLAUDE.md. Returns (values, errors); a missing key is absent from values."""
    lines = _strip_ignored(text.splitlines())
    heads = _section_heads(lines, LOCATIONS_HEADING)
    if not heads:
        return {}, []
    if len(heads) > 1:
        return {}, [f"CLAUDE.md:{i + 1}: duplicate '{LOCATIONS_HEADING}' heading" for i in heads[1:]]
    values, errors = {}, []
    for i in range(heads[0] + 1, _section_end(lines, heads[0])):
        m = re.match(r"^- ([A-Za-z_]+):(.*)$", lines[i].rstrip())
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key not in LOCATION_KEYS + VAULT_REL_KEYS + HERDR_NAME_KEYS + ("vault", "reference", ADVISOR_KEY):
            errors.append(f"CLAUDE.md:{i + 1}: unknown key {key!r} "
                          f"(use {list(LOCATION_KEYS + ('vault', 'reference') + VAULT_REL_KEYS + HERDR_NAME_KEYS + (ADVISOR_KEY,))})")
        elif key in values:
            errors.append(f"CLAUDE.md:{i + 1}: duplicate key {key!r}")
        elif key == "name_prefix":
            if NAME_PREFIX_RE.match(value):
                values[key] = value
            else:
                errors.append(f"CLAUDE.md:{i + 1}: name_prefix must be 2-24 characters of a-z 0-9 - _, start with a letter "
                              f"or digit, and end in - or _, got {value!r}")
        elif key == "herdr_space":
            if value:
                values[key] = value
            else:
                errors.append(f"CLAUDE.md:{i + 1}: herdr_space must not be empty")
        elif key in VAULT_REL_KEYS:
            if not _vault_relative(value) or (key == "dashboard") != value.endswith(".md"):
                errors.append(f"CLAUDE.md:{i + 1}: {key} must be a path relative to the vault without '..'"
                              f"{' ending in .md' if key == 'dashboard' else ''}, got {value!r}")
            else:
                values[key] = value
        elif not (os.path.isabs(value) or value == "~" or value.startswith("~/")):
            errors.append(f"CLAUDE.md:{i + 1}: {key} must be an absolute path or start with ~, got {value!r}")
        else:
            values[key] = value
    templates, root = values.get("templates", TEMPLATES_DIR), values.get("root")
    if root and (root == templates or root.startswith(templates + "/")):
        errors.append(f"CLAUDE.md: root {root!r} must not be the template folder {templates!r} or inside it")
    return ({}, errors) if errors else (values, [])


def name_prefix(text):
    """The name_prefix of the `## Locations` of CLAUDE.md text ("" without it). Raises StateError when it is invalid."""
    values, errors = parse_locations(text)
    if errors:
        raise StateError(errors)
    return values.get("name_prefix", "")


def _claude_md_text(path):
    return Path(path).read_text(encoding="utf-8") if os.path.exists(path) else ""


def dir_name_prefix(supervisor_dir):
    claude_md = os.path.join(supervisor_dir, "CLAUDE.md")
    return name_prefix(_claude_md_text(claude_md))


def own_terminals(terminals, prefix):
    """`hc ls` terminals as this supervisor sees them: its own names without the prefix, and no name for a terminal
    named like a managed one without the prefix (another supervisor's). Other terminals keep their names."""
    if not prefix:
        return terminals
    out = []
    for t in terminals:
        name = t.get("name") or ""
        if name.startswith(prefix):
            t = dict(t, name=name[len(prefix):])
        elif MANAGED_NAME_RE.match(name):
            t = dict(t, name=None)
        out.append(t)
    return out


def default_locations(supervisor_dir):
    sup = os.path.normpath(supervisor_dir)
    return {"clone_root": "~/src", "work_root": os.path.join(os.path.dirname(sup), os.path.basename(sup) + "-work"),
            "worktree_root": "~/.claude-worktrees"}


def add_missing_locations(text, supervisor_dir):
    """Return CLAUDE.md text with each missing `## Locations` key added at its default. Existing values are kept."""
    values, errors = parse_locations(text)
    if errors:
        raise StateError(errors)
    defaults = default_locations(supervisor_dir)
    missing = [f"- {key}: {defaults[key]}\n" for key in LOCATION_KEYS if key not in values]
    return _add_section_lines(text, LOCATIONS_HEADING, LOCATIONS_NOTE, missing)


def parse_herdr(text):
    """Parse the `## Herdr` section of CLAUDE.md. Returns (values, errors); max_workers is an int, worker_path a string."""
    lines = _strip_ignored(text.splitlines())
    heads = _section_heads(lines, HERDR_HEADING)
    if not heads:
        return {}, []
    if len(heads) > 1:
        return {}, [f"CLAUDE.md:{i + 1}: duplicate '{HERDR_HEADING}' heading" for i in heads[1:]]
    values, errors = {}, []
    for i in range(heads[0] + 1, _section_end(lines, heads[0])):
        m = re.match(r"^- ([A-Za-z_]+):(.*)$", lines[i].rstrip())
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key not in HERDR_KEYS:
            errors.append(f"CLAUDE.md:{i + 1}: unknown key {key!r} (use {list(HERDR_KEYS)})")
        elif key in values:
            errors.append(f"CLAUDE.md:{i + 1}: duplicate key {key!r}")
        elif key == "max_workers" and not re.match(r"^[1-9]\d*$", value):
            errors.append(f"CLAUDE.md:{i + 1}: max_workers must be a positive integer, got {value!r}")
        elif key == "worker_path" and not value:
            errors.append(f"CLAUDE.md:{i + 1}: worker_path must not be empty")
        else:
            values[key] = int(value) if key == "max_workers" else value
    return ({}, errors) if errors else (values, [])


def parse_cloud(text):
    """Parse the `## Cloud` section of CLAUDE.md (references/cloud-workers.md). Returns (values, errors)."""
    lines = _strip_ignored(text.splitlines())
    heads = _section_heads(lines, CLOUD_HEADING)
    if not heads:
        return {}, []
    if len(heads) > 1:
        return {}, [f"CLAUDE.md:{i + 1}: duplicate '{CLOUD_HEADING}' heading" for i in heads[1:]]
    values, errors = {}, []
    for i in range(heads[0] + 1, _section_end(lines, heads[0])):
        m = re.match(r"^- ([A-Za-z_]+):(.*)$", lines[i].rstrip())
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key not in CLOUD_KEYS:
            errors.append(f"CLAUDE.md:{i + 1}: unknown key {key!r} (use {list(CLOUD_KEYS)})")
        elif key in values:
            errors.append(f"CLAUDE.md:{i + 1}: duplicate key {key!r}")
        elif key == "default_runtime" and value not in WORKER_RUNTIMES:
            errors.append(f"CLAUDE.md:{i + 1}: default_runtime must be one of {list(WORKER_RUNTIMES)}, got {value!r}")
        elif key == "mailbox" and not MAILBOX_RE.match(value):
            errors.append(f"CLAUDE.md:{i + 1}: mailbox must be an artifact URL https://claude.ai/artifact/<id>, got {value!r}")
        else:
            values[key] = value
    return ({}, errors) if errors else (values, [])


def _github_origin(cwd):
    """Whether the git repository at cwd has its origin on github.com."""
    proc = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True)
    return proc.returncode == 0 and "github.com" in proc.stdout


def worker_runtime(state, notes, task_id, cloud, cwd=None, github=_github_origin):
    """{runtime, source} of a new worker of task_id: the `worker_runtime` property of the task note, else of its project
    note, else `default_runtime` of `## Cloud`, else local. notes maps uid to note text. With cwd, a cloud answer
    becomes local unless cwd is a git repository on github.com (cloud sessions clone from GitHub)."""
    task = next((t for t in state.get("tasks", []) if t.get("id") == task_id), None)
    if task is None:
        raise StateError(f"{task_id} is not a live task")
    project = next((p for p in _projects(state) if p.get("id") == task.get("project_id")), None)
    runtime, source = "local", "default"
    for item, name in ((task, "task"), (project, "project")):
        value = parse_frontmatter(notes.get((item or {}).get("uid"), ""))[0].get(WORKER_RUNTIME_PROP)
        if value is not None:
            if value not in WORKER_RUNTIMES:
                raise StateError(f"{WORKER_RUNTIME_PROP} of the {name} note of {task_id} must be one of "
                                 f"{list(WORKER_RUNTIMES)}, got {value!r}")
            runtime, source = value, name
            break
    else:
        if cloud.get("default_runtime"):
            runtime, source = cloud["default_runtime"], "supervisor"
    if runtime == "cloud" and cwd is not None and not github(cwd):
        return {"runtime": "local", "source": source, "reason": f"{cwd} is not a git repository with its origin on github.com"}
    return {"runtime": runtime, "source": source}


def default_herdr(env_path, shims_dir):
    """Defaults for `## Herdr`. worker_path is set only when mise shims exist and are missing from the given PATH."""
    defaults = {"max_workers": DEFAULT_MAX_WORKERS}
    if shims_dir and shims_dir not in (env_path or "").split(os.pathsep):
        defaults["worker_path"] = os.pathsep.join(p for p in (shims_dir, env_path) if p)
    return defaults


def add_missing_herdr(text, env_path, shims_dir):
    """Return CLAUDE.md text with each missing `## Herdr` key added at its default. Existing values are kept."""
    values, errors = parse_herdr(text)
    if errors:
        raise StateError(errors)
    defaults = default_herdr(env_path, shims_dir)
    missing = [f"- {key}: {defaults[key]}\n" for key in HERDR_KEYS if key in defaults and key not in values]
    return _add_section_lines(text, HERDR_HEADING, HERDR_NOTE, missing)


def _add_section_lines(text, heading, note, missing):
    if not missing:
        return text
    heads = _section_heads(_strip_ignored(text.splitlines()), heading)
    if not heads:
        section = f"{heading}\n\n{note}\n\n" + "".join(missing)
        return text.rstrip("\n") + "\n\n" + section if text.strip() else section
    lines = text.splitlines(keepends=True)
    end = _section_end(_strip_ignored(text.splitlines()), heads[0])
    last = max(i for i in range(heads[0], end) if lines[i].strip())
    if not lines[last].endswith("\n"):
        lines[last] += "\n"
    return "".join(lines[:last + 1] + missing + lines[last + 1:])


def clone_url_parts(url):
    """(host, owner, repo) of an https or scp-style ssh clone url whose parts are plain names, else None."""
    for pattern in CLONE_URL_RES:
        m = pattern.match(url)
        if m and all(CLONE_PART_RE.match(part) for part in m.groups()):
            return m.groups()
    return None


def _fm_scalar(raw):
    """(value, error) of one frontmatter value. Unquoted scalars other than null and booleans stay strings."""
    if raw is None or raw in ("", "null", "Null", "NULL", "~"):
        return None, None
    if raw in ("true", "false"):
        return raw == "true", None
    if raw[0] == '"':
        try:
            return json.loads(raw), None
        except ValueError:
            return None, f"invalid quoted value {raw!r}"
    if raw[0] == "'":
        if len(raw) < 2 or raw[-1] != "'":
            return None, f"invalid quoted value {raw!r}"
        return raw[1:-1].replace("''", "'"), None
    if raw[0] == "[":
        try:
            value = json.loads(raw)
        except ValueError:
            if raw[-1] != "]" or "[" in raw[1:-1]:
                return None, f"unsupported value {raw!r}"
            parts = [_fm_scalar(p.strip()) for p in raw[1:-1].split(",") if p.strip()]
            errors = [e for _, e in parts if e]
            return (None, errors[0]) if errors else ([v for v, _ in parts], None)
        return (value, None) if isinstance(value, list) else (None, f"unsupported value {raw!r}")
    if raw[0] in "{|>&*!":
        return None, f"unsupported value {raw!r}"
    return raw, None


def _frontmatter(text):
    """Line-oriented frontmatter subset, or None when the text does not start with `---`.
    entries: (key, start, end, value) with end exclusive, so a block list's `  - x` lines belong to its key."""
    # Not splitlines(): it also splits at U+2028, U+0085 and others, which a YAML value may contain.
    lines = re.split(r"(?<=\n)", text)
    if lines[0].rstrip("\r\n") != "---":
        return None
    close = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    if close is None:
        return {"lines": lines, "close": None, "entries": [], "errors": ["frontmatter is not closed"]}
    entries, errors, seen = [], [], set()
    i = 1
    while i < close:
        line = lines[i].rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        m = FM_KEY_RE.match(line)
        if not m:
            errors.append(f"frontmatter line {i + 1}: unsupported {line.strip()!r}")
            i += 1
            continue
        key, raw, j = m.group(1), m.group(2), i + 1
        value, error = _fm_scalar(raw)
        if raw is None or raw == "":
            items = []
            while j < close and (im := FM_ITEM_RE.match(lines[j].rstrip("\r\n"))):
                item, error = _fm_scalar(im.group(1))
                if error:
                    break
                items.append(item)
                j += 1
            if items:
                value = items
        if error:
            errors.append(f"frontmatter line {i + 1}: {error}")
        if key in seen:
            errors.append(f"frontmatter line {i + 1}: duplicate key {key!r}")
        seen.add(key)
        entries.append((key, i, j, value))
        i = j
    return {"lines": lines, "close": close, "entries": entries, "errors": errors}


def parse_frontmatter(text):
    """(props, body, errors) of a note. Any error means the frontmatter is outside the supported subset."""
    fm = _frontmatter(text)
    if fm is None:
        return {}, text, ["missing frontmatter"]
    if fm["close"] is None:
        return {}, text, fm["errors"]
    props = {}
    for key, _, _, value in fm["entries"]:
        props.setdefault(key, value)
    return props, "".join(fm["lines"][fm["close"] + 1:]), fm["errors"]


def _prop_line(key, value):
    if key in NOTE_RAW_KEYS and isinstance(value, str):
        return f"{key}: {value}"
    return f"{key}: {json.dumps(value, ensure_ascii=False, separators=(',', ':'))}"


def set_props(text, changes):
    """Return text with each changed note property rewritten. A property whose value is already equal keeps its bytes;
    a missing one is inserted at its NOTE_KEYS position. Every other line is left byte-identical."""
    unknown = [k for k in changes if k not in NOTE_KEYS]
    if unknown:
        raise StateError(f"unknown note keys {unknown}")
    fm = _frontmatter(text)
    if fm is None or fm["errors"]:
        raise StateError(fm["errors"] if fm else "missing frontmatter")
    lines, close = fm["lines"], fm["close"]
    nl = "\r\n" if lines[0].endswith("\r\n") else "\n"
    spans = {key: (start, end, value) for key, start, end, value in fm["entries"]}
    replace, inserts = {}, []
    for key, value in changes.items():
        line = _prop_line(key, value) + nl
        if key in spans:
            start, end, old = spans[key]
            if old != value:
                replace[start] = (end, line)
            continue
        rank = NOTE_KEYS.index(key)
        before = [spans[k][1] for k in NOTE_KEYS[:rank] if k in spans]
        after = [spans[k][0] for k in NOTE_KEYS[rank + 1:] if k in spans]
        if before:
            pos = max(before)
        elif after:
            pos = min(after)
        else:
            pos = close
            while pos > 1 and not lines[pos - 1].strip():
                pos -= 1
        inserts.append((pos, rank, line))
    out, i = [], 0
    while i < len(lines):
        out += [line for pos, _, line in sorted(inserts) if pos == i]
        if i in replace:
            end, line = replace[i]
            out.append(line)
            i = end
        else:
            out.append(lines[i])
            i += 1
    return "".join(out)


SUPERVISED_TAG = "supervised"
# A project note also carries `task` so that daily notes listing `task` notes show the project, not its tasks.
NOTE_TAGS = {"task": (SUPERVISED_TAG,), "project": (SUPERVISED_TAG, "project", "task")}


def note_kind(props):
    """task / project for a note with the supervised tag, else None (the user's own notes are never picked up)."""
    tags = props.get("tags") if isinstance(props.get("tags"), list) else [props.get("tags")]
    if SUPERVISED_TAG not in tags:
        return None
    return "project" if "project" in tags else "task"


def new_note_text(uid, title, kind, status, assignee, now, request="", parent=None, follows=None, original=None,
                  proposed_by=None, parent_title=None, parent_tags=()):
    """Text of a new task or project note in the create-task format. parent and follows are note uids; parent_title (the
    project's title) becomes the alias of the parent link, as the plugin's project command writes it; parent_tags (the
    project's project_tag) follow the note's own tags, as the plugin's project command adds them. original (the
    chat message the request was written from) follows the request as a folded 依頼の原文 callout. proposed_by is the
    P-id of the project manager whose proposal the note holds."""
    if kind not in ("task", "project"):
        raise StateError(f"note kind must be task or project, got {kind!r}")
    if status not in NOTE_STATUSES or assignee not in ASSIGNEES:
        raise StateError(f"invalid status/assignee {status!r}/{assignee!r}")
    alias = "|" + re.sub(r'[|\]"]', " ", parent_title) if parent_title else ""
    values = {
        "uid": uid, "title": title, "para": "Project", "aliases": [], "created_at": f"{now[:10]} {now[11:19]}",
        "archived_at": None,
        "tags": list(NOTE_TAGS[kind]) + project_tags(list(parent_tags or ())),
        "start_date": None, "due_date": None, "pending_until": None,
        "started_at": None, "completed_at": None, "agent_cost": None, "status": status, "assignee": assignee, "summary": None,
        "parent": f"[[{parent}{alias}]]" if parent else None, "follows": f"[[{follows}]]" if follows else None,
        "proposed_by": proposed_by,
    }
    head = "".join(_prop_line(k, values[k]) + "\n" for k in NOTE_KEYS
                   if k in values and (values[k] is not None or k not in ("parent", "proposed_by", "follows"))
                   and (k != "agent_cost" or kind == "task"))
    content = (request or "").strip("\n")
    if original and original.strip("\n"):
        content = "\n\n".join(c for c in (content, "\n".join([QUOTE_HEAD] + _quote(original.strip("\n")))) if c)
    sections = [f"## {name}\n\n{content}\n" if name == "概要" and content else f"## {name}\n\n" for name in NOTE_SECTIONS
                if name not in ((KN_SECTION,) if kind == "task" else PROJECT_OMITTED_SECTIONS)]
    body = "\n".join(sections[:1] + [PROJECT_TASKS_SECTION] * (kind == "project") + sections[1:])
    return f"---\n{head}---\n{body}"


def parse_sections(body):
    """{title: text} for every `## title` of a note body (first occurrence wins). A section runs to the next H1/H2;
    headings inside fenced blocks and comments do not count."""
    lines = body.split("\n")
    stripped = _strip_ignored(lines)
    sections = {}
    for i, line in enumerate(stripped):
        m = re.match(r"^## (.+)$", line.rstrip())
        if m and m.group(1).strip() not in sections:
            sections[m.group(1).strip()] = "\n".join(lines[i + 1:_section_end(stripped, i)])
    return sections


_LIST_MARK_RE = re.compile(r"(?:(?:[-*+]|\d+[.)]|\[[ xX]\])\s+)+")


def done_criteria(body):
    """The criteria of a `## 完了条件` body: every list item of any level (with its indented continuation lines) and
    every other line, except headings, fenced blocks, comments, and lines without a word."""
    items, in_item = [], False
    for line in _strip_ignored((body or "").split("\n")):
        text = line.strip()
        if not text:
            continue
        mark = _LIST_MARK_RE.match(text)
        if re.match(r"#{1,6}\s", text):
            in_item = False
        elif mark:
            items.append(text[mark.end():])
            in_item = True
        elif in_item and line[0].isspace():
            items[-1] += " " + text
        else:
            items.append(text)
            in_item = False
    return [item for item in items if re.search(r"\w", item)]


def _squeeze(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _criterion_key(text):
    """What two spellings of one criterion share: the list mark, the line breaks, the spaces, and full-width or
    half-width forms do not count."""
    return _squeeze(" ".join(done_criteria(text)) or text)


def criteria_not_in(done_when, text):
    """The done criteria that a completion report does not name. The longest are looked up first and each uses up its
    place, so that a criterion inside the text of another one does not count as named."""
    rest, lacking = _squeeze(text), []
    criteria = done_criteria(done_when)
    for c in sorted(criteria, key=len, reverse=True):
        if _criterion_key(c) in rest:
            rest = rest.replace(_criterion_key(c), "\n", 1)
        else:
            lacking.append(c)
    return [c for c in criteria if c in lacking]


def _push_only(worker):
    """A worker whose current work is only a push: its title is `push <branch>`, the branch possibly shortened
    (references/intake-launch.md 6.2.2)."""
    title, branch = worker.get("title") or "", worker.get("branch") or ""
    if worker.get("delivery") != "push_pr" or not title.startswith("push ") or not branch:
        return False
    head, *tail = re.split(r"…|\.\.\.", title[len("push "):].strip())
    # Without an ellipsis, only a title near the limit of 52 characters can be a cut one.
    if not tail:
        return head == branch or (len(title) >= 40 and branch.startswith(head))
    return bool(head or tail[-1]) and branch.startswith(head.strip()) and branch.endswith(tail[-1].strip())


def _result_settled(task, worker):
    """The worker's latest `done` was verified: it is finished, kept, or in the review of its project manager."""
    review, report = worker.get("review") or {}, worker.get("last_report") or {}
    return (_finished(worker) or worker.get("id") in task.get("kept", [])
            or (review.get("state") in ("requested", "approved") and review.get("message_ref") == report.get("message_ref")))


def criteria_check(done_when, report, task, worker, workers, subtasks=()):
    """Compares `criteria` of a parsed `done` with the note's current `## 完了条件`. None when there is nothing to check:
    another status, a task without done criteria, or a push-only worker. failures: the failed checks. left_out: criteria
    the report omits while another worker or a later subtask of the task can still settle them (no failure yet).
    unmatched: reported criteria that the note does not have (now)."""
    wanted = {_criterion_key(c): c for c in done_criteria(done_when)}
    if report["status"] != "done" or not wanted or _push_only(worker):
        return None
    failures, unmatched, seen = [], [], set()
    for entry in report.get("criteria", []):
        text = entry.get("text")
        key = _criterion_key(text) if isinstance(text, str) else None
        if key not in wanted:
            unmatched.append(text)
            continue
        seen.add(key)
        problem = _criterion_problem(entry)
        if problem:
            failures.append(f"done criterion {problem}: {wanted[key]}")
    others = [w for w in workers if w.get("task_id") == task.get("id") and w.get("id") != worker.get("id")
              and not w.get("replaced_by")]
    # A worker that now only pushes was verified before: its criteria count, and it settles no further one.
    settled = [w for w in others if _push_only(w) or _result_settled(task, w)]
    seen |= {_criterion_key(c["text"]) for w in settled for c in (w.get("last_report") or {}).get("criteria", [])}
    finished = report.get("subtasks_done", [])
    # The note still shows the steps of the worker's own plan open that this report finishes.
    steps = {p["text"].strip() for p in report.get("subtasks_plan", []) if p.get("done")}
    more = len(settled) < len(others) or (bool(finished) and any(
        s["assignee"] == "agent" and not s["done"] and s["id"] not in finished and s["text"] not in steps for s in subtasks))
    missing = [text for key, text in wanted.items() if key not in seen]
    if not more:
        failures += [f"done criterion is not reported in `criteria`: {text}" for text in missing]
    return {"failures": failures, "left_out": missing if more else [], "unmatched": unmatched}


def _ua_meta(meta):
    ua = {"kind": None, "detector": None, "answer_required": False, "since": None, "rule": None, "url": None,
          "done": None, "done_rev": None}
    for token in meta.split():
        if token in ("ask", "req"):
            ua["kind"] = token
        elif token.startswith("auto="):
            ua["kind"], ua["detector"] = "auto", token[5:]
        elif token == "answer":
            ua["answer_required"] = True
        elif re.fullmatch(r"r\d+", token):
            ua["done_rev"] = int(token[1:])
        elif "=" in token:
            key, value = token.split("=", 1)
            if key in UA_META_KEYS + ("done",):
                ua[key] = value
    return ua


def _quote(text):
    return [f"> {line}" if line.strip() else ">" for line in text.split("\n")]


def _unquote(lines):
    return [line[2:] if line.startswith("> ") else line[1:] for line in lines]


def _text_of(lines):
    """Text of a body or an answer: one quote level is removed from each blank-line separated run whose lines are all
    quoted, so a quoted text followed by a plain link or a later answer reads back as written."""
    out, run = [], []
    for line in list(lines) + [""]:
        if line.strip():
            run.append(line)
            continue
        out += (_unquote(run) if all(r.startswith(">") for r in run) else run) + [""]
        run = []
    while out and not out[-1].strip():
        out.pop()
    while out and not out[0].strip():
        out.pop(0)
    return "\n".join(out)


def _answer_at(content):
    """Index of the `#### やりとり` line in an item's content lines (fenced lines do not count), or None."""
    return next((k for k, line in enumerate(_strip_ignored(content)) if UA_ANSWER_RE.match(line)), None)


def _callout_plain(line):
    return line[6:] if line.startswith(">     ") else ""


def _mark_end(content, k):
    """End of the callout or mark that starts at content[k]: it runs while the lines are quoted."""
    j = k + 1
    while j < len(content) and content[j].startswith(">"):
        j += 1
    return j


def _thread(content):
    """Messages [{from, text, at}] of the lines under `#### やりとり`. Plain text is the user's;
    `> [!sv-agent]` callouts are the supervisor's. Unchecked option lines (`- [ ] ...`) are not text."""
    msgs, plain, k = [], [], 0

    def flush():
        text = _text_of([line for line in plain if not UA_OPTION_OPEN_RE.match(line)])
        if text:
            msgs.append({"from": "user", "text": text, "at": None})
        plain.clear()

    while k < len(content):
        m = UA_AGENT_RE.match(content[k])
        if not m:
            plain.append(content[k])
            k += 1
            continue
        j = _mark_end(content, k)
        flush()
        msgs.append({"from": "agent", "text": "\n".join(_unquote(content[k + 1:j])).strip("\n"), "at": m.group(1) or None})
        k = j
    flush()
    return msgs


def _pending(thread, req):
    """The user's text after the supervisor's last message: the answer of a user action, the follow-up of an agent action
    (which needs a reply of the supervisor first)."""
    if req and not any(m["from"] == "agent" for m in thread):
        return ""
    tail = []
    for m in reversed(thread):
        if m["from"] == "agent":
            break
        tail.insert(0, m["text"])
    return "\n\n".join(tail)


def _body_of(lines):
    """Body text of an action: the `[!sv-agent]` callout of a user action (0.65.2 and later) without its title, or a
    plain quote (older notes, agent actions) with one quote level removed."""
    i = next((j for j, line in enumerate(lines) if line.strip()), None)
    if i is None or not UA_AGENT_RE.match(lines[i]):
        return _text_of(lines)
    j = _mark_end(lines, i)
    rest = _text_of(lines[j:])
    return "\n".join(_unquote(lines[i + 1:j])).strip("\n") + ("\n\n" + rest if rest else "")


def _ua_full(ua, ua_id, description, content):
    k = _answer_at(content)
    thread = [] if k is None else _thread(content[k + 1:])
    answer = _pending(thread, ua["kind"] == "req")
    return {"id": ua_id, "assignee": "agent" if ua["kind"] == "req" else "user", "description": description, **ua,
            "body": _body_of(content if k is None else content[:k]), "answer": answer,
            "done_marked": any(UA_DONE_MARK_RE.match(line) for line in answer.split("\n")), "thread": thread}


def _restore_displaced_meta(lines, start, end):
    """Move the `<!-- sv -->` line of an open item back under its heading when the user typed text (often a
    `### @agent` request) between the blank line after the heading and the sv line: otherwise the item reads as the
    user's text, is never acked, and adoption of the request carries the line away. Searches up to the next numbered
    item or the 完了 callout; keeps the length of lines."""
    stripped = [""] * start + _strip_ignored(lines[start:end])
    heads = [k for k in range(start, end) if re.match(r"^#{1,3} ", stripped[k]) or UA_CALLOUT_RE.match(stripped[k])]
    for n in reversed(range(len(heads))):
        k = heads[n]
        if not UA_HEAD_RE.match(stripped[k]) or k + 2 >= end or lines[k + 1].strip() or UA_META_RE.match(lines[k + 2]):
            continue
        limit = next((h for h in heads[n + 1:] if UA_HEAD_RE.match(stripped[h]) or UA_CALLOUT_RE.match(stripped[h])), end)
        j = next((j for j in range(k + 2, limit) if UA_META_RE.match(lines[j])), None)
        if j is not None:
            lines.insert(k + 2, lines.pop(j))


def _ua_layout(lines, start, end):
    """(entries, callout) of the action section lines[start:end]. An entry is {ua, at, first, stop, done}: at is the
    heading or callout item line, lines[first:stop] its content. callout is (head, end) of the 完了 callout or None.
    An open item runs to the next H1-H3 heading or the callout; headings inside fenced blocks do not count.
    lines is repaired in place first (_restore_displaced_meta), so an op that writes it back keeps the repair."""
    _restore_displaced_meta(lines, start, end)
    stripped = [""] * start + _strip_ignored(lines[start:end])
    # A quoted `[!done]- 完了 (N)` line of outside text is not the callout: the real one starts with an item.
    head = next((k for k in range(start, end - 1) if UA_CALLOUT_RE.match(stripped[k]) and UA_DONE_RE.match(lines[k + 1])), None)
    callout = None if head is None else (head, next((k for k in range(head + 1, end) if not lines[k].startswith(">")), end))
    entries = []
    # Items are read above the callout and, for requests the user appended at the end, below it.
    for lo, hi in ((start, end),) if callout is None else ((start, callout[0]), (callout[1], end)):
        heads = [k for k in range(lo, hi) if re.match(r"^#{1,3} ", stripped[k])]
        for n, k in enumerate(heads):
            stop = heads[n + 1] if n + 1 < len(heads) else hi
            at = k + 2
            meta = UA_META_RE.match(lines[at]) if at < stop and not lines[k + 1].strip() else None
            ua = _ua_meta(meta.group(1)) if meta else None
            m, req = UA_HEAD_RE.match(stripped[k]), UA_REQ_RE.match(stripped[k])
            if m and ua and ua["kind"]:
                entries.append({"ua": _ua_full(ua, m.group(1), m.group(2), lines[at + 1:stop]), "at": k,
                                "meta": at, "first": at + 1, "stop": stop, "done": False})
            elif req and not meta:
                entries.append({"ua": _ua_full(dict(_ua_meta(""), kind="req"), None, req.group(1), lines[k + 1:stop]),
                                "at": k, "first": k + 1, "stop": stop, "done": False})
    if callout is not None:
        k = head + 1
        while k < callout[1]:
            m = UA_DONE_RE.match(lines[k])
            ua = _ua_meta(m.group(3)) if m else {}
            if not ua.get("kind"):
                k += 1
                continue
            # Content lines are `>     ` lines; a bare `>` counts only when one follows it.
            last = k
            for j in range(k + 1, callout[1]):
                if lines[j].startswith(">     "):
                    last = j
                elif not re.fullmatch(r">[ \t]*", lines[j]):
                    break
            content = [_callout_plain(line) for line in lines[k + 1:last + 1]]
            entries.append({"ua": _ua_full(ua, m.group(1), m.group(2), content), "at": k, "first": k + 1,
                            "stop": last + 1, "done": True})
            k = last + 1
    return entries, callout


def parse_user_actions(section_text):
    """Action items of a `## アクション` section: open `### [UA|AA-NNNN] @user|@agent` headings with a
    `<!-- sv ... -->` line, unnumbered `### @agent` requests (id None, kind req), then the items of the 完了 callout.
    Anything else is the user's and is skipped. body and answer are read with one quote level removed."""
    lines = (section_text or "").split("\n")
    return [e["ua"] for e in _ua_layout(lines, 0, len(lines))[0]]


def ua_open(ua):
    """True for an action without a done mark."""
    return not ua.get("done")


def _st_match(line):
    m = ST_LINE_RE.match(line)
    return m if m and m.group(4).strip() else None


def _st_item(m):
    return {"id": m.group(2), "done": m.group(1) != " ", "assignee": m.group(3) or "agent", "text": m.group(4).strip(),
            "worker": m.group(5), "commit": m.group(6)}


def parse_subtasks(section_text):
    """Subtasks of a `## サブタスク` section in line order: {id, done, assignee, text, worker, commit}. id is None for a
    line the supervisor has not numbered yet, and a line without @ is the agent's. Indented lines, fenced blocks and
    comments are the user's notes."""
    return [_st_item(m) for m in map(_st_match, _strip_ignored((section_text or "").split("\n"))) if m]


def subtask_progress(text):
    """The subtasks prop of a note (checked/all, e.g. 2/5), or None when its `## サブタスク` has no checklist line."""
    sts = parse_subtasks(parse_sections(parse_frontmatter(text)[1]).get(ST_SECTION, ""))
    return f"{sum(st['done'] for st in sts)}/{len(sts)}" if sts else None


def _ua_tokens(ua):
    meta = [f"auto={ua['detector']}" if ua["kind"] == "auto" else ua["kind"]]
    if ua.get("answer_required"):
        meta.append("answer")
    meta += [f"{key}={ua[key]}" for key in UA_META_KEYS if ua.get(key)]
    return " ".join(meta)


def _ua_title(ua):
    return f"[{ua['id']}] @{'agent' if ua['kind'] == 'req' else 'user'} {ua['description']}"


def _answer_lines(text):
    text = text.strip("\n")
    return [text] if "\n" not in text and not text.lstrip().startswith(("#", ">", "```", "~~~")) else _quote(text)


def _agent_lines(text, at):
    """A `[!sv-agent]` callout, closed by an empty `>` line, so text typed right below it stays outside (lazy continuation)."""
    return [f"> [!sv-agent] {at}" if at else "> [!sv-agent]"] + _quote(text.strip("\n")) + [">"]


def _short_time(at):
    return f"{at[:10]} {at[11:16]}" if isinstance(at, str) and len(at) >= 16 else None


def _ua_content(ua):
    # The supervisor's body of a user action is its first message, a callout like its replies; the body of an agent
    # action is the user's request, quoted.
    lines = []
    if ua.get("body"):
        lines = (_quote(ua["body"]) if ua["kind"] == "req" else _agent_lines(ua["body"], _short_time(ua.get("since")))) + [""]
    thread = ua.get("thread") or []
    if thread or ua["kind"] == "ask" or ua.get("detector") in UA_ANSWER_DETECTORS:
        lines.append(UA_THREAD_HEAD)
        for m in thread:
            lines += [""] + (_agent_lines(m["text"], m["at"]) if m["from"] == "agent" else _answer_lines(m["text"]))
        waiting = thread[-1]["from"] == "agent" if thread else ua["kind"] != "req"
        if waiting:
            lines += [""] + _option_lines(ua.get("options"), ua["kind"])
    return lines[:-1] if lines and not lines[-1] else lines


def _callout_lines(content):
    return [f">     {line}" if line.strip() else ">" for line in content]


def render_ua_block(ua):
    """Lines of an open action: heading, metadata, a blank line, the quoted body and the `#### やりとり` thread."""
    content = _ua_content(ua)
    return [f"### {_ua_title(ua)}", "", f"<!-- sv {_ua_tokens(ua)} -->"] + ([""] + content if content else [])


def _ua_errors(ua):
    errors = []
    valid_id = isinstance(ua.get("id"), str) and UA_ID_RE.match(ua["id"])
    if not valid_id:
        errors.append(f"invalid user action id {ua.get('id')!r}")
    if ua.get("kind") not in UA_KINDS:
        errors.append(f"user action kind must be one of {list(UA_KINDS)}")
    elif (ua["kind"] == "auto") != (ua.get("detector") in UA_DETECTORS) or (ua["kind"] == "req" and ua.get("detector")):
        errors.append(f"auto needs a detector in {list(UA_DETECTORS)}, got {ua.get('detector')!r}")
    elif valid_id and ua["id"][:2] != ("AA" if ua["kind"] == "req" else "UA"):
        errors.append(f"{ua['id']}: a {ua['kind']} action takes the {'AA' if ua['kind'] == 'req' else 'UA'}- prefix")
    if not isinstance(ua.get("description"), str) or not ua["description"].strip() or "\n" in ua["description"]:
        errors.append("user action description must be one non-empty line")
    if ua.get("body") is not None and not isinstance(ua["body"], str):
        errors.append("user action body must be a string")
    errors += [f"{key} must not contain spaces" for key in UA_META_KEYS if ua.get(key) and re.search(r"\s", str(ua[key]))]
    return errors


def _art_json(data):
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _art_text(item):
    if item.get("label"):
        return item["label"]
    ref = item.get("ref") or ""
    if item["kind"] == "commit":
        ref = ref[:10]
    elif "#" in ref:
        ref = ref.rsplit("#", 1)[1]
    elif not ref and item["kind"] == "pr":
        ref = follow_up_label(None, item["url"])
    return f"{item['kind']} {ref or item.get('url')}"


def pr_status_text(status):
    """The display of a pr row's status, e.g. `Open · 承認済み · CI 成功 · マージ可能`."""
    parts = [PR_STATUS_TEXT[k][status[k]] for k in PR_STATUS_FIELDS]
    return " · ".join(parts + ([PR_READY_TEXT] if status.get("ready") else []))


def _art_shown(item):
    if item["kind"] == "file":
        return f"`{item.get('path')}`"
    if item["kind"] == "explainer":
        path = item.get("path") or ""
        return f"[[{path}|{item.get('label') or os.path.basename(path)}]]"
    text = _art_text(item) + (f" {item['title']}" if item.get("title") else "")
    text = text.replace("[", "\\[").replace("]", "\\]")
    shown = f"[{text}]({item['url']})" if item.get("url") else text
    return shown + (f" {pr_status_text(item['status'])}" if item.get("status") else "")


def render_artifact_line(item):
    """One `## 成果物` line: display text, the sv-art JSON comment, and the block id ^sv-art-<n>."""
    data = {k: item[k] for k in ART_KEYS if item.get(k) is not None}
    return f"- {_art_shown(item)} <!-- sv-art {_art_json(data)} --> ^sv-art-{item['n']}"


def _render_art_rows(item):
    """The artifact line followed by its description line (`desc`), which is display only like the link text."""
    return [render_artifact_line(item)] + ([f"  - {item['desc'].strip()}"] if item.get("desc") else [])


def _children_end(lines, i, end):
    """Index after the indented lines right below line i (its child list items)."""
    j = i + 1
    while j < end and lines[j][:1] in (" ", "\t") and lines[j].strip():
        j += 1
    return j


def _art_errors(data):
    if not isinstance(data, dict):
        return ["sv-art data must be an object"]
    errors = [f"{key} must be a positive integer" for key in ("n", "g")
              if not isinstance(data.get(key), int) or isinstance(data.get(key), bool) or data[key] < 1]
    if "label" in data and not isinstance(data["label"], str):
        errors.append("label must be a string")
    if data.get("desc") is not None and (not isinstance(data["desc"], str) or "\n" in data["desc"]):
        errors.append("desc must be one line")
    if data.get("st") is not None and not (isinstance(data["st"], str) and ST_ID_RE.match(data["st"])):
        errors.append(f"st must be a subtask id, got {data['st']!r}")
    if data.get("title") is not None and (data.get("kind") != "pr" or not isinstance(data["title"], str)
                                          or not data["title"].strip() or "\n" in data["title"]):
        errors.append("title must be one non-empty line of a pr row")
    if data.get("status") is not None:
        errors += _pr_status_errors(data["status"], data.get("kind"))
    return errors + _validate_artifact("sv-art", {k: data[k] for k in ART_FIELDS if k in data}, None)


def _pr_status_errors(status, kind):
    if kind != "pr":
        return ["status is only for a pr row"]
    if not isinstance(status, dict) or set(status) - set(PR_STATUS_FIELDS) - {"ready"}:
        return [f"status must be an object of {list(PR_STATUS_FIELDS)} and ready"]
    errors = [f"status.{k} must be one of {list(PR_STATUS_VALUES[k])}" for k in PR_STATUS_FIELDS
              if status.get(k) not in PR_STATUS_VALUES[k]]
    return errors + (["status.ready must be a boolean"] if not isinstance(status.get("ready", False), bool) else [])


def parse_artifacts(section_text):
    """(items, problems) of a `## 成果物` section. Items are sorted by (g, n), not by line position.
    A line with broken or invalid metadata, or sharing its n with another line, is left out and reported."""
    found, problems = {}, []
    for k, line in enumerate(section_text.split("\n"), 1):
        m = ART_COMMENT_RE.search(line)
        if not m:
            continue
        try:
            data = json.loads(m.group(1))
        except ValueError:
            problems.append(f"line {k}: invalid sv-art JSON")
            continue
        errors = _art_errors(data)
        if errors:
            problems += [f"line {k}: {e}" for e in errors]
            continue
        found.setdefault(data["n"], []).append((k, {key: data[key] for key in ART_KEYS if key in data}))
    items = []
    for n, rows in found.items():
        if len(rows) > 1:
            problems.append(f"lines {', '.join(str(k) for k, _ in rows)}: duplicate n {n}")
        else:
            items.append(rows[0][1])
    return sorted(items, key=lambda a: (a["g"], a["n"])), problems


def _group_incomplete(kinds):
    """True when a branch in the group's kinds is not directly followed by a commit."""
    return any(k == "branch" and kinds[j + 1:j + 2] != ["commit"] for j, k in enumerate(kinds))


def artifacts_view(items, art_from=None):
    """v1 artifacts of the items numbered art_from or later, in (g, n) order. A group whose branch is not directly
    followed by a commit is incomplete and left out whole."""
    items = sorted((i for i in items if art_from is None or i["n"] >= art_from), key=lambda a: (a["g"], a["n"]))
    groups = {}
    for item in items:
        groups.setdefault(item["g"], []).append(item)
    view = []
    for members in groups.values():
        kinds = [m["kind"] for m in members]
        if _group_incomplete(kinds):
            continue
        view += [{k: m[k] for k in ART_FIELDS if k in m} for m in members]
    return view


def art_sha(items):
    """Hash of the artifact data in (g, n) order. label and display text are excluded."""
    rows = [[i["n"], i["g"], i["kind"], i.get("ref"), i.get("url"), i.get("path")]
            for i in sorted(items, key=lambda a: (a["g"], a["n"]))]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def _split_note(text):
    fm = _frontmatter(text)
    if fm is None or fm["close"] is None:
        return "", text
    return "".join(fm["lines"][:fm["close"] + 1]), "".join(fm["lines"][fm["close"] + 1:])


def _section_span(lines, title):
    stripped = _strip_ignored(lines)
    heads = _section_heads(stripped, f"## {title}")
    return (heads[0], _section_end(stripped, heads[0])) if heads else None


def _ensure_section(lines, title):
    """(head, end) of the section, creating it before the next existing section in NOTE_SECTIONS order."""
    span = _section_span(lines, title)
    if span:
        return span
    later = [s for s in (_section_span(lines, t) for t in NOTE_SECTIONS[NOTE_SECTIONS.index(title) + 1:]) if s]
    if later:
        pos = min(head for head, _ in later)
        lines[pos:pos] = ([""] if pos > 0 and lines[pos - 1].strip() else []) + [f"## {title}", ""]
    else:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += (["", f"## {title}", ""] if lines else [f"## {title}", ""])
    span = _section_span(lines, title)
    if not span:
        raise StateError(f"`## {title}` cannot be written: an unclosed code fence or `<!--` in the note hides it")
    return span


def _hidden_sections(before, after):
    """Titles of the sections of the note text before that the note text after does not show any more."""
    shown = parse_sections(_split_note(after)[1])
    return [title for title in parse_sections(_split_note(before)[1]) if title not in shown]


def _insert_in_section(lines, title, new_lines):
    """Append new_lines after the last non-blank line of the section, keeping a blank line before the next heading."""
    head, end = _ensure_section(lines, title)
    last = max((i for i in range(head + 1, end) if lines[i].strip()), default=head)
    block = ([""] if last == head else []) + new_lines
    pos = last + 1
    if pos >= len(lines) or lines[pos].strip():
        block.append("")
    lines[pos:pos] = block


def _has_block(lines, block_id):
    if re.fullmatch(r"(?:ua|aa)-\d+", block_id):
        return _find_ua(lines, block_id.upper()) is not None
    if re.fullmatch(r"st-\d+", block_id):
        return _find_st(lines, block_id.upper()) is not None
    pattern = re.compile(rf"\^{re.escape(block_id)}[ \t]*$")
    return any(pattern.search(line) for line in lines)


def _find_ua(lines, ua_id):
    """The layout entry of the action numbered like ua_id (UA and AA share one numbering), or None."""
    span = _section_span(lines, UA_SECTION)
    number = _ua_number(ua_id)
    if not span or not number:
        return None
    return next((e for e in _ua_layout(lines, span[0] + 1, span[1])[0]
                 if e["ua"]["id"] and _ua_number(e["ua"]["id"]) == number), None)


def _st_lines(lines):
    """(index, match) of each subtask line of `## サブタスク`."""
    span = _section_span(lines, ST_SECTION)
    if not span:
        return []
    stripped = _strip_ignored(lines[span[0] + 1:span[1]])
    return [(span[0] + 1 + k, m) for k, m in enumerate(map(_st_match, stripped)) if m]


def _find_st(lines, st_id):
    return next(((i, m) for i, m in _st_lines(lines) if m.group(2) == st_id), None)


def _render_st(done, st_id, who, text, worker=None, commit=None):
    mark = f" ({worker}{' ' + commit if commit else ''})" if worker else ""
    return f"- [{'x' if done else ' '}] [{st_id}] {'@' + who + ' ' if who else ''}{text}{mark}"


def _st_errors(name, st, fields=("id", "text")):
    errors = []
    if "id" in fields and not (isinstance(st.get("id"), str) and ST_ID_RE.match(st["id"])):
        errors.append(f"invalid subtask id {st.get('id')!r}")
    if "text" in fields and (not isinstance(st.get("text"), str) or not st["text"].strip() or "\n" in st["text"]):
        errors.append("subtask text must be one non-empty line")
    if st.get("assignee") is not None and st["assignee"] not in ASSIGNEES:
        errors.append(f"subtask assignee must be one of {list(ASSIGNEES)}")
    if st.get("worker") is not None and not re.fullmatch(r"w-\d+", str(st["worker"])):
        errors.append(f"invalid worker {st['worker']!r}")
    if st.get("commit") is not None and not re.fullmatch(r"[0-9a-f]{7,40}", str(st["commit"])):
        errors.append(f"commit must be a hex sha, got {st['commit']!r}")
    if errors:
        raise StateError(f"{name}: {errors}")


def _put_block(lines, pos, block):
    """Insert block at pos with a blank line before and after it."""
    before = [""] if pos > 0 and lines[pos - 1].strip() else []
    after = [""] if pos >= len(lines) or lines[pos].strip() else []
    lines[pos:pos] = before + block + after


def _open_end(lines):
    """Position right after the last non-blank line before the 完了 callout (or the section end)."""
    head, end = _ensure_section(lines, UA_SECTION)
    callout = _ua_layout(lines, head + 1, end)[1]
    limit = callout[0] if callout else end
    return max((i for i in range(head + 1, limit) if lines[i].strip()), default=head) + 1


def _art_data(line):
    m = ART_COMMENT_RE.search(line)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _art_op_lines(op, g, rev):
    items = []
    for item in op.get("items") or []:
        item = {**item, "g": g, "r": rev}
        if item.get("kind") in LEGACY_ARTIFACT_KINDS:
            raise StateError(f"{op['op']}: {item['kind']} is no artifact; record work branches in task.branches")
        errors = _art_errors(item)
        if errors:
            raise StateError(f"{op['op']}: {errors}")
        items.append(item)
    if not items:
        raise StateError(f"{op['op']} needs items")
    return items


def _op_log(lines, op, now, rev, index, problems):
    block_id = op.get("id") or f"sv-log-r{rev}-{index}"
    if not isinstance(op.get("text"), str) or not op["text"].strip():
        raise StateError("log needs text")
    if _has_block(lines, block_id):
        return []
    first, *rest = op["text"].strip("\n").split("\n")
    entry = [f"- {now[:10]} {now[11:16]} {first} ^{block_id}"] + [f"    {line}".rstrip() for line in rest]
    _insert_in_section(lines, LOG_SECTION, entry)
    return [block_id]


def _op_ua_add(lines, op, now, rev, index, problems):
    ua = {"since": now, **(op.get("ua") or {}), "done": None, "done_rev": None, "answer": ""}
    errors = _ua_errors(ua)
    if errors:
        raise StateError(f"ua_add: {errors}")
    if op.get("reply") is not None and ua["kind"] != "req":
        raise StateError("ua_add: only a req item takes a reply")
    options = _options(op, "ua_add")
    if options and ua["kind"] == "req":
        raise StateError("ua_add: only a user action takes options")
    if _find_ua(lines, ua["id"]):
        return []
    block = render_ua_block(dict(ua, options=options))
    # A user action that waits for an answer ends with a blank line and an empty line to type in, besides the blank line
    # that separates the next block.
    # It goes after the blank lines that end the last item, which keep the empty line to type in of a waiting item.
    pos = _open_end(lines)
    while not lines[pos - 1].startswith("## ") and pos < len(lines) and not lines[pos].strip():
        pos += 1
    _put_block(lines, pos, block + (["", ""] if ua["kind"] != "req" and UA_THREAD_HEAD in block else []))
    _reply(lines, op, ua["id"], now, rev, problems)
    return [ua["id"].lower()]


def _options(op, name):
    options = op.get("options") or []
    if not isinstance(options, list) or not all(isinstance(o, str) and o.strip() and "\n" not in o for o in options):
        raise StateError(f"{name}: options must be a list of one-line texts")
    return [o.strip() for o in options]


def _option_lines(options, kind):
    """Unchecked option lines under an item that waits for the user: the options of a user action, then the done option."""
    return [f"- [ ] {o}" for o in (options or []) if kind != "req" and o != UA_DONE_OPTION] + [f"- [ ] {UA_DONE_OPTION}"]


def _drop_marks(content):
    """content without unchecked option lines under `#### やりとり`, with one blank line below the heading,
    blank runs collapsed and trailing blank lines removed."""
    k = _answer_at(content)
    out, j = list(content if k is None else content[:k + 1] + [""]), (len(content) if k is None else k + 1)
    while j < len(content):
        if not UA_OPTION_OPEN_RE.match(content[j]) and (content[j].strip() or out[-1].strip()):
            out.append(content[j])
        j += 1
    while out and not out[-1].strip():
        out.pop()
    return out


def _reply(lines, op, ua_id, now, rev, problems):
    """The agent's reply to a req item numbered in this same op, whose id the supervisor could not name in a ua_answer."""
    if op.get("reply") is not None:
        _op_ua_answer(lines, {"id": ua_id, "text": op["reply"]}, now, rev, None, problems)


def _op_ua_ack(lines, op, now, rev, index, problems):
    e = _find_ua(lines, op["id"])
    if e is None:
        problems.append(f"ua_ack {op['id']}: item not found")
        return []
    if e["done"]:
        return []
    tokens = UA_META_RE.match(lines[e["meta"]]).group(1).split()
    if not any(t.startswith("done=") for t in tokens):
        tokens += [f"done={op.get('at') or now}", f"r{rev}"]
    content = _drop_marks(lines[e["first"]:e["stop"]])
    while content and not content[0].strip():
        content.pop(0)
    item = [f"> - {_ua_title(e['ua'])} <!-- sv {' '.join(tokens)} -->"] + _callout_lines(content)
    del lines[e["at"]:e["stop"]]
    head, end = _section_span(lines, UA_SECTION)
    callout = _ua_layout(lines, head + 1, end)[1]
    if callout is None:
        _put_block(lines, _open_end(lines), ["> [!done]- 完了 (1)"] + item)
        return []
    lines[callout[1]:callout[1]] = item
    count = sum(1 for line in lines[callout[0] + 1:callout[1] + len(item)] if UA_DONE_RE.match(line))
    lines[callout[0]] = f"> [!done]- 完了 ({count})"
    return []


def _op_ua_answer(lines, op, now, rev, index, problems):
    e = _find_ua(lines, op["id"])
    if e is None:
        problems.append(f"ua_answer {op['id']}: item not found")
        return []
    if not isinstance(op.get("text"), str) or not op["text"].strip():
        raise StateError("ua_answer needs text")
    ua = e["ua"]
    who = op.get("from") or ("agent" if ua["kind"] == "req" else "user")
    if who not in ASSIGNEES:
        raise StateError(f"ua_answer: from must be one of {list(ASSIGNEES)}")
    options = _options(op, "ua_answer")
    text = op["text"].strip("\n")
    last = ua["thread"][-1] if ua["thread"] else None
    if last and last["from"] == who and text in last["text"]:
        return []
    raw = lines[e["first"]:e["stop"]]
    content = [_callout_plain(line) for line in raw] if e["done"] else list(raw)
    tail = []
    while content and not content[-1].strip():
        tail.insert(0, content.pop())
    content = _drop_marks(content)
    if _answer_at(content) is None:
        content += ([""] if content or not e["done"] else []) + [UA_THREAD_HEAD]
    content += [""] + (_agent_lines(text, _short_time(now)) if who == "agent" else _answer_lines(text))
    if who == "agent" and not e["done"]:
        content += [""] + _option_lines(options, ua["kind"])
    if e["done"]:
        lines[e["first"]:e["stop"]] = _callout_lines(content)
    else:
        # After the supervisor's message the user writes next: leave a blank line, an empty line to type in and one
        # before the next block.
        tail = ["", "", ""] if who == "agent" else tail or ([""] if e["stop"] < len(lines) and lines[e["stop"]].strip() else [])
        lines[e["first"]:e["stop"]] = content + tail
    return []


def _op_ua_adopt(lines, op, now, rev, index, problems):
    ua = dict(op.get("ua") or {}, kind="req")
    errors = _ua_errors(ua)
    if errors:
        raise StateError(f"ua_adopt: {errors}")
    if _find_ua(lines, ua["id"]):
        return []
    span = _section_span(lines, UA_SECTION)
    entries = _ua_layout(lines, span[0] + 1, span[1])[0] if span else []
    e = next((e for e in entries if e["ua"]["id"] is None and e["ua"]["description"] == ua["description"]), None)
    if e is None:
        problems.append(f"ua_adopt {ua['id']}: no unnumbered @agent request {ua['description']!r}")
        return []
    k = e["at"]
    blank = [""] if k + 1 < len(lines) and lines[k + 1].strip() else []
    lines[k:k + 1] = [f"### {_ua_title(ua)}", "", f"<!-- sv req since={ua.get('since') or now} -->"] + blank
    _reply(lines, op, ua["id"], now, rev, problems)
    return [ua["id"].lower()]


def _op_st_adopt(lines, op, now, rev, index, problems):
    st = op.get("st") or {}
    _st_errors("st_adopt", st)
    if _find_st(lines, st["id"]):
        return []
    found = next(((i, m) for i, m in _st_lines(lines) if m.group(2) is None and m.group(4).strip() == st["text"].strip()), None)
    if found is None:
        problems.append(f"st_adopt {st['id']}: no unnumbered subtask {st['text']!r}")
        return []
    i, m = found
    lines[i] = lines[i][:6] + f"[{st['id']}] " + lines[i][6:]
    return [st["id"].lower()]


def _op_st_add(lines, op, now, rev, index, problems):
    st = op.get("st") or {}
    _st_errors("st_add", st)
    if _find_st(lines, st["id"]):
        return []
    if st.get("commit") and not st.get("worker"):
        raise StateError(f"st_add {st['id']}: a commit needs the worker that made it")
    _insert_in_section(lines, ST_SECTION, [_render_st(bool(st.get("done")), st["id"], st.get("assignee"), st["text"].strip(),
                                                      st.get("worker"), st.get("commit"))])
    return [st["id"].lower()]


def _op_st_set(lines, op, now, rev, index, problems):
    """Sets the given fields of a subtask line: done (the checkbox), assignee, worker and commit (the trailing mark;
    worker null removes it). Fields left out keep their value, so the op can be applied again."""
    _st_errors("st_set", op, fields=("id",))
    found = _find_st(lines, op["id"])
    if found is None:
        problems.append(f"st_set {op['id']}: subtask not found")
        return []
    i, m = found
    cur = _st_item(m)
    done = op["done"] if "done" in op else cur["done"]
    who = op["assignee"] if op.get("assignee") else m.group(3)
    worker = op["worker"] if "worker" in op else cur["worker"]
    commit = op["commit"] if "commit" in op else (cur["commit"] if worker == cur["worker"] else None)
    if commit and not worker:
        raise StateError(f"st_set {op['id']}: a commit needs the worker that made it")
    lines[i] = _render_st(bool(done), op["id"], who, cur["text"], worker, commit)
    return []


def _link_to_subtasks(lines, items, problems):
    """Lists each item with an `st` as a child line `  - <link>` of that subtask line, once."""
    for item in items:
        if not item.get("st"):
            continue
        found = _find_st(lines, item["st"])
        if found is None:
            problems.append(f"artifact {item['n']}: subtask {item['st']} not found")
            continue
        i = found[0]
        child = f"  - {_art_shown(item)}"
        end = _children_end(lines, i, len(lines))
        if child not in lines[i + 1:end]:
            lines.insert(end, child)


def _op_art_add(lines, op, now, rev, index, problems):
    items = op.get("items") or []
    g = op.get("g") or (items[0].get("n") if items else None)
    items = _art_op_lines(op, g, rev)
    added, block = [], []
    for item in items:
        block_id = f"sv-art-{item['n']}"
        if not _has_block(lines, block_id):
            block += _render_art_rows(item)
            added.append(block_id)
    if block:
        _insert_in_section(lines, ART_SECTION, block)
    _link_to_subtasks(lines, items, problems)
    return added


def _op_art_set(lines, op, now, rev, index, problems):
    span = _section_span(lines, ART_SECTION)
    i = next((i for i in range(*span) if (_art_data(lines[i]) or {}).get("n") == op["n"]), None) if span else None
    if i is None:
        problems.append(f"art_set {op['n']}: artifact line not found")
        return []
    data = _art_data(lines[i])
    if data.get("r") == rev:
        return []
    old_url = data.get("url")
    for key, value in (op.get("fields") or {}).items():
        if key == "desc":
            continue
        if key not in ART_FIELDS + ("status", "title"):
            raise StateError(f"art_set cannot change {key!r}")
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    data["r"] = rev
    errors = _art_errors(data)
    if errors:
        raise StateError(f"art_set: {errors}")
    m = ART_COMMENT_RE.search(lines[i])
    shown, rest = lines[i][:m.start()], lines[i][m.end():]
    if ({"status", "title"} | ({"path", "label"} if data["kind"] == "explainer" else set())) & set(op.get("fields") or {}):
        shown = f"- {_art_shown(data)} "
    if old_url and data.get("url") and data["url"] != old_url:
        shown = shown.replace(f"]({old_url})", f"]({data['url']})")
        st_span = _section_span(lines, ST_SECTION)
        for k in range(*st_span) if st_span else ():
            if lines[k][:1] in (" ", "\t"):
                lines[k] = lines[k].replace(f"]({old_url})", f"]({data['url']})")
    lines[i] = shown + f"<!-- sv-art {_art_json({k: data[k] for k in ART_KEYS if k in data})} -->" + rest
    if "desc" in (op.get("fields") or {}):
        end = _children_end(lines, i, span[1])
        desc = (op["fields"]["desc"] or "").strip()
        lines[i + 1:end] = [f"  - {desc}"] if desc else []
    return []


def _op_art_replace_group(lines, op, now, rev, index, problems):
    g = op.get("g")
    items = _art_op_lines(op, g, rev)
    block_ids = [f"sv-art-{item['n']}" for item in items]
    if any(_has_block(lines, b) for b in block_ids):
        return []
    new = [row for item in items for row in _render_art_rows(item)]
    head, end = _ensure_section(lines, ART_SECTION)
    group = [i for i in range(head + 1, end) if (_art_data(lines[i]) or {}).get("g") == g]
    if not group:
        _insert_in_section(lines, ART_SECTION, new)
        _link_to_subtasks(lines, items, problems)
        return block_ids
    old_links = {"  - " + lines[i][2:ART_COMMENT_RE.search(lines[i]).start()].strip() for i in group}
    for i in reversed(group):
        del lines[i:_children_end(lines, i, len(lines))]
    lines[group[0]:group[0]] = new
    st_span = _section_span(lines, ST_SECTION)
    if st_span:
        lines[st_span[0] + 1:st_span[1]] = [l for l in lines[st_span[0] + 1:st_span[1]] if l not in old_links]
    _link_to_subtasks(lines, items, problems)
    return block_ids


def _knowledge_errors(item):
    if not isinstance(item, dict) or not (isinstance(item.get("key"), str) and KN_KEY_RE.fullmatch(item["key"])
                                          and len(item["key"]) <= 40):
        return "each knowledge entry needs a key of lowercase letters, digits, and dashes (at most 40 characters)"
    if not isinstance(item.get("text"), str) or "\n" in item["text"]:
        return f"knowledge {item['key']}: text must be one line (empty to remove the entry)"
    return None


def _op_kn_set(lines, op, now, rev, index, problems):
    """Sets the `## 知見` entry `- <text> ^sv-kn-<key>`: replaces the line that carries the block id, appends it when
    there is none, and removes it when text is empty. Lines without an sv-kn block id are the user's."""
    error = _knowledge_errors(op)
    if error:
        raise StateError(f"kn_set: {error}")
    block_id = f"sv-kn-{op['key']}"
    text = op["text"].strip()
    span = _section_span(lines, KN_SECTION)
    pattern = re.compile(rf"\^{re.escape(block_id)}[ \t]*$")
    at = next((i for i in range(*span) if pattern.search(lines[i])), None) if span else None
    line = f"- {text} ^{block_id}"
    if at is not None:
        if text:
            lines[at] = line
        else:
            del lines[at]
        return []
    if not text:
        return []
    _insert_in_section(lines, KN_SECTION, [line])
    return [block_id]


def _op_report_set(lines, op, now, rev, index, problems):
    """Replaces the body of `## 完了報告` with text: why the supervisor judged the task's work finished."""
    text = op.get("text")
    if not isinstance(text, str) or not text.strip():
        raise StateError("report_set needs text")
    body = text.strip("\n").split("\n")
    if any(re.match(r"#{1,2}\s", line) for line in body):
        raise StateError("report_set: text must not contain # or ## headings")
    head, end = _ensure_section(lines, REPORT_SECTION)
    lines[head + 1:end] = [""] + body + [""]
    return []


def _op_done_when_set(lines, op, now, rev, index, problems):
    """Replaces the body of `## 完了条件` with text: what has to hold for the task's work to count as finished."""
    text = op.get("text")
    if not isinstance(text, str) or not text.strip():
        raise StateError("done_when_set needs text")
    body = text.strip("\n").split("\n")
    if any(re.match(r"#{1,2}\s", line) for line in body):
        raise StateError("done_when_set: text must not contain # or ## headings")
    head, end = _ensure_section(lines, DONE_WHEN_SECTION)
    lines[head + 1:end] = [""] + body + [""]
    return []


_NOTE_BODY_OPS = {
    "log": _op_log, "ua_add": _op_ua_add, "ua_answer": _op_ua_answer, "ua_ack": _op_ua_ack, "ua_adopt": _op_ua_adopt,
    "art_add": _op_art_add, "art_set": _op_art_set, "art_replace_group": _op_art_replace_group,
    "st_adopt": _op_st_adopt, "st_add": _op_st_add, "st_set": _op_st_set, "kn_set": _op_kn_set,
    "report_set": _op_report_set, "done_when_set": _op_done_when_set,
}


def note_summary(text):
    """The summary prop the kanban shows: one line of at most NOTE_SUMMARY_MAX characters."""
    if not isinstance(text, str) or not text.strip():
        raise StateError("summary needs text")
    line = " ".join(text.split())
    return line if len(line) <= NOTE_SUMMARY_MAX else line[:NOTE_SUMMARY_MAX - 1] + "…"


_CODE_OR_COMMENT_MARK_RE = re.compile(r"(`+).+?(?<!`)\1(?!`)|%{2,}|(?<!\\)<(/?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>\n]*)?/?)>")
_FENCE_RE = re.compile(r"^[ \t>]*(```|~~~)")


def _escape_mark(m):
    if m.group(1):
        return m.group(0)
    if m.group(2) is not None:
        return f"\\<{m.group(2)}\\>"
    return f"`{m.group(0)}`"


def escape_comment_marks(value):
    """Wrap each bare `%%` of the texts in value (a string, or lists and dicts of them) in backticks, and escape the
    `<` and `>` of each bare HTML-tag-like text (`<target>`, `</b>`, `<a href="x">`) with backslashes.
    Obsidian hides everything from a `%%` to the next one (to the end of the note when there is none), so a `%%` in
    a report or a log would hide the rest of the note, and it renders a tag-like text as HTML, which hides it or
    breaks the layout. Autolinks (`<https://...>`) and HTML comments are not tags and stay. Code spans and fenced code
    blocks are left alone, which also makes this idempotent."""
    if isinstance(value, dict):
        return {key: escape_comment_marks(item) for key, item in value.items()}
    if isinstance(value, list):
        return [escape_comment_marks(item) for item in value]
    if not isinstance(value, str) or ("%%" not in value and "<" not in value):
        return value
    lines, fenced = [], False
    for line in value.split("\n"):
        if _FENCE_RE.match(line):
            fenced = not fenced
        elif not fenced:
            line = _CODE_OR_COMMENT_MARK_RE.sub(_escape_mark, line)
        lines.append(line)
    return "\n".join(lines)


def apply_note_ops(text, ops, now, rev):
    """Apply note ops to a note's text. Returns (text, new_ids, problems).
    Re-applying the same ops with the same rev is a no-op: lines are added once per block id, and edits of existing
    lines leave a rev mark (done=<at> r<rev>, "r": <rev>). new_ids are the block ids this call added.
    create writes a note only into empty text; assign_uid sets uid only when the note has none; summary sets the
    summary prop."""
    new_ids, problems = [], []
    for index, op in enumerate(ops):
        name = op.get("op")
        if name == "create":
            if not text.strip():
                text = new_note_text(op["uid"], op["title"], op["kind"], op["status"], op["assignee"], now,
                                     escape_comment_marks(op.get("request", "")), op.get("parent"), op.get("follows"),
                                     escape_comment_marks(op.get("original")),
                                     op.get("proposed_by"), op.get("parent_title"), op.get("parent_tags"))
            continue
        if name == "assign_uid":
            props, _, errors = parse_frontmatter(text)
            if errors:
                problems.append(f"assign_uid: {errors}")
            elif not props.get("uid"):
                text = set_props(text, {"uid": op["uid"]})
            continue
        if name == "summary":
            text = set_props(text, {"summary": note_summary(op.get("text"))})
            continue
        if name not in _NOTE_BODY_OPS:
            raise StateError(f"unknown note op {name!r}")
        head, body = _split_note(text)
        lines = body.split("\n")
        new_ids += _NOTE_BODY_OPS[name](lines, escape_comment_marks(op), now, rev, index, problems)
        text = head + "\n".join(lines)
    return text, new_ids, problems


def _ua_number(ua_id):
    return _id_number(UA_ID_RE, ua_id) or 0


def _note_view(text):
    """(props, sections, artifact items) of a note text."""
    props, body, _ = parse_frontmatter(text)
    sections = parse_sections(body)
    return props, sections, parse_artifacts(sections.get(ART_SECTION, ""))[0]


def _view_user_actions(section_text):
    """Open user actions in the domain view shape. Requests to the agent are left out: derive_status would count them."""
    actions = []
    for ua in parse_user_actions(section_text or ""):
        if not ua_open(ua) or ua["kind"] == "req":
            continue
        item = {"id": ua["id"], "description": ua["description"], "since": ua["since"]}
        if ua["rule"]:
            item["follow_up"] = {"rule": ua["rule"], "url": ua["url"],
                                 "close_on": "pr_closed" if ua["detector"] == "pr_closed" else "manual"}
        if ua["kind"] == "auto":
            item["detector"] = ua["detector"]
        if ua["answer_required"]:
            item["needs_answer"] = True
        actions.append(item)
    return actions


def _view_agent_actions(section_text):
    """Open numbered requests to the agent (AA-NNNN). split_view acks them when the task leaves the view.
    texts are the user's words in each: its heading, its request, and the follow-ups of its thread (a push consent
    may quote one)."""
    return [{"id": ua["id"], "description": ua["description"], "since": ua["since"],
             "texts": [t for t in [ua["description"], ua["body"]] + [m["text"] for m in ua["thread"] if m["from"] == "user"] if t]}
            for ua in parse_user_actions(section_text or "") if ua["kind"] == "req" and ua["id"] and ua_open(ua)]


def _request_text(section):
    """The task request: the 依頼の原文 callout of `## 概要` when there is one, else the whole section."""
    lines = (section or "").split("\n")
    k = next((i for i, line in enumerate(lines) if line.rstrip() == QUOTE_HEAD), None)
    if k is None:
        return (section or "").strip()
    quoted = []
    for line in lines[k + 1:]:
        if not line.startswith(">"):
            break
        quoted.append(line)
    return "\n".join(_unquote(quoted)).strip("\n")


def _review_prs(items):
    """The labels of the open PRs of `## 成果物` rows that wait for a review, or [] while another open PR is a draft or
    has changes requested: that one is the user's or the agent's to move on."""
    prs = [(i, i.get("status") or {}) for i in items if i["kind"] == "pr"]
    live = [(i, s) for i, s in prs if s.get("state") in ("draft", "open")]
    if any(s["state"] == "draft" or s.get("review") == "changes_requested" for _, s in live):
        return []
    # Without a required review, an open PR whose CI passed is still not ready only under a `review: approved` rule
    # (or with a conflict, which a worker takes up at once).
    return [_art_text(i).removeprefix("pr ") for i, s in live if s.get("review") == "review_required"
            or (s.get("review") == "none" and s.get("ready") is False and s.get("ci") in ("success", "none"))]


def _note_title(item, props):
    # digest must not fail when the vault cannot be read: show the uid and the note path instead.
    return props.get("title") or f"{item.get('uid')} ({item.get('note')})"


def join_view(state, notes):
    """Domain view of a v3 state. notes maps uid to note text (after this commit's ops).
    Tasks get title, request (## 概要), done_when (## 完了条件), open user actions, artifacts
    (## 成果物 rows numbered art_from or later) and status; stubs get title, request and the rows before the art_from
    of a revived task with the same id (all rows otherwise); projects get name, context_doc_url, overview (## 概要)
    and user actions."""
    view = copy.deepcopy(state)
    view["schema_version"] = SCHEMA_VERSION
    parsed = {uid: _note_view(text) for uid, text in notes.items() if isinstance(text, str)}
    empty = ({}, {}, [])
    sup = view["supervisor"]
    numbers = [_ua_number(ua["id"]) for _, sections, _ in parsed.values()
               for ua in parse_user_actions(sections.get(UA_SECTION, "")) if ua["id"]]
    numbers += [_id_number(ST_ID_RE, st["id"]) for _, sections, _ in parsed.values()
                for st in parse_subtasks(sections.get(ST_SECTION, "")) if st["id"]]
    sup["last_action_number"] = max(numbers + [sup.get("last_action_number", 0)])
    for project in view.get("projects", []):
        props, sections, _ = parsed.get(project.get("uid"), empty)
        urls = re.findall(r"https?://[^\s)>\]]+", sections.get("概要", "") + "\n" + sections.get("関連資料", ""))
        project.update(name=_note_title(project, props), context_doc_url=urls[0] if urls else None,
                       overview=(sections.get("概要") or "").strip(),
                       user_actions=_view_user_actions(sections.get(UA_SECTION)))
    names = {p["id"]: p["name"] for p in view.get("projects", [])}
    workers_by_id = {w["id"]: w for w in view["workers"]}
    live = {t["id"]: t for t in view["tasks"]}
    for task in view["tasks"]:
        props, sections, items = parsed.get(task.get("uid"), empty)
        _fold_legacy_branches(task, artifacts_view(items, task.get("art_from")))
        task.update(title=_note_title(task, props), request=_request_text(sections.get("概要")),
                    user_actions=_view_user_actions(sections.get(UA_SECTION)),
                    agent_actions=_view_agent_actions(sections.get(UA_SECTION)),
                    subtasks=[st for st in parse_subtasks(sections.get(ST_SECTION)) if st["id"]],
                    done_when=(sections.get(DONE_WHEN_SECTION) or "").strip(),
                    review_prs=_review_prs(i for i in items if i["n"] >= (task.get("art_from") or 1)),
                    last_artifact_number=max([i["n"] for i in items] + [task.get("last_artifact_number", 0)]))
        task["status"] = derive_status(task, workers_by_id)
        if isinstance(task.get("proposal"), dict):
            # A task picked up from a proposal note stores only {from, message_ref}; the note is the proposal.
            task["proposal"] = dict({"title": task["title"], "text": task["request"]}, **task["proposal"])
    for stub in view["history"]:
        props, sections, items = parsed.get(stub.get("uid"), empty)
        last = max([i["n"] for i in items] + [stub.get("last_artifact_number", 0)])
        if stub["id"] in live:
            items = [i for i in items if i["n"] < (live[stub["id"]].get("art_from") or 1)]
        _fold_legacy_branches(stub, artifacts_view(items))
        stub.update(title=_note_title(stub, props), request=_request_text(sections.get("概要")), last_artifact_number=last)
        if "project" in stub:
            stub["project"] = {"id": stub["project"]["id"], "name": names.get(stub["project"]["id"], stub["project"]["id"])}
    return view


def _ua_add_op(owner_id, ua):
    follow_up = ua.get("follow_up") or {}
    detector = ua.get("detector")
    if detector is None and _is_waiting_start(ua, owner_id):
        detector = "start_possible"
    if detector is None and follow_up.get("close_on") == "pr_closed":
        detector = "pr_closed"
    item = {"id": ua["id"], "description": ua["description"], "kind": "auto" if detector else "ask"}
    if detector:
        item["detector"] = detector
    if ua.get("needs_answer"):
        item["answer_required"] = True
    if follow_up:
        item.update(rule=follow_up.get("rule"), url=follow_up.get("url"))
    if ua.get("since"):
        item["since"] = ua["since"]
    return {"op": "ua_add", "ua": item}


def split_view(view_cand, view_new, ops=None):
    """(state_v3, ops) for a view next_state returned. ops ({uid: [op, ...]}) gain a ua_add for each user action
    next_state added and a ua_ack for each it removed (including every open action of a task it moved to history).
    last_action_number rises to the highest number used."""
    state = copy.deepcopy(view_new)
    state["schema_version"] = SCHEMA_VERSION
    ops = {uid: list(items) for uid, items in (ops or {}).items()}
    numbers = [state["supervisor"].get("last_action_number", 0)]
    for key in ("tasks", "projects"):
        after_by_id = {o["id"]: o for o in view_new.get(key, [])}
        for old in view_cand.get(key, []):
            before = {ua["id"] for ua in old.get("user_actions", [])}
            after = after_by_id.get(old["id"], {}).get("user_actions", [])
            numbers += [_ua_number(ua["id"]) for ua in after]
            added = [_ua_add_op(old["id"], ua) for ua in after if ua["id"] not in before]
            acked = [{"op": "ua_ack", "id": i} for i in sorted(before - {ua["id"] for ua in after})]
            requests = {ua["id"] for ua in after_by_id.get(old["id"], {}).get("agent_actions", [])}
            acked += [{"op": "ua_ack", "id": ua["id"]} for ua in old.get("agent_actions", []) if ua["id"] not in requests]
            if added or acked:
                ops.setdefault(old.get("uid"), []).extend(added + acked)
    state["supervisor"]["last_action_number"] = max(numbers)
    cand_uids = {t["id"]: t.get("uid") for t in view_cand["tasks"]}
    for key, moved in NOTE_MOVED_KEYS.items():
        for item in state.get(key, []):
            for k in moved:
                item.pop(k, None)
    for stub in state["history"]:
        if not stub.get("uid") and cand_uids.get(stub["id"]):
            stub["uid"] = cand_uids[stub["id"]]
        if "project" in stub:
            stub["project"] = {"id": stub["project"]["id"]}
    return state, ops


def _runtime_shape_errors(prefix, item):
    errors = []
    seen = item.get("note_seen")
    if seen is not None and not (isinstance(seen, dict) and set(seen) <= set(SEEN_KEYS)
                                 and all(v is None or isinstance(v, str) for v in seen.values())):
        errors.append(f"{prefix}: note_seen must be {{{', '.join(SEEN_KEYS)}}} with strings or null")
    hold = item.get("user_hold")
    if hold is not None and not (isinstance(hold, dict) and _str(hold.get("at")) and hold.get("reason") in HOLD_REASONS):
        errors.append(f"{prefix}: user_hold must be {{at, status, assignee, reason}} with reason in {list(HOLD_REASONS)}")
    for key, fields in (("confirmed", ("at",)), ("external_wait", ("at", "for")), ("artifacts_quarantine", ("at", "ua")), ("done_proposed", ("at", "summary"))):
        if item.get(key) is not None and not _fields_ok(item[key], fields):
            errors.append(f"{prefix}: {key} must be {{{', '.join(fields)}}} with non-empty strings")
    if "art_from" in item and not (_nonneg_int(item["art_from"]) and item["art_from"] >= 1):
        errors.append(f"{prefix}: art_from must be a positive integer")
    if not _nonneg_int(item.get("last_artifact_number", 0)):
        errors.append(f"{prefix}: last_artifact_number must be a non-negative integer")
    return errors


def _removed_form_errors(state):
    """Forms of a v3 state that version 0.3.0 still read. A candidate that has one is refused, so that nothing it says
    is dropped silently; each error says what to write instead."""
    errors, gone = [], "was removed after version 0.3.0"
    items = lambda key: [i for i in state.get(key) or [] if isinstance(i, dict)]
    for t in items("tasks"):
        if "awaiting_read" in t:
            errors.append(f"task {t.get('id')}: awaiting_read {gone}; remove the key, and put a listed worker whose result "
                          "is recorded in kept")
    sessions = [(f"worker {w.get('id')}", w) for w in items("workers")]
    sessions += [(f"project {p.get('id')}: manager", p.get("manager") or {}) for p in items("projects")]
    for prefix, session in sessions:
        if session.get("intended_state") == "running" and session.get("runtime") is None:
            errors.append(f"{prefix}: a running session without runtime (started in the desktop app) {gone}; ask the user to "
                          "finish it in the app, then set intended_state and observed_state to terminated")
        if "read_confirmed" in (session.get("last_report") or {}):
            errors.append(f"{prefix}: last_report.read_confirmed {gone}; remove the key")
    return errors


def _storage_errors(state, notes):
    """Checks of the v3 storage form that the domain view cannot see. notes maps uid to note text."""
    if state.get("schema_version") != SCHEMA_VERSION:
        return [f"schema_version must be {SCHEMA_VERSION}"]
    errors = []
    sup = state.get("supervisor") or {}
    if not _nonneg_int(sup.get("last_action_number", 0)):
        errors.append("supervisor.last_action_number must be a non-negative integer")
    if not isinstance(sup.get("note_warnings", {}), dict):
        errors.append("supervisor.note_warnings must be an object")
    journal = sup.get("note_journal")
    if journal is not None and not (isinstance(journal, dict) and _nonneg_int(journal.get("rev"))
                                    and isinstance(journal.get("entries"), list)):
        errors.append("supervisor.note_journal must be null or {rev, entries}")
    live_uids = {}
    for key in ("tasks", "projects", "history"):
        for item in state.get(key, []):
            prefix = f"{key} {item.get('id')}"
            if "followups" in item:
                errors.append(f"{prefix}: followups was removed in schema_version {SCHEMA_VERSION}; use agent_actions (AA-NNNN)")
            moved = [k for k in NOTE_MOVED_KEYS[key] if k in item]
            if moved:
                errors.append(f"{prefix}: {moved} belong to the note")
            uid = item.get("uid")
            if not _str(uid):
                errors.append(f"{prefix}: uid must be a non-empty string")
                continue
            # A stub's note may be gone (the user deleted it); only live items need theirs.
            if uid not in notes and key != "history":
                errors.append(f"{prefix}: note {uid} not found")
            if key != "history":
                if uid in live_uids:
                    errors.append(f"{prefix}: uid {uid} is also used by {live_uids[uid]}")
                live_uids[uid] = prefix
            errors += _runtime_shape_errors(prefix, item)
    stub_ids = {s.get("id") for s in state.get("history", [])}
    for t in state.get("tasks", []):
        if t.get("id") in stub_ids and "art_from" not in t:
            errors.append(f"tasks {t.get('id')}: a revived task needs art_from")
    return errors


def note_props(kind, item, workers_by_id):
    """(status, assignee) commit derives for a live task or project of the view (3.4 (1)), or None to leave the
    note's props alone (stubs, user_hold). An archived result has assignee None: keep the note's assignee."""
    if kind not in ("task", "project"):
        return None
    if item.get("confirmed"):
        return ("done", "user")
    if item.get("cancel" if kind == "task" else "close"):
        return ("archived", None)
    if item.get("user_hold"):
        return None
    if kind == "project":
        return ("in progress", "user") if item.get("user_actions") or item.get("done_proposed") else ("in progress", "agent")
    actions = item.get("user_actions", [])
    status = derive_status(item, workers_by_id)
    # Completion is the user's to confirm: a finished task is done/user only once confirmed, and a task waiting only
    # for the user to read held results is in progress/user until the user sets done/user. A batch member waiting
    # only for its confirmation is done/agent: the user confirms it with the batch's review task (references/queues-batches-prs.md 6.16).
    if status == "done":
        return ("done", "user")
    if external_wait(item, workers_by_id):
        return EXTERNAL_PAIR
    if _awaiting_review(item):
        return ("done", "agent")
    return ("in progress", "user") if status == "needs_user" else ("in progress", "agent")


def id_props(state):
    """{uid: {task_id, project_id}} commit writes to the notes of a state or view, so the kanban shows
    them. A live task wins over its stub; a project note has no task_id."""
    out = {}
    for sb in state.get("history", []):
        out[sb.get("uid")] = {"task_id": sb["id"], "project_id": (sb.get("project") or {}).get("id")}
    for t in state.get("tasks", []):
        out[t.get("uid")] = {"task_id": t["id"], "project_id": t.get("project_id")}
    for p in state.get("projects", []):
        out[p.get("uid")] = {"task_id": None, "project_id": p["id"]}
    out.pop(None, None)
    return out


def _id_changes(text, ids):
    props = parse_frontmatter(text)[0]
    return {k: v for k, v in ids.items() if props.get(k) != v}


NOTE_USER_VALUES = (("in progress", "user"), ("pending", "user"), ("backlog", "user"))
NOTE_AGENT_RESUME = (("in progress", "agent"), ("backlog", "agent"))


def user_transition(seen, cur, ctx):
    """Classify a user's change of a note (3.4 (2)). seen and cur are {status, assignee, ua_sha, art_sha}; seen is
    None for an untracked note, cur None when the frontmatter cannot be read. ctx: tracked, live, active,
    hold (None, "pause", "invalid"), open_ua, confirmable (every open user action is a held read action or completion ask),
    done_proposed, kind ("task" or "project"), duplicate, artifacts_ok.
    Returns {event, row, ack, clear_invalid[, pause]}: row is the table row (0 for no change), ack the values to copy
    into note_seen once handled (an invalid change acks nothing; a status change leaves an artifact change for later)."""
    hold = ctx.get("hold")

    def result(event, row, ack, **extra):
        return {"event": event, "row": row, "ack": ack, "clear_invalid": hold == "invalid" and event != "invalid", **extra}

    if not ctx.get("tracked"):
        if cur is None or cur.get("assignee") != "agent":
            return result("none", 2, None)
        return result("pickup", 1, cur) if cur.get("status") == "backlog" else result("invalid", 3, None)
    pair = ((cur or {}).get("status"), (cur or {}).get("assignee"))
    task = ctx.get("kind") == "task"
    if (cur is None or ctx.get("duplicate") or pair[0] not in NOTE_STATUSES or pair[1] not in NOTE_ASSIGNEES
            or pair in (("pending", "agent"), ("waiting", "agent")) or (not task and "waiting" in pair)
            or (pair[1] == "external" and (not task or (pair[0] not in ("waiting", "done", "archived") and seen.get("assignee") != "external")))):
        return result("invalid", 4, seen)
    prev = (seen.get("status"), seen.get("assignee"))
    if pair != prev and pair[1] == "external" and pair[0] != "waiting":
        # A drag on the user's kanban changes only the status: outside its waiting column a card is the user's.
        pair = (pair[0], "user")
    art_changed = cur.get("art_sha") != seen.get("art_sha")
    # A project-note edit left out of another event's ack is reported by the next scan.
    doc_changed = ctx.get("kind") == "project" and bool(doc_changes(seen, cur))
    doc_kept = dict(cur, doc_shas=seen.get("doc_shas")) if doc_changed else cur
    if pair == prev:
        if art_changed:
            if ctx.get("artifacts_ok", True) or not (ctx.get("live") and ctx.get("kind") == "task"):
                return result("artifacts_edit", 22, doc_kept)
            return result("artifacts_broken", 23, doc_kept)
        if doc_changed:
            return result("project_edit", 26, cur)
        # A checkbox or sub-item edit alone never needs handling: answers are read on resume.
        return result("none", 10 if pair == ("in progress", "user") and ctx.get("open_ua") else 0, cur)
    ack = dict(doc_kept, art_sha=seen.get("art_sha")) if art_changed else doc_kept
    if prev[0] == "archived":
        return result("invalid", 19, seen)
    if pair[0] == "archived":
        return result("cancel", 17, ack) if task else result("close", 18, ack)
    if task and not ctx.get("live") and pair in NOTE_AGENT_RESUME:
        # A stub has no worker or hold to resume: handing it to the agent is a reopen whatever it showed before.
        return result("reopen", 16, ack)
    found = None
    if pair[0] == "waiting":
        # waiting/user is a status set by hand without the assignee.
        if ctx.get("live") and (hold == "pause" or prev[0] in ("in progress", "waiting")):
            found = ("wait", 28)
    elif hold == "pause":
        if pair in NOTE_AGENT_RESUME:
            found = ("resume", 8)
        elif pair in NOTE_USER_VALUES:
            found = ("none", 9)
        elif task and pair[0] == "done":
            found = ("cancel", 15)
        elif not task and pair == ("done", "user") and prev[0] in ("done", "in progress", "pending"):
            found = ("confirm", 14)
    elif prev[0] in ("in progress", "waiting"):
        if prev[1] in ("agent", "external") and pair in NOTE_USER_VALUES:
            found = ("pause", 5 if ctx.get("active") else 7)
        elif prev[1] == "user" and pair in NOTE_USER_VALUES[1:]:
            found = ("pause", 6 if ctx.get("active") else 7)
        elif prev[1] == "agent" and pair == ("backlog", "agent"):
            found = ("restore", 12)
        elif prev[1] == "user" and pair == ("in progress", "agent") and not task and ctx.get("done_proposed"):
            return result("reject_done", 24, ack)
        elif prev[1] in ("user", "external") and pair in NOTE_AGENT_RESUME:
            found = ("resume", 11)
        elif task and pair == ("done", "user") and ctx.get("confirmable"):
            found = ("confirm", 13)
        elif task and pair[0] == "done":
            found = ("cancel", 15)
        elif not task and pair == ("done", "user"):
            found = ("confirm", 14)
    elif prev == ("done", "agent"):
        if pair == ("done", "user"):
            found = ("confirm", 13 if task else 14)
        elif pair == ("backlog", "agent"):
            found = ("reopen", 16)
        elif not task and pair[0] == "in progress":
            return result("reject_done", 21, ack, pause=pair[1] == "user")
    elif prev == ("done", "user"):
        if pair == ("done", "agent"):
            found = ("restore", 20)
        elif pair == ("backlog", "agent"):
            found = ("reopen", 16)
    return result(found[0], found[1], ack) if found else result("invalid", None, seen)


def artifact_needs(view_task, workers, items):
    """Unmet needs of a live task on its `## 成果物` rows (3.9), as text for the quarantine user action.
    items are parse_artifacts rows, not the view, so a group broken by the user is seen as broken."""
    art_from = view_task.get("art_from")
    rows = [i for i in items if art_from is None or i["n"] >= art_from]
    artifacts = artifacts_view(rows)
    recorded = {"artifacts": artifacts, "branches": view_task.get("branches")}
    mine = [w for w in workers if w.get("task_id") == view_task["id"]]
    needs = []
    for w in mine:
        if (w.get("intended_state") == "terminated" and not view_task.get("cancel") and w.get("observed_state") != "missing"
                and not w.get("replaced_by") and w["id"] not in _no_result_ids(view_task)
                and not _delivery_artifacts_ok(w.get("delivery"), recorded)):
            needs.append(f"{w['id']} の完了の記録({w.get('delivery')} の成果物)")
    pr_urls = set(_pr_urls({"artifacts": artifacts}))
    for ua in view_task.get("user_actions", []):
        url = (ua.get("follow_up") or {}).get("url")
        if url and url not in pr_urls:
            needs.append(f"{ua['id']} の PR {url}")
        for w in mine:
            if w.get("kind") == "git" and _is_push_decision(ua, w) and not _worker_branch(recorded, w):
                needs.append(f"{ua['id']} の対象 {w['id']} の branch {w.get('branch')} の記録")
    for g in sorted({i["g"] for i in rows}):
        kinds = [i["kind"] for i in rows if i["g"] == g]
        if _group_incomplete(kinds):
            needs.append(f"グループ {g} の branch の直後の commit")
    return needs


def _text_sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def note_values(text):
    """{status, assignee, ua_sha, art_sha, doc_shas} of a note (what note_seen tracks), or None when its frontmatter is
    unreadable. doc_shas (project notes only, else None) is a JSON object {section: sha} of the sections the user writes."""
    props, body, errors = parse_frontmatter(text)
    if errors:
        return None
    sections = parse_sections(body)
    doc = None
    if note_kind(props) == "project":
        doc = json.dumps({k: _text_sha(v.strip())[:16] for k, v in sections.items() if k not in DOC_SKIP_SECTIONS},
                         ensure_ascii=False, sort_keys=True)
    return {"status": props.get("status"), "assignee": props.get("assignee"),
            "ua_sha": _text_sha(sections.get(UA_SECTION, "")),
            "art_sha": art_sha(parse_artifacts(sections.get(ART_SECTION, ""))[0]), "doc_shas": doc}


def doc_changes(seen, cur):
    """Names of the project-note sections whose text differs between two note_values (added and removed ones too);
    empty when either side has no doc_shas (a task note, or a note_seen written before doc_shas existed)."""
    if not (seen or {}).get("doc_shas") or not (cur or {}).get("doc_shas"):
        return []
    old, new = json.loads(seen["doc_shas"]), json.loads(cur["doc_shas"])
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))


def _pair(values):
    return ((values or {}).get("status"), (values or {}).get("assignee"))


def journal_reflected(text, entry, rev):
    """True when the note (None when missing) already shows a journal entry's write (3.5 step 1): its sha is after_sha,
    one of the block ids it created exists, one of its rev marks exists, its props are the written after values, or the
    note is not the one before the write any more and its ops have nothing left to change (the user moved the card since).
    Block ids that existed before the write are not in new_ids, so they never count."""
    if text is None:
        return False
    if _text_sha(text) == entry.get("after_sha"):
        return True
    lines = text.split("\n")
    if any(_has_block(lines, block_id) for block_id in entry.get("new_ids", [])):
        return True
    if re.search(rf"\bdone=\S+ r{rev}(?=[ \t])|\"r\":{rev}[,}}]", text):
        return True
    after, before = _pair(entry.get("after")), _pair(entry.get("before"))
    if after != before and _pair(note_values(text)) == after:
        return True
    if entry.get("before_sha") in (None, _text_sha(text)):
        return False
    try:
        return apply_note_ops(text, entry.get("ops", []), entry["at"], rev)[0] == text
    except StateError:
        return False


def number_note_ops(ops, next_ua, art_last):
    """Fill the user action ids and artifact numbers the supervisor left out (3.5 step 3). ops is {uid: [op, ...]},
    next_ua the first free action number (UA- for user actions, AA- for requests to the agent), art_last {uid: highest artifact number used}. Returns new ops."""
    out = {}
    for uid in sorted(ops):
        last = art_last.get(uid, 0)
        filled = []
        for op in copy.deepcopy(ops[uid]):
            if op.get("op") in ("st_add", "st_adopt") and not (op.get("st") or {}).get("id"):
                op.setdefault("st", {})["id"] = f"ST-{next_ua:04d}"
                next_ua += 1
            if op.get("op") in ("ua_add", "ua_adopt") and not (op.get("ua") or {}).get("id"):
                req = op["op"] == "ua_adopt" or (op.get("ua") or {}).get("kind") == "req"
                op.setdefault("ua", {})["id"] = f"{'AA' if req else 'UA'}-{next_ua:04d}"
                next_ua += 1
            if op.get("op") in ("art_add", "art_replace_group"):
                for item in op.get("items") or []:
                    if "n" not in item:
                        last += 1
                        item["n"] = last
                    last = max(last, item["n"]) if isinstance(item["n"], int) else last
            filled.append(op)
        out[uid] = filled
    return out


def _free_uid(t, taken):
    """The note uid of time t, one second later while taken."""
    while t.strftime("%Y%m%d_%H%M%S") in taken:
        t += timedelta(seconds=1)
    return t.strftime("%Y%m%d_%H%M%S")


def _pr_urls(task):
    urls = []
    for a in task.get("artifacts", []):
        if a.get("kind") == "pr" and isinstance(a.get("url"), str) and a["url"] not in urls:
            urls.append(a["url"])
    return urls


def new_pr_urls(current, candidate):
    """(task_id, url) for every pr artifact url in the candidate that the same task does not have in current."""
    cur_tasks = {t.get("id"): t for t in current.get("tasks", [])}
    found = []
    for task in candidate.get("tasks", []):
        old = set(_pr_urls(cur_tasks.get(task.get("id"), {})))
        found += [(task.get("id"), url) for url in _pr_urls(task) if url not in old]
    return found


def follow_up_label(artifact, url):
    label = (artifact or {}).get("label")
    if isinstance(label, str) and label.strip():
        return label
    m = PR_URL_RE.match(url)
    return f"{m.group(1)}/{m.group(2)}#{m.group(3)}" if m else url


def follow_up_actions(state, task_id, url, rules, now, closed=False):
    """New follow-up user actions for one pr url of a task. Does not modify state.
    A rule whose (rule, url) pair the task already has is skipped, and so is every pr_closed rule when closed."""
    task = next((t for t in state.get("tasks", []) if t.get("id") == task_id), None)
    if task is None:
        raise StateError(f"task {task_id} not found")
    artifact = next((a for a in task.get("artifacts", []) if a.get("kind") == "pr" and a.get("url") == url), None)
    label = follow_up_label(artifact, url)
    have = {(ua["follow_up"].get("rule"), ua["follow_up"].get("url"))
            for ua in task.get("user_actions", []) if isinstance(ua.get("follow_up"), dict)}
    next_num = _next_ua_number(state)
    actions = []
    for rule in rules:
        if (rule["id"], url) in have or (closed and rule["close_on"] == "pr_closed"):
            continue
        actions.append({
            "id": f"UA-{next_num:04d}",
            "description": re.sub(r"\{(label|url)\}", lambda m: label if m.group(1) == "label" else url, rule["text"]),
            "since": now,
            "follow_up": {"rule": rule["id"], "url": url, "close_on": rule["close_on"]},
        })
        next_num += 1
    return actions


def _project(state, project_id):
    project = next((p for p in _projects(state) if p.get("id") == project_id), None)
    if project is None:
        raise StateError(f"project {project_id} not found")
    return project


def parse_project_report(text, expect_project=None):
    """Extract the last project-report block of a project manager's message."""
    blocks = PROJECT_REPORT_RE.findall(text)
    if not blocks:
        return {"ok": False, "error": "no project-report block found"}
    try:
        report = json.loads(blocks[-1])
    except json.JSONDecodeError as e:
        return {"ok": False, "error": f"invalid JSON in project-report block: {e}"}
    if not isinstance(report, dict):
        return {"ok": False, "error": "project-report must be a JSON object"}
    missing = [f for f in ("project_id", "status", "summary", "reviews", "plans", "questions") if f not in report]
    if missing:
        return {"ok": False, "error": f"missing fields: {missing}"}
    if report["status"] not in MANAGER_REPORT_STATUSES:
        return {"ok": False, "error": f"invalid status {report['status']!r}"}
    if not isinstance(report["project_id"], str) or not isinstance(report["summary"], str):
        return {"ok": False, "error": "project_id and summary must be strings"}
    if not isinstance(report["questions"], list) or not all(
            (isinstance(q, str) and q) or (_fields_ok(q, ("task_id", "text")) and TASK_ID_RE.match(q["task_id"]))
            for q in report["questions"]):
        return {"ok": False, "error": "questions must be a list of non-empty strings or {task_id: T-NNNN, text} objects"}
    if report["status"] == "needs_input" and not report["questions"]:
        return {"ok": False, "error": "status needs_input requires at least one question"}
    if not isinstance(report["reviews"], list) or not isinstance(report["plans"], list):
        return {"ok": False, "error": "reviews and plans must be lists"}
    for r in report["reviews"]:
        if not isinstance(r, dict) or _id_number(REVIEW_ID_RE, r.get("review_id")) is None:
            return {"ok": False, "error": "each review needs review_id R-NNNN"}
        if r.get("verdict") not in ("approve", "reject"):
            return {"ok": False, "error": f"review {r['review_id']}: verdict must be approve or reject"}
        if not all(isinstance(r.get(k, ""), str) for k in ("comment", "redo")):
            return {"ok": False, "error": f"review {r['review_id']}: comment and redo must be strings"}
        if r["verdict"] == "reject" and not r.get("redo", "").strip():
            return {"ok": False, "error": f"review {r['review_id']}: reject requires a non-empty redo"}
    for plan in report["plans"]:
        kind = plan.get("kind") if isinstance(plan, dict) else None
        keys = {"redo": ("task_id", "text"), "new": ("title", "text")}.get(kind)
        if keys is None:
            return {"ok": False, "error": "each plan needs kind redo or new"}
        if not _fields_ok(plan, keys) or not isinstance(plan.get("worker_id", ""), str):
            return {"ok": False, "error": f"a {kind} plan needs non-empty {' and '.join(keys)} (worker_id, when given, a string)"}
        if not isinstance(plan.get("done_when", ""), str):
            return {"ok": False, "error": f"a {kind} plan's done_when, when given, must be a string"}
    if not isinstance(report.get("knowledge", []), list):
        return {"ok": False, "error": "knowledge, when given, must be a list"}
    for item in report.get("knowledge", []):
        error = _knowledge_errors(item)
        if error:
            return {"ok": False, "error": error}
    if "done" in report and not (isinstance(report["done"], str) and report["done"].strip()):
        return {"ok": False, "error": "done, when given, must be a non-empty summary string"}
    if expect_project is not None and report["project_id"] != expect_project:
        return {"ok": False, "error": f"project_id {report['project_id']!r} does not match {expect_project!r}"}
    return {"ok": True, "report": report}


def _live(worker):
    # A worker that can take a message right now.
    return worker.get("intended_state") == "running" and worker.get("observed_state") in ("running", "idle", "needs_input")


def _review_action(worker, verdict, running):
    review = worker["review"]
    if review.get("state") == "requested" and not worker.get("replaced_by"):
        matches = ((worker.get("last_report") or {}).get("message_ref") == review.get("message_ref")
                   or worker.get("observed_state") in ("terminated", "missing"))
        if matches and worker["id"] not in running:
            return f"{verdict}_ok"
        if review.get("stale_notified") != review.get("message_ref"):
            return "stale_notify"
    return "stale_silent"


def plan_actions(state, project_id, report, running=(), proposal_titles=()):
    """Turn a project-report's reviews and plans into the operations the supervisor performs. Does not modify state.
    `running` holds the worker ids the supervisor just found running with get. For a project with a note (uid), a new
    task proposal becomes proposal_note (a backlog/user task note with parent); proposal_titles are the titles of its
    backlog/user child notes, which make a proposal with the same title a duplicate."""
    project = _project(state, project_id)
    tasks = {t["id"]: t for t in state.get("tasks", [])}
    workers_by_id = {w["id"]: w for w in state.get("workers", [])}
    by_review = {w["review"]["id"]: w for w in state.get("workers", [])
                 if isinstance(w.get("review"), dict) and tasks.get(w.get("task_id"), {}).get("project_id") == project_id}
    actions = []
    for r in report.get("reviews", []):
        base = {"review_id": r["review_id"], "verdict": r["verdict"], "comment": r.get("comment", ""), "redo": r.get("redo", "")}
        w = by_review.get(r["review_id"])
        if w is None or tasks[w["task_id"]].get("cancel"):
            reason = "no such review in this project" if w is None else "the task was cancelled"
            actions.append(dict(base, kind="stale_silent", reason=reason))
            continue
        actions.append(dict(base, kind=_review_action(w, r["verdict"], set(running)), worker_id=w["id"], task_id=w["task_id"]))
    stubs = {s["id"]: s for s in state.get("history", [])}
    open_titles = {ua["proposal"]["title"] for ua in project.get("user_actions", []) if isinstance(ua.get("proposal"), dict)}
    open_titles |= set(proposal_titles)
    seen_redos = set()
    for plan in report.get("plans", []):
        if plan["kind"] == "new":
            dup = plan["title"] in open_titles
            open_titles.add(plan["title"])
            action = {"kind": "proposal_dup" if dup else "proposal_add", "title": plan["title"], "text": plan["text"]}
            if project.get("uid") and not dup:
                action.update(kind="proposal_note", parent=project["uid"])
                if plan.get("done_when", "").strip():
                    action["done_when"] = plan["done_when"].strip()
            actions.append(action)
            continue
        tid, text = plan["task_id"], plan["text"]
        action = {"task_id": tid, "text": text}
        task = tasks.get(tid)
        if task is None:
            mine = (stubs.get(tid, {}).get("project") or {}).get("id") == project_id
            actions.append(dict(action, kind="redo_archived" if mine else "redo_foreign"))
            continue
        if task.get("project_id") != project_id:
            actions.append(dict(action, kind="redo_foreign"))
            continue
        if (tid, text) in seen_redos or any(x.get("text") == text for x in task.get("redos", [])):
            actions.append(dict(action, kind="redo_dup"))
            continue
        seen_redos.add((tid, text))
        live = [w for w in (workers_by_id.get(wid) for wid in task.get("worker_ids", [])) if w and _live(w)]
        target = next((w for w in live if w["id"] == plan.get("worker_id")), None)
        if target is None and len(live) == 1:
            target = live[0]
        if target is not None:
            actions.append(dict(action, kind="redo_send", worker_id=target["id"]))
        else:
            actions.append(dict(action, kind="redo_ambiguous" if live else "redo_start",
                                worker_ids=[w["id"] for w in live]))
    if project.get("uid"):
        actions += [{"kind": "knowledge", "uid": project["uid"], "key": k["key"], "text": k["text"].strip()}
                    for k in report.get("knowledge", [])]
    for q in report.get("questions", []) if report.get("status") == "needs_input" else []:
        # A question about one task of this project goes to that task's note; anything else stays on the project note.
        task = tasks.get(q["task_id"]) if isinstance(q, dict) else None
        if task is not None and task.get("project_id") == project_id:
            actions.append({"kind": "question", "task_id": task["id"], "uid": task.get("uid"), "text": q["text"]})
        else:
            text = f"{q['task_id']}: {q['text']}" if isinstance(q, dict) else q
            actions.append({"kind": "question", "uid": project.get("uid"), "text": text})
    if report.get("done"):
        actions.append({"kind": "project_done", "summary": report["done"]})
    return actions


def _parent_uids(value):
    """Note uids a parent property links: "[[uid]]", a path ending in uid.md, or a list of those."""
    return set(re.findall(r"\d{8}_\d{6}", json.dumps(value)))


def parent_project_id(state, parent):
    """P-id of the open project whose note the parent property links ([[uid]], [[path|alias]], a path, or a list of
    those), or None. The plugin's project command writes [[<path without .md>|<title>]]."""
    names = set()
    for value in parent if isinstance(parent, list) else [parent]:
        if isinstance(value, str):
            for target in re.findall(r"\[\[([^\]|#]+)", value) or [value]:
                name = target.strip().rsplit("/", 1)[-1]
                names.add(name[:-3] if name.endswith(".md") else name)
    for p in state.get("projects", []):
        note = (p.get("note") or "").rsplit("/", 1)[-1]
        if not p.get("close") and names & {p.get("uid"), note[:-3] if note.endswith(".md") else note} - {None, ""}:
            return p["id"]
    return None


def proposal_titles(texts, project_uid):
    """Titles of the backlog/user task notes whose parent is the project note: proposals waiting for the user."""
    titles = set()
    for text in texts.values():
        props = parse_frontmatter(text)[0]
        if (note_kind(props) == "task" and (props.get("status"), props.get("assignee")) == ("backlog", "user")
                and project_uid in _parent_uids(props.get("parent")) and isinstance(props.get("title"), str)):
            titles.add(props["title"])
    return titles


def _cell(value):
    return ("-" if value in (None, "") else str(value)).replace("|", "\\|").replace("\n", " ")


def roster(state, project_id, prefix=""):
    """Markdown roster of a project's workers and open reviews, sent to its manager session. `terminal` is the hc name
    of a herdr worker (prefix + handle)."""
    project = _project(state, project_id)
    tasks = {t["id"]: t for t in state.get("tasks", []) if t.get("project_id") == project_id}
    workers = [w for w in state.get("workers", []) if w.get("task_id") in tasks]
    lines = [f"### Workers of {project_id} {project['name']}", ""]
    if not workers:
        lines.append("(no workers)")
    else:
        lines += ["| worker | task | task title | worker title | cwd | session_id | observed | report | review | terminal |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for w in workers:
            review = w.get("review") or {}
            rv = f"{review['id']} {review['state']}" if review else ""
            lines.append("| " + " | ".join(_cell(v) for v in (
                w["id"], w["task_id"], tasks[w["task_id"]].get("title"), w.get("title"), w.get("cwd"), w.get("session_id"),
                w.get("observed_state"), (w.get("last_report") or {}).get("status"), rv,
                prefix + w["handle"] if w.get("handle") and w.get("runtime") != "cloud" else "")) + " |")
    lines += ["", "### Open reviews", ""]
    open_reviews = [w for w in workers if (w.get("review") or {}).get("state") == "requested" and not w.get("replaced_by")
                    and not tasks[w["task_id"]].get("cancel")]
    if not open_reviews:
        lines.append("(none)")
    else:
        lines += ["| review | worker | task | ref | requested at |", "| --- | --- | --- | --- | --- |"]
        for w in open_reviews:
            r = w["review"]
            lines.append("| " + " | ".join(_cell(v) for v in (r["id"], w["id"], w["task_id"], r.get("ref"), r.get("at"))) + " |")
    return "\n".join(lines) + "\n"


def _parse_time(value):
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return t if t.tzinfo else t.astimezone()


def _held(item):
    """Whether the sessions of a task or project must not be started."""
    return any(item.get(k) for k in ("cancel", "user_hold", "artifacts_quarantine"))


def waits(state, now, hub_minutes=HUB_WAIT_MINUTES, review_minutes=REVIEW_WAIT_MINUTES, restarting=(), resumed_at=None):
    """Workers whose wait for their project manager crossed a threshold and has no wait user action yet. The user can do
    nothing about a wait for a manager that the supervisor starts again (recorded so, or in restarting: project ids), and
    the wait counts anew from that start, or from resumed_at, when sv.sh last resumed managers."""
    now_t = _parse_time(now)
    if now_t is None:
        raise StateError(f"--now {now!r} is not an ISO time")
    tasks = {t["id"]: t for t in state.get("tasks", []) if t.get("project_id")}
    down, started = set(restarting), {}
    for p in _projects(state):
        m = p.get("manager") or {}
        if not _held(p) and (m.get("intended_state") == "queued" or m.get("intended_state") == "running" and _gone(m)):
            down.add(p["id"])
        started[p["id"]] = max((_parse_time(t) for t in m.get("restarts", [])), default=None)

    def over(since, project_id, minutes):
        times = [t for t in (_parse_time(since), started.get(project_id), _parse_time(resumed_at)) if t]
        return _parse_time(since) and (now_t - max(times)).total_seconds() > minutes * 60

    found = []
    for w in state.get("workers", []):
        task = tasks.get(w.get("task_id"))
        if task is None or task.get("cancel") or w.get("replaced_by") or task["project_id"] in down:
            continue
        descs = [ua.get("description", "") for ua in task.get("user_actions", [])]
        base = {"worker_id": w["id"], "task_id": task["id"], "project_id": task["project_id"]}
        report = w.get("last_report") or {}
        if (report.get("status") == "awaiting_manager" and w.get("observed_state") in ("idle", "needs_input")
                and not any(d.startswith(p.format(wid=w["id"])) for p in HUB_WAIT_PREFIXES for d in descs)):
            if over(w.get("awaiting_since"), task["project_id"], hub_minutes):
                found.append(dict(base, kind="hub", since=w["awaiting_since"]))
        review = w.get("review") or {}
        if review.get("state") == "requested" and not any(
                d.startswith(p.format(wid=w["id"])) for p in REVIEW_WAIT_PREFIXES for d in descs):
            if over(review.get("at"), task["project_id"], review_minutes):
                found.append(dict(base, kind="review", review_id=review["id"], since=review["at"]))
    return found


def _resumable_manager(manager):
    sid = manager.get("session_id")
    return manager.get("runtime") == "herdr" and isinstance(sid, str) and bool(UUID_RE.match(sid))


def _restart_row(manager, now_t):
    """The recorded starts since the manager last stayed up, oldest first."""
    row, after = [], now_t
    for t in reversed(manager.get("restarts", [])):
        if (after - _parse_time(t)).total_seconds() > RESTART_ROW_MINUTES * 60:
            break
        row.insert(0, t)
        after = _parse_time(t)
    return row


def restart_due(manager, now_t):
    """When the supervisor may start this gone manager again, or None when it may now."""
    row = _restart_row(manager, now_t)
    if not row:
        return None
    due = _parse_time(row[-1]) + timedelta(minutes=RESTART_DELAYS[min(len(row), len(RESTART_DELAYS) - 1)])
    return due if due > now_t else None


def vanished_managers(state, terminals):
    """Handles of the running herdr managers whose terminal is gone from `hc ls --all` (own_terminals) and that can be
    resumed: after a machine or Herdr restart sv.sh resumes them (launch-plan --resume --run). A manager with
    `resumed_at` already had its resume and is left to the supervisor (references/projects.md 6.12); one of a project on
    hold stays stopped."""
    names = {t.get("name") for t in terminals}
    return [manager_handle(p) for p in _projects(state)
            if (p.get("manager") or {}).get("intended_state") == "running" and _resumable_manager(p["manager"])
            and not p["manager"].get("resumed_at") and not _held(p) and manager_handle(p) not in names]


def manager_reconcile(manager, rows, events=None, now=None, held=False):
    """Decisions for one manager session from rows (manager_rows_from_hc) and an optional summary of its latest message.
    rows: objects with session_id, started_by, and running / archived flags.
    events: {"last_message_ref": str | null, "pending_approval": bool}; without it, handle_turn and pending_approval are not
    judged, and a gone manager counts as one without a conversation to resume.
    now: ISO time; without it, the recorded restarts are not judged. held: its project is on hold."""
    sid = manager.get("session_id")
    previous = set(manager.get("previous_session_ids", []))
    decisions = []
    row = None
    for r in rows:
        rid = r.get("session_id")
        archived = r.get("archived")
        # Listed until archived, so its user action is resolved by observing the archive.
        if r.get("started_by") in previous | {sid} - {None} and not archived:
            decisions.append({"decision": "foreign_session", "session_id": rid})
        if rid in previous and not archived:
            decisions.append({"decision": "stale_previous", "session_id": rid})
        if sid is not None and rid == sid:
            row = r
    if sid is None or manager.get("intended_state") == "queued":
        return decisions
    if row is None or row.get("archived"):
        missing = {"decision": "update", "observed_state": "missing"}
        now_t = _parse_time(now)
        due = now_t and restart_due(manager, now_t)
        if manager.get("intended_state") == "terminated":
            if row is not None:
                decisions.append({"decision": "update", "observed_state": "terminated"})
            elif not _gone(manager):
                decisions.append(missing)
        elif held:
            decisions.append(missing)
        elif due:
            decisions += [{"decision": "restart_wait", "until": due.isoformat(timespec="seconds")}, missing]
        else:
            # The same conversation once, when there is one; a session that does not stay up is replaced.
            resumable = (_resumable_manager(manager) and (events or {}).get("last_message_ref") and not manager.get("resumed_at")
                         and not (now_t and _restart_row(manager, now_t)))
            decisions.append({"decision": "resume" if resumable else "replace", "session_id": sid,
                              "terminal": "gone" if row is None else "finished"})
        return decisions
    if manager.get("resumed_at"):
        decisions.append({"decision": "resumed", "session_id": sid})
    running = row.get("running")
    observed = "running" if running else "idle"
    if not running and events and events.get("pending_approval"):
        observed = "needs_input"
        decisions.append({"decision": "pending_approval", "session_id": sid})
    decisions.append({"decision": "update", "observed_state": observed})
    last = (events or {}).get("last_message_ref")
    if not running and last and last != (manager.get("last_report") or {}).get("message_ref"):
        decisions.append({"decision": "handle_turn", "message_ref": last})
    return decisions


# ---------------------------------------------------------------- imperative shell


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_tmp(dir_path, text):
    fd, tmp = tempfile.mkstemp(dir=dir_path, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        os.unlink(tmp)
        raise
    return tmp


def _write_atomic(path, text):
    os.replace(_write_tmp(os.path.dirname(os.path.abspath(path)), text), path)


def cmd_version(args):
    print(hashlib.sha256((HERE / Path(__file__).name).read_bytes()).hexdigest()[:12])
    return 0


def _write_state(state_path, new):
    _write_atomic(state_path, serialize(new))
    return {"rev": new["rev"]}


def cmd_commit(args):
    # Held from the read to the last note write, so that a commit started meanwhile sees the new rev and fails.
    lock = os.open(os.path.dirname(os.path.abspath(args.state)), os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = _read_json(args.state)
        _require_v3(current, args.state)
        result = _commit_v3(args, current)
    finally:
        os.close(lock)
    print(json.dumps(result, ensure_ascii=False))
    return 0


VAULT_DIR = "vault"
DASHBOARD_NOTE = "Supervisor.md"
TEMPLATES_DIR = "_templates"
ATTACHMENTS_DIR = "_attachments/supervisor"
# The plugin's settings, where the user sets the folders of the figures and explainer pages of each root
# (`attachments` / `explainers`: {root: folder}).
PLUGIN_DATA = ".obsidian/plugins/session-supervisor/data.json"
# ponytail: assumes the default config folder .obsidian; read it from the vault if someone changes it.
# The image formats Obsidian embeds with `![[...]]`.
IMAGE_EXTS = (".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp")
PAGE_EXTS = (".html", ".md")


def vault_locations(supervisor_dir):
    """(vault, dashboard, templates) from `## Locations`: the vault's absolute path, and the dashboard note and the
    template folder relative to it. Without `vault` the vault is <dir>/vault."""
    sup = os.path.abspath(supervisor_dir)
    claude_md = os.path.join(sup, "CLAUDE.md")
    text = _claude_md_text(claude_md)
    values, errors = parse_locations(text)
    if errors:
        raise StateError(errors)
    vault = os.path.join(sup, VAULT_DIR)
    if "vault" in values:
        vault = _real(values["vault"])
        defaults = default_locations(sup)
        for key in LOCATION_KEYS:
            root = _real(values.get(key, defaults[key]))
            if _cwds_overlap(vault, root):
                raise StateError(f"vault {vault} and {key} {root} are nested")
    dashboard = f"{values['root']}/{DASHBOARD_NOTE}" if "root" in values else DASHBOARD_NOTE
    return vault, values.get("dashboard", dashboard), values.get("templates", TEMPLATES_DIR)


def notes_root(supervisor_dir):
    """(notes_dir, root, reference): the folder of the supervisor's notes (<vault>/<root>, or the vault without root),
    root ("" without it), and the resolved reference file (None without it), which lies outside both <dir> and notes_dir."""
    sup = os.path.abspath(supervisor_dir)
    vault = vault_locations(sup)[0]
    claude_md = os.path.join(sup, "CLAUDE.md")
    values = parse_locations(_claude_md_text(claude_md))[0]
    root = values.get("root", "")
    notes_dir = os.path.join(vault, root) if root else vault
    reference = _real(values["reference"]) if "reference" in values else None
    if reference and (_under(reference, sup) or _under(reference, notes_dir)):
        raise StateError(f"reference {reference} must be outside the supervisor directory {sup} and the notes folder {notes_dir}")
    return notes_dir, root, reference


def _vault_index(state_path):
    """(notes_dir, texts, uids) of the notes configured for this supervisor directory."""
    sup = os.path.dirname(os.path.abspath(state_path))
    _, dashboard, templates = vault_locations(sup)
    notes_dir, root, _ = notes_root(sup)
    if root:
        if not os.path.isdir(notes_dir):
            raise FileNotFoundError(f"notes folder {notes_dir} (root {root!r}) does not exist")
        dashboard, templates = (p[len(root) + 1:] if p.startswith(root + "/") else None for p in (dashboard, templates))
    return (notes_dir, *_index_vault(notes_dir, dashboard, templates))


def _new_note_path(uid):
    return f"{uid[:4]}/{uid[4:6]}/{uid}.md"


def _index_vault(vault, dashboard=DASHBOARD_NOTE, templates=TEMPLATES_DIR):
    """({relpath: text}, {uid: [relpath, ...]}) of the vault's notes, without the template folder, hidden folders and
    the dashboard note."""
    texts, uids = {}, {}
    if not os.path.isdir(vault):
        return texts, uids
    for root, dirs, files in os.walk(vault):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                         and Path(os.path.relpath(os.path.join(root, d), vault)).as_posix() != templates)
        for name in sorted(files):
            rel = Path(os.path.relpath(os.path.join(root, name), vault)).as_posix()
            if not name.endswith(".md") or rel == dashboard:
                continue
            try:
                text = Path(root, name).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            texts[rel] = text
            uid = parse_frontmatter(text)[0].get("uid")
            if isinstance(uid, str) and uid:
                uids.setdefault(uid, []).append(rel)
    return texts, uids


def _notes_by_uid(texts, uids):
    return {uid: texts[paths[0]] for uid, paths in uids.items()}


def _write_note(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_atomic(path, text)


def _load_view(state_path, strict_vault=True):
    """The domain view of a v3 state.json joined with its vault notes."""
    state = _read_json(state_path)
    _require_v3(state, state_path)
    try:
        _, texts, uids = _vault_index(state_path)
    except (OSError,) if strict_vault else (OSError, StateError):
        texts, uids = {}, {}
    return join_view(state, _notes_by_uid(texts, uids))


def _entry_rev(entry, journal):
    # An entry carried over after a failed write keeps the rev of the commit that made its ops (ids and marks).
    return entry.get("rev", journal["rev"])


def _creates_note(entry):
    return any(op.get("op") == "create" for op in entry.get("ops", []))


def _unreflected(state, texts, uids):
    """Journal entries of the last commit whose notes do not show their write yet, in journal order."""
    journal = (state.get("supervisor") or {}).get("note_journal")
    if not journal or journal.get("rev") != state.get("rev"):
        return []
    return [e for e in journal.get("entries", [])
            if not journal_reflected(texts.get((uids.get(e.get("uid")) or [e.get("path")])[0]), e, _entry_rev(e, journal))]


def _pending_entries(state, texts, uids):
    """The first unreflected journal entry of each note, by uid (its before values are what the note still shows)."""
    pending = {}
    for entry in _unreflected(state, texts, uids):
        pending.setdefault(entry.get("uid"), entry)
    return pending


def _replay_journal(state, vault, texts, uids, warnings):
    """Re-apply each unreflected entry of the last commit once (3.5 step 1). Returns the entries to carry over."""
    journal = (state.get("supervisor") or {}).get("note_journal")
    if not journal or journal.get("rev") != state.get("rev"):
        return []
    carried = []
    for entry in _unreflected(state, texts, uids):
        uid = entry.get("uid")
        rel = (uids.get(uid) or [entry["path"]])[0]
        text = texts.get(rel)
        if text is None and not _creates_note(entry):
            warnings.append(f"note {rel}: gone; dropped the unwritten changes of rev {_entry_rev(entry, journal)}")
            continue
        new_text, _, _ = apply_note_ops(text or "", entry.get("ops", []), entry.get("at") or _now(), _entry_rev(entry, journal))
        if entry.get("props") and _pair(note_values(text or new_text)) == _pair(entry.get("before") or note_values(new_text)):
            # A start the user corrected right after the commit is kept, not taken for an unwritten one.
            started = parse_frontmatter(new_text)[0].get("started_at")
            new_text = set_props(new_text, {k: v for k, v in entry["props"].items() if k != "started_at" or not started})
        try:
            _write_note(os.path.join(vault, rel), new_text)
        except OSError as e:
            tries = entry.get("tries", 0) + 1
            if tries >= 2:
                warnings.append(f"note {rel}: dropped the unwritten changes of rev {_entry_rev(entry, journal)} after {tries} tries ({e})")
            else:
                carried.append(dict(entry, tries=tries, rev=_entry_rev(entry, journal)))
            continue
        texts[rel] = new_text
        uids.setdefault(uid, [rel])
    return carried


def _ops_arg(path):
    ops = _read_json(path) if path else {}
    if not isinstance(ops, dict) or not all(isinstance(v, list) and all(isinstance(o, dict) for o in v) for v in ops.values()):
        raise StateError("--notes must be a JSON object {uid: [op, ...]}")
    return ops


def _numbered_ops(raw_ops, candidate, base, view_cur):
    next_ua = max(_next_ua_number(view_cur), (candidate.get("supervisor") or {}).get("last_action_number", 0) + 1)
    art_last = {}
    for key in ("tasks", "history"):
        for item in candidate.get(key, []):
            art_last[item.get("uid")] = max(art_last.get(item.get("uid"), 0), item.get("last_artifact_number", 0))
    for uid in raw_ops:
        rows = parse_artifacts(parse_sections(parse_frontmatter(base.get(uid) or "")[1]).get(ART_SECTION, ""))[0]
        art_last[uid] = max([art_last.get(uid, 0)] + [r["n"] for r in rows])
    return number_note_ops(raw_ops, next_ua, art_last)


def project_tags(value):
    """The tags a project gives its tasks: its project_tag (a list, or a string of tags split by spaces or commas)
    without `#` and the management tags, as the plugin reads it."""
    items = value if isinstance(value, list) else [value]
    tags = [t.lstrip("#") for v in items if isinstance(v, str) for t in re.split(r"[\s,]+", v)]
    return list(dict.fromkeys(t for t in tags if t and t not in NOTE_TAGS["project"]))


def _fill_parent_titles(ops, notes):
    """Give each create op with a parent the parent note's title (parent_title) and project_tag (parent_tags), from a
    create op of the same commit or the note in the vault, so the new note's parent link shows the project's name and
    the note has the project's tags. The ops are journaled with them."""
    titles = {uid: o.get("title") for uid, items in ops.items() for o in items if o.get("op") == "create"}
    for items in ops.values():
        for op in items:
            if op.get("op") != "create" or not op.get("parent"):
                continue
            props = parse_frontmatter(notes.get(op["parent"]) or "")[0]
            if not op.get("parent_title"):
                title = titles.get(op["parent"]) or props.get("title")
                if isinstance(title, str) and title.strip():
                    op["parent_title"] = title.strip()
            if "parent_tags" not in op and project_tags(props.get("project_tag")):
                op["parent_tags"] = project_tags(props.get("project_tag"))


NOTE_PROPS_HEADING = "## Note props"
# Properties the supervisor may set when a note reaches done / archived; the ones it owns or the user delegates with
# (status, assignee, tags, ids, links) are not among them.
NOTE_PROP_KEYS = ("para", "aliases", "archived_at", "start_date", "due_date", "pending_until", "completed_at")
NOTE_PROP_RESET = {"para": "Project", "aliases": []}
NOW_TOKENS = (("YYYY", "%Y"), ("MM", "%m"), ("DD", "%d"), ("HH", "%H"), ("mm", "%M"), ("ss", "%S"))
DEFAULT_NOTE_PROPS = {"done": {"completed_at": "{now}"}, "archived": {"archived_at": "{now}"}, "now_format": "YYYY-MM-DD HH:mm:ss"}


def parse_note_props(text):
    """Parse `## Note props` of CLAUDE.md: `- done: k=v, ...`, `- archived: k=v, ...`, `- now_format: <format>`.
    Returns (props, errors); a missing line keeps its default. `{now}` is the time in now_format; `k=` writes null."""
    lines = _strip_ignored(text.splitlines())
    heads = _section_heads(lines, NOTE_PROPS_HEADING)
    props = {key: (dict(value) if isinstance(value, dict) else value) for key, value in DEFAULT_NOTE_PROPS.items()}
    if not heads:
        return props, []
    if len(heads) > 1:
        return props, [f"CLAUDE.md:{i + 1}: duplicate '{NOTE_PROPS_HEADING}' heading" for i in heads[1:]]
    errors, seen = [], set()
    for i in range(heads[0] + 1, _section_end(lines, heads[0])):
        m = re.match(r"^- ([A-Za-z_]+):(.*)$", lines[i].rstrip())
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        where = f"CLAUDE.md:{i + 1}"
        if key not in DEFAULT_NOTE_PROPS:
            errors.append(f"{where}: unknown key {key!r} (use {list(DEFAULT_NOTE_PROPS)})")
        elif key in seen:
            errors.append(f"{where}: duplicate key {key!r}")
        elif key == "now_format":
            if not any(token in value for token, _ in NOW_TOKENS) or "%" in value:
                errors.append(f"{where}: now_format must use YYYY, MM, DD, HH, mm, ss, got {value!r}")
            else:
                props[key] = value
        else:
            pairs = {}
            for part in filter(None, (p.strip() for p in value.split(","))):
                name, eq, val = part.partition("=")
                name, val = name.strip(), val.strip()
                if not eq or name not in NOTE_PROP_KEYS or name in pairs:
                    errors.append(f"{where}: {part!r} must be <key>=<value> once per key, with a key in {list(NOTE_PROP_KEYS)}")
                else:
                    pairs[name] = val or None
            props[key] = pairs
        seen.add(key)
    return props, errors


def _note_props_for(state_path):
    claude_md = os.path.join(os.path.dirname(os.path.abspath(state_path)), "CLAUDE.md")
    props, errors = parse_note_props(_claude_md_text(claude_md))
    if errors:
        raise StateError(errors)
    return props


def _format_now(now, fmt):
    for token, code in NOW_TOKENS:
        fmt = fmt.replace(token, code)
    return datetime.fromisoformat(now).strftime(fmt)


def _date_props(status, now, conf=DEFAULT_NOTE_PROPS):
    """The properties a note gets when it reaches done / archived (`## Note props`)."""
    return {k: (_format_now(now, conf["now_format"]) if v == "{now}" else v) for k, v in conf.get(status, {}).items()}


def _reset_props(props, conf):
    """Back to the values of a new note for every property `## Note props` sets, when a note leaves done / archived."""
    keys = set(conf.get("done", {})) | set(conf.get("archived", {}))
    return {k: NOTE_PROP_RESET.get(k) for k in sorted(keys) if props.get(k) not in (None, "", NOTE_PROP_RESET.get(k))}


def _just_started(kind, item, workers, current):
    """Whether this commit records the first start of a live task (a worker's session) or project (its manager's).
    Only the step itself counts, so work that started before `started_at` existed never gets a made-up time, and a
    revived task (`art_from`) or a replaced manager is no first start."""
    if kind == "project":
        sessions, revived = [item.get("manager") or {}], bool((item.get("manager") or {}).get("previous_session_ids"))
        before = [p.get("manager") or {} for p in current.get("projects", []) if p["id"] == item["id"]]
    else:
        sessions, revived = [workers.get(wid, {}) for wid in item.get("worker_ids", [])], "art_from" in item
        ids = {wid for t in current.get("tasks", []) if t["id"] == item["id"] for wid in t.get("worker_ids", [])}
        before = [w for w in current.get("workers", []) if w["id"] in ids]
    # A launch given up as missing never started, but a missing session seen before may have.
    return (not revived and any(s.get("observed_state", "none") not in ("none", "missing") for s in sessions)
            and all(s.get("observed_state", "none") == "none" for s in before))


# USD per million tokens: (input, cache read, output); a cache write costs 1.25 (5 minutes) or 2 (1 hour) times the input.
# From https://platform.claude.com/docs/en/about-claude/pricing and .../models/overview, read on 2026-12-25. Only sessions
# without a total of Claude Code use it (state-schema.md, Agent cost): add a new model here, or its cost stays unknown.
MODEL_PRICES = {
    "claude-fable-5-2": (8, 0.2, 40), "claude-fable-5-1": (10, 0.25, 50), "claude-fable-5": (10, 1, 50),
    "claude-opus-5-6": (4, 0.2, 20), "claude-opus-5-5": (4, 0.2, 20), "claude-opus-5": (5, 0.5, 25),
    "claude-opus-4-8": (5, 0.5, 25), "claude-opus-4-7": (5, 0.5, 25), "claude-opus-4-6": (5, 0.5, 25),
    "claude-opus-4-5": (5, 0.5, 25),
    "claude-sonnet-5-6": (2, 0.1, 10), "claude-sonnet-5-5": (2, 0.1, 10), "claude-sonnet-5": (2, 0.2, 10),
    "claude-sonnet-4-6": (3, 0.3, 15), "claude-sonnet-4-5": (3, 0.3, 15),
    "claude-haiku-5-5": (0.1, 0.01, 0.5), "claude-haiku-4-5": (1, 0.1, 5),
}
# {model: (prompt tokens, factor)}: a request with a longer prompt costs factor times as much.
LONG_PROMPT_PRICES = {"claude-haiku-5-5": (100_000, 5)}
FAST_MODE_MODELS = ("claude-fable-5-2", "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5")
FAST_MODE_FACTOR = 2
US_INFERENCE_FACTOR = 1.1
WEB_SEARCH_USD = 0.01
AGENT_COST_TEXT = {
    "ja": {"head": "agent_cost を記録できませんでした: {reasons}", "cloud": "クラウドのセッションの transcript はこのマシンにありません",
           "transcript": "transcript が見つからないか、読めません", "usage": "transcript に使用量の記録がありません",
           "price": "{model} の価格が分かりません", "earlier": "再開前の作業の費用が記録されていません"},
    "en": {"head": "agent_cost was not recorded: {reasons}", "cloud": "the transcript of a cloud session is not on this machine",
           "transcript": "its transcript is missing or cannot be read", "usage": "its transcript has no usage record",
           "price": "the price of {model} is unknown", "earlier": "the cost of the work before the reopening is not recorded"},
}


def request_cost(message):
    """USD of one API response by its usage, or None when its model or speed has no known price."""
    usage = message["usage"]
    model = re.sub(r"-\d{8}$", "", message.get("model") or "")
    fast = usage.get("speed") == "fast"
    if model not in MODEL_PRICES or (fast and model not in FAST_MODE_MODELS) or usage.get("speed") not in (None, "standard", "fast"):
        return None
    price_in, price_read, price_out = MODEL_PRICES[model]
    fresh, read, written = (usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    hour = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    cost = (fresh * price_in + read * price_read + ((written - hour) * 1.25 + hour * 2) * price_in
            + (usage.get("output_tokens") or 0) * price_out) / 1e6
    limit, factor = LONG_PROMPT_PRICES.get(model, (None, 1))
    if limit and fresh + read + written > limit:
        cost *= factor
    cost *= (FAST_MODE_FACTOR if fast else 1) * (US_INFERENCE_FACTOR if usage.get("inference_geo") == "us" else 1)
    return cost + ((usage.get("server_tool_use") or {}).get("web_search_requests") or 0) * WEB_SEARCH_USD


def _responses(lines):
    """{message id: message} of the API responses in transcript lines. A response spans several lines with the same id;
    the last one has its final usage."""
    found = {}
    for line in lines:
        if '"assistant"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("message") if isinstance(entry, dict) and entry.get("type") == "assistant" else None
        if isinstance(message, dict) and isinstance(message.get("usage"), dict) and message.get("model") != "<synthetic>":
            found[message.get("id") or entry.get("uuid")] = message
    return found


def session_cost(path):
    """(USD, estimated) of a finished session with its subagents, or (None, (reason, model)). Claude Code writes the
    session's running total as a `cost-state` line when it exits; without one that covers the whole session (a crash, a
    model Claude Code has no price for), the cost is estimated from the usage of each response."""
    total, before, since = None, [], []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"cost-state"' in line:
                try:
                    entry = json.loads(line)
                except ValueError:
                    entry = None
                if isinstance(entry, dict) and entry.get("type") == "cost-state" and entry.get("sessionId", path.stem) == path.stem:
                    total, before, since = entry, before + since, []
            elif '"assistant"' in line:
                since.append(line)
    usd = (total or {}).get("totalCostUSD")
    known = isinstance(usd, (int, float)) and not isinstance(usd, bool) and usd >= 0 and not total.get("hasUnknownModelCost")
    if known and not _responses(since):
        return usd, False
    responses = _responses(before + since)
    for sub in sorted(path.with_suffix("").rglob("*.jsonl")):
        with open(sub, encoding="utf-8", errors="replace") as f:
            responses.update(_responses(f))
    if not responses:
        return None, ("usage", None)
    unpriced = [m.get("model") for m in responses.values() if request_cost(m) is None]
    if unpriced:
        return None, ("price", unpriced[0])
    # A total written before the session went on is still a lower bound.
    return max(sum(map(request_cost, responses.values())), usd if known else 0), True


def task_cost(task, workers):
    """(USD, estimated, problems) of the workers of a finished task, each session counted once. problems is
    [(worker id, reason, model)]: with one of them the sum is incomplete."""
    usd, estimated, problems, counted = 0, False, [], set()
    for wid in task.get("worker_ids", []):
        worker = workers.get(wid) or {}
        sid, observed = worker.get("session_id"), worker.get("observed_state", "none")
        if not sid or observed == "none" or sid in counted:
            continue
        counted.add(sid)
        if worker.get("runtime") == "cloud":
            problems.append((wid, "cloud", None))
            continue
        try:
            path = _transcript_path(worker.get("cwd") or "", sid)
        except StateError:
            # A launch given up as missing never started: it left neither a transcript nor a report.
            if observed != "missing" or worker.get("last_report"):
                problems.append((wid, "transcript", None))
            continue
        try:
            cost, detail = session_cost(path)
        except (OSError, TypeError, ValueError, AttributeError):
            # The transcript format is internal to Claude Code; a change of it must not stop commit.
            problems.append((wid, "transcript", None))
            continue
        if cost is None:
            problems.append((wid, *detail))
        else:
            usd, estimated = usd + cost, estimated or detail
    return usd, estimated, problems


def agent_cost_changes(task, workers, props, lang):
    """(props, log text or None) for the note of a task that moves to history. A reopened task (`art_from`) adds the
    cost of its new workers to the value of the note."""
    if not any((workers.get(wid) or {}).get("session_id") and workers[wid].get("observed_state", "none") != "none"
               for wid in task.get("worker_ids", [])):
        return {}, None
    reopened = "art_from" in task
    if props.get("agent_cost") not in (None, "") and not reopened:
        return {}, None
    # The frontmatter reader gives numbers as text.
    earlier = props.get("agent_cost") if re.fullmatch(r"\d+(\.\d+)?", str(props.get("agent_cost"))) else None
    usd, estimated, problems = task_cost(task, workers)
    texts = AGENT_COST_TEXT[lang]
    reasons = [f"{wid} ({texts[reason].format(model=model)})" for wid, reason, model in problems]
    if reopened and earlier is None:
        reasons.append(texts["earlier"])
    if reasons:
        cleared = {k: None for k in ("agent_cost", "agent_cost_estimated") if props.get(k) not in (None, "")}
        return cleared, texts["head"].format(reasons=", ".join(reasons))
    if not usd:
        return {}, None
    changes = {"agent_cost": round(usd + float(earlier or 0), 2)}
    if estimated:
        changes["agent_cost_estimated"] = True
    return changes, None


def _commit_v3(args, current):
    now = _now()
    note_conf = _note_props_for(args.state)
    vault, texts, uids = _vault_index(args.state)
    candidate = _read_json(args.candidate)
    if not isinstance(candidate, dict):
        raise StateError("candidate must be a JSON object")
    removed = _removed_form_errors(candidate)
    if removed:
        raise StateError(removed)
    raw_ops = _ops_arg(args.notes)
    rev = current["rev"] + 1
    warnings = []
    # 1. Re-apply the last commit's note writes that did not happen.
    carried = _replay_journal(current, vault, texts, uids, warnings)
    pending = {e["uid"]: e for e in carried}

    # 2. Locate the notes and check the acks the supervisor copied into note_seen.
    paths = {uid: rels[0] for uid, rels in uids.items()}
    for uid, ops in raw_ops.items():
        creates = sum(o.get("op") == "create" for o in ops)
        if creates > 1:
            raise StateError(f"note {uid}: {creates} create ops; reserve one uid per note with new-note --count")
        if creates and (uid in uids or os.path.exists(os.path.join(vault, _new_note_path(uid)))):
            raise StateError(f"note {uid} already exists; reserve a new uid with new-note")
        if len(uids.get(uid, [])) > 1:
            raise StateError(f"note uid {uid} is used by {uids[uid]}")
        if uid in paths:
            continue
        given = next((o.get("path") for o in ops if o.get("op") == "assign_uid"), None)
        if given in texts:
            paths[uid] = given
        elif creates:
            paths[uid] = _new_note_path(uid)
        else:
            raise StateError(f"note {uid} not found in {vault}")
    notes = _notes_by_uid(texts, uids)
    base = {uid: texts.get(rel) for uid, rel in paths.items()}
    seen_store, cur_items = {}, {}
    for key in ("tasks", "projects", "history"):
        cur_items.update({(key, i.get("id")): i for i in current.get(key, [])})
        for item in candidate.get(key, []):
            uid, seen = item.get("uid"), item.get("note_seen")
            if seen is not None:
                seen_store.setdefault(uid, seen)
            prev = cur_items.get((key, item.get("id")), {}).get("note_seen")
            if seen is not None and seen != prev:
                values = note_values(base.get(uid) or "") if base.get(uid) else None
                # An ack keeps the previous art_sha / doc_shas when it leaves that section change for the next scan.
                if values is None or any(values[k] != seen.get(k) and not (k in ("art_sha", "doc_shas") and seen.get(k) == (prev or {}).get(k))
                                         for k in SEEN_KEYS):
                    raise StateError(f"note {uid} changed after notes-scan; run notes-scan again and rebuild the candidate")
    seen_cmp = dict(seen_store, **{uid: e.get("before") for uid, e in pending.items()})

    # 3. Apply the ops in memory.
    view_cur = join_view(current, notes)
    ops = _numbered_ops(raw_ops, candidate, base, view_cur)
    _fill_parent_titles(ops, notes)
    after, new_ids, problems = dict(base), {}, []
    for uid, items in ops.items():
        after[uid], new_ids[uid], probs = apply_note_ops(base.get(uid) or "", items, now, rev)
        problems += [f"{paths[uid]}: {p}" for p in probs]
    notes_after = dict(notes, **{uid: text for uid, text in after.items() if text})

    # 4. Views and validation.
    view_cand = join_view(candidate, notes_after)
    view_new = next_state(view_cur, view_cand, now)

    # 5. Note props, including the tasks this commit archives (they are stubs in view_new).
    live_ids = {t["id"] for t in view_new["tasks"]}
    workers_new = {w["id"]: w for w in view_new["workers"]}
    workers_cand = {w["id"]: w for w in view_cand["workers"]}
    targets = ([("task", t, workers_new) for t in view_new["tasks"]] + [("project", p, {}) for p in view_new.get("projects", [])]
               + [("task", t, workers_cand) for t in view_cand["tasks"] if t["id"] not in live_ids])
    props, deferred = {}, []
    for kind, item, workers in targets:
        uid = item.get("uid")
        if not after.get(uid):
            continue
        derived = note_props(kind, item, workers)
        cur_pair = _pair(note_values(after[uid]))
        if derived is None and cur_pair[0] == "waiting":
            continue
        seen = seen_cmp.get(uid)
        if seen is not None and base.get(uid) and _pair(note_values(base[uid])) != _pair(seen):
            if derived is not None:
                deferred.append(uid)
            continue
        fm = parse_frontmatter(after[uid])[0]
        # `external` goes only with waiting: a card dragged out of that column becomes the user's, a held one too.
        changes = {"assignee": "user"} if cur_pair[1] == "external" and (derived or cur_pair)[0] != "waiting" else {}
        if derived is None:
            derived = (cur_pair[0], None)
            date_props = {}
        else:
            date_props = _date_props(derived[0], now, note_conf)
        if derived[0] != cur_pair[0]:
            changes["status"] = derived[0]
            if derived[0] not in ("done", "archived"):
                changes.update(_reset_props(fm, note_conf))
        # A time is set when the note reaches done / archived, also when the user moved it there first; a fixed value
        # (e.g. para) is always written.
        changes.update({k: v for k, v in date_props.items()
                        if fm.get(k) != v and not (note_conf[derived[0]].get(k) == "{now}" and fm.get(k))})
        if derived[1] and derived[1] != cur_pair[1]:
            changes["assignee"] = derived[1]
        waiting_for = external_wait(item, workers) if derived == EXTERNAL_PAIR else None
        if fm.get("waiting_for") != waiting_for:
            changes["waiting_for"] = waiting_for
        if changes:
            try:
                after[uid] = set_props(after[uid], changes)
                props[uid] = changes
            except StateError as e:
                problems.append(f"{paths[uid]}: props not written ({e})")
    # Unlike status / assignee, the start is written on a held or deferred note too: it happens in one commit only.
    for kind, item, workers in targets:
        uid = item.get("uid")
        if after.get(uid) and _just_started(kind, item, workers, current) and not parse_frontmatter(after[uid])[0].get("started_at"):
            changes = {"started_at": _format_now(now, note_conf["now_format"])}
            try:
                after[uid] = set_props(after[uid], changes)
                props[uid] = dict(props.get(uid, {}), **changes)
            except StateError as e:
                problems.append(f"{paths[uid]}: props not written ({e})")
    # The worker records leave the state with this commit, so the cost of a finished task is read here.
    cost_logs = {}
    for task in view_cand["tasks"]:
        uid = task.get("uid")
        if task["id"] in live_ids or not after.get(uid):
            continue
        try:
            changes, log = agent_cost_changes(task, workers_cand, parse_frontmatter(after[uid])[0], note_lang(task.get("request")))
            if changes:
                after[uid] = set_props(after[uid], changes)
                props[uid] = dict(props.get(uid, {}), **changes)
        except StateError as e:
            problems.append(f"{paths[uid]}: props not written ({e})")
            continue
        if log:
            cost_logs[uid] = {"op": "log", "id": f"sv-log-r{rev}-cost", "text": log}
    task_uids = {t.get("uid") for key in ("tasks", "history") for t in view_new.get(key, [])}
    # A task note created without a task waits for the user to delegate it (a chat request or a proposal, references/intake-launch.md 6.1).
    loose = sorted(uid for uid, items in ops.items() for o in items
                   if o.get("op") == "create" and o.get("kind") == "task" and uid not in task_uids
                   and (o.get("status"), o.get("assignee")) != ("backlog", "user"))
    if loose:
        raise StateError(f"note {', '.join(loose)}: a task note created without a task must be backlog / user "
                         "(references/intake-launch.md 6.1, From this chat)")
    for uid, ids in id_props(view_new).items():
        if uid in task_uids and after.get(uid):
            ids = dict(ids, subtasks=subtask_progress(after[uid]))
        changes = _id_changes(after[uid], ids) if after.get(uid) else {}
        if changes:
            try:
                after[uid] = set_props(after[uid], changes)
                props[uid] = dict(props.get(uid, {}), **changes)
            except StateError as e:
                problems.append(f"{paths[uid]}: props not written ({e})")

    # 6. Storage form, the ops commit itself adds, note_seen and the journal.
    state_new, ops_all = split_view(view_cand, view_new, ops)
    for uid, op in cost_logs.items():
        ops_all.setdefault(uid, []).append(op)
    # The completion ask points the user at 完了報告, so the commit that adds it must write the grounds.
    task_ids = {t.get("uid"): t["id"] for t in view_new["tasks"]}
    unreported = [task_ids.get(uid, uid) for uid, items in ops_all.items()
                  if any(o.get("op") == "ua_add" and o["ua"].get("detector") == "task_done" for o in items[len(ops.get(uid, [])):])
                  and not any(o.get("op") == "report_set" for o in ops.get(uid, []))]
    if unreported:
        raise StateError(f"the work of {', '.join(sorted(unreported))} is finished: add report_set {{text}} with the grounds "
                         "for completion to the ops of its note (references/state-change-details.md, Completion report)")
    new_workers = {w["id"]: w for w in view_new["workers"]}
    for t in view_new["tasks"]:
        uid = t.get("uid")
        # A member of a batch gets no completion ask, but its report is read the same way.
        if any(o.get("op") == "report_set" for o in ops.get(uid, [])) and _work_finished(t, new_workers):
            sections = parse_sections(parse_frontmatter(after[uid])[1])
            lacking = criteria_not_in(sections.get(DONE_WHEN_SECTION), sections.get(REPORT_SECTION, ""))
            if lacking:
                raise StateError([f"report_set of {t['id']} lacks these done criteria of its note; give each "
                                  "with its result and evidence (references/state-change-details.md, Completion report):"]
                                 + [f"  {c}" for c in lacking])
    for uid, items in ops_all.items():
        extra = items[len(ops.get(uid, [])):]
        if extra and after.get(uid):
            after[uid], ids, probs = apply_note_ops(after[uid], extra, now, rev)
            new_ids[uid] = new_ids.get(uid, []) + ids
            problems += [f"{paths[uid]}: {p}" for p in probs]
    hidden = [f"{paths[uid]}: the text of an op hides `## {title}`" for uid in ops_all if base.get(uid) and after.get(uid)
              for title in _hidden_sections(base[uid], after[uid])]
    if hidden:
        raise StateError(hidden + ["close the code fence, and put `<!--` into a code span"])
    written = sorted(uid for uid in after if after[uid] and after[uid] != base.get(uid))
    marked = [f"{task_ids.get(uid, uid)} {ua['id']}" for uid in written
              for ua in parse_user_actions(parse_sections(parse_frontmatter(after[uid])[1]).get(UA_SECTION, ""))
              if ua_open(ua) and ua["done_marked"] and ua["id"]]
    if marked:
        raise StateError(f"the user checked {UA_DONE_OPTION} on {', '.join(marked)}: ack them (ua_ack) in this candidate "
                         "(references/user-actions.md, Done mark)")
    new_seen = {}
    for uid in written:
        values, old, seen = note_values(after[uid]), note_values(base[uid]) if base.get(uid) else None, seen_cmp.get(uid)
        if seen is None or values is None:
            new_seen[uid] = values
            continue
        merged = dict(seen)
        # A status the user set and no scan has handled yet stays unseen, on a held note too.
        if old is None or _pair(old) == _pair(seen):
            merged.update(status=values["status"], assignee=values["assignee"])
        # Our own section writes are acked, a user's unhandled section change is left for the next scan.
        for key in ("ua_sha", "art_sha", "doc_shas"):
            if old is None or seen.get(key) is None or old[key] == seen.get(key):
                merged[key] = values[key]
        new_seen[uid] = merged
    cand_tasks = {t["id"]: t for t in candidate.get("tasks", [])}
    for key in ("tasks", "projects", "history"):
        for item in state_new.get(key, []):
            uid = item.get("uid")
            if key == "history" and "note_seen" not in item and cand_tasks.get(item["id"], {}).get("uid") == uid:
                item["note_seen"] = seen_store.get(uid)
            if uid in new_seen:
                item["note_seen"] = new_seen[uid]
            if key != "history" and uid in paths:
                item["note"] = paths[uid]
    entries = list(carried) + [{
        "uid": uid, "path": paths[uid], "before": seen_cmp.get(uid), "after": new_seen.get(uid),
        "ops": ops_all.get(uid, []), "props": props.get(uid, {}), "new_ids": new_ids.get(uid, []),
        "before_sha": _text_sha(base[uid]) if base.get(uid) else None, "after_sha": _text_sha(after[uid]), "tries": 0, "at": now, "rev": rev,
    } for uid in written]
    state_new["supervisor"]["note_journal"] = {"rev": rev, "entries": entries} if entries else None
    errors = _storage_errors(state_new, dict(notes_after, **{uid: after[uid] for uid in written}))
    if errors:
        raise StateError(errors)

    # 7. state.json (with the journal) first, then the notes.
    result = _write_state(args.state, state_new)
    written_paths, failed = [], []
    for uid in written:
        target = os.path.join(vault, paths[uid])
        try:
            now_text = Path(target).read_text(encoding="utf-8") if os.path.exists(target) else None
            text = after[uid]
            if now_text is None and base.get(uid):
                raise StateError(f"note {paths[uid]} is gone")
            if now_text != base.get(uid):
                # The user saved the note meanwhile: build on what is there now.
                text = apply_note_ops(now_text or "", ops_all.get(uid, []), now, rev)[0]
                if props.get(uid) and _pair(note_values(now_text or text)) == _pair(seen_cmp.get(uid) or note_values(text)):
                    text = set_props(text, props[uid])
            _write_note(target, text)
            written_paths.append(paths[uid])
        except (OSError, StateError):
            failed.append(paths[uid])
    result.update(notes_written=written_paths, notes_deferred=[paths[u] for u in deferred],
                  notes_failed=failed, note_problems=problems)
    if warnings:
        result["warnings"] = warnings
    return result


def cmd_digest(args):
    try:
        state = _load_view(args.state, strict_vault=False)
        if not isinstance(state, dict):
            raise ValueError("state is not a JSON object")
        sup = os.path.dirname(os.path.abspath(args.state))
        try:
            reference = notes_root(sup)[2]
        except (StateError, OSError):
            reference = None
        try:
            prefix = dir_name_prefix(sup)
        except (StateError, OSError):
            prefix = None
        print(digest(state, os.path.abspath(args.state), reference=reference, prefix=prefix))
    except Exception as e:  # The hook must never fail the session start.
        print(f"[session-supervisor] state not readable at {args.state} ({type(e).__name__}: {e}); use the session-supervisor skill to recover.")
    return 0


def cmd_parse_report(args):
    text = Path(args.file).read_text(encoding="utf-8") if args.file != "-" else sys.stdin.read()
    result = parse_report(text, args.expect_task, args.expect_worker, args.allow_awaiting_manager)
    if args.state and result["ok"]:
        state, report = _read_json(args.state), result["report"]
        _require_v3(state, args.state)
        worker = next((w for w in state["workers"] if w.get("id") == report["worker_id"]), None)
        task = next((t for t in state["tasks"] if worker and t.get("id") == worker.get("task_id")), None)
        sections = brief_note_sections(args.state, state, worker["id"]) if task else {}
        if task and task.get("uid") and not sections:
            raise StateError(f"the note {task['uid']} of {task['id']} is not in the vault or has no sections; its done "
                             "criteria cannot be checked")
        checked = task and criteria_check(sections.get(DONE_WHEN_SECTION), report, task, worker, state["workers"],
                                 parse_subtasks(sections.get(ST_SECTION, "")))
        if checked:
            if checked["failures"]:
                checked["format"] = CRITERIA_RULE
            result["criteria"] = checked
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


def cmd_serial_check(args):
    print(json.dumps(serial_status(_load_view(args.state), args.task, args.cwd), ensure_ascii=False))
    return 0


def cmd_check_cwd(args):
    print("busy" if cwd_busy(_load_view(args.state), _real(args.cwd)) else "free")
    return 0


def _inside_git(path):
    p = Path(path).resolve()
    for candidate in (p, *p.parents):
        if (candidate / ".git").exists():
            return True
    return False


CLAUDE_MD = """# Session supervisor directory

This directory belongs to the session-supervisor skill. It is not a project.

- Use the session-supervisor skill first, and read the state with `python3 .supervisor/state_tool.py digest --state state.json`.
- Write `state.json` only through `python3 .supervisor/state_tool.py commit`.
- `supervisor.termination_consent` in `state.json` is the user's explicit consent that terminating requires. It covers only workers and managers with `runtime: "herdr"` in `state.json`.
- The supervisor runs in the Herdr terminal `sv`, with `sv-watch` (`state_tool.py watch-vault`) beside it. It starts sessions only with `state_tool.py launch-plan --run`, and never deletes branches.
- The supervisor only operates sessions, changes state through commit, and talks to the user. Workers edit, commit, push, and open PRs; `state_tool.py observe` collects fixed read-only facts and an observer subagent investigates questions; both write under .supervisor/observations/.
- A PreToolUse hook (state_tool.py guard) blocks edits outside this directory and mutating git / jj / gh commands. The allowed exceptions are `state_tool.py prepare-dir`, `prepare-worktree`, and `remove-worktree`, which write only under the `## Locations` roots. To disable it, remove its entry from .claude/settings.json by hand; the supervisor asks before restoring a missing entry.
- The Obsidian vault (`vault` in `## Locations`, default `vault/`) has one note per task and project, tagged `supervised`: the note holds the meaning (title, `## 概要`, status, assignee, `## アクション`, `## 成果物`). Only `python3 .supervisor/state_tool.py commit --notes <ops.json>` writes it (the guard blocks edits); read changes with `notes-scan` and a note with `note-show`. The `dashboard` note (default `vault/Supervisor.md`) is the kanban: moving a card changes the note's status. Delegate a task by setting a note tagged `supervised` to `backlog` / `agent`.
- `## Follow-ups` (optional) turns each newly verified PR into a user action such as "Review org/repo#42". Format: references/follow-ups-format.md in the session-supervisor skill. Check it with `python3 .supervisor/state_tool.py validate-follow-ups --claude-md CLAUDE.md`.
- `## Merge-ready` (optional) sets, per repository, when a task's PR counts as ready to merge (its `## 成果物` row shows the PR status, and a task whose PRs are all ready waits for the user). Format: references/follow-ups-format.md in the session-supervisor skill. Check it with `python3 .supervisor/state_tool.py validate-merge-ready --claude-md CLAUDE.md`.

<!-- Example: remove the comment markers to enable it.
## Follow-ups

### review-pr
- on: pr
- text: Review {label}
- close_on: pr_closed

## Merge-ready

### *
- review: required
- ci: success
-->
"""


def cmd_setup(args):
    target = Path(os.path.abspath(os.path.expanduser(args.dir)))
    if _inside_git(target):
        raise StateError(f"{target} is inside a git repository; choose a directory outside any repository")
    claude_md = target / "CLAUDE.md"
    old_md = claude_md.read_text(encoding="utf-8") if claude_md.exists() else None
    shims = os.path.expanduser(MISE_SHIMS)
    new_md = add_missing_herdr(add_missing_locations(CLAUDE_MD if old_md is None else old_md, str(target)),
                               os.environ.get("PATH", ""), shims if os.path.isdir(shims) else None)
    vault_report = []
    if args.vault:
        vault = os.path.expanduser(args.vault)
        if not os.path.isabs(vault):
            raise StateError(f"--vault must be an absolute path or start with ~, got {args.vault!r}")
        current = parse_locations(new_md)[0].get("vault")
        if current is None:
            new_md = _add_section_lines(new_md, LOCATIONS_HEADING, LOCATIONS_NOTE, [f"- vault: {vault}\n"])
        elif _real(current) != _real(vault):
            vault_report.append(("kept", f"vault {current} (not {vault}; change it in CLAUDE.md)"))
    settings_path = target / ".claude" / "settings.json"
    settings = _read_settings(settings_path, ("SessionStart", "PreToolUse"), "setup")

    report = []
    sv_dir = target / ".supervisor"
    sv_dir.mkdir(parents=True, exist_ok=True)
    name = Path(__file__).name
    dest = sv_dir / name
    src_bytes = (HERE / name).read_bytes()
    status = "exists" if dest.exists() and dest.read_bytes() == src_bytes else ("updated" if dest.exists() else "created")
    if status != "exists":
        shutil.copyfile(HERE / name, dest)
    report.append((status, dest))

    state_path = target / "state.json"
    script = sv_dir / Path(__file__).name
    wanted = (
        ("SessionStart", "startup|resume|clear|compact", f"python3 {shlex.quote(str(script))} digest --state {shlex.quote(str(state_path))}"),
        ("PreToolUse", GUARD_MATCHER, guard_hook_command(script, target)),
    )
    # A model the user already chose is kept; the Capability check (references/capability-check.md) reports a non-opus supervisor.
    report.append((_install_hooks(settings_path, settings, wanted, SUPERVISOR_SETTINGS), settings_path))

    if state_path.exists():
        report.append(("exists", state_path))
    else:
        _write_atomic(str(state_path), serialize(empty_state(str(target))))
        report.append(("created", state_path))

    # CLAUDE.md goes first: _setup_vault reads its vault, which --vault may have just added.
    if old_md is None:
        claude_md.write_text(new_md, encoding="utf-8")
        md_report = ("created", claude_md)
    elif new_md != old_md:
        _write_atomic(str(claude_md), new_md)
        md_report = ("updated", claude_md)
    else:
        md_report = ("exists", claude_md)

    report += _setup_vault(target)
    report += _setup_chat(target, script)
    report.append(_setup_launcher(target))
    report.append(_setup_core_rules(target))
    report += [md_report] + vault_report

    for status, path in report:
        print(f"{status}: {path}")
    return 0


# A task's `priority` prop (A, B, or C) ranks its card in a column: A first, then B, then C; a note without it, or with
# another value, ranks as B. Cards of one rank are sorted by the last change of the note, newest first.
PRIORITY_FORMULA = """\n  priority_rank: 'if(priority == "A", 1, if(priority == "C", 3, 2))'"""
TASK_SORT = ("\n    sort:\n      - property: formula.priority_rank\n        direction: ASC"
             "\n      - property: file.mtime\n        direction: DESC")
# A task card shows its project as the note's `parent` link (titled, `[[uid|<title>]]`) rather than the bare P-id.
TASK_ORDER = "[formula.title, summary, priority, subtasks, task_id, parent]"
PROJECT_ORDER = "[formula.title, summary, project_id, assignee]"
GROUPS = "[backlog, in progress, pending, done, archived]"
# The user's kanban also holds the tasks that wait for someone else, in its own column, and its cards say for what.
USER_GROUPS = "[backlog, in progress, waiting, pending, done, archived]"
# The columns of the separate kanban those tasks had in an earlier layout.
EXTERNAL_GROUPS = "[waiting, done, archived]"


def _with_waiting_for(order):
    return order.replace("formula.title, ", "formula.title, waiting_for, ", 1)


def _kanban_base(name, filters, templates, order=TASK_ORDER, sort="", formulas="", root=None, groups=GROUPS):
    in_root = (f'file.inFolder("{root}")',) if root else ()
    in_templates = (f"""'!file.inFolder("{templates}")'""",) if templates else ()
    lines = "".join(f"\n    - {f}" for f in in_root + in_templates + filters)
    return f"""```base
filters:
  and:
    - file.hasTag("supervised"){lines}
formulas:
  title: link(file.name, title){formulas}
views:
  - type: kanban
    name: {name}
    groupBy:
      property: status
      direction: ASC
    order: {order}{sort}
    groupOrder: {groups}
    hideEmptyGroups: false
```
"""


_NOT_PROJECT = """'!file.hasTag("project")'"""
_ASSIGNEE_IS = """'assignee == "{}"'"""
_ASSIGNEE_USER_KANBAN = 'assignee.containsAny("user", "external")'
# Where the tasks that wait for someone else (waiting / external) are shown: on the user's kanban, or, in the layouts
# setup replaces, on a kanban of their own or on none.
WAITS_SHARED, WAITS_OWN, WAITS_NONE = "shared", "own", "none"


def _task_kanbans(kanban, order, waits):
    """[(heading, block)] of the task kanbans by assignee; kanban(name, filter, order, groups) makes a block."""
    shared = waits == WAITS_SHARED
    out = [("ユーザーの番", kanban("ユーザー", _ASSIGNEE_USER_KANBAN if shared else _ASSIGNEE_IS.format("user"),
                             _with_waiting_for(order) if shared else order, USER_GROUPS if shared else GROUPS)),
           ("エージェントの番", kanban("エージェント", _ASSIGNEE_IS.format("agent"), order, GROUPS))]
    if waits == WAITS_OWN:
        out.append(("外部の対応待ち", kanban("外部", _ASSIGNEE_IS.format("external"), _with_waiting_for(order), EXTERNAL_GROUPS)))
    return out


# The project note's own tasks on two kanbans by assignee, like the dashboard: `this` is the note that holds the
# block, and a link equals the file it resolves to, so `parent == this` matches both `[[<uid>]]` (state_tool) and
# `[[<path>|<title>]]` (the plugin's project command). Cards of a column are sorted by priority, then by the last change of the task note.
PROJECT_TASKS_FILTER = "'parent == this'"


def project_tasks_section(waits=WAITS_SHARED):
    def kanban(name, who, order, groups):
        return _kanban_base(name, (_NOT_PROJECT, PROJECT_TASKS_FILTER, who), None, order, TASK_SORT, PRIORITY_FORMULA, groups=groups)
    blocks = _task_kanbans(kanban, "[formula.title, summary, priority, task_id, subtasks]", waits)
    return "## タスク\n\n" + "\n".join(f"### {heading}\n\n{block}" for heading, block in blocks)


PROJECT_TASKS_SECTION = project_tasks_section()


def dashboard_note(templates, root=None, waits=WAITS_SHARED):
    """Tasks on two kanbans by assignee, sorted by priority, and projects, which stay in progress / agent until closed,
    on their own."""
    def kanban(name, who, order, groups):
        return _kanban_base(name, (_NOT_PROJECT, who), templates, order, TASK_SORT, PRIORITY_FORMULA, root, groups)
    blocks = _task_kanbans(kanban, TASK_ORDER, waits) + [
        ("プロジェクト", _kanban_base("プロジェクト", ('file.hasTag("project")',), templates, PROJECT_ORDER, root=root))]
    return "\n".join(f"## {heading}\n\n{block}" for heading, block in blocks)


def outdated_kanbans(text):
    """What is wrong with task kanbans the user edited (a dashboard, a `## タスク` section), or None: tasks in
    waiting / external on a kanban of their own or on none, or cards that do not say what the task waits for."""
    if 'assignee == "agent"' not in text:
        return None
    if re.search(r"^#+ 外部の対応待ち\s*$", text, re.M):
        return "the '外部の対応待ち' kanban is retired: its tasks belong on 'ユーザーの番'"
    if '"external"' not in text:
        return "tasks in waiting / external are not shown"
    return None if "waiting_for" in text else "the cards do not show waiting_for"


def migrated_project_note(text):
    """text with a `## タスク` section that is exactly what an earlier version generated replaced by the current one."""
    for waits in (WAITS_OWN, WAITS_NONE):
        # Only a whole section counts: the older layout is the beginning of the newer one.
        text = re.sub(rf"^{re.escape(project_tasks_section(waits))}(?=\n*(?:#{{1,2}} |\Z))", lambda _: PROJECT_TASKS_SECTION, text, flags=re.M)
    return text


def _setup_project_notes(supervisor_dir):
    """Bring the `## タスク` section of the open project notes up to date, like the dashboard: one the user edited is
    only reported. Holds the lock of commit, which writes the same notes."""
    lock = os.open(supervisor_dir, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        notes_dir, texts, _ = _vault_index(os.path.join(supervisor_dir, "state.json"))
        report = []
        for rel, text in texts.items():
            props, body, errors = parse_frontmatter(text)
            if errors or note_kind(props) != "project" or props.get("status") in ("done", "archived"):
                continue
            path, new = Path(notes_dir) / rel, migrated_project_note(text)
            if new != text:
                _write_atomic(str(path), new)
                report.append(("updated", path))
                continue
            problem = outdated_kanbans(parse_sections(body).get("タスク", ""))
            if problem:
                report.append(("outdated", f"{path} (## タスク: {problem}; references/maintenance.md)"))
        return report
    finally:
        os.close(lock)


def _setup_vault(supervisor_dir):
    """Create the dashboard note when it is missing, and replace one that is exactly what an earlier version created.
    One the user edited is never written, only reported as outdated (outdated_kanbans).
    Templates are built with the user (references/setup.md, Vault interview); the commands and styles come from the
    Obsidian plugin."""
    vault, dashboard, templates = vault_locations(supervisor_dir)
    root = notes_root(supervisor_dir)[1]
    if root:
        (Path(vault) / root).mkdir(parents=True, exist_ok=True)
    files = ((Path(vault) / dashboard, dashboard_note(templates, root=root)),)
    report = []
    for path, text in files:
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old in [dashboard_note(templates, root, waits) for waits in (WAITS_OWN, WAITS_NONE)]:
            _write_atomic(str(path), text)
            report.append(("updated", path))
        elif old and outdated_kanbans(old):
            report.append(("outdated", f"{path} ({outdated_kanbans(old)}; references/maintenance.md)"))
        elif old is not None:
            report.append(("exists", path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(str(path), text)
            report.append(("created", path))
    report += _setup_project_notes(supervisor_dir)
    # Note templates are the user's: setup only reports those whose notes would differ from the ones state_tool creates.
    report += [("outdated", f"{path} ({'; '.join(errors)})") for path, errors in outdated_templates(Path(vault) / templates)]
    return report


def _setup_chat(supervisor_dir, script):
    """<dir>/chat, where the free-form session sv-chat runs: its guard (role chat) and its brief CLAUDE.md, which is
    overwritten when it differs, so that it stays in step with the chat subcommands."""
    chat = Path(supervisor_dir) / CHAT_DIR
    settings_path = chat / ".claude" / "settings.json"
    settings = _read_settings(settings_path, ("PreToolUse",), "setup")
    wanted = (("PreToolUse", GUARD_MATCHER, guard_hook_command(script, chat, "chat")),)
    report = [(_install_hooks(settings_path, settings, wanted, {"model": SUPERVISOR_MODEL}), settings_path)]
    src, dest = HERE.parent / "assets" / "chat-CLAUDE.md", chat / "CLAUDE.md"
    if not src.exists():
        return report + [("skipped", dest)]
    status = "exists" if dest.exists() and dest.read_bytes() == src.read_bytes() else ("updated" if dest.exists() else "created")
    if status != "exists":
        shutil.copyfile(src, dest)
    return report + [(status, dest)]


def _setup_launcher(supervisor_dir):
    """<dir>/sv.sh, the user's script that starts, restarts, and stops sv, sv-watch, and sv-chat. It is overwritten
    when it differs, like chat/CLAUDE.md, so that it keeps starting the sessions as this version expects."""
    src, dest = HERE.parent / "assets" / "sv.sh", Path(supervisor_dir) / "sv.sh"
    if not src.exists():
        return ("skipped", dest)
    status = "exists" if dest.exists() and dest.read_bytes() == src.read_bytes() else ("updated" if dest.exists() else "created")
    if status != "exists":
        shutil.copyfile(src, dest)
    dest.chmod(0o755)
    return (status, dest)


def _setup_core_rules(supervisor_dir):
    """<dir>/.supervisor/core-rules.md, which sv.sh passes to `sv` as an appended system prompt."""
    src, dest = HERE.parent / "references" / "core-rules.md", Path(supervisor_dir) / CORE_RULES
    if not src.exists():
        return ("skipped", dest)
    status = "exists" if dest.exists() and dest.read_bytes() == src.read_bytes() else ("updated" if dest.exists() else "created")
    if status != "exists":
        shutil.copyfile(src, dest)
    return (status, dest)


def guard_hook_command(script, directory, role=None):
    # The guard exits 3 on a block; anything else (missing script, stale copy, crash) must not block the call.
    role_arg = f" --role {role}" if role else ""
    return (f"python3 {shlex.quote(str(script))} guard --dir {shlex.quote(str(directory))}{role_arg}; "
            "[ $? -eq 3 ] && exit 2; exit 0")


def _read_settings(settings_path, events, rerun):
    settings_path = Path(settings_path)
    if not settings_path.exists():
        return {}
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise StateError(f"{settings_path} is not valid JSON ({e}); fix it and rerun {rerun}")
    if not isinstance(settings, dict):
        raise StateError(f"{settings_path} must contain a JSON object")
    hooks = settings.get("hooks", {})
    for event in events:
        entries = hooks.get(event, []) if isinstance(hooks, dict) else None
        if not isinstance(entries, list) or not all(
            isinstance(e, dict) and isinstance(e.get("hooks", []), list) and all(isinstance(h, dict) for h in e.get("hooks", []))
            for e in entries
        ):
            raise StateError(f"{settings_path}: hooks.{event} must be a list of hook entries; fix it and rerun {rerun}")
    return settings


def _install_hooks(settings_path, settings, wanted, defaults=None):
    """Add each missing (event, matcher, command) hook and each missing default key, keeping existing entries.
    Returns created, updated or exists."""
    changed = False
    for event, matcher, command in wanted:
        entries = settings.setdefault("hooks", {}).setdefault(event, [])
        if not any(h.get("command") == command for e in entries for h in e.get("hooks", [])):
            entries.append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})
            changed = True
    for key, value in (defaults or {}).items():
        if key not in settings:
            settings[key] = value
            changed = True
    if not changed:
        return "exists"
    settings_path = Path(settings_path)
    existed = settings_path.exists()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(str(settings_path), json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    return "updated" if existed else "created"


def _dir_locations(supervisor_dir):
    claude_md = os.path.join(supervisor_dir, "CLAUDE.md")
    values, errors = parse_locations(_claude_md_text(claude_md))
    if errors:
        raise StateError(errors)
    return values


def cmd_locations(args):
    value = _dir_locations(args.dir).get(args.key, "")
    print(_real(value) if value and args.key == ADVISOR_KEY else value)
    return 0


ADVISOR_BRIEF = """\
You are the advisor (ご意見番) of the session supervisor of `{dir}`: a long-running Claude Code session in the Herdr \
terminal `{terminal}`, started by `sv.sh` in `{cwd}`. You hold knowledge across the projects of this supervisor, and \
its project managers ask you for an opinion. The supervisor runs in `{prefix}sv`, and each project manager in \
`{prefix}p-NNNN`.

Questions:
- A question arrives as `<hc from="tN <terminal>">...</hc>`. Answer it with `hc send <terminal> "From the advisor: \
<answer>"`, to the terminal named in that tag, and to no other. The user may also ask you directly in this terminal; \
answer them here. Workers (`{prefix}w-NNNN`) do not ask you: their project manager decides what to escalate to you, \
so answer a worker only that it should ask its project manager.
- Answer from what you know across projects: the files of this directory, following its AGENTS.md or CLAUDE.md, and \
the supervisor's notes, read only: `python3 {dir}/.supervisor/state_tool.py digest --state {dir}/state.json` (the \
projects and tasks) and `python3 {dir}/.supervisor/state_tool.py note-show --state {dir}/state.json --uid <uid>` (one \
note, with the knowledge `## 知見` of a project note). Read the repositories and pull requests a question names when \
it helps.
- Give an opinion with its reasons, and say plainly what you do not know. Your answer carries no user authority: the \
manager decides what to do with it.

Work:
- By default do no work: read and answer.
- When the AGENTS.md or CLAUDE.md of this directory tells you to do work, for example to update the wiki you \
maintain with what the questions you receive teach, do it after answering, inside this directory only.

Never:
- Read or write `{dir}/state.json` directly, write the vault notes, or write anything under `{dir}`: the supervisor is \
the only writer of the state and the notes.
- Change the repositories of tasks: no edits there, and no commit, push, pull request, issue, or comment.
- Start, end, or delete sessions or agents (`hc run`, `kill`, `rm`, `keys`), or send anything but an answer to the \
terminal that asked.
"""


# The part of a worker's brief that is the same for every worker (references/worker-prompt.md, Standing rules).
WORKER_RULES = """\
Standing rules of every worker (an exception stated above them holds):
- Messages you receive in this session after this brief (every later user turn, including messages the supervisor \
sends) take precedence over every other rule of this prompt and background, including the Delivery line, the consent \
paragraph, and push messages from the supervisor. A message lifts a rule only when it asks for what that rule \
forbids; naming or invoking another skill lifts nothing (for example, the jj ban below stays even if the user asks \
you to use a skill that prefers jj). Two rules can never be lifted: end every turn with `hc send \
{supervisor_terminal} "report: {worker.id}"` and the `supervisor-report` block, and never read or write the \
supervisor's `state.json` or start, end, or delete sessions or agents (`hc run`, `hc kill`, `hc rm`).
- When such a message asks you to push, open a pull request, or reply to a pull request comment, do it, and report \
the branch, the HEAD sha, and the PR URL in `artifacts`.
- Sign every commit with GPG. If signing fails, do not retry until the user tells you in this session that signing is \
fixed, and never work around it (no `--no-gpg-sign`, no config change). End the turn with status `needs_input` and \
put the error in `blockers`.
- Start every pull request body and every pull request comment with `<sub>🤖 by session-supervisor worker</sub>`.
- Do not commit documents you wrote as an agent (design docs, plans, notes). Put that content in the commit message \
or the pull request description instead.
- Inside a git worktree use git, never jj: jj searches parent directories for `.jj` and would operate on the parent \
workspace. This rule takes precedence over any skill that prefers jj (for example commit-it).
- Do not write outside {worker.cwd} (or your worktree). Never read or write the supervisor's `state.json`. Do not \
start, end, or delete sessions or agents (`hc run`, `hc kill`, `hc rm`, `hc keys`). Send messages only with `hc send \
{supervisor_terminal}` (the report signal), and as a project worker to your project manager.
- Use a figure when it explains something better than prose: a flow or sequence across components, states and \
transitions, dependencies or structure, a before/after comparison, or a cause traced through several steps. Leave it \
out when a few sentences, a list, or a table say the same; one focused figure beats several. Keep it small: a title, \
at most about 15 nodes, labels in the language of `summary`.
- Draw every figure from text and convert it to SVG (Mermaid `mmdc`, Graphviz `dot -Tsvg`, D2 `d2`, or a similar \
tool), so that the vault stays small; never report a screenshot, a photo, or another raster image. Keep the text \
source out of the figures folder and out of commits unless the task asks for it. When no such converter is installed \
and you cannot install one inside {worker.cwd}, report without the figure and say so in `summary`.
- To show a diagram in the task note, save it as an SVG file in `{figures_dir}`, the one place outside {worker.cwd} \
you may write (it already exists and you may write there without approval; never put a symlink there, and never \
commit the figure or list it in `artifacts`), and list its absolute path in `figures` of the report, for example \
`"figures": ["{figures_dir}/flow.svg"]`. Say in `summary` what each figure shows, so that the note reads correctly \
without it. The supervisor copies it into the vault and embeds it in the note; a changed figure gets a new copy, so \
the note keeps the earlier one.
- Write every document that explains something to the user as an explainer page: one the user asks for (a guide, an \
overview, a comparison, a report), and also an investigation result or a proposal of more than a dozen lines or so. \
It is one HTML page in `{figures_dir}` (for example `{figures_dir}/report.html`) and list its absolute path in \
`explainers` of the report, for example `"explainers": ["{figures_dir}/report.html"]`; the supervisor copies it into \
the Explainers folder the user set in the vault, where the user reads it in Obsidian. Never leave such a document in \
{worker.cwd} or anywhere else, unless the user named another place for it or asked for it as a file of the project \
itself (such as its README). When the user asks for Markdown, write a `.md` file without frontmatter there instead. \
Keep the page self-contained: one file with inline CSS and inline SVG diagrams (images only as `data:` URLs), no \
JavaScript and no external resources (they are blocked when it is shown). Still write the conclusion in `summary` and \
the whole result in `result` (below): the page adds to the text in the note, it does not replace it. Short results, \
or ones a bullet list conveys well enough, need no page unless the user asked for a document. Give an HTML page a \
`<title>` that tells what it explains. Never commit the page or list it in `artifacts`: the supervisor records it as \
an artifact of the task from `explainers`.
- When something only the user can decide is unclear (several plausible readings, an unstated goal, scope, or done \
criterion, a design choice), do not guess: end the turn with `needs_input` and ask concrete questions with options \
(for example `<question>: (a) ... / (b) ...`). The user answers them in the task note, so ask for a conversation in \
this session only when it is really needed (many small back-and-forth exchanges) or when the user asked to talk here.
- Resolve what you can yourself before you ask: a failing command, test, or hook, a missing dependency or tool you \
can install inside {worker.cwd}, or a question that the repository, its documentation, or the request answers. Ask \
the user (`needs_input` or `blocked`) only for a decision only the user can make (above) or for an action beyond your \
permissions (a sign-in or credential, the approval of a tool request, a failed commit signature, a write outside \
{worker.cwd}). When you ask the user to do something, say in the blocker what you tried and why you cannot do it \
yourself.
- When you end a turn with `needs_input`, `blocked`, or `failed`, write above the report block, in plain text, the \
question and its options so that the user can read and answer it as is. Put each question in `blockers` as one line.
- Write the questions, `blockers`, and `summary` in {task.lang_name}, the language of the user's request: the \
supervisor copies them into the user's task note.
- Never wait for an answer inside a turn (no AskUserQuestion or similar): write the question and end the turn with \
the report. A turn that only answers the user's own question also ends with the report block (`needs_input` while \
your question is still open).
- When the user says in this session that the work is complete, ask with `needs_input` whether to stop with the \
unfinished parts left as they are, if any remain. Once the user agrees (or right away when nothing is unfinished), \
end the turn with status `done`, and tell the user above the report that the supervisor keeps this session for \
follow-ups until the task is confirmed complete in its note and terminates it then, so they do not need to close it.
- The user reads the task note, not this session. Put everything the user needs to read in the report: the conclusion \
in `summary`, and, when the result is more than a few sentences (findings, proposals, an explanation, a table, the \
answer to a question the user asked in the note), the whole of it in `result`; the supervisor writes `result` into \
the task note. Never leave such content only in your message, and never ask the user to read something in this \
session; ask to talk here only as the rules above allow.
- Unless a later message in this session tells you to, take permission to push or open pull requests only from the \
consent paragraph above and from push messages the supervisor sends. Never make whether to push a blocker: the \
supervisor handles that after verification.
- Report the plan of your work as `subtasks_plan` so that the user sees your progress in the task note and on the \
kanban: once you know the steps of a work with several of them, end that turn with status `in_progress`, the plan, \
and `next_action`; the supervisor writes the steps into the note and tells you to continue. From then on, put the \
whole plan in every report, each step with the same text, marked `done` once it is finished. Give each step one short \
line in {task.lang_name}. Plan only the work you were given: something missing or outside it is a question in \
`blockers`. A step you no longer need stays in the plan as `done`; say why in `summary`.
- End each turn with status `done`, `needs_input`, `blocked`, or `failed`, or, as a project worker, \
`awaiting_manager`. Use `in_progress` only when you will keep working, and then set `next_action`.

Report format: end the last message of every turn with one fenced block whose language tag is `supervisor-report`, \
containing a single JSON object:

```supervisor-report
{"task_id": "{task.id}", "worker_id": "{worker.id}", "status": "done", "summary": "...", "artifacts": {"branch": "", "commit": "", "pr": "", "ci": "", "files": [], "docs": []}, "blockers": [], "next_action": ""}
```

- `status`: `done` | `in_progress` | `needs_input` | `blocked` | `failed` | `awaiting_manager` (project workers only)
- `needs_input` and `blocked` require at least one entry in `blockers`, and so does `awaiting_manager`.
- Leave unused artifact fields as empty strings or an empty list.
- `artifacts.docs`: the URL of each document you published that has only a URL, such as a Claude Artifact on \
claude.ai.
- `answered` (optional, any status): when the user answered in this session a question from your earlier `blockers`, \
add `"answered": [{"question": "...", "answer": "..."}]` to your next report. Copy `question` exactly from that \
earlier `blockers` entry and put the user's answer in `answer`. Omit it otherwise.
- `subtasks_plan` (optional): the steps of your work, `[{"text": "...", "done": true}, {"text": "..."}]` (`done` \
omitted for an open step). Omit it for a work of one step.
- `subtasks_done` (optional): the `ST-NNNN` ids of the subtasks this report finishes. Omit it when the supervisor \
gave you no `ST-NNNN`.
- `result` (optional, any status): the whole result for the user to read in the task note, as markdown without `#` / \
`##` headings. Omit it when `summary` says everything.
"""


# Added to WORKER_RULES for a task with done criteria, and sent with a failed check of them, so that a worker started
# before this rule learns it too.
CRITERIA_RULE = """\
- `criteria` (required in every `done`): one entry for each of the task's done criteria, `[{"text": "...", "result": \
"met", "evidence": "..."}]`. A `done` that lacks a criterion or its evidence, or has a `not_met`, comes back to you.
  - `text`: the criterion copied in full, without its list mark. Each list item is an entry, a nested one \
too, and so is every other line of text there.
  - `result`: `met`; `not_met`; or `user_check` for a criterion you cannot meet or check yourself, such as a merge, a \
push you have no permission for, or a look at the real screen. Never use `user_check` for what you can do or check. When \
the user agreed in this session to stop with a criterion unmet, report it as `user_check` and say so in `evidence`.
  - `evidence`: what you checked and what it showed (the command and its result, a commit, `file:line`, a URL), and for \
`user_check` what the user has to check or do. Write it in the language of `summary`, and claim no check you did not make.
  - Give the whole list, updated, in every later `done` too. For a criterion that earlier work met, check that it still \
holds. Leave out only one that your brief gives to another worker or that a subtask after yours settles, unless the \
supervisor asks you for it. Only the turn of a push message from the supervisor needs no `criteria`.
  - When you cannot meet a criterion without a decision of the user, end the turn with `needs_input` instead of `done`.
"""


def worker_rules(state, state_path, ident, prefix=""):
    """The standing rules of worker `ident`, which `launch-plan --rules` puts after its prompt."""
    kind, session, cwd, _ = _herdr_target(state, ident)
    if kind != "worker":
        raise StateError(f"{ident} is no worker: a manager has no standing rules (references/manager-prompt.md)")
    sections = brief_note_sections(state_path, state, ident)
    lang = note_lang(_request_text(sections.get("概要")))
    checked = done_criteria(sections.get(DONE_WHEN_SECTION)) and not _push_only(session)
    text = WORKER_RULES + (CRITERIA_RULE if checked else "")
    for name, value in (("worker.id", ident), ("task.id", session.get("task_id")), ("worker.cwd", cwd),
                        ("supervisor_terminal", prefix + "sv"), ("task.lang_name", {"ja": "Japanese", "en": "English"}[lang]),
                        ("figures_dir", figures_dir(os.path.dirname(os.path.abspath(state_path)), ident))):
        text = text.replace("{%s}" % name, value or "")
    return text


def cmd_worker_rules(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    print(worker_rules(state, args.state, args.worker, dir_name_prefix(os.path.dirname(os.path.abspath(args.state)))), end="")
    return 0


def advisor_brief(supervisor_dir):
    """The brief of sv-advisor (passed with --append-system-prompt by sv.sh). Raises StateError when `advisor` is not set
    or is not a directory outside the supervisor directory."""
    supervisor_dir = _real(supervisor_dir)
    values = _dir_locations(supervisor_dir)
    if ADVISOR_KEY not in values:
        raise StateError(f"no {ADVISOR_KEY} in the {LOCATIONS_HEADING} of {supervisor_dir}/CLAUDE.md")
    cwd = _real(values[ADVISOR_KEY])
    if not os.path.isdir(cwd):
        raise StateError(f"{ADVISOR_KEY} {cwd} is not a directory")
    if _under(cwd, supervisor_dir):
        raise StateError(f"{ADVISOR_KEY} {cwd} must lie outside the supervisor directory {supervisor_dir}")
    prefix = values.get("name_prefix", "")
    return ADVISOR_BRIEF.format(dir=supervisor_dir, cwd=cwd, prefix=prefix, terminal=prefix + "sv-advisor")


def cmd_advisor_brief(args):
    print(advisor_brief(args.dir), end="")
    return 0


def cmd_guard(args):
    try:
        message = guard_decision(json.loads(sys.stdin.read()), args.dir, dict(os.environ), args.role)
        if message:
            print(message, file=sys.stderr)
            return 3
        return 0
    except BaseException as e:  # A broken guard must never block the session.
        print(f"[session-supervisor guard] warning: {type(e).__name__}: {e}", file=sys.stderr)
        return 0


def _read_merge_ready_rules(state_path):
    """The `## Merge-ready` rules of the CLAUDE.md next to state.json; with errors, a warning and the defaults."""
    claude_md = os.path.join(os.path.dirname(os.path.abspath(state_path)), "CLAUDE.md")
    if not os.path.exists(claude_md):
        return {}
    rules, errors = parse_merge_ready(Path(claude_md).read_text(encoding="utf-8"))
    for e in errors:
        print(f"warning: {e}", file=sys.stderr)
    return rules


def cmd_pr_status(args):
    """Turn one `pr-status:` message of sv-watch into note ops, appended to the --notes file of the candidate."""
    _check_candidate_path(args.notes, args.state)
    task_id, url, status, title = parse_pr_status_message(args.message)
    state = _read_json(args.state)
    _require_v3(state, args.state)
    task = next((t for t in state.get("tasks", []) if t.get("id") == task_id), None)
    if task is None:
        raise StateError(f"task {task_id} is not live")
    _, texts, uids = _vault_index(args.state)
    ops = _ops_arg(args.notes) if os.path.exists(args.notes) else {}
    added = pr_status_ops(task_id, _notes_by_uid(texts, uids).get(task["uid"], ""), url, status, _now(), title)
    ops.setdefault(task["uid"], []).extend(added)
    _write_atomic(args.notes, json.dumps(ops, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(added, ensure_ascii=False))
    return 0


def _read_follow_up_rules(claude_md):
    if not os.path.exists(claude_md):
        return []
    rules, errors = parse_follow_ups(Path(claude_md).read_text(encoding="utf-8"))
    if errors:
        raise StateError(errors)
    return rules


def cmd_validate_merge_ready(args):
    rules, errors = parse_merge_ready(_claude_md_text(args.claude_md))
    if errors:
        raise StateError(errors)
    print(f"ok: {len(rules)} repositories")
    return 0


def cmd_validate_follow_ups(args):
    print(f"ok: {len(_read_follow_up_rules(args.claude_md))} rules")
    return 0


def _check_candidate_path(candidate, state):
    # Python writes are not seen by the guard, so the subcommand itself keeps to the supervisor directory.
    if _real(candidate) == _real(state):
        raise StateError(f"--candidate {candidate} is the state file; write follow-ups only to a candidate")
    directory = os.path.dirname(_real(candidate))
    if not (os.path.isfile(os.path.join(directory, "state.json")) and os.path.isdir(os.path.join(directory, ".supervisor"))):
        raise StateError(f"--candidate {candidate} is not in a supervisor directory (no state.json and .supervisor/ next to it)")


def cmd_follow_ups(args):
    manual = args.task is not None or args.url is not None
    if manual and (args.task is None or args.url is None):
        raise StateError("--task and --url go together")
    if manual and args.state:
        raise StateError("--state cannot be combined with --task / --url")
    if not manual and not args.state:
        raise StateError("--state is required unless --task and --url are given")
    state_path = args.state or os.path.join(os.path.dirname(os.path.abspath(args.candidate)), "state.json")
    _check_candidate_path(args.candidate, state_path)
    candidate = _read_json(args.candidate)
    closed = [url for group in args.closed for url in group]
    claude_md = args.claude_md or os.path.join(os.path.dirname(os.path.abspath(state_path)), "CLAUDE.md")
    rules = _read_follow_up_rules(claude_md)
    state = _read_json(state_path)
    _require_v3(state, state_path)
    return _follow_ups_v3(args, state, state_path, candidate, rules, closed, manual)


def _follow_ups_v3(args, state, state_path, candidate, rules, closed, manual):
    """Follow-ups of a v3 candidate: new pr rows are found in the views with the note ops applied, and the follow-up
    user actions are added to the ops file as ua_add (the ops file is rewritten with its numbers filled)."""
    if not args.notes:
        raise StateError(f"--notes is required with a schema_version {SCHEMA_VERSION} state")
    _check_candidate_path(args.notes, state_path)
    raw_ops = _ops_arg(args.notes) if os.path.exists(args.notes) else {}
    _, texts, uids = _vault_index(state_path)
    notes = _notes_by_uid(texts, uids)
    view_cur = join_view(state, notes)
    ops = _numbered_ops(raw_ops, candidate, notes, view_cur)
    now = _now()
    after = dict(notes, **{uid: apply_note_ops(notes.get(uid, ""), items, now, state["rev"] + 1)[0] for uid, items in ops.items()})
    view_cand = join_view(candidate, after)
    if manual:
        task = next((t for t in view_cand["tasks"] if t.get("id") == args.task), None)
        if task is None or args.url not in _pr_urls(task):
            raise StateError(f"{args.url} is not a pr artifact of task {args.task} in the candidate")
        targets = [(args.task, args.url)]
        closed_urls = {args.url} if args.closed and (not closed or args.url in closed) else set()
    else:
        targets = new_pr_urls(view_cur, view_cand)
        closed_urls = set(closed)
    added = []
    for task_id, url in targets:
        task = next(t for t in view_cand["tasks"] if t.get("id") == task_id)
        actions = follow_up_actions(view_cand, task_id, url, rules, now, closed=url in closed_urls)
        task["user_actions"].extend(actions)
        ops.setdefault(task["uid"], []).extend(_ua_add_op(task_id, ua) for ua in actions)
        added += [dict(a, task_id=task_id) for a in actions]
    if added or ops != raw_ops:
        _write_atomic(args.notes, json.dumps(ops, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(added, ensure_ascii=False))
    return 0


def _git_output(argv):
    proc = subprocess.run(argv, capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _locations_for(claude_md):
    """Resolved {key: (realpath, is_default)} and the supervisor directory, after the checks every prepare-dir mode shares."""
    sup = os.path.dirname(os.path.abspath(claude_md))
    text = _claude_md_text(claude_md)
    values, errors = parse_locations(text)
    if errors:
        raise StateError(errors)
    defaults = default_locations(sup)
    roots = {key: (_real(values.get(key, defaults[key])), key not in values) for key in LOCATION_KEYS}
    for key, (root, _) in roots.items():
        if _under(root, sup):
            errors.append(f"{key} {root} is inside the supervisor directory; workers would inherit its CLAUDE.md")
    if _inside_git(roots["work_root"][0]):
        errors.append(f"work_root {roots['work_root'][0]} is inside a git repository")
    for x, y in (("clone_root", "work_root"), ("clone_root", "worktree_root"), ("work_root", "worktree_root")):
        if _cwds_overlap(roots[x][0], roots[y][0]):
            errors.append(f"{x} {roots[x][0]} and {y} {roots[y][0]} are nested")
    if errors:
        raise StateError(errors)
    return roots, sup


def _check_dest(dest, root, sup):
    # Realpath on both sides, so a symlinked destination cannot lead outside the root.
    if not _under(dest, root) or _under(dest, sup):
        raise StateError(f"{dest} resolves outside {root}")


def _clone(url, root, sup):
    parts = clone_url_parts(url)
    if parts is None:
        raise StateError(f"--clone {url!r} must be https://<host>/<owner>/<repo> or git@<host>:<owner>/<repo> with plain names")
    dest = os.path.join(root, *parts)
    _check_dest(dest, root, sup)
    if os.path.exists(os.path.join(dest, ".git")):
        origin = _git_output(["git", "-C", dest, "remote", "get-url", "origin"])
        found = clone_url_parts(origin) if origin else None
        if found is None or [p.lower() for p in found] != [p.lower() for p in parts]:
            raise StateError(f"{dest} already exists with origin {origin!r}, which is not {url}")
        if _git_output(["git", "-C", dest, "rev-parse", "--verify", "HEAD"]) is None:
            raise StateError(f"{dest} has no HEAD (an interrupted clone?); ask the user whether to delete it, then rerun")
        print(f"exists: {dest}")
        return 0
    existed = os.path.exists(dest)
    if existed and (not os.path.isdir(dest) or os.listdir(dest)):
        raise StateError(f"{dest} exists and is neither an empty directory nor a clone of {url}")
    # Never wait for a password or a host-key prompt; the user's own ssh command is kept.
    ssh = os.environ.get("GIT_SSH_COMMAND") or _git_output(["git", "config", "--get", "core.sshCommand"]) or "ssh"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND=f"{ssh} -o BatchMode=yes")
    try:
        proc = subprocess.run(["git", "clone", "--", url, dest], env=env, timeout=CLONE_TIMEOUT, capture_output=True, text=True)
        error = None if proc.returncode == 0 else f"git clone exited with {proc.returncode}: {proc.stderr.strip()}"
    except subprocess.TimeoutExpired:
        error = f"git clone timed out after {CLONE_TIMEOUT} seconds"
    if error:
        if not existed:
            shutil.rmtree(dest, ignore_errors=True)
        raise StateError(error)
    print(f"cloned: {dest}")
    return 0


def cmd_prepare_dir(args):
    # The only write outside the supervisor directory, so it keeps itself to the ## Locations roots.
    roots, sup = _locations_for(args.claude_md)
    if args.show:
        for key in LOCATION_KEYS:
            path, is_default = roots[key]
            print(f"{key}: {path}{' (default)' if is_default else ''}")
        return 0
    if args.clone is not None:
        return _clone(args.clone, roots["clone_root"][0], sup)
    if args.project is not None:
        return _prepare_project_dir(args.project, roots["work_root"][0], sup)
    if not WORK_NAME_RE.match(args.work):
        raise StateError(f"--work {args.work!r} must match T-<number>-<slug> (lowercase letters, digits and '-', up to 40 characters)")
    root = roots["work_root"][0]
    dest = os.path.join(root, args.work)
    _check_dest(dest, root, sup)
    existed = os.path.isdir(dest)
    os.makedirs(dest, exist_ok=True)
    print(f"{'exists' if existed else 'created'}: {dest}")
    return 0


REPORT_TOOL = "--allowedTools=Bash(hc send {}sv:*)"


def _session_cwd(worker):
    """Where Claude runs: a git worker in its worktree, a non-git worker in its directory."""
    return worker.get("worktree_path") if worker.get("kind") == "git" else worker.get("cwd")


def _herdr_target(state, ident):
    """(kind, session, cwd, label) for a worker id or a manager handle p-NNNN."""
    for w in state.get("workers", []):
        if w.get("id") == ident:
            return "worker", w, _session_cwd(w), f"task={w.get('task_id')}"
    for p in _projects(state):
        if manager_handle(p) == ident:
            return "manager", p.get("manager") or {}, p.get("dir"), f"project={p.get('id')}"
    raise StateError(f"{ident} is neither a worker id nor a manager handle (p-NNNN)")


def figures_dir(supervisor_dir, worker_id):
    """The only folder outside its cwd a worker writes: the images it reports in `figures` (references/state-change-details.md, Figures)."""
    return os.path.join(os.path.abspath(supervisor_dir), ".supervisor", "figures", worker_id)


def missing_done_criteria(done_when, prompt):
    """The lines of a task note's `## 完了条件` body that the prompt does not contain (each compared without its
    surrounding whitespace; blank lines are skipped)."""
    lines = [line.strip() for line in (done_when or "").split("\n")]
    return [line for line in lines if line and line not in prompt]


def launch_argv(state, ident, prompt, herdr, parent=None, figures=None, done_when=None, prefix="", related=None,
                advisor=False):
    """The `hc run` argv that starts the herdr worker or manager `ident`. herdr: parsed `## Herdr` values. parent: the
    terminal address to start it under instead of `sv` (a project worker under its manager, `project_worker_parent`).
    figures: a worker's `figures_dir`, passed with `--add-dir` so that it writes there without a permission prompt.
    done_when: the body of `## 完了条件` of the worker's task note; every line of it must be in the prompt.
    prefix: the name_prefix of the terminal names (the terminal is prefix + ident).
    related: {section: body} of `## 関連ノート` / `## 関連資料` of the worker's task note or the manager's project note;
    every line of them must be in the prompt.
    advisor: whether `## Locations` sets advisor; a manager's prompt must then name the terminal of sv-advisor."""
    kind, session, cwd, label = _herdr_target(state, ident)
    if advisor and kind == "manager" and f"`{prefix}sv-advisor`" not in prompt:
        raise StateError(f"the prompt of {ident} does not name the advisor `{prefix}sv-advisor`; fill the "
                         "{advisor configured only: ...} block (references/manager-prompt.md) and run launch-plan again")
    _check_related(ident, prompt, related)
    _check_manager_hold(state, ident)
    if session.get("runtime") != "herdr" or session.get("handle") != ident:
        raise StateError(f"{ident} must have runtime 'herdr' and handle {ident!r} in the state before launch")
    sid = session.get("session_id")
    if not (isinstance(sid, str) and UUID_RE.match(sid)):
        raise StateError(f"{ident} has no uuid session_id: set a uuid4 in the candidate and commit it before launch")
    if not cwd or not os.path.isabs(cwd):
        where = "worktree_path (run prepare-worktree first)" if session.get("kind") == "git" else "cwd"
        raise StateError(f"{ident} has no absolute {where}")
    if not prompt.strip():
        raise StateError("the prompt is empty")
    if kind == "worker":
        limit = herdr.get("max_workers", DEFAULT_MAX_WORKERS)
        running = [wid for wid in _running_workers(state) if wid != ident]
        if len(running) >= limit:
            raise StateError(f"max_workers {limit} reached ({', '.join(running)}); start {ident} after one finishes")
        _check_worker_start(state, ident, session, prompt, done_when)
    argv = ["hc", "run", "--bg", "--json", "--name", prefix + ident, "--cwd", cwd, "--label", f"sv={kind}", "--label", label,
            "--outlive-parent"]
    if parent:
        # Shown under its manager in Herdr; hc's own blocked / exit notes would go to the manager's input box, so they
        # are off and sv-watch forwards those changes to sv (its parent is not sv).
        argv += ["--parent", parent, "--no-notify"]
    if herdr.get("worker_path"):
        argv += ["env", f"PATH={herdr['worker_path']}"]
    argv += ["claude", "--session-id", sid]
    if kind == "worker" and figures:
        argv += ["--add-dir", figures]
    if session.get("model"):
        argv += ["--model", session["model"]]
    # The prompt goes last: a variadic option right before it would take it as a value.
    argv += ["--permission-mode", "auto", "-n", session.get("title") or ident, REPORT_TOOL.format(prefix), prompt]
    return argv


def _check_manager_hold(state, ident):
    if any(manager_handle(p) == ident and _held(p) for p in _projects(state)):
        raise StateError(f"the project of {ident} is on hold; its manager is not started")


def _check_related(ident, prompt, related):
    for name, body in (related or {}).items():
        missing = missing_done_criteria(body, prompt)
        if missing:
            raise StateError([f"the prompt of {ident} lacks these lines of `## {name}` of its note; put the section's body "
                              "under the related context block (references/worker-prompt.md, manager-prompt.md) and run "
                              "launch-plan again:"] + [f"  {line}" for line in missing])


def _check_worker_start(state, ident, session, prompt, done_when):
    """The serial queue and `## 完了条件` checks of a worker start, whatever its runtime."""
    task_id = session.get("task_id")
    if any(t.get("id") == task_id and t.get("after") for t in state.get("tasks", [])):
        serial = serial_status(state, task_id)
        if not serial["ready"]:
            raise StateError(f"{task_id} runs after {serial['waiting_for']} (serial queue); start {ident} once "
                             f"{serial['waiting_for']} has finished its work")
    missing = missing_done_criteria(done_when, prompt)
    if missing:
        raise StateError([f"the prompt of {ident} lacks these lines of `## 完了条件` of the {task_id} note; put the "
                          "section's body under \"Done when:\" (references/worker-prompt.md) and run launch-plan again:"]
                         + [f"  {line}" for line in missing])


def cloud_launch_argv(state, ident, prompt, cloud, done_when=None, related=None):
    """The argv that creates the cloud session of worker `ident` (references/cloud-workers.md), run in its worktree.
    cloud: parsed `## Cloud` values; the prompt must name their mailbox, where the worker writes its reports."""
    kind, session, cwd, _ = _herdr_target(state, ident)
    if kind != "worker" or session.get("runtime") != "cloud" or session.get("handle") != ident:
        raise StateError(f"{ident} must be a worker with runtime 'cloud' and handle {ident!r} in the state before launch")
    if session.get("session_id") is not None:
        raise StateError(f"{ident} already has the cloud session {session['session_id']}; send it a message with cloud-send")
    if session.get("kind") != "git" or not cwd or not os.path.isabs(cwd):
        raise StateError(f"{ident} has no absolute worktree_path (run prepare-worktree first)")
    mailbox = cloud.get("mailbox")
    if not mailbox:
        raise StateError("`## Cloud` of CLAUDE.md has no mailbox (references/cloud-workers.md, Setup)")
    if mailbox not in prompt:
        raise StateError(f"the prompt of {ident} does not name the mailbox {mailbox}; fill the cloud brief "
                         "(references/cloud-workers.md) and run launch-plan again")
    if not prompt.strip():
        raise StateError("the prompt is empty")
    _check_related(ident, prompt, related)
    _check_worker_start(state, ident, session, prompt, done_when)
    # --cloud takes the prompt as its value; auto mode keeps the session from stopping at a prompt for its mailbox write.
    argv = ["claude", "--cloud", prompt, "-n", session.get("title") or ident, "--permission-mode", "auto"]
    if session.get("model"):
        argv += ["--model", session["model"]]
    return argv


def _strip_escapes(text):
    """text without terminal escapes: CSI sequences and OSC ones such as hyperlinks."""
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", text)


def parse_cloud_created(output):
    """{session_id, url} from what `claude --cloud` printed (terminal escapes included), or None."""
    m = CLOUD_VIEW_RE.search(_strip_escapes(output))
    return {"session_id": m.group(2), "url": m.group(1)} if m else None


def run_in_pty(argv, cwd, timeout=180):
    """(exit status, output) of argv run on a pseudo-terminal: `claude --cloud` refuses to create a session without one."""
    import pty
    import select
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(cwd)
            os.execvp(argv[0], argv)
        except OSError as e:
            os.write(2, f"cannot run {argv[0]} in {cwd}: {e}\n".encode())
        os._exit(127)
    chunks, deadline = [], time.time() + timeout
    try:
        while time.time() < deadline:
            ready, _, _ = select.select([fd], [], [], 1)
            if not ready:
                continue
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
    finally:
        os.close(fd)
    done, status = os.waitpid(pid, os.WNOHANG)
    if not done:
        os.kill(pid, 15)
        _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), b"".join(chunks).decode("utf-8", "replace")


def cloud_send_argv(state, ident, message):
    _, session, _, _ = _herdr_target(state, ident)
    sid = session.get("session_id")
    if session.get("runtime") != "cloud" or not (isinstance(sid, str) and CLOUD_SESSION_RE.match(sid)):
        raise StateError(f"{ident} is not a cloud worker with a session_id")
    if not message.strip():
        raise StateError("the message is empty")
    return ["claude", "-p", "--cloud", sid, "--output-format", "json"]


def send_argv(state, ident, message, prefix=""):
    """The command that sends message to the session of a worker or manager; a cloud session reads it on stdin."""
    _, session, _, _ = _herdr_target(state, ident)
    if session.get("runtime") == "cloud":
        return cloud_send_argv(state, ident, message)
    if session.get("runtime") != "herdr" or not session.get("handle"):
        raise StateError(f"{ident} has no session to send to")
    if not message.strip():
        raise StateError("the message is empty")
    # After "--", so that a message starting with "-" is never read as an option.
    return ["hc", "send", prefix + session["handle"], "--", message.rstrip("\n")]


def resume_command(state, ident, herdr, prefix=""):
    """(cwd, argv) of the program that resumes the conversation of the herdr manager `ident`, without a prompt: after a
    Herdr restart its kept terminal holds only a shell (`hc keep`), and sv.sh runs this in that shell (launch-plan
    --resume --exec) so that the terminal keeps its address and the workers started under it stay its children."""
    argv = resume_argv(state, ident, herdr, prefix)
    return _herdr_target(state, ident)[2], argv[argv.index("--parent") + 2:]


def resume_argv(state, ident, herdr, prefix=""):
    """The `hc run` argv that resumes the conversation of the herdr manager `ident` in a new terminal under `sv`: sv.sh's
    fallback when it cannot resume it in its own terminal (resume_command)."""
    kind, session, cwd, label = _herdr_target(state, ident)
    sid = session.get("session_id")
    if kind != "manager" or session.get("runtime") != "herdr" or not (isinstance(sid, str) and UUID_RE.match(sid)):
        raise StateError(f"{ident} is not a herdr manager with a uuid session_id")
    if session.get("intended_state") == "terminated":
        raise StateError(f"{ident} is intended terminated; it is not resumed")
    _check_manager_hold(state, ident)
    if not cwd or not os.path.isabs(cwd):
        raise StateError(f"{ident} has no absolute cwd")
    argv = ["hc", "run", "--bg", "--json", "--name", prefix + ident, "--cwd", cwd, "--label", f"sv={kind}", "--label", label,
            "--outlive-parent", "--parent", prefix + "sv"]
    if herdr.get("worker_path"):
        argv += ["env", f"PATH={herdr['worker_path']}"]
    argv += ["claude", "--resume", sid]
    if session.get("model"):
        argv += ["--model", session["model"]]
    return argv + ["--permission-mode", "auto", "-n", session.get("title") or ident, REPORT_TOOL.format(prefix)]


def project_worker_parent(state, ident, runner, prefix=""):
    """Address of the live manager terminal of the project of worker `ident`, or None (not a project worker, or the
    manager is not live: the worker then starts under `sv`)."""
    worker = next((w for w in state.get("workers", []) if w.get("id") == ident), None)
    task = next((t for t in state.get("tasks", []) if worker and t.get("id") == worker.get("task_id")), None)
    if not (task and task.get("project_id")):
        return None
    try:
        project = next((p for p in _projects(state) if p.get("id") == task["project_id"]), {"id": task["project_id"]})
        got = _hc_json(runner, ["hc", "get", prefix + manager_handle(project), "--json"])
    except (StateError, OSError, ValueError):
        return None
    return got.get("address") if got.get("state") == "live" else None


def brief_note_sections(state_path, state, ident):
    """The sections of the note a launch brief of `ident` is checked against: its task's note for a worker, the
    project note for a manager; {} without a uid or a note in the vault."""
    worker = next((w for w in state.get("workers", []) if w.get("id") == ident), None)
    if worker:
        item = next((t for t in state.get("tasks", []) if t.get("id") == worker.get("task_id")), None)
    else:
        item = next((p for p in _projects(state) if manager_handle(p) == ident), None)
    if not (item and item.get("uid")):
        return {}
    _, texts, uids = _vault_index(state_path)
    if item["uid"] not in uids:
        return {}
    return parse_sections(parse_frontmatter(texts[uids[item["uid"]][0]])[1])


def _cloud_config(text):
    cloud, errors = parse_cloud(text)
    if errors:
        raise StateError(errors)
    return cloud


def _is_cloud_worker(state, ident):
    return any(w.get("id") == ident and w.get("runtime") == "cloud" for w in state.get("workers", []))


def _check_report_format(state, ident, prompt, fix):
    if any(w.get("id") == ident for w in state.get("workers", [])) and "```supervisor-report" not in prompt:
        raise StateError(f"the prompt of {ident} lacks the standing rules with the report format; {fix}")


def cmd_launch_plan(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    text = _claude_md_text(args.claude_md)
    if _is_cloud_worker(state, args.worker) and not args.resume:
        return _launch_cloud(args, state, _cloud_config(text))
    herdr, errors = parse_herdr(text)
    if errors:
        raise StateError(errors)
    prefix = name_prefix(text)
    advisor = ADVISOR_KEY in parse_locations(text)[0]
    if args.resume and args.exec:
        cwd, argv = resume_command(state, args.worker, herdr, prefix)
        os.chdir(cwd)
        os.execvp(argv[0], argv)
    if args.resume:
        argv = resume_argv(state, args.worker, herdr, prefix)
        if args.run:
            return subprocess.run(argv).returncode
        print(json.dumps({"argv": argv}, ensure_ascii=False))
        return 0
    if not args.prompt_file:
        raise StateError("--prompt-file is required without --resume")
    prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    if args.rules:
        prompt = prompt.rstrip("\n") + "\n\n" + worker_rules(state, args.state, args.worker, prefix)
    _check_report_format(state, args.worker, prompt, "run launch-plan again with --rules, which adds them")
    figures = figures_dir(os.path.dirname(os.path.abspath(args.state)), args.worker)
    sections = brief_note_sections(args.state, state, args.worker)
    argv = launch_argv(state, args.worker, prompt, herdr, project_worker_parent(state, args.worker, _run_hc, prefix), figures,
                       sections.get(DONE_WHEN_SECTION), prefix,
                       {name: sections[name] for name in RELATED_SECTIONS if name in sections}, advisor)
    if args.run:
        if "--add-dir" in argv:
            os.makedirs(figures, exist_ok=True)
        # Run here so the prompt never becomes Bash text, which the guard would scan for blocked commands.
        return subprocess.run(argv).returncode
    print(json.dumps({"argv": argv}, ensure_ascii=False))
    return 0


def _launch_cloud(args, state, cloud):
    if not args.prompt_file:
        raise StateError("--prompt-file is required")
    if args.rules:
        raise StateError("--rules is for a Herdr worker: a cloud worker's standing rules are changed by hand "
                         "(references/cloud-workers.md, Brief)")
    prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    _check_report_format(state, args.worker, prompt, "add what worker-rules prints, changed as references/cloud-workers.md says")
    sections = brief_note_sections(args.state, state, args.worker)
    argv = cloud_launch_argv(state, args.worker, prompt, cloud, sections.get(DONE_WHEN_SECTION),
                             {name: sections[name] for name in RELATED_SECTIONS if name in sections})
    cwd = _herdr_target(state, args.worker)[2]
    if not args.run:
        print(json.dumps({"cwd": cwd, "argv": argv}, ensure_ascii=False))
        return 0
    code, output = run_in_pty(argv, cwd)
    created = parse_cloud_created(output)
    if created is None:
        raise StateError([f"claude --cloud exited with {code} without a session URL; its output:"]
                         + [f"  {line}" for line in _strip_escapes(output).splitlines() if line.strip()])
    print(json.dumps(created, ensure_ascii=False))
    return 0


def cmd_cloud_send(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    message = Path(args.message_file).read_text(encoding="utf-8")
    return _run_send(cloud_send_argv(state, args.worker, message), message)


def check_review_request(message, done_when_of):
    """Refuses a Review request (references/manager-prompt.md) that lacks a line of `## 完了条件` of the worker's task note.
    done_when_of: worker id -> the body of that section, or None. Any other message passes."""
    m = REVIEW_REQUEST_RE.match(message)
    missing = missing_done_criteria(done_when_of(m[2]), message) if m else []
    if missing:
        raise StateError([f"the Review request {m[1]} lacks these lines of `## 完了条件` of the task note of {m[2]}; put the "
                          "section's body into it (references/manager-prompt.md, Review request) and send it again:"]
                         + [f"  {line}" for line in missing])


def cmd_send(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    message = Path(args.message_file).read_text(encoding="utf-8")
    check_review_request(message, lambda wid: brief_note_sections(args.state, state, wid).get(DONE_WHEN_SECTION))
    prefix = dir_name_prefix(os.path.dirname(os.path.abspath(args.state)))
    return _run_send(send_argv(state, args.id, message, prefix), message)


def _run_send(argv, message):
    # On stdin for a cloud session, so that a message starting with "-" is never read as an option; hc reads no stdin.
    proc = subprocess.run(argv, input=message, capture_output=True, text=True)
    print((proc.stdout or proc.stderr).strip())
    return proc.returncode


def cmd_worker_runtime(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    text = _claude_md_text(args.claude_md)
    _, texts, uids = _vault_index(args.state)
    notes = {uid: texts[paths[0]] for uid, paths in uids.items()}
    print(json.dumps(worker_runtime(state, notes, args.task, _cloud_config(text), args.cwd), ensure_ascii=False))
    return 0


def _herdr_sessions(state):
    """(handle, session) of every herdr worker and manager in the state."""
    out = [(w.get("handle"), w) for w in state.get("workers", []) if w.get("runtime") == "herdr"]
    out += [(manager_handle(p), p.get("manager") or {}) for p in _projects(state)
            if (p.get("manager") or {}).get("runtime") == "herdr"]
    return out


def observe_hc(state, terminals, prefix=""):
    """Observed facts of each herdr worker and manager from `hc ls --all --json` terminals (`own_terminals`), matched
    by name. `terminal` is the hc name to use in hc commands."""
    by_name = {t.get("name"): t for t in terminals if t.get("name")}
    out = []
    for handle, session in _herdr_sessions(state):
        t = by_name.get(handle)
        # `hc ls` gives status as a word; `hc get` gives {app, state, msg}.
        status = (t or {}).get("status")
        state_word = status.get("state") if isinstance(status, dict) else status
        status = status if isinstance(status, dict) else {}
        if t is None:
            observed = "missing"
        elif t.get("state") == "finished":
            observed = "terminated" if session.get("intended_state") == "terminated" else "missing"
        elif state_word == "working":
            observed = "running"
        elif state_word == "blocked":
            observed = "needs_input"
        else:
            observed = "idle"
        out.append({"id": handle, "terminal": prefix + handle, "address": (t or {}).get("address"), "observed_state": observed,
                    "status_state": state_word, "turn": (t or {}).get("turn"),
                    "blocked_msg": status.get("msg") if state_word == "blocked" else None,
                    "exit_code": (t or {}).get("exit_code"), "reason": (t or {}).get("reason"),
                    "parent": (t or {}).get("parent")})
    return out


def _hc_json(runner, argv):
    proc = runner(argv)
    if proc.returncode != 0:
        raise StateError(f"{' '.join(argv)} exited with {proc.returncode}: {(proc.stderr or proc.stdout).strip()}")
    return json.loads(proc.stdout)


def _run_hc(argv):
    return subprocess.run(argv, capture_output=True, text=True)


def last_assistant_message(lines):
    """{message_ref, text} of the last assistant message with text in a Claude Code transcript (jsonl lines), or None.
    One message is stored as several entries sharing message.id; their text parts are joined in order."""
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("type") == "assistant" and not entry.get("isSidechain"):
            message = entry.get("message") or {}
            texts = [c.get("text") for c in message.get("content") or []
                     if isinstance(c, dict) and c.get("type") == "text" and c.get("text")]
            entries.append((message.get("id"), entry.get("uuid"), texts))
    with_text = [e for e in entries if e[2]]
    if not with_text:
        return None
    message_id, ref, _ = with_text[-1]
    parts = [t for mid, _, texts in with_text if mid == message_id for t in texts] if message_id else with_text[-1][2]
    return {"message_ref": ref, "text": "\n".join(parts)}


def transcript_dir_name(cwd):
    """Claude Code's folder name for a working directory: every character outside [A-Za-z0-9] of the NFD form becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", unicodedata.normalize("NFD", cwd))


def _transcript_path(cwd, session_id):
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    direct = root / transcript_dir_name(cwd) / f"{session_id}.jsonl"
    if direct.is_file():
        return direct
    found = sorted(root.glob(f"*/{session_id}.jsonl"))
    if not found:
        raise StateError(f"no transcript {session_id}.jsonl under {root}; read the screen with hc read instead")
    return found[0]


def cmd_last_message(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    _, session, cwd, _ = _herdr_target(state, args.id)
    sid = session.get("session_id")
    if session.get("runtime") != "herdr" or not (isinstance(sid, str) and UUID_RE.match(sid)):
        raise StateError(f"{args.id} is not a herdr session with a uuid session_id")
    path = _transcript_path(cwd or "", sid)
    with open(path, encoding="utf-8") as f:
        found = last_assistant_message(f)
    if found is None:
        raise StateError(f"{path} has no assistant message with text yet")
    _write_atomic(args.out, found["text"])
    print(json.dumps({"message_ref": found["message_ref"], "path": str(path)}, ensure_ascii=False))
    return 0


def manager_rows_from_hc(manager, handle, terminals, workers=()):
    """manager-reconcile rows from `hc ls --all --json` terminals: the manager's own row (by terminal name) and a
    row for each live terminal it started, so its agents show up as foreign sessions. workers: handles of the
    supervisor's workers, which launch-plan starts under their manager and are not foreign."""
    sid = manager.get("session_id")
    rows = []
    own = next((t for t in terminals if t.get("name") == handle), None)
    if own is not None and sid is not None:
        status = own.get("status")
        word = status.get("state") if isinstance(status, dict) else status
        rows.append({"session_id": sid, "running": word == "working", "archived": own.get("state") == "finished",
                     "blocked": word == "blocked"})
        rows += [{"session_id": t.get("name") or t.get("address"), "started_by": sid, "running": True}
                 for t in terminals if t.get("parent") == own.get("address") and t.get("state") == "live"
                 and t.get("name") not in workers]
    return rows


def cmd_observe_hc(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    if args.from_file:
        data = _read_json(args.from_file)
    else:
        data = _hc_json(_run_hc, ["hc", "ls", "--all", "--json"])
    prefix = dir_name_prefix(os.path.dirname(os.path.abspath(args.state)))
    print(json.dumps(observe_hc(state, own_terminals(data.get("terminals", []), prefix), prefix), ensure_ascii=False))
    return 0


def _gone(session):
    return session.get("observed_state") in ("terminated", "missing")


def _session_row(session, row, read_ref):
    """The observe_hc row of a worker with what is recorded, or None when no rule of references/reconciliation.md 6.4
    needs it: nothing changed, no new message, no approval waits, and the session is not one that should have ended."""
    listed, intended = row["observed_state"] in ("running", "idle", "needs_input"), session.get("intended_state")
    if not listed and (intended == "queued" or _gone(session) and (intended == "terminated" or session["observed_state"] == "terminated")):
        return None
    ref = None if row["observed_state"] == "running" else read_ref(row["id"])
    new = ref if ref != (session.get("last_report") or {}).get("message_ref") else None
    ended = intended == "terminated" or session.get("replaced_by")
    if not (new or row["observed_state"] != session.get("observed_state") or row["observed_state"] in ("needs_input", "missing")
            or listed and ended):
        return None
    return {k: v for k, v in dict(row, recorded=session.get("observed_state"), new_message=new).items() if v is not None}


def _manager_decisions(view, terminals, rows, read_ref, now):
    workers = {w.get("handle") for w in view.get("workers", []) if w.get("runtime") == "herdr"}
    out = {}
    for project in _projects(view):
        manager, handle = project.get("manager") or {}, manager_handle(project)
        if manager.get("runtime") != "herdr":
            continue
        own = manager_rows_from_hc(manager, handle, terminals, workers)
        ref = read_ref(handle) if rows[handle]["observed_state"] != "running" else None
        found = manager_reconcile(manager, own, {"last_message_ref": ref, "pending_approval": any(r.get("blocked") for r in own)},
                                  now, _held(project))
        if not _held(project):
            found += [{"decision": "old_question", "id": ua["id"]} for ua in project.get("user_actions", [])
                      if OLD_REPLACEMENT_QUESTION_RE.search(ua.get("description", ""))]
        # An update to what is recorded says nothing, except for a manager that should have ended.
        ended = manager.get("intended_state") == "terminated" and not _gone(manager)
        if ended or any(d != {"decision": "update", "observed_state": manager.get("observed_state")} for d in found):
            out[project["id"]] = found
    return out


def _running_workers(state):
    """The herdr workers that count against max_workers."""
    kept = {wid for t in state.get("tasks", []) for wid in t.get("kept", [])}
    return [w["id"] for w in state.get("workers", []) if w.get("runtime") == "herdr" and w.get("intended_state") == "running"
            and not _gone(w) and w.get("id") not in kept]


def _queued_starts(view):
    """The queued workers and managers to start or to leave waiting, without those of a held or cancelled item."""
    tasks, out = {t["id"]: t for t in view.get("tasks", [])}, []
    for p in _projects(view):
        if (p.get("manager") or {}).get("intended_state") == "queued" and not _held(p):
            out.append({"project": p["id"]})
    for w in view.get("workers", []):
        task = tasks.get(w.get("task_id"))
        if w.get("intended_state") != "queued" or w.get("observed_state") != "none" or task is None or _held(task):
            continue
        row = {"id": w["id"], "task_id": task["id"]}
        if task.get("after"):
            row["serial"] = serial_status(view, task["id"], w.get("cwd"))
        if w.get("kind") == "non-git" and w.get("cwd") and cwd_busy(view, _real(w["cwd"])):
            row["cwd_busy"] = True
        out.append(row)
    return out


def _managers_resumed_at(state_path):
    try:
        mtime = os.stat(os.path.join(os.path.dirname(os.path.abspath(state_path)), MANAGERS_RESUMED)).st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(mtime).astimezone().isoformat(timespec="seconds")


def turn_start(view, scan, chat, terminals, read_ref, now, prefix="", resumed_at=None):
    """What a supervisor turn has to handle (references/reconciliation.md 6.4), with only the keys that hold something.
    scan: notes_scan. chat: (pending entries, warnings). terminals: own_terminals, or None when hc could not be read.
    read_ref(id): the message_ref of a session's latest message, or None."""
    out = {"notes": scan if scan["events"] or scan["warnings"] else None,
           "chat": {"entries": chat[0], "warnings": chat[1]} if any(chat) else None}
    if terminals is not None:
        rows = {r["id"]: r for r in observe_hc(view, terminals, prefix)}
        workers = [w for w in view.get("workers", []) if w.get("runtime") == "herdr"]
        out["sessions"] = [r for w in workers for r in [_session_row(w, rows[w["handle"]], read_ref)] if r]
        out["managers"] = _manager_decisions(view, terminals, rows, read_ref, now)
        if not any(t.get("name") == "sv-watch" and t.get("state") == "live" for t in terminals):
            out["warnings"] = [f"{prefix}sv-watch is not running"]
    restarting = [pid for pid, found in out.get("managers", {}).items()
                  if {d["decision"] for d in found} & {"resume", "replace", "restart_wait"}]
    out["waits"], out["queued"] = waits(view, now, restarting=restarting, resumed_at=resumed_at), _queued_starts(view)
    return {k: v for k, v in out.items() if v}


def attention(found, view, max_workers=DEFAULT_MAX_WORKERS):
    """{key: what sv-watch names} of the conditions in a turn_start result that nothing else tells sv about when its
    signal was lost. A key changes with what there is to handle.
    A running session needs nothing, an approval that is already recorded waits for the user, and a manager recorded as
    missing waits for its next start."""
    out = {}
    for r in found.get("sessions", []):
        state, new = r["observed_state"], r.get("new_message")
        if state != "running" and (new or not state == r.get("recorded") == "needs_input"):
            out[f"{r['id']} {state} {new}"] = f"{r['id']} {'has an unread message' if new else state}"
    managers = {p["id"]: p.get("manager") or {} for p in _projects(view)}
    for pid, decisions in found.get("managers", {}).items():
        kinds = {d["decision"] for d in decisions}
        waiting = (kinds == {"pending_approval", "update"} and managers[pid].get("observed_state") == "needs_input"
                   or kinds == {"restart_wait", "update"} and managers[pid].get("observed_state") == "missing")
        if not waiting and any(d.get("observed_state") != "running" for d in decisions):
            out[f"{pid} {json.dumps(decisions, sort_keys=True)}"] = f"{manager_handle({'id': pid})} {', '.join(sorted(kinds - {'update'})) or 'stopped'}"
    for e in found.get("chat", {}).get("entries", []):
        out[f"chat {e['id']}"] = f"chat {e['id']}"
    for w in found.get("waits", []):
        out[f"wait {w['worker_id']} {w['kind']} {w['since']}"] = f"{w['worker_id']} waits for its manager"
    full = len(_running_workers(view)) >= max_workers
    for q in found.get("queued", []):
        if "project" in q or not (full or q.get("cwd_busy") or not q.get("serial", {}).get("ready", True)):
            ident = q.get("project") or q["id"]
            out[f"start {ident}"] = f"{ident} can start"
    return out


def attention_message(standing, memo, now, grace):
    """The `attention:` message for the keys of attention() that are due, or None. A key is due once it stood for grace
    seconds, and again an hour later, then after twice the time each: the turn it started may have failed too."""
    seen = memo.setdefault("attention", {})
    for key in set(seen) - set(standing):
        del seen[key]
    due = []
    for key, label in standing.items():
        at, gap = seen.setdefault(key, (now + grace, 3600))
        if now >= at:
            seen[key] = (now + gap, gap * 2)
            due.append(label)
    return "attention: " + ", ".join(dict.fromkeys(due)) if due else None


def _latest_ref(path):
    """message_ref of last_assistant_message, from the end of the transcript when it is there: a transcript grows to
    many megabytes, and every turn reads one per idle session."""
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        for start in sorted({max(0, size - 1_000_000), 0}, reverse=True):
            f.seek(start)
            lines = f.read().decode("utf-8", "replace").split("\n")
            found = last_assistant_message(lines[1:] if start else lines)
            if found:
                return found["message_ref"]
    return None


def _ref_reader(state, cache=None):
    """read_ref of turn_start. cache keeps the answer for each transcript until the file changes."""
    cache = {} if cache is None else cache

    def read_ref(ident):
        _, session, cwd, _ = _herdr_target(state, ident)
        try:
            path = _transcript_path(cwd or "", session.get("session_id"))
            stat = path.stat()
            stamp = (str(path), stat.st_mtime_ns, stat.st_size)
            if cache.get(ident, (None,))[0] != stamp:
                cache[ident] = (stamp, _latest_ref(path))
            return cache[ident][1]
        except (StateError, OSError):
            return None
    return read_ref


def cmd_turn_start(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    sup = os.path.dirname(os.path.abspath(args.state))
    prefix = dir_name_prefix(sup)
    warnings, terminals = [], None
    try:
        for handle in {h for h, _ in _herdr_sessions(state)} & set(args.wait):
            _run_hc(["hc", "wait", prefix + handle, "--timeout", "60"])
        terminals = own_terminals(_hc_json(_run_hc, ["hc", "ls", "--all", "--json"]).get("terminals", []), prefix)
    except (StateError, OSError, ValueError) as e:
        warnings.append(f"the sessions could not be listed: {e}")
    vault, texts, uids = _vault_index(args.state)
    view = join_view(state, _notes_by_uid(texts, uids))

    out = turn_start(view, notes_scan(state, texts, uids, vault), _pending_chat(args.state), terminals, _ref_reader(state), _now(), prefix,
                     _managers_resumed_at(args.state))
    extracted = Path(vault_locations(sup)[0], os.path.dirname(PLUGIN_DATA), "skill/scripts/state_tool.py")
    if extracted.is_file() and extracted.read_bytes() != Path(__file__).read_bytes():
        warnings.append(f"the installed state_tool.py differs from the extracted skill ({extracted}): do step 5 of the Capability check")
    if warnings:
        out["warnings"] = out.get("warnings", []) + warnings
    print(json.dumps(out, ensure_ascii=False))
    return 0


# The fixed facts of references/observer-brief.md: {purpose: its target fields}. A value starting with `[` is a list.
OBSERVE_TARGETS = {
    "kind": ("dirs",), "locate": ("clone_root", "names", "owner"), "base": ("repo", "branch"),
    "verify-git": ("worktree", "branch", "base_branch", "pr", "expected_sha"), "verify-files": ("cwd", "files"),
    "repo-side": ("repo", "branch", "base_branch", "pr"), "pr-state": ("repo", "branch"),
    "verify-remote": ("repo", "branch", "base_branch"), "git-identity": ("repo",),
}
OBSERVE_OPTIONAL = {("locate", "owner"), ("base", "branch"), ("verify-git", "base_branch"), ("verify-git", "pr"),
                    ("verify-git", "expected_sha"), ("repo-side", "base_branch"), ("repo-side", "pr")}
OBSERVE_LISTS = ("dirs", "names", "files")
OBSERVE_PATHS = ("dirs", "files", "clone_root", "repo", "worktree", "cwd")
OBSERVE_ID_RE = re.compile(r"^[Tw]-\d+$")
ORIGIN_RE = re.compile(r"^(?:(?:https?|ssh|git)://(?:[^@/]+@)?[^/]+/|(?:[^@/:]+@)?[^/:]+:)([^/]+)/([^/]+?)(?:\.git)?/?$")


def _run_observe(argv, cwd=None):
    # C.UTF-8 keeps the messages of git and gh in English (pr-state reads one); nothing may prompt or lock the worktree.
    env = dict(os.environ, LC_ALL="C.UTF-8", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GH_PROMPT_DISABLED="1")
    return subprocess.run(argv, capture_output=True, text=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL, timeout=60)


def observe_target(purpose, pairs):
    """The target dict of a purpose from its `name=value` arguments; raises StateError on anything the purpose cannot use."""
    target = {name: [] if name in OBSERVE_LISTS else None for name in OBSERVE_TARGETS[purpose]}
    for pair in pairs:
        name, eq, value = pair.partition("=")
        if not eq or name not in target:
            raise StateError(f"--target {pair!r}: {purpose} takes {', '.join(f'{n}=...' for n in target)}")
        if name in OBSERVE_LISTS:
            try:
                value = json.loads(value)
            except ValueError:
                value = None
            if not (isinstance(value, list) and value and all(isinstance(v, str) and v for v in value)):
                raise StateError(f"--target {name} must be a JSON array of strings")
        target[name] = value or target[name]
    for name, value in target.items():
        if not value and (purpose, name) not in OBSERVE_OPTIONAL:
            raise StateError(f"{purpose} needs --target {name}=...")
        for v in value if isinstance(value, list) else [value] if value else []:
            # A leading dash would be read as an option of git or gh.
            if v.startswith("-") or name in OBSERVE_PATHS and not os.path.isabs(v):
                raise StateError(f"--target {name}: {v!r} must {'be an absolute path' if name in OBSERVE_PATHS else 'not start with a dash'}")
            if name in ("names", "owner") and not CLONE_PART_RE.match(v):
                raise StateError(f"--target {name}: {v!r} is not a repository or owner name")
    return target


def observe_facts(purpose, target, runner):
    """(facts, errors) of one purpose, from its fixed read-only commands. A command that fails gives null and an error."""
    errors = []

    def run(argv, quiet=False, cwd=None):
        """stdout, or None when the command failed. quiet: the failure is a fact of the purpose, not an error."""
        try:
            proc = runner(argv, cwd=cwd)
        except (OSError, subprocess.SubprocessError) as e:
            errors.append(f"{' '.join(argv)}: {e}")
            return None
        if proc.returncode != 0:
            if not quiet:
                errors.append(f"{' '.join(argv)} exited with {proc.returncode}: {proc.stderr.strip()}")
            return None
        return proc.stdout.strip()

    def gh_json(argv):
        out = run(argv)
        return json.loads(out) if out else None

    repo = target.get("worktree") or target.get("repo")
    git = lambda *args, **kw: run(["git", "-C", repo, *args], **kw)
    branch, base, pr = target.get("branch"), target.get("base_branch"), target.get("pr")

    def branch_head():
        return git("rev-parse", "--verify", f"refs/heads/{branch}", quiet=True) if branch else None

    def commit_count(tip):
        out = git("rev-list", "--count", *([f"{base}..{tip}"] if base else [tip, "--not", "--remotes"]))
        return {"commit_count": int(out) if out else None, "commit_count_basis": "base" if base else "not-remotes"}

    def remote():
        """(sha of the branch on origin, <owner>/<repo>); a repository without an origin has neither, which is no error."""
        url = git("remote", "get-url", "origin", quiet=True)
        if not url:
            return None, None
        out, m = git("ls-remote", "origin", f"refs/heads/{branch}"), ORIGIN_RE.match(url)
        if not m:
            errors.append(f"origin {url} names no <owner>/<repo>")
        return out.split()[0] if out else None, f"{m.group(1)}/{m.group(2)}" if m else None

    def web_url(name):
        return run(["gh", "repo", "view", name, "--json", "url", "-q", ".url"]) if name else None

    pr_fields = ["--json", "url,headRefOid,state"]
    if purpose == "kind":
        found = []
        for d in target["dirs"]:
            exists = os.path.lexists(d)
            root = run(["git", "-C", d, "rev-parse", "--show-toplevel"], quiet=True) if exists else None
            has_jj = exists and any((p / ".jj").is_dir() for p in (Path(d), *Path(d).parents))
            kind = ("git" if root else "jj-only" if has_jj else "non-git") if exists else None
            found.append({"cwd": d, "exists": exists, "kind": kind, "repo_root": root, "has_jj": has_jj})
        return {"targets": found}, errors
    if purpose == "locate":
        root, owner = Path(target["clone_root"]), target["owner"]
        names = [{"name": n, "local": [str(p) for p in sorted(root.glob(f"*/*/{n}"))],
                  "remote": gh_json(["gh", "repo", "view", f"{owner}/{n}" if owner else n, "--json", "url,sshUrl"])}
                 for n in target["names"]]
        return {"git_protocol": run(["gh", "config", "get", "git_protocol"]) or None, "names": names}, errors
    if purpose == "base":
        return {"base_branch": git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", quiet=True),
                "branch_head": branch_head()}, errors
    if purpose == "verify-git":
        status, (sha, name) = git("status", "--porcelain"), remote()
        facts = {"porcelain_empty": None if status is None else not status, "head": git("rev-parse", "HEAD"),
                 "expected_sha": target["expected_sha"], **commit_count("HEAD"), "remote_sha": sha}
        return {**facts, "pr": gh_json(["gh", "pr", "view", pr, *pr_fields]) if pr else None, "web_url": web_url(name)}, errors
    if purpose == "verify-files":
        return {"files_exist": {f: os.path.lexists(f) for f in target["files"]}}, errors
    if purpose == "repo-side":
        head, (sha, name) = branch_head(), remote()
        facts = {"branch_exists": head is not None, "branch_head": head,
                 **(commit_count(branch) if head else {"commit_count": None, "commit_count_basis": None}), "remote_sha": sha}
        if pr:
            found = gh_json(["gh", "pr", "view", pr, *pr_fields])
        else:
            found = gh_json(["gh", "pr", "list", "--repo", name, "--head", branch, "--state", "all", *pr_fields, "--limit", "1"]) if name else None
            found = found[0] if found else None
        return {**facts, "pr": found, "web_url": web_url(name)}, errors
    if purpose == "pr-state":
        out = run(["gh", "pr", "view", branch, "--json", "state,url,headRefName"], cwd=repo)
        found = json.loads(out) if out else {}
        # Only this message means that there is no PR: any other failure must not look like one.
        none = not found and any("no pull requests found" in e for e in errors)
        if none:
            errors.pop()
        return {"ok": bool(found) or none, "state": found.get("state"), "url": found.get("url"),
                "head_ref_name": found.get("headRefName")}, errors
    if purpose == "verify-remote":
        sha, name = remote()
        facts = {"remote_sha": sha, "ahead_by": None, "files": None}
        if name and sha:
            found = gh_json(["gh", "api", f"repos/{name}/compare/{base.removeprefix('origin/')}...{branch}"]) or {}
            facts.update(ahead_by=found.get("ahead_by"), files=[f["filename"] for f in found["files"]] if "files" in found else None)
        return facts, errors
    return {"name": git("config", "user.name") or None, "email": git("config", "user.email") or None}, errors


def cmd_observe(args, runner=None):
    """Run the fixed read-only commands of one purpose; write the result file and print it."""
    if not OBSERVE_ID_RE.match(args.id):
        raise StateError(f"--id {args.id!r} must be a worker or task id")
    _require_v3(_read_json(args.state), args.state)
    target = observe_target(args.purpose, args.target)
    facts, errors = observe_facts(args.purpose, target, runner or _run_observe)
    result = {"purpose": args.purpose, **({} if args.purpose == "kind" else {"target": target}), **facts,
              "observed_at": _now(), "errors": errors}
    folder = Path(os.path.dirname(os.path.abspath(args.state))) / ".supervisor" / "observations"
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, ensure_ascii=False)
    _write_atomic(folder / f"{args.purpose}-{args.id}.json", text + "\n")
    print(text)
    return 0


WORKTREE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")


def _git_run(argv):
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        raise StateError(f"{' '.join(argv)} exited with {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def cmd_prepare_worktree(args):
    # Besides prepare-dir, the only write outside the supervisor directory: a worktree under worktree_root.
    roots, sup = _locations_for(args.claude_md)
    root = roots["worktree_root"][0]
    repo = _git_output(["git", "-C", _real(args.repo), "rev-parse", "--show-toplevel"])
    if repo is None:
        raise StateError(f"--repo {args.repo} is not a git repository")
    if _git_output(["git", "check-ref-format", "--branch", args.branch]) is None:
        raise StateError(f"--branch {args.branch!r} is not a valid branch name")
    slug = args.slug or args.branch.rsplit("/", 1)[-1]
    if not WORKTREE_SLUG_RE.match(slug):
        raise StateError(f"slug {slug!r} must be letters, digits, '.', '_' or '-', up to 60 characters")
    dest = os.path.join(root, os.path.basename(repo), slug)
    _check_dest(dest, root, sup)
    common = _real(_git_run(["git", "-C", repo, "rev-parse", "--path-format=absolute", "--git-common-dir"]))
    if os.path.exists(dest):
        dest_common = _git_output(["git", "-C", dest, "rev-parse", "--path-format=absolute", "--git-common-dir"])
        branch = _git_output(["git", "-C", dest, "symbolic-ref", "--short", "HEAD"])
        if dest_common is None or _real(dest_common) != common or branch != args.branch:
            raise StateError(f"{dest} exists and is not a worktree of {repo} on {args.branch}")
        status = "exists"
    else:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        _git_run(["git", "-C", repo, "worktree", "add", "-b", args.branch, dest, args.base])
        status = "created"
    head = _git_run(["git", "-C", dest, "rev-parse", "HEAD"])
    trusted, untrusted = _mise_trust(dest)
    print(json.dumps({"status": status, "path": dest, "repo": repo, "branch": args.branch, "base": args.base, "head": head,
                      "mise_trusted": trusted, "mise_untrusted": untrusted}))
    return 0


# Config files at a worktree's root that mise refuses until trusted (its trust is per path, so every new worktree
# needs it again, for example for a .mise.local.toml copied from the main clone by a post-checkout hook).
MISE_CONFIG_NAMES = (".mise.local.toml", "mise.local.toml", ".mise.toml", "mise.toml", ".config/mise.toml",
                     ".config/mise/config.toml", ".mise/config.toml")


def _mise_trust(dest):
    """Trust the mise config files at the worktree root only (not its parents). Returns (trusted, untrusted) paths."""
    found = [os.path.join(dest, n) for n in MISE_CONFIG_NAMES if os.path.isfile(os.path.join(dest, n))]
    mise = shutil.which("mise")
    if not found or mise is None:
        if found:
            print("warning: mise is not on PATH; could not trust " + ", ".join(found), file=sys.stderr)
        return [], found
    trusted, untrusted = [], []
    for path in found:
        proc = subprocess.run([mise, "trust", "--quiet", path], capture_output=True, text=True)
        if proc.returncode == 0:
            trusted.append(path)
        else:
            untrusted.append(path)
            print(f"warning: mise trust {path} exited with {proc.returncode}: {proc.stderr.strip()}", file=sys.stderr)
    return trusted, untrusted


def cmd_remove_worktree(args):
    roots, _ = _locations_for(args.claude_md)
    root = roots["worktree_root"][0]
    path = _real(args.path)
    if not _under(path, root) or path == root:
        raise StateError(f"{path} is not under worktree_root {root}")
    top = _git_output(["git", "-C", path, "rev-parse", "--show-toplevel"])
    if top is None or _real(top) != path:
        raise StateError(f"{path} is not the top of a git worktree")
    if _git_run(["git", "-C", path, "status", "--porcelain"]):
        raise StateError(f"{path} has uncommitted changes; leave it for the user")
    branch = _git_output(["git", "-C", path, "symbolic-ref", "--short", "HEAD"])
    common = _git_run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"])
    _git_run(["git", "-C", os.path.dirname(common), "worktree", "remove", path])
    print(json.dumps({"status": "removed", "path": path, "branch": branch}))
    return 0


def _prepare_project_dir(name, root, sup):
    if not PROJECT_NAME_RE.match(name):
        raise StateError(f"--project {name!r} must match P-<number>-<slug> (lowercase letters, digits and '-', up to 40 characters)")
    dest = os.path.join(root, name)
    _check_dest(dest, root, sup)
    settings_path = Path(dest) / ".claude" / "settings.json"
    settings = _read_settings(settings_path, ("PreToolUse",), "prepare-dir")
    existed = os.path.isdir(dest)
    os.makedirs(dest, exist_ok=True)
    print(f"{'exists' if existed else 'created'}: {dest}")
    script = Path(sup) / ".supervisor" / Path(__file__).name
    wanted = (("PreToolUse", GUARD_MATCHER, guard_hook_command(script, dest, "manager")),)
    print(f"{_install_hooks(settings_path, settings, wanted)}: {settings_path}")
    return 0


def _read_text_arg(path):
    return Path(path).read_text(encoding="utf-8") if path != "-" else sys.stdin.read()


def cmd_parse_project_report(args):
    result = parse_project_report(_read_text_arg(args.file), args.expect_project)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


def cmd_plan_actions(args):
    result = parse_project_report(_read_text_arg(args.file), args.project)
    if not result["ok"]:
        raise StateError(result["error"])
    view = _load_view(args.state)
    project_uid = (_project(view, args.project) or {}).get("uid")
    titles = proposal_titles(_vault_index(args.state)[1], project_uid) if project_uid else ()
    print(json.dumps(plan_actions(view, args.project, result["report"], args.running, titles), ensure_ascii=False))
    return 0


def cmd_roster(args):
    print(roster(_load_view(args.state), args.project, dir_name_prefix(os.path.dirname(os.path.abspath(args.state)))), end="")
    return 0


def cmd_waits(args):
    print(json.dumps(waits(_load_view(args.state), args.now or _now(), args.hub_minutes, args.review_minutes,
                           resumed_at=_managers_resumed_at(args.state)), ensure_ascii=False))
    return 0


def cmd_vanished_managers(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    data = _read_json(args.from_file) if args.from_file else _hc_json(_run_hc, ["hc", "ls", "--all", "--json"])
    terminals = own_terminals(data.get("terminals", []), dir_name_prefix(os.path.dirname(os.path.abspath(args.state))))
    for handle in vanished_managers(state, terminals):
        print(handle)
    return 0


def cmd_manager_reconcile(args):
    view = _load_view(args.state)
    project = _project(view, args.project)
    data = _read_json(args.from_file) if args.from_file else _hc_json(_run_hc, ["hc", "ls", "--all", "--json"])
    workers = {w.get("handle") for w in view.get("workers", []) if w.get("runtime") == "herdr"}
    terminals = own_terminals(data.get("terminals", []), dir_name_prefix(os.path.dirname(os.path.abspath(args.state))))
    rows = manager_rows_from_hc(project["manager"], manager_handle(project), terminals, workers)
    ref = args.last_message_ref or _ref_reader(view)(manager_handle(project))
    events = {"last_message_ref": ref, "pending_approval": any(r.get("blocked") for r in rows)}
    print(json.dumps(manager_reconcile(project["manager"], rows, events, _now(), _held(project)), ensure_ascii=False))
    return 0


def _require_v3(state, path):
    if not isinstance(state, dict) or state.get("schema_version") != SCHEMA_VERSION:
        raise StateError(f"{path} is not a schema_version {SCHEMA_VERSION} state")


def _ua_summary(ua):
    return {k: ua[k] for k in ("id", "kind", "assignee", "detector", "answer_required", "done", "description", "body", "answer",
                               "done_marked", "thread", "rule", "url")}


def _ua_brief(ua):
    """An open action whole, a done one as its id, kind, and description: a long-running note has many done ones, and
    what is printed stays in the reader's context."""
    return _ua_summary(ua) if ua_open(ua) else {"id": ua["id"], "kind": ua["kind"], "description": ua["description"], "done": True}


def _scan_ctx(kind, item, view_item, workers, live, duplicate, items):
    uas = (view_item or {}).get("user_actions") or []
    # done/user confirms a task whose only open item is the completion ask, or, with nothing open,
    # whose workers are done (the user checked the last @user subtask): anything else open is cancelled (row 15).
    rest = dict(view_item or {}, user_actions=[], subtasks=[])
    settled = (kind == "task" and not any(not st["done"] for st in (view_item or {}).get("subtasks", []))
               and (bool(uas) or derive_status(rest, {w["id"]: w for w in workers}) == "done"))
    if kind == "project":
        active = _occupies(item.get("manager") or {})
    else:
        active = any(_occupies(w) for w in workers if w.get("task_id") == item.get("id"))
    ctx = {"tracked": True, "live": live, "kind": kind, "active": active, "duplicate": duplicate,
           "hold": (item.get("user_hold") or {}).get("reason"), "open_ua": bool((view_item or {}).get("user_actions")),
           "confirmable": settled and all(ua.get("detector") == "task_done" for ua in uas),
           "done_proposed": bool(item.get("done_proposed"))}
    needs = artifact_needs(view_item, workers, items) if live and kind == "task" and view_item else []
    return dict(ctx, artifacts_ok=not needs), needs


def _proposed_uid(path, taken):
    st_ = os.stat(path)
    return _free_uid(datetime.fromtimestamp(getattr(st_, "st_birthtime", st_.st_mtime)), taken)


def _recently_changed(path):
    try:
        return time.time() - os.stat(path).st_mtime < PROJECT_EDIT_SETTLE
    except OSError:
        return False


def notes_scan(state, texts, uids, vault=None):
    """Events for the notes the user changed (3.4 (2)), without writing anything."""
    view = join_view(state, _notes_by_uid(texts, uids))
    pending = _pending_entries(state, texts, uids)
    view_items = {(k, i["id"]): i for k in ("tasks", "projects", "history") for i in view.get(k, [])}
    tracked = {}
    for key, kind, live in (("tasks", "task", True), ("projects", "project", True), ("history", "task", False)):
        for item in state.get(key, []):
            if item.get("uid") and item["uid"] not in tracked:
                tracked[item["uid"]] = (key, kind, item, live)
    events, warnings = [], []
    warned = (state.get("supervisor") or {}).get("note_warnings") or {}
    for uid, (key, kind, item, live) in tracked.items():
        rels = uids.get(uid, [])
        if not rels:
            if live and not (uid in pending and _creates_note(pending[uid])):
                warnings.append(f"{item.get('id')}: note {uid} ({item.get('note')}) not found")
            continue
        text = texts[rels[0]]
        cur = note_values(text)
        seen = (pending[uid].get("before") if uid in pending else item.get("note_seen")) or cur
        body = parse_sections(parse_frontmatter(text)[1])
        rows = parse_artifacts(body.get(ART_SECTION, ""))[0]
        ctx, needs = _scan_ctx(kind, item, view_items.get((key, item["id"])), view["workers"], live, len(rels) > 1, rows)
        result = user_transition(seen, cur, ctx)
        uas = parse_user_actions(body.get(UA_SECTION, ""))
        if result["event"] == "none" and any(ua_open(u) and u["done_marked"] and u["id"] for u in uas):
            # The user checked 完了にする: the item is acked now, whoever the assignee is (row 25).
            result = dict(result, event="ua_done", row=25)
        elif (result["event"] == "none" and kind == "task" and live and not ctx["hold"] and _pair(cur) in (("in progress", "agent"), EXTERNAL_PAIR)
              and any(u["id"] is None and u["kind"] == "req" and ua_open(u) for u in uas)):
            # A request written while the task runs is read without a pause once the user has left it for a while (row 27).
            if vault and _recently_changed(os.path.join(vault, rels[0])):
                continue
            result = dict(result, event="request", row=27)
        # A change that needs nothing (an answer or checkbox edit, a paused note moved between user values) is not
        # printed; it is acked with the next event of the note. AC-12: nothing happens while the assignee is user.
        if result["event"] == "none" and not result["clear_invalid"]:
            continue
        if result["event"] == "project_edit" and vault and _recently_changed(os.path.join(vault, rels[0])):
            continue
        hold = item.get("user_hold") or {}
        if result["event"] == "invalid" and hold.get("reason") == "invalid" and (hold.get("status"), hold.get("assignee")) == _pair(cur):
            continue
        warning = None
        if result["event"] == "invalid" and not live:
            # A stub has no user_hold (plan #19): its warning is recorded in note_warnings like an untracked note's.
            warning = _text_sha(json.dumps(_pair(cur), ensure_ascii=False))
            if warned.get(uid) == warning:
                continue
        event = dict(result, uid=uid, path=rels[0], id=item.get("id"), kind=kind, live=live, seen=seen, cur=cur,
                     actions=[_ua_brief(u) for u in uas])
        if kind == "task":
            event["subtasks"] = parse_subtasks(body.get(ST_SECTION, ""))
        if result["event"] == "wait":
            event["waiting_for"] = parse_frontmatter(text)[0].get("waiting_for")
        if result["event"] == "project_edit":
            event["sections"] = doc_changes(seen, cur)
        if needs:
            event["needs"] = needs
        if warning:
            event["warning_key"], event["warning_sha"] = uid, warning
        events.append(event)
    taken = set(uids) | set(tracked)
    for rel, text in texts.items():
        props, body_text, _ = parse_frontmatter(text)
        uid = props.get("uid") if isinstance(props.get("uid"), str) and props.get("uid") else None
        kind = note_kind(props)
        if kind is None:
            continue
        if uid in tracked:
            continue
        cur = note_values(text)
        if uid and _former_note(props, body_text):
            event = _former_follow_up(uid, rel, kind, props, body_text, cur)
            if event:
                events.append(event)
            continue
        result = user_transition(None, cur, {"tracked": False})
        if result["event"] == "none":
            continue
        event = dict(result, uid=uid, path=rel, kind=kind, cur=cur)
        if result["event"] == "invalid":
            sha = _text_sha(json.dumps(_pair(cur), ensure_ascii=False))
            if warned.get(uid or rel) == sha:
                continue
            event["warning_key"], event["warning_sha"] = uid or rel, sha
        sections = parse_sections(body_text)
        event.update(title=props.get("title"), request=sections.get("概要", "").strip(),
                     lang=note_lang(sections.get("概要", "")),
                     parent=props.get("parent"), project_id=parent_project_id(state, props.get("parent")),
                     proposed_by=props.get("proposed_by"), follows=props.get("follows"),
                     actions=[_ua_brief(u) for u in parse_user_actions(sections.get(UA_SECTION, ""))])
        if kind == "task":
            event["subtasks"] = parse_subtasks(sections.get(ST_SECTION, ""))
        if uid is None and vault:
            event["proposed_uid"] = _proposed_uid(os.path.join(vault, rel), taken)
            taken.add(event["proposed_uid"])
        events.append(event)
    return {"events": events, "warnings": warnings}


FORMER_MARK_RE = re.compile(r"\^(?:sv-log-[\w-]+|sv-art-\d+)[ \t]*$|<!--[ \t]*sv(?:-art)? ", re.M)


def _former_note(props, body):
    """A note state_tool wrote for a task that no longer is in state (its stub left the history window)."""
    return bool(props.get("completed_at")) or bool(FORMER_MARK_RE.search(body))


def _former_follow_up(uid, rel, kind, props, body, cur):
    """done/archived or anything but backlog/agent: no event. backlog/agent: a reopen (#16) without a stub, carrying
    the actions (unnumbered `### @agent` requests have id None) and the highest artifact number, so the new T-id keeps
    the uid and starts its own rows."""
    if _pair(cur) != ("backlog", "agent"):
        return None
    sections = parse_sections(body)
    uas = parse_user_actions(sections.get(UA_SECTION, ""))
    rows = parse_artifacts(sections.get(ART_SECTION, ""))[0]
    return {"event": "reopen", "row": 16, "ack": cur, "clear_invalid": False, "uid": uid, "path": rel, "kind": kind,
            "live": False, "former": True, "cur": cur, "title": props.get("title"),
            "request": _request_text(sections.get("概要")), "last_artifact_number": max([r["n"] for r in rows] + [0]),
            "actions": [_ua_brief(u) for u in uas], "subtasks": parse_subtasks(sections.get(ST_SECTION, ""))}


def cmd_notes_scan(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    vault, texts, uids = _vault_index(args.state)
    print(json.dumps(notes_scan(state, texts, uids, vault), ensure_ascii=False))
    return 0


def _notes_signature(scan):
    return sorted(json.dumps([e.get("uid"), e.get("event"), e.get("ack")], sort_keys=True) for e in scan.get("events", []))


def watch_messages(scan, terminals, notify_address, memo):
    """Messages for the supervisor from one watch tick. memo carries what was already sent between ticks.

    Notes: one message that names the notes with an event that the last tick did not have. Sessions: one message per
    newly blocked or finished herdr terminal whose parent is not the current supervisor terminal (hc tells its own
    children's parent).
    """
    messages = []
    sig = _notes_signature(scan)
    new = set(sig) - set(memo.get("notes") or [])
    if new:
        messages.append("notes: " + " ".join(sorted({uid for uid, *_ in map(json.loads, new) if uid})))
    memo["notes"] = sig
    forwarded = memo.setdefault("sessions", {})
    for t in terminals:
        name = t.get("name") or ""
        if not re.match(r"^(w-\d+|p-\d+)$", name):
            continue
        status = t.get("status")
        word = status.get("state") if isinstance(status, dict) else status
        change = "finished" if t.get("state") == "finished" else ("blocked" if word == "blocked" else None)
        key = f"{t.get('address')}:{change}"
        if change is None:
            forwarded.pop(name, None)
            continue
        if forwarded.get(name) == key:
            continue
        forwarded[name] = key
        if t.get("parent") != notify_address:
            messages.append(f"worker: {name} {change} (hc read {t.get('address')})")
    return messages


def _pr_from_graphql(node):
    """One PullRequest node of PR_FRAGMENT with the field names of `gh pr view --json`, plus `comments`: [{kind, id, at,
    user: {login, type}, body}] by publication time. A review not submitted yet is the user's own draft: left out."""
    rollup = ((node["commits"]["nodes"] or [{"commit": {}}])[0]["commit"].get("statusCheckRollup") or {}).get("contexts") or {}
    checks = [dict(c, startedAt=c.get("startedAt") or c.get("createdAt")) for c in rollup.get("nodes") or []]

    def comment(kind, c, at, author):
        author = author or {}
        return {"kind": kind, "id": int(c["fullDatabaseId"]), "at": at, "body": c.get("body"),
                "user": {"login": author.get("login"), "type": author.get("__typename")}}

    comments = [comment("issue", c, c["publishedAt"], c["author"]) for c in node["comments"]["nodes"]]
    for r in node["reviews"]["nodes"]:
        if r["submittedAt"]:
            comments.append(comment("review", r, r["submittedAt"], r["author"]))
            # ponytail: first 100 comments of one review; page through when a review outgrows that.
            comments += [comment("inline", c, r["submittedAt"], r["author"]) for c in r["comments"]["nodes"]]
    return dict(node, statusCheckRollup=checks, more_checks=bool((rollup.get("pageInfo") or {}).get("hasNextPage")),
                comments=sorted(comments, key=lambda c: (c["at"], PR_COMMENT_KINDS.index(c["kind"]), c["id"])))


def fetch_prs(runner, urls):
    """{url: PR as of _pr_from_graphql, with viewer: the login of the gh user} of the PRs, read with one GraphQL request per
    PR_BATCH PRs of a host. A PR that cannot be read is left out with a warning."""
    prs, by_host = {}, {}
    for url in dict.fromkeys(urls):
        by_host.setdefault(url.split("/")[2], []).append(url)
    for host, group in by_host.items():
        for start in range(0, len(group), PR_BATCH):
            chunk = group[start:start + PR_BATCH]
            fields = "\n".join(f"p{i}: resource(url: {json.dumps(url.rstrip('/'))}) {{ ...pr }}" for i, url in enumerate(chunk))
            proc = runner(["gh", "api", "graphql", "--hostname", host, "-f",
                           f"query=query {{ viewer {{ login }}\n{fields}\n}}\n{PR_FRAGMENT}"])
            try:
                data = json.loads(proc.stdout or "{}").get("data") or {}
            except ValueError:
                data = {}
            # gh exits 1 when any PR has an error, and still prints the others.
            error = (proc.stderr or "").strip() or "not found"
            if not data:
                print(f"warning: gh api graphql ({len(chunk)} PRs of {host}): {error}", file=sys.stderr)
                continue
            for i, url in enumerate(chunk):
                if not data.get(f"p{i}"):
                    print(f"warning: {url}: {error}", file=sys.stderr)
                    continue
                try:
                    pr = dict(_pr_from_graphql(data[f"p{i}"]), viewer=data["viewer"]["login"])
                    if pr["more_checks"]:
                        more = runner(["gh", "pr", "view", url, "--json", "statusCheckRollup"])
                        if more.returncode != 0:
                            raise ValueError(f"gh pr view: {(more.stderr or more.stdout).strip()}")
                        pr["statusCheckRollup"] = json.loads(more.stdout)["statusCheckRollup"]
                except (KeyError, TypeError, AttributeError, ValueError) as e:
                    # GitHub may answer null for almost any field; one such PR must not stop the others or sv-watch.
                    print(f"warning: {url}: unreadable answer: {e!r}", file=sys.stderr)
                    continue
                prs[url] = pr
    return prs


def classify_pr_comment(comment, login, can_write):
    """own, others, or None (left out) for one comment of fetch_prs. The worker posts with the user's gh auth, so a body
    starting with the worker mark is a worker's reply, not the user's comment. A marked comment of another person is the
    reply of that person's worker: answering it would let two workers answer each other without end."""
    body, name = (comment.get("body") or "").strip(), comment["user"].get("login") or ""
    if not body or body.startswith(WORKER_MARK) or comment["user"].get("type") == "Bot" or name.endswith("[bot]"):
        return None
    if name == login:
        return "own"
    return "others" if name and can_write(name) else None


def pr_comment_message(task_id, url, comments, seen, login, can_write):
    """(message or None, new seen) for one PR. seen is the publication time of the last comment handed over (ids
    do not work: a review comment gets its id when it is drafted, possibly before comments published earlier); the new
    seen covers the left-out comments too."""
    if isinstance(seen, dict):
        raise StateError("pr_comments_seen holds comment ids, a form removed after version 0.3.0; "
                         "set it to the time of the last handled comment")
    new = [c for c in comments if c["at"] > (seen or "")]
    if not new:
        return None, seen
    groups = {"own": [], "others": []}
    for c in new:
        who = classify_pr_comment(c, login, can_write)
        if who:
            groups[who].append(f"{c['kind']}:{c['id']}")
    new_seen = max(c["at"] for c in new)
    if not groups["own"] and not groups["others"]:
        return None, new_seen
    fmt = lambda items: ",".join(items) or "-"
    return f"pr-comments: {task_id} {url} own={fmt(groups['own'])} others={fmt(groups['others'])} seen={new_seen}", new_seen


def _can_write(runner, url, name, perms):
    """Whether name has write access to the repository of the PR. A failure that is not an answer (rate limit, network)
    raises, so that the comment is judged again at the next poll instead of being left out for good."""
    host, owner, repo = url.split("/")[2:5]
    path = f"repos/{owner}/{repo}/collaborators/{name}/permission"
    if (host, path) not in perms:
        proc = runner(["gh", "api", "--hostname", host, path, "--jq", ".permission"])
        error = (proc.stderr or proc.stdout).strip()
        refused = "HTTP 404" in error or "HTTP 403" in error and "rate limit" not in error.lower()
        if proc.returncode != 0 and not refused:
            raise StateError(f"gh api {path}: {error}")
        perms[host, path] = proc.stdout.strip() if proc.returncode == 0 else "none"
    return perms[host, path] in ("admin", "maintain", "write")


def pr_comment_poll(state, notes, prs, runner, memo):
    """`pr-comments:` messages for sv about the new comments on the open PRs of prs (fetch_prs) that the user opened, for
    the first task not on hold when several name the PR, unless its pr_comment_watch is false (references/
    queues-batches-prs.md 6.17). memo keeps the write permissions and what was already sent, so a comment is sent once
    until sv records it in pr_comments_seen."""
    perms, sent = memo.setdefault("perms", {}), memo.setdefault("pr_seen", {})
    read, messages = set(), []
    for task, row in pr_status_rows(state, notes):
        url = row["url"]
        pr = prs.get(url)
        if pr is None or pr["state"] != "OPEN" or _pr_on_hold(task) or url in read:
            continue
        read.add(url)
        # A PR a cloud session opened may belong to a bot; its worker knows whether it is its own.
        author = pr.get("author") or {}
        if author.get("login") != pr["viewer"] and author.get("__typename") != "Bot" or task.get("pr_comment_watch") is False:
            continue
        seen, last = (task.get("pr_comments_seen") or {}).get(url), sent.get(url)
        if last and (seen is None or isinstance(seen, str) and last > seen):
            seen = last
        try:
            message, sent[url] = pr_comment_message(task["id"], url, pr["comments"], seen, pr["viewer"],
                                                    lambda name: _can_write(runner, url, name, perms))
        except StateError as e:
            print(f"warning: {url}: {e}", file=sys.stderr)
            continue
        if message:
            messages.append(message)
    return messages


def _pr_rows(text):
    """The pr rows of a note's `## 成果物` with a GitHub PR url."""
    items = parse_artifacts(parse_sections(parse_frontmatter(text)[1]).get(ART_SECTION, ""))[0]
    return [i for i in items if i["kind"] == "pr" and PR_URL_RE.match(i.get("url") or "")]


def pr_status_message(task_id, url, status, title=None):
    fields = " ".join(f"{k}={status[k]}" for k in PR_STATUS_FIELDS)
    tail = f" title={title}" if title else ""
    return f"pr-status: {task_id} {url} {fields} ready={'yes' if status['ready'] else 'no'}{tail}"


def parse_pr_status_message(text):
    """(task_id, url, status, title) of a `pr-status:` message of sv-watch; title is None when the message has none."""
    m = re.fullmatch(r"pr-status: (T-\d+) (\S+) state=(\w+) review=(\w+) ci=(\w+) ready=(yes|no)(?: title=(.+))?",
                     text.strip())
    if not m:
        raise StateError(f"not a pr-status message: {text!r}")
    status = dict(zip(PR_STATUS_FIELDS, m.group(3, 4, 5)), ready=m.group(6) == "yes")
    errors = _pr_status_errors(status, "pr")
    if errors:
        raise StateError(errors)
    return m.group(1), m.group(2), status, m.group(7)


def pr_ci_message(task, url, pr):
    """The `pr-ci:` message for one open PR (references/queues-batches-prs.md 6.19), or None. `failed` once no check run
    is still running (GitHub re-runs only a finished run), unless task.pr_ci already records that failure; `passed` when
    CI succeeds after a recorded failure. tries counts the earlier heads that failed since CI last passed; rerun=yes
    means that this head already failed before and its checks ran again."""
    checks, head = pr.get("statusCheckRollup") or [], pr.get("headRefOid")
    if (pr.get("state") or "").lower() != "open" or not head:
        return None
    if any(_check_pending(c) and not _is_status_context(c) for c in checks):
        return None
    rec = (task.get("pr_ci") or {}).get(url)
    failed = [c for c in checks if _check_failed(c)]
    if not failed:
        passed = rec and checks and not any(map(_check_pending, checks))
        return f"pr-ci: {task['id']} {url} passed" if passed else None
    at = max(c.get("completedAt") or c.get("startedAt") or "-" for c in failed)
    same_head = bool(rec) and rec["head"] == head
    if same_head and at <= rec["at"]:
        return None
    tries = 0 if not rec else rec["tries"] + (not same_head)
    return f"pr-ci: {task['id']} {url} failed head={head} at={at} tries={tries} rerun={'yes' if same_head else 'no'}"


def pr_conflict_message(task, url, pr):
    """The `pr-conflict:` message for one PR that conflicts with its base branch (references/queues-batches-prs.md
    6.19), or None when task.pr_conflict already records that head and base."""
    rec = {"head": pr.get("headRefOid"), "base": pr.get("baseRefName")}
    if not all(rec.values()) or (task.get("pr_conflict") or {}).get(url) == rec:
        return None
    return f"pr-conflict: {task['id']} {url} head={rec['head']} base={rec['base']}"


def _pr_on_hold(task):
    return bool(task.get("user_hold") or task.get("artifacts_quarantine") or task.get("cancel"))


def _pr_closed_actions(text, url):
    """The open user actions of a note that end when the PR url is merged or closed (follow-ups, close_on: pr_closed)."""
    actions = parse_user_actions(parse_sections(parse_frontmatter(text)[1]).get(UA_SECTION, ""))
    return [ua for ua in actions if ua_open(ua) and ua["id"] and ua["detector"] == "pr_closed" and ua["url"] == url]


def pr_status_rows(state, notes):
    """(task, pr row) for each pr row of the live tasks to read: a merged or closed row that has its title is read
    again only while an action waits for its end."""
    return [(task, row) for task in state.get("tasks", [])
            for text in [notes.get(task.get("uid"), "")] for row in _pr_rows(text)
            if not ((row.get("status") or {}).get("state") in ("merged", "closed") and row.get("title"))
            or _pr_closed_actions(text, row["url"])]


def pr_status_poll(state, notes, prs, memo, rules):
    """`pr-status:` messages for the pr rows of the live tasks whose status on GitHub differs from the row's or whose
    PR has ended while an action still waits for that, and
    `pr-conflict:` or `pr-ci:` messages for their merge conflicts and CI failures (of the first task not on hold when
    several name the PR), from prs (fetch_prs). memo keeps what was sent, so a status, a conflict, or a failure is sent
    once until sv records it. A PR whose CI only started again keeps its row, unless that changes ready (ADR 36)."""
    sent, messages = memo.setdefault("pr_status", {}), []
    problem_sent, problem_read = memo.setdefault("pr_problem", {}), set()
    for task, row in pr_status_rows(state, notes):
        url = row["url"]
        pr = prs.get(url)
        if pr is None:
            continue
        status = pr_status(pr, merge_ready_rule(rules, url))
        title = " ".join(str(pr.get("title") or "").split()) or row.get("title")
        # Keyed by the row's status too, so a row rewritten without its status (a replaced group) gets it again.
        due = status["state"] in ("merged", "closed") and bool(_pr_closed_actions(notes.get(task.get("uid"), ""), url))
        pair, key = [row.get("status"), row.get("title"), status, title, due], f"{task['id']} {url}"
        ci_started = status["ci"] == "pending" and title == row.get("title") and status == dict(row.get("status") or {}, ci="pending")
        if (due or (status, title) != (row.get("status"), row.get("title")) and not ci_started) and sent.get(key) != pair:
            sent[key] = pair
            messages.append(pr_status_message(task["id"], url, status, title))
        if _pr_on_hold(task) or url in problem_read:
            continue
        problem_read.add(url)
        # GitHub runs no pull_request workflow on a conflicting PR, so its CI is handled after the conflict.
        conflicting = status["state"] in ("open", "draft") and pr.get("mergeable") == "CONFLICTING"
        message = (pr_conflict_message if conflicting else pr_ci_message)(task, url, pr)
        if message and problem_sent.get(url) != message:
            messages.append(message)
        problem_sent[url] = message
    return messages


def pr_status_ops(task_id, text, url, status, now, title=None):
    """Note ops that record one `pr-status:` message on a task note: art_set of the url's rows, a summary of every pr
    row, the merge-ready user action (auto=pr_ready), added when every open PR of the task is ready and acked when
    that no longer holds, and the acks of the follow-ups that the end of the PR completes."""
    rows = _pr_rows(text)
    if not any(r["url"] == url for r in rows):
        raise StateError(f"{url} is not a pr row of {task_id}'s note")
    fields = dict({"status": status}, **({"title": title} if title else {}))
    ops = [{"op": "art_set", "n": r["n"], "fields": fields} for r in rows if r["url"] == url]
    for r in rows:
        if r["url"] == url:
            r["status"] = status
    live = [r for r in rows if (r.get("status") or {}).get("state") not in ("merged", "closed")]
    shown = [f"{_art_text(r).removeprefix('pr ')} {pr_status_text(r['status'])}" for r in rows if r.get("status")]
    ops.append({"op": "summary", "text": "PR: " + "、".join(shown)})
    sections = parse_sections(parse_frontmatter(text)[1])
    open_ready = [ua for ua in parse_user_actions(sections.get(UA_SECTION, ""))
                  if ua_open(ua) and ua.get("id") and ua.get("detector") == "pr_ready"]
    if live and all((r.get("status") or {}).get("ready") for r in live):
        if not open_ready:
            lang = note_lang(_request_text(sections.get("概要")))
            labels = ", ".join(_art_text(r).removeprefix("pr ") for r in live)
            ops.append({"op": "ua_add", "ua": {"kind": "auto", "detector": "pr_ready", "since": now,
                                               "description": PR_READY_ASK[lang].format(labels=labels)}})
    else:
        ops += [{"op": "ua_ack", "id": ua["id"]} for ua in open_ready]
    if status["state"] in ("merged", "closed"):
        ops += [{"op": "ua_ack", "id": ua["id"]} for ua in _pr_closed_actions(text, url)]
    return ops


def tab_renames(state, spaces, prefix=""):
    """(tab id, new name) for each Herdr tab that is still named after the herdr worker or manager in it, as Herdr names
    the tab when the user gives that terminal a pane: `w-NNNN <task title>` / `p-NNNN <project name>` (with the
    name_prefix). A tab the user named otherwise is left alone. spaces: `herdr-app ls` spaces."""
    purpose = {prefix + w.get("handle"): w.get("title") for w in state.get("workers", [])
               if w.get("runtime") == "herdr" and w.get("handle")}
    # A v2 state keeps the project name only in the manager's title `P-NNNN <name>` (the note holds the name).
    purpose.update({prefix + manager_handle(p): re.sub(r"^P-\d+\s+", "", p["manager"].get("title") or "")
                    for p in _projects(state) if (p.get("manager") or {}).get("runtime") == "herdr"})
    out = []
    for space in spaces:
        for tab in space.get("tabs", []):
            name = tab.get("name")
            if purpose.get(name) and any(t.get("name") == name for t in tab.get("terminals", [])):
                out.append((tab.get("id"), f"{name} {purpose[name]}"))
    return out


def rename_tabs(state, runner, prefix=""):
    """Rename the Herdr tabs of `tab_renames`. Without a Herdr window (`herdr-app ls` fails) there is nothing to do."""
    try:
        spaces = _hc_json(runner, ["herdr-app", "ls"]).get("spaces", [])
    except (StateError, OSError, ValueError):
        return []
    renames = tab_renames(state, spaces, prefix)
    for tab_id, name in renames:
        argv = ["herdr-app", "do", "tab.rename", json.dumps({"id": tab_id, "name": name}, ensure_ascii=False)]
        proc = runner(argv)
        if proc.returncode != 0:
            raise StateError(f"{' '.join(argv)} exited with {proc.returncode}: {(proc.stderr or proc.stdout).strip()}")
    return renames


def watch_tick(state_path, notify, runner, memo, pr_interval=180, clock=time.monotonic, grace=300):
    """One tick of watch-vault: scan notes, read hc, send the messages, read the tracked PRs (at most every
    pr_interval seconds), name the Herdr tabs of kept sessions. Writes nothing of the supervisor. What is still
    unhandled after grace seconds is named in an `attention:` message, in case its signal was lost. A message stays in
    memo["outbox"] until its send succeeds (hc refuses while notify shows a dialog). Returns the messages sent."""
    state = _read_json(state_path)
    _require_v3(state, state_path)
    prefix = dir_name_prefix(os.path.dirname(os.path.abspath(state_path)))
    notify = notify or prefix + "sv"
    vault, texts, uids = _vault_index(state_path)
    scan = notes_scan(state, texts, uids, vault)
    terminals = own_terminals(_hc_json(runner, ["hc", "ls", "--all", "--json"]).get("terminals", []), prefix)
    target = _hc_json(runner, ["hc", "get", notify, "--json"]).get("address")
    outbox = memo.setdefault("outbox", [])

    def queue(messages):
        outbox.extend(m for m in messages if m not in outbox)

    queue(watch_messages(scan, terminals, target, memo))
    try:
        view = join_view(state, _notes_by_uid(texts, uids))
        found = turn_start(view, scan, _pending_chat(state_path), terminals, _ref_reader(state, memo.setdefault("refs", {})), _now(), prefix,
                           _managers_resumed_at(state_path))
        herdr, _ = parse_herdr(_claude_md_text(os.path.join(os.path.dirname(os.path.abspath(state_path)), "CLAUDE.md")))
        message = attention_message(attention(found, view, herdr.get("max_workers", DEFAULT_MAX_WORKERS)), memo, clock(), grace)
        queue([message] if message else [])
    except Exception as e:  # the other messages must still go out
        print(f"warning: attention: {type(e).__name__}: {e}", file=sys.stderr)
    if clock() - memo.get("pr_at", float("-inf")) >= pr_interval:
        memo["pr_at"] = clock()
        notes = _notes_by_uid(texts, uids)
        try:
            prs = fetch_prs(runner, [row["url"] for _, row in pr_status_rows(state, notes)])
            queue(pr_comment_poll(state, notes, prs, runner, memo))
            queue(pr_status_poll(state, notes, prs, memo, _read_merge_ready_rules(state_path)))
        except (StateError, ValueError, OSError) as e:
            print(f"warning: {e}", file=sys.stderr)
    sent = []
    while outbox:
        proc = runner(["hc", "send", notify, outbox[0]])
        if proc.returncode != 0:
            print(f"warning: hc send {notify} exited with {proc.returncode}, {len(outbox)} message(s) kept: "
                  f"{(proc.stderr or proc.stdout).strip()}", file=sys.stderr)
            break
        sent.append(outbox.pop(0))
    rename_tabs(state, runner, prefix)
    return sent


def _run_watch(argv):
    # sv-watch is the only fallback for lost signals: a gh or hc that hangs must not stop it.
    return subprocess.run(argv, capture_output=True, text=True, timeout=120)


def cmd_watch_vault(args, runner=None, sleep=time.sleep):
    runner = runner or _run_watch
    memo = {}
    while True:
        try:
            watch_tick(args.state, args.notify, runner, memo, args.pr_interval, grace=args.grace)
        except Exception as e:  # sv-watch must outlive any single bad note or answer
            print(f"warning: {type(e).__name__}: {e}", file=sys.stderr)
        if args.once:
            return 0
        sleep(args.interval)


def _chat_dir(state_path):
    return Path(os.path.dirname(os.path.abspath(state_path))) / CHAT_INBOX


def _chat_text(args):
    text = Path(args.text_file).read_text(encoding="utf-8") if args.text_file else args.text
    if not text or not text.strip():
        raise StateError("the text is empty")
    return text


def _chat_path(state_path, chat_id):
    if not CHAT_ID_RE.match(chat_id or ""):
        raise StateError(f"{chat_id!r} is not a chat request id (C-NNNN)")
    path = _chat_dir(state_path) / f"{chat_id}.json"
    if not path.exists():
        raise StateError(f"no chat request {chat_id}")
    return path


def chat_entries(state_path):
    """(entries, warnings): the chat requests under <dir>/.supervisor/chat, oldest id first."""
    entries, warnings = [], []
    folder = _chat_dir(state_path)
    names = sorted((p for p in folder.glob("C-*.json") if CHAT_ID_RE.match(p.stem)),
                   key=lambda p: int(CHAT_ID_RE.match(p.stem).group(1))) if folder.is_dir() else []
    for path in names:
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            warnings.append(f"{path.name}: {e}")
            continue
        if not isinstance(entry, dict) or entry.get("id") != path.stem or not isinstance(entry.get("text"), str):
            warnings.append(f"{path.name}: not a chat request")
            continue
        entries.append(entry)
    return entries, warnings


def cmd_chat_send(args, runner=None):
    """sv-chat: store the user's words as a chat request and tell sv. The file, not the signal, is the request."""
    text = _chat_text(args)
    notify = args.notify or dir_name_prefix(os.path.dirname(os.path.abspath(args.state))) + "sv"
    context = Path(args.context_file).read_text(encoding="utf-8") if args.context_file else None
    folder = _chat_dir(args.state)
    folder.mkdir(parents=True, exist_ok=True)
    n = max([int(CHAT_ID_RE.match(p.stem).group(1)) for p in folder.glob("C-*.json") if CHAT_ID_RE.match(p.stem)] + [0])
    entry = {"at": _now(), "text": text, "context": context or None, "reply": None, "replied_at": None}
    while True:
        n += 1
        chat_id = f"C-{n:04d}"
        try:
            # Exclusive creation: an id is never reused, even by a second send in the same moment.
            with open(folder / f"{chat_id}.json", "x", encoding="utf-8") as f:
                f.write(json.dumps({"id": chat_id, **entry}, ensure_ascii=False, indent=2) + "\n")
            break
        except FileExistsError:
            continue
    proc = (runner or _run_hc)(["hc", "send", notify, f"chat: {chat_id}"])
    print(json.dumps({"id": chat_id, "notified": proc.returncode == 0}, ensure_ascii=False))
    return 0


def _pending_chat(state_path):
    entries, warnings = chat_entries(state_path)
    return [{k: e.get(k) for k in ("id", "at", "text", "context")} for e in entries if e.get("replied_at") is None], warnings


def cmd_chat_inbox(args):
    pending, warnings = _pending_chat(args.state)
    print(json.dumps({"entries": pending, "warnings": warnings}, ensure_ascii=False))
    return 0


def cmd_chat_reply(args):
    path = _chat_path(args.state, args.id)
    entry = json.loads(path.read_text(encoding="utf-8"))
    if entry.get("replied_at") is not None:
        raise StateError(f"{args.id} was already answered at {entry['replied_at']}")
    entry.update(reply=_chat_text(args), replied_at=_now())
    _write_atomic(str(path), json.dumps(entry, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"id": args.id, "replied_at": entry["replied_at"]}))
    return 0


def cmd_chat_wait(args, sleep=time.sleep):
    path = _chat_path(args.state, args.id)
    waited = 0.0
    while True:
        entry = json.loads(path.read_text(encoding="utf-8"))
        if entry.get("replied_at") is not None or waited >= args.timeout:
            break
        sleep(2)
        waited += 2
    print(json.dumps({"id": args.id, "reply": entry.get("reply"), "replied_at": entry.get("replied_at")}, ensure_ascii=False))
    return 0


def resolve_wikilinks(vault, text):
    """[{link, path}] of the [[...]] links in `text`, in order and without repeats: path is the absolute path of the
    vault file the link resolves to (by its path from the vault root, else the file of that name nearest the root, as
    Obsidian picks it), or None."""
    links = list(dict.fromkeys(m.strip() for m in WIKILINK_RE.findall(text or "")))
    if not links:
        return []
    files = []
    for root, dirs, names in os.walk(vault):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        files += [Path(os.path.relpath(os.path.join(root, n), vault)).as_posix() for n in sorted(names)]
    out = []
    for link in links:
        want = [link, link + ".md"]
        hit = next((f for f in want if f in files), None)
        if hit is None:
            named = [f for f in files if f.rsplit("/", 1)[-1] in want]
            hit = min(named, key=lambda f: (f.count("/"), f)) if named else None
        out.append({"link": link, "path": os.path.join(vault, hit) if hit else None})
    return out


def cmd_note_show(args):
    vault, texts, uids = _vault_index(args.state)
    if args.uid not in uids:
        raise StateError(f"note {args.uid} not found in {vault}")
    rel = uids[args.uid][0]
    props, body, errors = parse_frontmatter(texts[rel])
    sections = parse_sections(body)
    uas = parse_user_actions(sections.get(UA_SECTION, ""))
    items, problems = parse_artifacts(sections.get(ART_SECTION, ""))
    shown, extra = sections, {}
    if not args.full:
        log = [line for line in sections.get(LOG_SECTION, "").split("\n") if line.strip()]
        shown = {k: v for k, v in sections.items() if k not in (UA_SECTION, ART_SECTION, ST_SECTION)}
        if log:
            shown[LOG_SECTION], extra = "\n".join(log[-NOTE_SHOW_LOG_LINES:]), {"log_lines": len(log)}
    print(json.dumps({"uid": args.uid, "path": rel, "abs_path": os.path.join(vault, rel), "props": props, "frontmatter_errors": errors, "sections": shown, **extra,
                      "request": _request_text(sections.get("概要")), "lang": note_lang(_request_text(sections.get("概要"))),
                      "user_actions": [(_ua_summary if args.full else _ua_brief)(u) for u in uas],
                      "requests": [_ua_summary(u) for u in uas if u["kind"] == "req" and ua_open(u)],
                      "subtasks": parse_subtasks(sections.get(ST_SECTION, "")),
                      "artifacts": items, "artifact_problems": problems,
                      "related": resolve_wikilinks(vault_locations(os.path.dirname(os.path.abspath(args.state)))[0],
                                                   "\n".join(sections.get(n, "") for n in RELATED_SECTIONS))},
                     ensure_ascii=False))
    return 0


def cmd_new_note(args):
    state = _read_json(args.state)
    _require_v3(state, args.state)
    _, _, uids = _vault_index(args.state)
    taken = set(uids) | {i.get("uid") for k in ("tasks", "projects", "history") for i in state.get(k, [])}
    if args.count < 1:
        raise StateError("--count must be 1 or more")
    t, notes = datetime.now(), []
    while len(notes) < args.count:
        uid = t.strftime("%Y%m%d_%H%M%S")
        if uid not in taken:
            notes.append({"uid": uid, "path": _new_note_path(uid), "kind": args.kind})
        t += timedelta(seconds=1)
    print(json.dumps(notes[0] if args.count == 1 else notes))
    return 0


def template_errors(text, kind):
    """What a task / project note template lacks for notes made from it to be picked up (references/setup.md, Vault interview)."""
    props, body, fm_errors = parse_frontmatter(text)
    errors = [f"frontmatter: {e}" for e in fm_errors]
    tags = props.get("tags") if isinstance(props.get("tags"), list) else [props.get("tags")]
    missing = [t for t in NOTE_TAGS[kind] if t not in tags]
    if missing:
        errors.append(f"tags must include {list(NOTE_TAGS[kind])}; missing {missing}")
    if kind == "task" and "project" in tags:
        errors.append("a task template must not have the project tag")
    if kind == "task" and "task" in tags:
        errors.append("a task template must not have the task tag (daily notes would list supervised tasks)")
    for key, want in (("status", "backlog"), ("assignee", "user")):
        if props.get(key) != want:
            errors.append(f"{key} must be {want}, got {props.get(key)!r}")
    if "summary" not in props:
        errors.append("the frontmatter must have the summary prop (empty)")
    sections = parse_sections(body)
    if "概要" not in sections:
        errors.append("the body must have a '## 概要' section")
    if kind == "project" and PROJECT_TASKS_SECTION not in body:
        errors.append("a project template must have the '## タスク' kanban of its tasks exactly as in the notes "
                      "state_tool creates")
    # Notes made from the template and by state_tool keep their sections in the same order.
    order = NOTE_SECTIONS[:1] + ("タスク",) + NOTE_SECTIONS[1:]
    found = [name for name in sections if name in order]
    if found != sorted(found, key=order.index):
        errors.append(f"sections must follow the order {[n for n in order if n in found]}; got {found}")
    return errors


def outdated_templates(folder):
    """[(path, errors)] of the supervised note templates in folder that differ from the notes state_tool creates."""
    found = []
    for path in sorted(Path(folder).glob("*.md")) if Path(folder).is_dir() else ():
        text = path.read_text(encoding="utf-8")
        kind = note_kind(parse_frontmatter(text)[0])
        errors = kind and template_errors(text, kind)
        if errors:
            found.append((path, errors))
    return found


def attach_name_error(name):
    """Why a file name cannot be embedded as `![[...]]`, or None."""
    if os.path.splitext(name)[1].lower() not in IMAGE_EXTS + PAGE_EXTS:
        return f"not an image Obsidian embeds ({', '.join(IMAGE_EXTS)}) nor an explainer page ({', '.join(PAGE_EXTS)})"
    if name.startswith(".") or WIKI_LINK_BAD_RE.search(name):
        return "the name must not start with '.' or contain [ ] | # ^ < > % \\ : or control characters"
    return None


def attach_image(src, folder):
    """Copy the image src into folder (created when missing) and return (status, dest). A file of the same name and
    content is reused; one of the same name and other content keeps its place and the copy gets `-2`, `-3`, ..."""
    stem, ext = os.path.splitext(os.path.basename(src))
    data = Path(src).read_bytes()
    os.makedirs(folder, exist_ok=True)
    for n in range(1, 1000):
        dest = os.path.join(folder, f"{stem}{'' if n == 1 else f'-{n}'}{ext}")
        if not os.path.exists(dest):
            Path(dest).write_bytes(data)
            return "created", dest
        if Path(dest).read_bytes() == data:
            return "exists", dest
    raise StateError(f"too many files named {stem}{ext} in {folder}")


def plugin_folder(vault, root, key):
    """The folder the plugin's settings give for root (`attachments` or `explainers` of its data.json), or None when unset."""
    path = os.path.join(vault, PLUGIN_DATA)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise StateError(f"{path}: {e}")
    folders = data.get(key) if isinstance(data, dict) else None
    value = folders.get(root) if isinstance(folders, dict) else None
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _vault_relative(value):
        raise StateError(f"{path}: {key} of root {root!r} must be a path relative to the vault without '..', got {value!r}")
    return value


def cmd_attach(args):
    sup = os.path.dirname(os.path.abspath(args.state))
    _, _, uids = _vault_index(args.state)
    vault = vault_locations(sup)[0]
    if args.uid not in uids or re.search(r"[/\\]", args.uid) or args.uid in (".", ".."):
        raise StateError(f"no note with uid {args.uid!r} in {vault}")
    text = _claude_md_text(Path(sup, "CLAUDE.md"))
    root = notes_root(sup)[1]
    attachments = plugin_folder(vault, root, "attachments") or parse_locations(text)[0].get("attachments", ATTACHMENTS_DIR)
    explainers = None
    if any(f.lower().endswith(PAGE_EXTS) for f in args.file):
        explainers = plugin_folder(vault, root, "explainers")
    if not re.fullmatch(r"w-\d+", args.worker):
        raise StateError(f"--worker must be a worker id w-NNNN, got {args.worker!r}")
    allowed = os.path.realpath(figures_dir(sup, args.worker)) + os.sep
    errors = []
    for src in args.file:
        error = (not os.path.realpath(src).startswith(allowed) and f"not inside {allowed}") or \
            (not os.path.isfile(src) and "not a file") or attach_name_error(os.path.basename(src)) or \
            (src.lower().endswith(".md") and Path(src).read_bytes().removeprefix(b"\xef\xbb\xbf").startswith(b"---")
             and "an explainer page must not start with frontmatter: it could be read as a task note")
        if error:
            errors.append(f"{src}: {error}")
    if errors:
        raise StateError(errors)
    results = []
    for src in args.file:
        page = src.lower().endswith(PAGE_EXTS)
        rel_dir = f"{(page and explainers) or attachments}/{args.uid}"
        status, dest = attach_image(src, os.path.join(vault, rel_dir))
        rel = f"{rel_dir}/{os.path.basename(dest)}"
        results.append({"file": src, "status": status, "path": rel, **({"link": f"[[{rel}]]"} if page else {"embed": f"![[{rel}]]"})})
    print(json.dumps(results, ensure_ascii=False))
    return 0


def cmd_check_template(args):
    errors = template_errors(Path(args.file).read_text(encoding="utf-8"), args.kind)
    if errors:
        raise StateError(errors)
    print(f"ok: {args.kind} template {args.file}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="state_tool.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="install the supervisor directory (idempotent)")
    p.add_argument("--dir", required=True)
    p.add_argument("--vault", help="the vault to write as `vault` in ## Locations when it has none")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("version", help="print the sha256 prefix of this script")
    p.set_defaults(func=cmd_version)

    p = sub.add_parser("commit", help="validate a candidate and atomically write state.json (and the notes)")
    p.add_argument("--state", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--notes", help="JSON file {uid: [note op, ...]} applied to the vault notes (schema_version 3)")
    p.set_defaults(func=cmd_commit)

    p = sub.add_parser("notes-scan", help="list the changes the user made to vault notes as events (JSON, writes nothing)")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_notes_scan)

    p = sub.add_parser("note-show", help="print a vault note's props, sections, user actions and artifacts (JSON)")
    p.add_argument("--state", required=True)
    p.add_argument("--uid", required=True)
    p.add_argument("--full", action="store_true",
                   help="also print done actions whole, the whole log, and the raw sections that are printed parsed")
    p.set_defaults(func=cmd_note_show)

    p = sub.add_parser("new-note", help="reserve a uid and path for a new task or project note (writes nothing)")
    p.add_argument("--state", required=True)
    p.add_argument("--kind", required=True, choices=("task", "project"))
    p.add_argument("--count", type=int, default=1, help="reserve this many distinct uids (prints a list when above 1)")
    p.set_defaults(func=cmd_new_note)

    p = sub.add_parser("check-template", help="check that a note template has what notes need to be picked up (writes nothing)")
    p.add_argument("--kind", required=True, choices=("task", "project"))
    p.add_argument("--file", required=True)
    p.set_defaults(func=cmd_check_template)

    p = sub.add_parser("attach", help="copy images into <vault>/<attachments>/<uid>/ (the plugin's setting of the root first; .html / .md explainer pages into its explainers folder when set) and print their ![[...]] embeds / [[...]] links (JSON)")
    p.add_argument("--state", required=True)
    p.add_argument("--uid", required=True, help="the uid of the note the images are embedded in")
    p.add_argument("--worker", required=True, help="the worker that reported the images; each --file must be in its figures folder")
    p.add_argument("--file", required=True, action="append", help="an image or .html file to copy (repeatable)")
    p.set_defaults(func=cmd_attach)

    p = sub.add_parser("digest", help="print the SessionStart summary (always exits 0)")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_digest)

    p = sub.add_parser("parse-report", help="extract the last supervisor-report block")
    p.add_argument("--file", required=True, help="text file with the worker's latest messages, or - for stdin")
    p.add_argument("--expect-task")
    p.add_argument("--expect-worker")
    p.add_argument("--allow-awaiting-manager", action="store_true", help="accept awaiting_manager (project task workers only)")
    p.add_argument("--state", help="also check `criteria` of a done against the done criteria of the worker's task note")
    p.set_defaults(func=cmd_parse_report)

    p = sub.add_parser("parse-project-report", help="extract the last project-report block of a project manager")
    p.add_argument("--file", required=True, help="text file with the manager's latest message, or - for stdin")
    p.add_argument("--expect-project")
    p.set_defaults(func=cmd_parse_project_report)

    p = sub.add_parser("plan-actions", help="turn a project-report into the operations the supervisor performs (JSON)")
    p.add_argument("--state", required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--file", required=True, help="text file with the manager's latest message, or - for stdin")
    p.add_argument("--running", action="append", default=[], metavar="WORKER_ID", help="a worker found running by get (repeatable)")
    p.set_defaults(func=cmd_plan_actions)

    p = sub.add_parser("roster", help="print the markdown roster of a project's workers and open reviews")
    p.add_argument("--state", required=True)
    p.add_argument("--project", required=True)
    p.set_defaults(func=cmd_roster)

    p = sub.add_parser("stale-waits", help="list project workers whose hub or review wait crossed its threshold (JSON)")
    p.add_argument("--state", required=True)
    p.add_argument("--now", help="ISO time (default: now)")
    p.add_argument("--hub-minutes", type=int, default=HUB_WAIT_MINUTES)
    p.add_argument("--review-minutes", type=int, default=REVIEW_WAIT_MINUTES)
    p.set_defaults(func=cmd_waits)

    p = sub.add_parser("manager-reconcile", help="judge a project manager session from its hc terminal and its latest message (JSON)")
    p.add_argument("--state", required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--from", dest="from_file", help="read `hc ls --all --json` output from this file instead of running hc")
    p.add_argument("--last-message-ref", help="message_ref printed by last-message for the manager (default: read from its transcript)")
    p.set_defaults(func=cmd_manager_reconcile)

    p = sub.add_parser("vanished-managers", help="print the handles of running herdr managers whose terminal is gone "
                       "and that sv.sh resumes (one per line)")
    p.add_argument("--state", required=True)
    p.add_argument("--from", dest="from_file", help="read `hc ls --all --json` output from this file instead of running hc")
    p.set_defaults(func=cmd_vanished_managers)

    p = sub.add_parser("guard", help="PreToolUse hook: exit 3 with a reason on stderr when the call is blocked, else 0")
    p.add_argument("--dir", required=True)
    p.add_argument("--role", choices=("manager", "chat"), help="manager: the guard of a project directory; chat: of <dir>/chat")
    p.set_defaults(func=cmd_guard)

    p = sub.add_parser("locations", help="print one Herdr key, or the advisor directory (resolved), of the ## Locations of <dir>/CLAUDE.md (empty when absent; exit 1 when invalid)")
    p.add_argument("--dir", required=True)
    p.add_argument("--key", required=True, choices=HERDR_NAME_KEYS + (ADVISOR_KEY,))
    p.set_defaults(func=cmd_locations)

    p = sub.add_parser("advisor-brief", help="print the brief of sv-advisor for the advisor of ## Locations (exit 1 when unset or invalid)")
    p.add_argument("--dir", required=True)
    p.set_defaults(func=cmd_advisor_brief)

    p = sub.add_parser("validate-follow-ups", help="check the ## Follow-ups section of CLAUDE.md (exit 1 with error lines when invalid)")
    p.add_argument("--claude-md", required=True)
    p.set_defaults(func=cmd_validate_follow_ups)

    p = sub.add_parser("validate-merge-ready", help="check the ## Merge-ready section of CLAUDE.md (exit 1 with error lines when invalid)")
    p.add_argument("--claude-md", required=True)
    p.set_defaults(func=cmd_validate_merge_ready)

    p = sub.add_parser("pr-status", help="append the note ops of one sv-watch `pr-status:` message to a candidate's ops file")
    p.add_argument("--state", required=True)
    p.add_argument("--notes", required=True, help="the candidate's note ops file (state.next.notes.json)")
    p.add_argument("message", help="the pr-status: line as sv-watch sent it")
    p.set_defaults(func=cmd_pr_status)

    p = sub.add_parser("follow-ups", help="add follow-up user actions for newly recorded pr artifacts to a candidate")
    p.add_argument("--state", help="committed state.json; the candidate's new pr artifacts are found by comparing with it")
    p.add_argument("--candidate", required=True)
    p.add_argument("--closed", action="append", nargs="*", default=[],
                   help="pr urls already merged or closed (pr_closed rules are skipped); a bare --closed in --task mode")
    p.add_argument("--claude-md", help="default: CLAUDE.md next to the state")
    p.add_argument("--task", help="manual mode: add follow-ups for --url of this task without comparing (re-adds removed ones)")
    p.add_argument("--url")
    p.add_argument("--notes", help="note ops file (schema_version 3): follow-ups are added to it as ua_add ops")
    p.set_defaults(func=cmd_follow_ups)

    p = sub.add_parser("prepare-dir", help="show the ## Locations roots, or clone a repository / create a work directory under them")
    p.add_argument("--claude-md", required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--show", action="store_true", help="print clone_root, work_root and worktree_root as absolute paths (read-only)")
    mode.add_argument("--work", metavar="NAME", help="create work_root/NAME (NAME is T-NNNN-<slug>)")
    mode.add_argument("--clone", metavar="URL", help="clone URL into clone_root/<host>/<owner>/<repo>")
    mode.add_argument("--project", metavar="NAME", help="create work_root/NAME with the manager guard hook (NAME is P-NNNN-<slug>)")
    p.set_defaults(func=cmd_prepare_dir)

    p = sub.add_parser("prepare-worktree", help="add a worker worktree under worktree_root/<repo>/<slug> on a new branch")
    p.add_argument("--claude-md", required=True)
    p.add_argument("--repo", required=True, help="the repository (its main checkout or any worktree)")
    p.add_argument("--branch", required=True, help="the new branch, e.g. claude/t0123-readme-fix")
    p.add_argument("--base", required=True, help="the ref the branch starts from")
    p.add_argument("--slug", help="the directory name (default: the branch's last path segment)")
    p.set_defaults(func=cmd_prepare_worktree)

    p = sub.add_parser("remove-worktree", help="remove a clean worker worktree under worktree_root (the branch stays)")
    p.add_argument("--claude-md", required=True)
    p.add_argument("--path", required=True)
    p.set_defaults(func=cmd_remove_worktree)

    p = sub.add_parser("launch-plan", help="print (or with --run, run) the argv that starts a herdr worker or manager, or a cloud worker")
    p.add_argument("--state", required=True)
    p.add_argument("--claude-md", required=True)
    p.add_argument("--worker", required=True, help="a worker id (w-0123) or a manager handle (p-0006)")
    p.add_argument("--prompt-file")
    p.add_argument("--rules", action="store_true", help="a herdr worker only: add its standing rules (worker-rules) after the prompt")
    p.add_argument("--resume", action="store_true",
                   help="a manager only: resume its conversation (claude --resume) under sv, without a prompt")
    p.add_argument("--run", action="store_true", help="run the argv and exit with its status instead of printing it")
    p.add_argument("--exec", action="store_true",
                   help="with --resume: replace this process with the manager's claude --resume in its cwd (run in the "
                        "manager's own terminal, so that it keeps its address)")
    p.set_defaults(func=cmd_launch_plan)

    p = sub.add_parser("worker-rules", help="print the standing rules of a worker, which launch-plan --rules adds to its prompt")
    p.add_argument("--state", required=True)
    p.add_argument("--worker", required=True)
    p.set_defaults(func=cmd_worker_rules)

    p = sub.add_parser("worker-runtime", help="print where a new worker of a task runs: local (Herdr) or cloud")
    p.add_argument("--state", required=True)
    p.add_argument("--claude-md", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--cwd", help="the repository the worker works in: cloud needs its origin on github.com")
    p.set_defaults(func=cmd_worker_runtime)

    p = sub.add_parser("send", help="send the text of a file to the session of a worker (w-NNNN) or manager (p-NNNN)")
    p.add_argument("--state", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--message-file", required=True)
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("cloud-send", help="queue a message into the cloud session of a cloud worker")
    p.add_argument("--state", required=True)
    p.add_argument("--worker", required=True)
    p.add_argument("--message-file", required=True)
    p.set_defaults(func=cmd_cloud_send)

    p = sub.add_parser("last-message", help="write the last assistant message of a herdr worker or manager from its transcript")
    p.add_argument("--state", required=True)
    p.add_argument("--id", required=True, help="worker id (w-NNNN) or manager handle (p-NNNN)")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_last_message)

    p = sub.add_parser("turn-start", help="print what a supervisor turn has to handle: note changes, chat requests, sessions, "
                       "manager decisions, waits, queued starts (JSON, writes nothing)")
    p.add_argument("--state", required=True)
    p.add_argument("--wait", action="append", default=[], metavar="ID",
                   help="first wait until this session (w-NNNN or p-NNNN), whose signal started the turn, stops working")
    p.set_defaults(func=cmd_turn_start)

    p = sub.add_parser("observe", help="collect the fixed read-only facts of one purpose with git and gh, write "
                       ".supervisor/observations/<purpose>-<id>.json, and print it")
    p.add_argument("--state", required=True)
    p.add_argument("--purpose", required=True, choices=OBSERVE_TARGETS)
    p.add_argument("--id", required=True, help="the worker id, or the task id for kind and locate")
    p.add_argument("--target", action="append", default=[], metavar="NAME=VALUE",
                   help="a target field of the purpose (references/observer-brief.md); dirs, names, and files are JSON arrays")
    p.set_defaults(func=cmd_observe)

    p = sub.add_parser("observe-hc", help="map hc terminals to observed states of herdr workers and managers (reads only)")
    p.add_argument("--state", required=True)
    p.add_argument("--from", dest="from_file", help="read `hc ls --all --json` output from this file instead of running hc")
    p.set_defaults(func=cmd_observe_hc)

    p = sub.add_parser("watch-vault", help="loop: tell the supervisor terminal about note changes and blocked / finished sessions, and name the Herdr tabs of kept sessions")
    p.add_argument("--state", required=True)
    p.add_argument("--notify", help="the supervisor terminal (default: <name_prefix>sv)")
    p.add_argument("--interval", type=float, default=10, help="seconds between ticks (default: 10)")
    p.add_argument("--pr-interval", type=float, default=180,
                   help="seconds between reads of the tracked PRs (default: 180)")
    p.add_argument("--grace", type=float, default=300,
                   help="seconds until something unhandled is named in an `attention:` message (default: 300)")
    p.add_argument("--once", action="store_true", help="run one tick and exit")
    p.set_defaults(func=cmd_watch_vault)

    def chat_text(p, required=True):
        group = p.add_mutually_exclusive_group(required=required)
        group.add_argument("--text")
        group.add_argument("--text-file")

    p = sub.add_parser("chat-send", help="sv-chat: store the user's words as a chat request C-NNNN and tell sv")
    p.add_argument("--state", required=True)
    chat_text(p)
    p.add_argument("--context-file", help="the chat session's own notes on the request (no user authority)")
    p.add_argument("--notify", help="the supervisor terminal (default: <name_prefix>sv)")
    p.set_defaults(func=cmd_chat_send)

    p = sub.add_parser("chat-inbox", help="list the chat requests sv has not answered yet (JSON, writes nothing)")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_chat_inbox)

    p = sub.add_parser("chat-reply", help="sv: answer a chat request once (it then leaves chat-inbox)")
    p.add_argument("--state", required=True)
    p.add_argument("--id", required=True)
    chat_text(p)
    p.set_defaults(func=cmd_chat_reply)

    p = sub.add_parser("chat-wait", help="sv-chat: wait up to --timeout seconds for sv's answer to a chat request")
    p.add_argument("--state", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--timeout", type=float, default=120)
    p.set_defaults(func=cmd_chat_wait)

    p = sub.add_parser("serial-check", help="print whether a task of a serial queue may start and the branch to start from (JSON)")
    p.add_argument("--state", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--cwd", help="repository root of the git worker to start (for base)")
    p.set_defaults(func=cmd_serial_check)
    p = sub.add_parser("check-cwd", help="print busy or free for a non-git cwd")
    p.add_argument("--state", required=True)
    p.add_argument("--cwd", required=True)
    p.set_defaults(func=cmd_check_cwd)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except StateError as e:
        for err in e.errors:
            print(f"error: {err}", file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # Malformed input must end in an error line, never a traceback.
        print(f"error: unexpected {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
