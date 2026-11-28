#!/usr/bin/env python3
"""Tests for scripts/migrate-v3.py (v2 -> v3 multi-root shared-vault migration)."""

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "migrate-v3.py"
sys.path.insert(0, str(REPO_ROOT / "skill" / "scripts"))
import state_tool as st  # noqa: E402


def load_migrate_module():
    if not SCRIPT_PATH.exists():
        raise ModuleNotFoundError(f"Migration script not found: {SCRIPT_PATH}")
    spec = importlib.util.spec_from_file_location("migrate_v3", str(SCRIPT_PATH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fake_runner(terminals, returncode=0, stderr=""):
    payload = json.dumps({"terminals": terminals}, ensure_ascii=False)

    def _run(argv):
        return subprocess.CompletedProcess(argv, returncode, stdout=payload if returncode == 0 else "", stderr=stderr)

    return _run


def make_task_note(
    uid,
    title,
    status="in progress",
    assignee="agent",
    tags=("supervised",),
    summary="",
    extra_body="",
    actions_body="",
    artifacts_body="",
    cancel_heading=None,
    cancel_body="",
    task_id=None,
    project_id=None,
):
    tag_lines = "\n".join(f"  - {t}" for t in tags)
    opt_ids = ""
    if task_id:
        opt_ids += f"task_id: {task_id}\n"
    if project_id:
        opt_ids += f"project_id: {project_id}\n"
    parts = [
        "---",
        f"uid: {uid}",
        f"title: {title}",
        "tags:",
        tag_lines,
        f"status: {status}",
        f"assignee: {assignee}",
        f"summary: {summary}",
    ]
    if opt_ids:
        parts.append(opt_ids.rstrip("\n"))
    parts.append("---")
    parts.append("")
    parts.append("## 概要")
    parts.append(extra_body or "タスクの概要です。")
    parts.append("")
    if cancel_heading:
        parts.append(f"## {cancel_heading}")
        parts.append(cancel_body or "不要になったため")
        parts.append("")
    if actions_body:
        parts.append("## アクション")
        parts.append(actions_body)
        parts.append("")
    if artifacts_body:
        parts.append("## 成果物")
        parts.append(artifacts_body)
        parts.append("")
    return "\n".join(parts)


def make_project_note(
    uid,
    title,
    status="in progress",
    assignee="agent",
    overview="プロジェクトの概要です。",
    cancel_heading=None,
    cancel_body="",
    actions_body="",
    project_id=None,
):
    opt = f"project_id: {project_id}\n" if project_id else ""
    parts = [
        "---",
        f"uid: {uid}",
        f"title: {title}",
        "tags:",
        "  - supervised",
        "  - project",
        f"status: {status}",
        f"assignee: {assignee}",
        "summary:",
    ]
    if opt:
        parts.append(opt.rstrip("\n"))
    parts.append("---")
    parts.append("")
    parts.append("## 概要")
    parts.append(overview)
    parts.append("")
    if cancel_heading:
        parts.append(f"## {cancel_heading}")
        parts.append(cancel_body or "プロジェクト終了理由")
        parts.append("")
    if actions_body:
        parts.append("## アクション")
        parts.append(actions_body)
        parts.append("")
    return "\n".join(parts)


def make_claude_md(vault_path, root, name_prefix=None, with_active_followups=True, with_commented_followups=True):
    lines = [
        "# Session supervisor directory",
        "",
        "## Locations",
        f"- vault: {vault_path}",
        f"- root: {root}",
        "- clone_root: ~/src",
        f"- work_root: /tmp/work-{root}",
        "- worktree_root: ~/.claude-worktrees",
    ]
    if name_prefix:
        lines.append(f"- name_prefix: {name_prefix}")
    lines.append("")
    lines.append("<!-- Unrelated comment:")
    lines.append("- done: do_not_touch")
    lines.append("-->")
    lines.append("")
    if with_active_followups:
        lines.extend([
            "## Follow-ups",
            "",
            "### review-pr",
            "- on: pr",
            "- text: Review {label}",
            "- done: pr_closed",
            "",
        ])
    if with_commented_followups:
        lines.extend([
            "<!-- Example: remove the comment markers to enable it.",
            "## Follow-ups",
            "",
            "### review-pr",
            "- on: pr",
            "- text: Review {label}",
            "- done: pr_closed",
            "-->",
            "",
        ])
    return "\n".join(lines)


def make_template(kind, with_legacy_cancel=True):
    tags = ["supervised", "project", "task"] if kind == "project" else ["supervised"]
    tag_lines = "\n".join(f"  - {t}" for t in tags)
    body_parts = ["## 概要", ""]
    if kind == "project":
        body_parts.extend([st.PROJECT_TASKS_SECTION, ""])
    if with_legacy_cancel:
        body_parts.extend(["## アーカイブ理由", ""])
    return (
        "---\n"
        "uid:\n"
        "title:\n"
        "tags:\n"
        f"{tag_lines}\n"
        "status: backlog\n"
        "assignee: user\n"
        "summary:\n"
        "---\n\n"
        + "\n".join(body_parts)
        + "\n"
    )


class MigrateV3Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vault = self.base / "vault"
        self.vault.mkdir()
        (self.vault / "_templates").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _build_multi_root_fixture(self):
        """Create two supervisor dirs sharing one vault (work with prefix work-, personal without prefix)."""
        sup_work = self.base / "sup-work"
        sup_personal = self.base / "sup-personal"
        sup_work.mkdir()
        sup_personal.mkdir()
        (self.vault / "work").mkdir()
        (self.vault / "personal").mkdir()

        # Shared templates
        (self.vault / "_templates" / "task.md").write_text(make_template("task", with_legacy_cancel=True), encoding="utf-8")
        (self.vault / "_templates" / "project.md").write_text(make_template("project", with_legacy_cancel=True), encoding="utf-8")

        # CLAUDE.md for both
        (sup_work / "CLAUDE.md").write_text(
            make_claude_md(str(self.vault), "work", name_prefix="work-", with_active_followups=True, with_commented_followups=True),
            encoding="utf-8",
        )
        (sup_personal / "CLAUDE.md").write_text(
            make_claude_md(str(self.vault), "personal", name_prefix=None, with_active_followups=False, with_commented_followups=True),
            encoding="utf-8",
        )

        # Dashboard notes (must NOT be modified)
        dash_text = "# Dashboard\n\n## アーカイブ理由\n"
        (self.vault / "work" / "Supervisor.md").write_text(dash_text, encoding="utf-8")
        (self.vault / "personal" / "Supervisor.md").write_text(dash_text, encoding="utf-8")

        # --- Work supervisor notes ---
        # 1) Live task T-0001 with rich legacy action formats, fenced block, quote callout, and cancel reason
        actions_t1 = "\n".join([
            "### [UA-0001] @user 確認してください",
            "<!-- sv ask since=2026-10-17T09:00:00+09:00 -->",
            "",
            "> [!sv-agent]",
            "> PR を確認してください。",
            "",
            "#### 回答   ",
            "",
            "> [!sv-input]",
            "> ここに入力してください",
            "",
            "- [ ] 完了にする",
            "",
            "### [AA-0002] @agent 調査して",
            "<!-- sv req since=2026-10-17T09:10:00+09:00 -->",
            "",
            "> ログを調べてください",
            "",
            "#### 回答",
            "",
            "調査しました。問題ありませんでした。",
            "",
            "> [!done]- 完了 (1)",
            "> - [UA-0003] @user 古い確認 <!-- sv ask since=2026-10-16T09:00:00+09:00 done=2026-10-16T10:00:00+09:00 r1 -->",
            ">     > 確認依頼",
            ">",
            ">     #### 回答",
            ">",
            ">     > [!sv-input]",
            ">     > プレースホルダ",
            ">",
            ">     確認しました",
        ])
        overview_t1 = "\n".join([
            "本文です。",
            "",
            "```markdown",
            "## アーカイブ理由",
            "#### 回答",
            "> [!sv-input]",
            "```",
            "",
            "> [!quote]- 依頼の原文",
            "> ## アーカイブ理由",
            "> #### 回答",
            "> > [!sv-input]",
        ])
        note_t1 = make_task_note(
            uid="20261017_090000",
            title="Work task 1",
            status="in progress",
            assignee="user",
            extra_body=overview_t1,
            actions_body=actions_t1,
            cancel_heading="アーカイブ理由",
            task_id="T-0001",
            project_id="P-0001",
        )
        t1_path = self.vault / "work" / "2026" / "10" / "20261017_090000.md"
        t1_path.parent.mkdir(parents=True, exist_ok=True)
        t1_path.write_text(note_t1, encoding="utf-8")

        # 2) Tracked task T-0002 WITHOUT supervised tag, with pending Kanban resume edit made while sv was stopped
        note_t2 = make_task_note(
            uid="20261017_090500",
            title="Untagged tracked task",
            status="in progress",  # User moved it from pending/user -> in progress/agent while sv was stopped
            assignee="agent",
            tags=("custom-only",),
            actions_body="### [UA-0004] @user テスト\n<!-- sv ask since=2026-10-17T09:05:00+09:00 -->\n\n#### 回答\n\n> [!sv-input]\n",
            artifacts_body='- 1. `/tmp/work-work/T-0002-a/out.txt` <!-- sv-art {"g":1,"kind":"file","label":"out.txt","n":1,"path":"/tmp/work-work/T-0002-a/out.txt"} --> ^sv-art-1',
            task_id="T-0002",
        )
        t2_path = self.vault / "work" / "2026" / "10" / "20261017_090500.md"
        t2_path.write_text(note_t2, encoding="utf-8")

        # 3) Project P-0001 note with pending ## 概要 edit made while sv was stopped + ## アーカイブ理由
        note_p1_before_user = make_project_note(
            uid="20261017_080000",
            title="Work project",
            overview="元のプロジェクト概要 https://example.com/spec/p1",
            cancel_heading="アーカイブ理由",
            project_id="P-0001",
        )
        p1_seen = st.note_values(note_p1_before_user)
        note_p1_current = make_project_note(
            uid="20261017_080000",
            title="Work project",
            overview="ユーザーが停止中に編集したプロジェクト概要 https://example.com/spec/p1",
            cancel_heading="アーカイブ理由",
            project_id="P-0001",
        )
        p1_path = self.vault / "work" / "2026" / "10" / "20261017_080000.md"
        p1_path.write_text(note_p1_current, encoding="utf-8")

        # 4) Out-of-window historical supervised note (not in state.json at all)
        note_hist = make_task_note(
            uid="20250101_000000",
            title="Old historical note",
            status="archived",
            assignee="user",
            cancel_heading="アーカイブ理由",
            actions_body="### [UA-0000] @user 昔の質問\n<!-- sv ask since=2025-01-01T00:00:00+09:00 -->\n\n#### 回答\n",
        )
        hist_path = self.vault / "work" / "2025" / "01" / "20250101_000000.md"
        hist_path.parent.mkdir(parents=True, exist_ok=True)
        hist_path.write_text(note_hist, encoding="utf-8")

        # 5) Stub note in archived/history
        note_stub = make_task_note(
            uid="20261016_120000",
            title="Cancelled stub",
            status="archived",
            assignee="user",
            cancel_heading="アーカイブ理由",
            task_id="T-0000",
        )
        stub_path = self.vault / "work" / "2026" / "10" / "20261016_120000.md"
        stub_path.write_text(note_stub, encoding="utf-8")

        t1_seen = st.note_values(note_t1)
        t2_seen = dict(st.note_values(note_t2), status="pending", assignee="user")
        stub_seen = st.note_values(note_stub)

        work_state_v2 = {
            "schema_version": 2,
            "rev": 5,
            "updated_at": "2026-10-17T10:00:00+09:00",
            "supervisor": {
                "dir": str(sup_work),
                "session_ids": ["sess_w1"],
                "archive_consent": {"text": "確認済みworkerは終了してよい", "at": "2026-10-16T09:00:00+09:00"},
                "last_ua_number": 4,
                "last_project_number": 1,
            },
            "projects": [
                {
                    "id": "P-0001",
                    "uid": "20261017_080000",
                    "note": "2026/10/20261017_080000.md",
                    "note_seen": p1_seen,
                    "dir": "/tmp/work-work/P-0001-work",
                    "last_review_number": 1,
                    "reviews": [
                        {
                            "id": "R-0001",
                            "task_id": "T-0001",
                            "worker_id": "w-0001",
                            "state": "waived",
                            "requested_at": "2026-10-17T09:30:00+09:00",
                            "resolved_at": "2026-10-17T09:35:00+09:00",
                            "summary": "Investigation only",
                            "waive_reason": "調査のみのためレビュー不要",
                        }
                    ],
                    "created_at": "2026-10-17T08:00:00+09:00",
                    "manager": {
                        "runtime": "herdr",
                        "handle": "m-p-0001",
                        "title": "P-0001 Work project",
                        "cwd": "/tmp/work-work/P-0001-work",
                        "session_id": "11111111-1111-1111-1111-111111111111",
                        "started_by": "sess_w1",
                        "intended_state": "archived",
                        "observed_state": "archived",
                        "observed_at": "2026-10-17T09:50:00+09:00",
                        "model": "sonnet",
                        "last_report": None,
                    },
                }
            ],
            "tasks": [
                {
                    "id": "T-0001",
                    "uid": "20261017_090000",
                    "note": "2026/10/20261017_090000.md",
                    "note_seen": t1_seen,
                    "project_id": "P-0001",
                    "investigation": True,
                    "push_consent": None,
                    "next_action": "ユーザー確認待ち",
                    "worker_ids": ["w-0001", "w-0002"],
                    "held": ["w-0001"],
                    "findings": [
                        {
                            "worker_id": "w-0001",
                            "session_id": "22222222-2222-2222-2222-222222222222",
                            "title": "調査結果",
                            "summary": "原因を特定しました",
                            "message_ref": "msg_01",
                            "at": "2026-10-17T09:35:00+09:00",
                        }
                    ],
                    "reviews": ["T-0002"],
                    "followups": [],
                    "created_at": "2026-10-17T09:00:00+09:00",
                },
                {
                    "id": "T-0002",
                    "uid": "20261017_090500",
                    "note": "2026/10/20261017_090500.md",
                    "note_seen": t2_seen,
                    "push_consent": None,
                    "next_action": "作業待ち",
                    "worker_ids": ["w-0003"],
                    "user_hold": {
                        "at": "2026-10-17T09:06:00+09:00",
                        "status": "pending",
                        "assignee": "user",
                        "reason": "pause",
                    },
                    "followups": [],
                    "created_at": "2026-10-17T09:05:00+09:00",
                },
            ],
            "workers": [
                {
                    "id": "w-0001",
                    "task_id": "T-0001",
                    "runtime": "herdr",
                    "session_id": "22222222-2222-2222-2222-222222222222",
                    "started_by": "sess_w1",
                    "handle": "w-0001",
                    "title": "worker 1",
                    "cwd": "/tmp/work-work/T-0001-a",
                    "kind": "non-git",
                    "delivery": "files",
                    "branch": None,
                    "worktree_path": None,
                    "intended_state": "running",
                    "observed_state": "idle",
                    "observed_at": "2026-10-17T09:40:00+09:00",
                    "model": "sonnet",
                    "review": {
                        "id": "R-0001",
                        "state": "waived",
                        "at": "2026-10-17T09:35:00+09:00",
                        "reason": "調査のみのためレビュー不要",
                    },
                    "last_report": None,
                },
                {
                    "id": "w-0002",
                    "task_id": "T-0001",
                    "runtime": "herdr",
                    "session_id": None,
                    "started_by": None,
                    "handle": "w-0002",
                    "title": "worker 2",
                    "cwd": "/tmp/work-work/T-0001-b",
                    "kind": "non-git",
                    "delivery": "files",
                    "branch": None,
                    "worktree_path": None,
                    "intended_state": "pending",
                    "observed_state": "none",
                    "observed_at": None,
                    "model": "sonnet",
                    "last_report": None,
                },
                {
                    "id": "w-0003",
                    "task_id": "T-0002",
                    "runtime": "herdr",
                    "session_id": "33333333-3333-3333-3333-333333333333",
                    "started_by": "sess_w1",
                    "handle": "w-0003",
                    "title": "worker 3",
                    "cwd": "/tmp/work-work/T-0002-a",
                    "kind": "non-git",
                    "delivery": "files",
                    "branch": None,
                    "worktree_path": None,
                    "intended_state": "archived",
                    "observed_state": "archived",
                    "observed_at": "2026-10-17T09:55:00+09:00",
                    "model": "sonnet",
                    "last_report": None,
                },
            ],
            "archived": [
                {
                    "id": "T-0000",
                    "uid": "20261016_120000",
                    "note": "2026/10/20261016_120000.md",
                    "note_seen": stub_seen,
                    "archived_at": "2026-10-16T15:00:00+09:00",
                    "cancelled": True,
                    "reason": "不要",
                    "followups": [],
                }
            ],
        }
        (sup_work / "state.json").write_text(json.dumps(work_state_v2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        # --- Personal supervisor notes (unprefixed) ---
        note_p_proj = make_project_note(
            uid="20261017_070000",
            title="Personal project",
            overview="個人プロジェクト https://example.com/spec/p2",
            cancel_heading="アーカイブ理由",
            project_id="P-0002",
        )
        p_proj_path = self.vault / "personal" / "2026" / "10" / "20261017_070000.md"
        p_proj_path.parent.mkdir(parents=True, exist_ok=True)
        p_proj_path.write_text(note_p_proj, encoding="utf-8")

        personal_state_v2 = {
            "schema_version": 2,
            "rev": 2,
            "updated_at": "2026-10-17T10:00:00+09:00",
            "supervisor": {
                "dir": str(sup_personal),
                "session_ids": ["sess_p1"],
                "last_ua_number": 0,
                "last_project_number": 2,
            },
            "projects": [
                {
                    "id": "P-0002",
                    "uid": "20261017_070000",
                    "note": "2026/10/20261017_070000.md",
                    "note_seen": st.note_values(note_p_proj),
                    "dir": "/tmp/work-personal/P-0002-personal",
                    "last_review_number": 0,
                    "reviews": [],
                    "created_at": "2026-10-17T07:00:00+09:00",
                    "manager": {
                        "runtime": "herdr",
                        "handle": "p-0002",
                        "title": "P-0002 Personal project",
                        "cwd": "/tmp/work-personal/P-0002-personal",
                        "session_id": "44444444-4444-4444-4444-444444444444",
                        "started_by": "sess_p1",
                        "intended_state": "running",
                        "observed_state": "idle",
                        "observed_at": "2026-10-17T09:50:00+09:00",
                        "model": "sonnet",
                        "last_report": None,
                    },
                }
            ],
            "tasks": [],
            "workers": [],
            "archived": [],
        }
        (sup_personal / "state.json").write_text(
            json.dumps(personal_state_v2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        # Idle p-0002 manager, kept (idle) work-w-0001 worker, finished work-m-p-0001 -> all allowed
        terminals = [
            {"name": "p-0002", "state": "live", "status": "idle", "address": "t1"},
            {"name": "work-w-0001", "state": "live", "status": "idle", "address": "t2"},
            {"name": "work-m-p-0001", "state": "finished", "status": None, "address": "t3"},
            {"name": "work-sv", "state": "finished", "status": None, "address": "t4"},
        ]
        return sup_work, sup_personal, terminals

    def _snapshot_tree(self, root):
        snap = {}
        for p in sorted(Path(root).rglob("*")):
            if p.is_file():
                snap[str(p.relative_to(root))] = p.read_bytes()
        return snap

    def test_multi_supervisor_shared_vault_happy_path(self):
        mod = load_migrate_module()
        sup_work, sup_personal, terminals = self._build_multi_root_fixture()

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = mod.main(["--dir", str(sup_work), "--dir", str(sup_personal)], runner=fake_runner(terminals))
        self.assertEqual(rc, 0, msg=f"stdout={out.getvalue()}\nstderr={err.getvalue()}")

        # 1. Verify work state.json migrated to v3
        w_state = json.loads((sup_work / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(w_state["schema_version"], 3)
        self.assertIn("termination_consent", w_state["supervisor"])
        self.assertNotIn("archive_consent", w_state["supervisor"])
        self.assertEqual(w_state["supervisor"]["last_action_number"], 4)
        self.assertNotIn("last_ua_number", w_state["supervisor"])
        self.assertIn("history", w_state)
        self.assertNotIn("archived", w_state)
        self.assertEqual(w_state["history"][0]["archived_at"], "2026-10-16T15:00:00+09:00")
        self.assertNotIn("followups", w_state["history"][0])

        t1 = next(t for t in w_state["tasks"] if t["id"] == "T-0001")
        self.assertEqual(t1["awaiting_read"], ["w-0001"])
        self.assertNotIn("held", t1)
        self.assertEqual(t1["confirms"], ["T-0002"])
        self.assertNotIn("reviews", t1)
        self.assertNotIn("followups", t1)

        t2 = next(t for t in w_state["tasks"] if t["id"] == "T-0002")
        self.assertEqual(t2["user_hold"]["status"], "pending")
        self.assertNotIn("followups", t2)

        w_by_id = {w["id"]: w for w in w_state["workers"]}
        self.assertEqual(w_by_id["w-0002"]["intended_state"], "queued")
        self.assertEqual(w_by_id["w-0003"]["intended_state"], "terminated")
        self.assertEqual(w_by_id["w-0003"]["observed_state"], "terminated")

        p1_mgr = w_state["projects"][0]["manager"]
        self.assertEqual(p1_mgr["handle"], "p-0001")
        self.assertEqual(p1_mgr["intended_state"], "terminated")
        self.assertEqual(p1_mgr["observed_state"], "terminated")

        # 2. Verify CLAUDE.md active + commented Follow-ups rewritten, unrelated comment untouched
        work_claude = (sup_work / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("- close_on: pr_closed", work_claude)
        self.assertIn("- done: do_not_touch", work_claude)
        self.assertEqual(work_claude.count("- close_on: pr_closed"), 2)
        rules, fu_errs = st.parse_follow_ups(work_claude)
        self.assertEqual(fu_errs, [])
        self.assertEqual(rules[0]["close_on"], "pr_closed")

        personal_claude = (sup_personal / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("- close_on: pr_closed", personal_claude)
        self.assertIn("- done: do_not_touch", personal_claude)

        # 3. Verify note structural transforms
        t1_text = (self.vault / "work" / "2026" / "10" / "20261017_090000.md").read_text(encoding="utf-8")
        self.assertIn("\n## 取り消し理由\n", t1_text)
        # Fenced block and quote callout preserved verbatim
        self.assertIn("```markdown\n## アーカイブ理由\n#### 回答\n> [!sv-input]\n```", t1_text)
        self.assertIn("> [!quote]- 依頼の原文\n> ## アーカイブ理由\n> #### 回答\n> > [!sv-input]", t1_text)
        # Blank line before <!-- sv ... -->
        self.assertIn("### [UA-0001] @user 確認してください\n\n<!-- sv ask since=2026-10-17T09:00:00+09:00 -->", t1_text)
        self.assertIn("### [AA-0002] @agent 調査して\n\n<!-- sv req since=2026-10-17T09:10:00+09:00 -->", t1_text)
        # #### 回答 -> #### やりとり (open & done callout)
        self.assertIn("\n#### やりとり\n", t1_text)
        self.assertIn("\n>     #### やりとり\n", t1_text)
        # > [!sv-input] deleted cleanly in both open and done callout (never left as user text)
        self.assertNotIn("ここに入力してください", t1_text)
        self.assertNotIn("プレースホルダ", t1_text)
        # Pre-0.65.0 AA-0002 plain-text agent reply wrapped in > [!sv-agent]
        self.assertIn("> [!sv-agent]\n> 調査しました。問題ありませんでした。", t1_text)
        # Verify state_tool parses the migrated actions cleanly
        uas = st.parse_user_actions(st.parse_sections(st.parse_frontmatter(t1_text)[1])[st.UA_SECTION])
        ua_by_id = {u["id"]: u for u in uas}
        self.assertEqual(ua_by_id["UA-0001"]["answer"], "")
        self.assertEqual(ua_by_id["AA-0002"]["thread"], [{"from": "agent", "text": "調査しました。問題ありませんでした。", "at": None}])
        self.assertEqual(ua_by_id["UA-0003"]["thread"], [{"from": "user", "text": "確認しました", "at": None}])

        # Untagged tracked note T-0002 and out-of-window historical note migrated too
        t2_text = (self.vault / "work" / "2026" / "10" / "20261017_090500.md").read_text(encoding="utf-8")
        self.assertIn("#### やりとり", t2_text)
        self.assertNotIn("[!sv-input]", t2_text)
        hist_text = (self.vault / "work" / "2025" / "01" / "20250101_000000.md").read_text(encoding="utf-8")
        self.assertIn("## 取り消し理由", hist_text)
        self.assertIn("#### やりとり", hist_text)
        # Dashboard untouched
        self.assertIn("## アーカイブ理由", (self.vault / "work" / "Supervisor.md").read_text(encoding="utf-8"))

        # 4. Verify targeted note_seen updates & notes_scan
        _, w_texts, w_uids = st._vault_index(str(sup_work / "state.json"))
        w_scan = st.notes_scan(w_state, w_texts, w_uids)
        events_by_id = {e["id"]: e for e in w_scan["events"]}
        # T-0001 had only migration edits -> zero spurious diff
        self.assertNotIn("T-0001", events_by_id)
        # T-0002 had pending Kanban edit -> preserved!
        self.assertIn("T-0002", events_by_id)
        self.assertEqual(events_by_id["T-0002"]["event"], "resume")
        # P-0001 had pending ## 概要 edit + ## アーカイブ理由 rename -> only 概要 reported, not 取り消し理由
        self.assertIn("P-0001", events_by_id)
        self.assertEqual(events_by_id["P-0001"]["event"], "project_edit")
        self.assertEqual(events_by_id["P-0001"]["sections"], ["概要"])

        # Personal supervisor had no pending edits -> zero events
        p_state = json.loads((sup_personal / "state.json").read_text(encoding="utf-8"))
        _, p_texts, p_uids = st._vault_index(str(sup_personal / "state.json"))
        p_scan = st.notes_scan(p_state, p_texts, p_uids)
        self.assertEqual(p_scan["events"], [])

        # 5. Verify shared templates migrated & valid via outdated_templates
        self.assertIn("## 取り消し理由", (self.vault / "_templates" / "task.md").read_text(encoding="utf-8"))
        self.assertIn("## 取り消し理由", (self.vault / "_templates" / "project.md").read_text(encoding="utf-8"))
        self.assertEqual(st.outdated_templates(self.vault / "_templates"), [])

        # 6. Verify backups created
        work_backups = list((sup_work / ".supervisor" / "backups").glob("v2-to-v3-*"))
        self.assertEqual(len(work_backups), 1)
        self.assertTrue((work_backups[0] / "state.json").is_file())
        self.assertTrue((work_backups[0] / "CLAUDE.md").is_file())

        # 7. Verify v3 storage + domain validation passes for both supervisors
        for sup, state, texts, uids in (
            (sup_work, w_state, w_texts, w_uids),
            (sup_personal, p_state, p_texts, p_uids),
        ):
            notes_map = st._notes_by_uid(texts, uids)
            self.assertEqual(st._storage_errors(state, notes_map), [], msg=f"storage errors in {sup}")
            self.assertEqual(st.validate(st.join_view(state, notes_map)), [], msg=f"validate errors in {sup}")

    def test_dry_run_writes_zero_files_and_idempotency(self):
        mod = load_migrate_module()
        sup_work, sup_personal, terminals = self._build_multi_root_fixture()
        before = self._snapshot_tree(self.base)

        # --dry-run writes zero files
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = mod.main(["--dir", str(sup_work), "--dir", str(sup_personal), "--dry-run"], runner=fake_runner(terminals))
        self.assertEqual(rc, 0, msg=err.getvalue())
        self.assertEqual(self._snapshot_tree(self.base), before)

        # Real run #1
        out1, err1 = io.StringIO(), io.StringIO()
        with redirect_stdout(out1), redirect_stderr(err1):
            rc1 = mod.main(["--dir", str(sup_work), "--dir", str(sup_personal)], runner=fake_runner(terminals))
        self.assertEqual(rc1, 0, msg=err1.getvalue())
        after_first = self._snapshot_tree(self.base)
        self.assertNotEqual(after_first, before)

        # Real run #2 (idempotent: zero changes, no new backups)
        out2, err2 = io.StringIO(), io.StringIO()
        with redirect_stdout(out2), redirect_stderr(err2):
            rc2 = mod.main(["--dir", str(sup_work), "--dir", str(sup_personal)], runner=fake_runner(terminals))
        self.assertEqual(rc2, 0, msg=err2.getvalue())
        self.assertEqual(self._snapshot_tree(self.base), after_first)

    def test_refuses_duplicate_dir_and_overlapping_roots(self):
        mod = load_migrate_module()
        sup_work, sup_personal, terminals = self._build_multi_root_fixture()
        before = self._snapshot_tree(self.base)

        # Duplicate --dir
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = mod.main(["--dir", str(sup_work), "--dir", str(sup_work)], runner=fake_runner(terminals))
        self.assertNotEqual(rc, 0)
        self.assertEqual(self._snapshot_tree(self.base), before)

        # Overlapping <vault>/<root> (personal nested under work/sub)
        (self.vault / "work" / "sub").mkdir(parents=True, exist_ok=True)
        (sup_personal / "CLAUDE.md").write_text(
            make_claude_md(str(self.vault), "work/sub", name_prefix="sub-"), encoding="utf-8"
        )
        before_overlap = self._snapshot_tree(self.base)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = mod.main(["--dir", str(sup_work), "--dir", str(sup_personal)], runner=fake_runner(terminals))
        self.assertNotEqual(rc, 0)
        self.assertEqual(self._snapshot_tree(self.base), before_overlap)

    def test_refuses_bad_state_variants(self):
        mod = load_migrate_module()
        cases = [
            ("schema_v1", lambda s: s.__setitem__("schema_version", 1)),
            ("note_journal", lambda s: s["supervisor"].__setitem__("note_journal", {"rev": 5, "entries": [{"uid": "20261017_090000"}]})),
            ("unexpected_user_actions", lambda s: s["tasks"][0].__setitem__("user_actions", [])),
            ("non_empty_followups", lambda s: s["tasks"][0].__setitem__("followups", [{"id": "F-1"}])),
        ]
        for label, mutate in cases:
            with self.subTest(label):
                with tempfile.TemporaryDirectory() as td:
                    orig_base, orig_vault = self.base, self.vault
                    try:
                        self.base = Path(td)
                        self.vault = self.base / "vault"
                        self.vault.mkdir()
                        (self.vault / "_templates").mkdir()
                        sup_work, _, terminals = self._build_multi_root_fixture()
                        sp = sup_work / "state.json"
                        data = json.loads(sp.read_text(encoding="utf-8"))
                        mutate(data)
                        sp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                        before = self._snapshot_tree(self.base)

                        out, err = io.StringIO(), io.StringIO()
                        with redirect_stdout(out), redirect_stderr(err):
                            rc = mod.main(["--dir", str(sup_work)], runner=fake_runner(terminals))
                        self.assertNotEqual(rc, 0, msg=f"{label} should have failed")
                        self.assertEqual(self._snapshot_tree(self.base), before)
                    finally:
                        self.base, self.vault = orig_base, orig_vault

    def test_refuses_live_sv_working_and_live_legacy_manager(self):
        mod = load_migrate_module()
        sup_work, sup_personal, _ = self._build_multi_root_fixture()
        before = self._snapshot_tree(self.base)

        bad_terminal_sets = [
            ("live_sv", [{"name": "work-sv", "state": "live", "status": "idle"}]),
            ("live_sv_watch", [{"name": "work-sv-watch", "state": "live", "status": "working"}]),
            ("live_sv_chat", [{"name": "work-sv-chat", "state": "live", "status": "idle"}]),
            ("working_worker", [{"name": "work-w-0001", "state": "live", "status": "working"}]),
            ("working_manager", [{"name": "p-0002", "state": "live", "status": {"state": "working"}}]),
            ("live_legacy_manager", [{"name": "work-m-p-0001", "state": "live", "status": "idle"}]),
        ]
        for label, terms in bad_terminal_sets:
            with self.subTest(label):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = mod.main(["--dir", str(sup_work), "--dir", str(sup_personal)], runner=fake_runner(terms))
                self.assertNotEqual(rc, 0, msg=f"{label} should be refused")
                self.assertEqual(self._snapshot_tree(self.base), before)

    def test_hc_unavailable_requires_force_offline(self):
        mod = load_migrate_module()
        sup_work, _, _ = self._build_multi_root_fixture()
        before = self._snapshot_tree(self.base)

        def missing_hc(argv):
            raise FileNotFoundError("hc not found")

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = mod.main(["--dir", str(sup_work)], runner=missing_hc)
        self.assertNotEqual(rc, 0)
        self.assertEqual(self._snapshot_tree(self.base), before)

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = mod.main(["--dir", str(sup_work), "--force-offline", "--dry-run"], runner=missing_hc)
        self.assertEqual(rc, 0, msg=err.getvalue())
        self.assertEqual(self._snapshot_tree(self.base), before)


if __name__ == "__main__":
    unittest.main()
