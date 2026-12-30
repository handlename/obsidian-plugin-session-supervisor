import argparse
import contextlib
import copy
import fcntl
import io
import json
import os
import time
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import uuid
from datetime import datetime, timedelta
from unittest import mock
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SKILL = TESTS.parent
SCRIPT = TESTS / "python" / "scripts" / "state_tool.py"
FIXTURES = TESTS / "fixtures"
sys.path.insert(0, str(SCRIPT.parent))

import state_tool as st  # noqa: E402

NOW = "2026-10-17T11:00:00+09:00"


def fixture_state():
    return json.loads((FIXTURES / "state_valid.json").read_text(encoding="utf-8"))


def find(items, item_id):
    return next(i for i in items if i["id"] == item_id)


def nongit_task(state, task_id, worker_id, cwd, intended, observed, session_id="sess_x"):
    state["tasks"].append({
        "id": task_id, "title": f"task {task_id}", "request": "do it", "push_consent": None,
        "status": "running", "next_action": "", "user_actions": [], "artifacts": [],
        "worker_ids": [worker_id], "created_at": NOW,
    })
    state["workers"].append({
        "id": worker_id, "task_id": task_id, "session_id": session_id, "started_by": "sess_sup_01",
        "handle": worker_id, "title": worker_id, "cwd": cwd, "kind": "non-git", "delivery": "files",
        "branch": None, "worktree_path": None, "intended_state": intended, "observed_state": observed,
        "observed_at": NOW, "last_report": None,
    })


def git_task(state, task_id, worker_id, delivery="commit", intended="running", observed="idle"):
    state["tasks"].append({
        "id": task_id, "title": f"task {task_id}", "request": "fix the LICENSE year", "push_consent": None,
        "status": "running", "next_action": "", "user_actions": [], "artifacts": [],
        "worker_ids": [worker_id], "created_at": NOW,
    })
    state["workers"].append({
        "id": worker_id, "task_id": task_id, "session_id": "sess_" + worker_id, "started_by": "sess_sup_01",
        "handle": worker_id, "title": worker_id, "cwd": "/repo/a", "kind": "git", "delivery": delivery,
        "branch": "claude/license-x1", "base_branch": "main", "worktree_path": "/repo/a/.claude/worktrees/license-x1",
        "intended_state": intended, "observed_state": observed, "observed_at": NOW, "last_report": None,
    })


def commit_artifacts(state, task_id, pushed=False):
    """Records the verified work branch of w-0020-like workers (task.branches; no artifact rows)."""
    find(state["tasks"], task_id)["branches"] = [{"ref": "/repo/a#claude/license-x1", "head": "abc1234", "pushed": pushed}]


def legacy_commit_artifacts(state, task_id):
    """The same record as rows of a note written before work branches left ## 成果物."""
    find(state["tasks"], task_id)["artifacts"] = [
        {"kind": "branch", "label": "a", "ref": "/repo/a#claude/license-x1"},
        {"kind": "commit", "label": "a", "ref": "abc123"},
    ]


def push_decision(state, task_id, ua_id="UA-0100"):
    find(state["tasks"], task_id)["user_actions"].append(
        {"id": ua_id, "description": "Decide whether to push branch claude/license-x1 of /repo/a (and open a PR)", "since": NOW}
    )


class NextStateTest(unittest.TestCase):
    def setUp(self):
        self.current = fixture_state()

    def candidate(self):
        return copy.deepcopy(self.current)

    def assertRejected(self, candidate, pattern):
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(self.current, candidate, NOW)
        self.assertRegex(str(ctx.exception), pattern)

    def test_fixture_is_valid(self):
        self.assertEqual(st.validate(self.current), [])

    def test_rev_increments_and_updated_at(self):
        new = st.next_state(self.current, self.candidate(), NOW)
        self.assertEqual(new["rev"], 13)
        self.assertEqual(new["updated_at"], NOW)
        self.assertEqual(self.current["rev"], 12)

    def test_stale_rev_rejected(self):
        cand = self.candidate()
        cand["rev"] = 11
        self.assertRejected(cand, "rev")

    def test_two_running_nongit_in_same_cwd_rejected(self):
        cand = self.candidate()
        nongit_task(cand, "T-0010", "w-0010", "/Users/handlename/notes", "running", "running")
        w7 = find(cand["workers"], "w-0007")
        w7["intended_state"], w7["observed_state"], w7["session_id"] = "running", "running", "sess_7"
        self.assertRejected(cand, "held by more than one worker")

    def test_cwd_normalized_for_busy_check(self):
        cand = self.candidate()
        nongit_task(cand, "T-0010", "w-0010", "/Users/handlename/notes/", "running", "running")
        w7 = find(cand["workers"], "w-0007")
        w7["cwd"] = "/Users/handlename/./notes"
        w7["intended_state"], w7["observed_state"], w7["session_id"] = "running", "running", "sess_7"
        self.assertRejected(cand, "held by more than one worker")

    def test_silent_task_removal_rejected(self):
        cand = self.candidate()
        cand["tasks"] = [t for t in cand["tasks"] if t["id"] != "T-0004"]
        cand["workers"] = [w for w in cand["workers"] if w["task_id"] != "T-0004"]
        self.assertRejected(cand, "T-0004 was removed")

    def test_worker_with_session_id_removal_rejected(self):
        cand = self.candidate()
        cand["workers"] = [w for w in cand["workers"] if w["id"] != "w-0005"]
        find(cand["tasks"], "T-0003")["worker_ids"] = ["w-0004"]
        self.assertRejected(cand, "w-0005 has a session_id")

    def test_pending_worker_without_session_id_can_be_removed(self):
        cand = self.candidate()
        nongit_task(cand, "T-0010", "w-0010", "/tmp/x", "queued", "none", session_id=None)
        cand["workers"].append(dict(find(cand["workers"], "w-0010"), id="w-0011"))
        find(cand["tasks"], "T-0010")["worker_ids"].append("w-0011")
        cur = st.next_state(self.current, cand, NOW)
        cand2 = copy.deepcopy(cur)
        cand2["workers"] = [w for w in cand2["workers"] if w["id"] != "w-0011"]
        find(cand2["tasks"], "T-0010")["worker_ids"] = ["w-0010"]
        st.next_state(cur, cand2, NOW)

    def test_push_pr_without_consent_rejected(self):
        cand = self.candidate()
        find(cand["tasks"], "T-0003")["push_consent"] = None
        self.assertRejected(cand, "push_consent")

    def test_push_pr_consent_not_substring_rejected(self):
        cand = self.candidate()
        find(cand["tasks"], "T-0003")["push_consent"]["text"] = "push してよい"
        self.assertRejected(cand, "push_consent")

    def test_archive_without_push_pr_artifacts_rejected(self):
        cand = self.candidate()
        task = find(cand["tasks"], "T-0003")
        task["artifacts"] = [a for a in task["artifacts"] if a["kind"] not in ("pr",)]
        find(cand["workers"], "w-0004")["intended_state"] = "terminated"
        self.assertRejected(cand, "lacks push_pr artifacts")

    def test_archive_push_pr_with_pushed_branch_url_accepted(self):
        cand = self.candidate()
        task = find(cand["tasks"], "T-0003")
        task["artifacts"] = [a for a in task["artifacts"] if a["kind"] in ("branch", "commit")]
        task["user_actions"] = [ua for ua in task["user_actions"] if not ua.get("follow_up")]
        task["artifacts"][0]["url"] = "https://github.com/org/repo-a/tree/hn/uploader-retry-x1"
        find(cand["workers"], "w-0004")["intended_state"] = "terminated"
        st.next_state(self.current, cand, NOW)

    def test_archive_commit_without_artifacts_rejected(self):
        git_task(self.current, "T-0020", "w-0020")
        cand = self.candidate()
        push_decision(cand, "T-0020")
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        self.assertRejected(cand, "lacks commit artifacts")

    def test_archive_files_without_file_rejected(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        self.assertRejected(cand, "lacks files artifacts")

    def test_archive_without_termination_consent_rejected(self):
        cand = self.candidate()
        cand["supervisor"]["termination_consent"] = None
        find(cand["workers"], "w-0004")["intended_state"] = "terminated"
        self.assertRejected(cand, "termination_consent")

    def test_already_archived_worker_skips_consent_check(self):
        self.current["supervisor"]["termination_consent"] = None
        find(self.current["workers"], "w-0004")["intended_state"] = "terminated"
        cand = self.candidate()
        find(cand["tasks"], "T-0003")["next_action"] = "changed"
        st.next_state(self.current, cand, NOW)

    def test_commit_delivery_archive_requires_push_decision(self):
        git_task(self.current, "T-0020", "w-0020")
        cand = self.candidate()
        commit_artifacts(cand, "T-0020")
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        self.assertRejected(cand, "push-decision")
        push_decision(cand, "T-0020")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")

    def kept_candidate(self):
        git_task(self.current, "T-0020", "w-0020")
        cand = self.candidate()
        commit_artifacts(cand, "T-0020")
        find(cand["workers"], "w-0020")["last_report"] = {"message_ref": "m1", "status": "done", "summary": "s",
                                                           "next_action": "", "at": NOW}
        find(cand["tasks"], "T-0020")["kept"] = ["w-0020"]
        return cand

    def test_kept_worker_counts_as_finished_and_archives_after_its_push_decision(self):
        cand = self.kept_candidate()
        self.assertRejected(cand, "keeping a commit delivery worker requires a push-decision")
        push_decision(cand, "T-0020")
        task = find(cand["tasks"], "T-0020")
        self.assertEqual(st.derive_status(dict(task, user_actions=[]), {w["id"]: w for w in cand["workers"]}), "done")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")
        self.assertEqual(find(new["workers"], "w-0020")["intended_state"], "running")
        cand = copy.deepcopy(new)
        find(cand["tasks"], "T-0020")["user_actions"] = [{"id": "UA-0101", "description": "completion", "since": NOW}]
        new = st.next_state(new, cand, NOW)
        cand = copy.deepcopy(new)
        find(cand["tasks"], "T-0020").pop("kept")
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        new = st.next_state(new, cand, NOW)
        self.assertEqual(find(new["workers"], "w-0020")["intended_state"], "terminated")

    def test_kept_worker_needs_a_live_recorded_done(self):
        base = self.kept_candidate()
        push_decision(base, "T-0020")
        for change in (lambda c: find(c["workers"], "w-0020")["last_report"].update(status="needs_input"),
                       lambda c: find(c["tasks"], "T-0020").update(branches=[]),
                       lambda c: find(c["workers"], "w-0020").update(observed_state="missing")):
            cand = copy.deepcopy(base)
            change(cand)
            self.assertRejected(cand, "kept w-0020 needs a live")

    def pushed_candidate(self):
        git_task(self.current, "T-0020", "w-0020")
        cand = self.candidate()
        legacy_commit_artifacts(cand, "T-0020")
        find(cand["tasks"], "T-0020")["artifacts"][1]["url"] = COMMIT_URL
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        return cand

    def test_commit_delivery_pushed_at_head_skips_push_decision(self):
        cand = self.pushed_candidate()
        find(cand["tasks"], "T-0020")["artifacts"].append({"kind": "pr", "url": PR43})
        new = st.next_state(self.current, cand, NOW)
        self.assertNotEqual(find(new["tasks"], "T-0020")["status"], "needs_user")

    def test_commit_delivery_stale_commit_url_requires_push_decision(self):
        cand = self.pushed_candidate()
        find(cand["tasks"], "T-0020")["artifacts"][1]["ref"] = "def456"
        self.assertRejected(cand, "push-decision")

    def test_commit_delivery_url_on_other_group_does_not_exempt(self):
        cand = self.pushed_candidate()
        find(cand["tasks"], "T-0020")["artifacts"][0]["ref"] = "/repo/b#x"
        self.assertRejected(cand, "push-decision")

    def test_commit_delivery_pushed_sibling_does_not_exempt_unpushed_worker(self):
        cand = self.pushed_candidate()
        task = find(cand["tasks"], "T-0020")
        task["worker_ids"].append("w-0021")
        task["artifacts"] += [
            {"kind": "branch", "label": "b", "ref": "/repo/b#claude/b-x1"},
            {"kind": "commit", "label": "b", "ref": "def456"},
        ]
        sibling = copy.deepcopy(find(cand["workers"], "w-0020"))
        sibling.update({"id": "w-0021", "session_id": "sess_w-0021", "handle": "w-0021", "title": "w-0021",
                        "cwd": "/repo/b", "branch": "claude/b-x1", "worktree_path": "/repo/b/.claude/worktrees/b-x1"})
        cand["workers"].append(sibling)
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(self.current, cand, NOW)
        self.assertIn("worker w-0021: commit delivery termination requires a push-decision", str(ctx.exception))
        self.assertNotIn("worker w-0020: commit delivery", str(ctx.exception))

    def test_commit_delivery_pr_between_branch_and_commit_fails_closed(self):
        cand = self.pushed_candidate()
        find(cand["tasks"], "T-0020")["artifacts"].insert(1, {"kind": "pr", "url": PR43})
        self.assertRejected(cand, "push-decision|lacks commit artifacts")

    def test_commit_delivery_stays_needs_user_after_archive(self):
        git_task(self.current, "T-0020", "w-0020", intended="terminated", observed="idle")
        commit_artifacts(self.current, "T-0020")
        push_decision(self.current, "T-0020")
        cand = self.candidate()
        find(cand["workers"], "w-0020")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")
        self.assertIn("w-0020", [w["id"] for w in new["workers"]])

    def test_removing_push_decision_after_archive_moves_task(self):
        git_task(self.current, "T-0020", "w-0020", intended="terminated", observed="terminated")
        commit_artifacts(self.current, "T-0020")
        push_decision(self.current, "T-0020")
        cand = self.candidate()
        find(cand["tasks"], "T-0020").update(user_actions=[], confirmed={"at": NOW})
        new = st.next_state(self.current, cand, NOW)
        self.assertNotIn("T-0020", [t["id"] for t in new["tasks"]])
        self.assertNotIn("w-0020", [w["id"] for w in new["workers"]])
        self.assertEqual(new["history"][0]["id"], "T-0020")
        self.assertEqual(new["history"][0]["archived_at"], NOW)

    def test_removing_push_decision_while_archive_refused_accepted(self):
        git_task(self.current, "T-0020", "w-0020", intended="terminated", observed="idle")
        commit_artifacts(self.current, "T-0020")
        push_decision(self.current, "T-0020")
        cand = self.candidate()
        find(cand["tasks"], "T-0020").update(user_actions=[], confirmed={"at": NOW})
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "running")

    def test_file_artifact_with_url_rejected(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        find(cand["tasks"], "T-0030")["artifacts"] = [{"kind": "file", "path": "/data/x/a.txt", "url": "https://x"}]
        self.assertRejected(cand, "must not have url")

    def test_file_artifact_outside_cwd_rejected(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        find(cand["tasks"], "T-0030")["artifacts"] = [{"kind": "file", "path": "/data/xy/a.txt"}]
        self.assertRejected(cand, "outside the worker cwd")

    def test_non_http_url_rejected(self):
        cand = self.candidate()
        find(cand["tasks"], "T-0003")["artifacts"][2]["url"] = "javascript:alert(1)"
        self.assertRejected(cand, "http")

    def test_status_derivation(self):
        cand = self.candidate()
        nongit_task(cand, "T-0040", "w-0040", "/d/run", "running", "running")
        cand["workers"].append(dict(find(cand["workers"], "w-0040"), id="w-0041", cwd="/d/pend", intended_state="queued", observed_state="none", session_id=None))
        find(cand["tasks"], "T-0040")["worker_ids"].append("w-0041")
        nongit_task(cand, "T-0041", "w-0042", "/d/wait", "queued", "none", session_id=None)
        nongit_task(cand, "T-0042", "w-0043", "/d/done", "terminated", "terminated")
        find(cand["tasks"], "T-0042").update(artifacts=[{"kind": "file", "path": "/d/done/out.txt"}], confirmed={"at": NOW})
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0003")["status"], "needs_user")
        self.assertEqual(find(new["tasks"], "T-0040")["status"], "running")
        self.assertEqual(find(new["tasks"], "T-0041")["status"], "waiting")
        self.assertNotIn("T-0042", [t["id"] for t in new["tasks"]])
        self.assertEqual(new["history"][0]["id"], "T-0042")

    def test_intended_archived_observed_idle_does_not_move(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        find(cand["tasks"], "T-0030")["artifacts"] = [{"kind": "file", "path": "/data/x/a.txt"}]
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0030")["status"], "running")

    def test_archived_truncated_to_20(self):
        self.current["history"] = [{"id": f"T-9{i:03d}", "title": "x", "artifacts": [], "archived_at": NOW} for i in range(20)]
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "terminated", "idle")
        find(self.current["tasks"], "T-0030")["artifacts"] = [{"kind": "file", "path": "/data/x/a.txt"}]
        cand = self.candidate()
        find(cand["tasks"], "T-0030")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0030")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(len(new["history"]), 20)
        self.assertEqual(new["history"][0]["id"], "T-0030")
        self.assertEqual(new["history"][-1]["id"], "T-9018")

    def test_last_report_shapes(self):
        cand = self.candidate()
        st.next_state(self.current, cand, NOW)
        del find(cand["workers"], "w-0004")["last_report"]["message_ref"]
        self.assertRejected(cand, "message_ref")
        cand = self.candidate()
        del find(cand["workers"], "w-0005")["last_report"]["error"]
        self.assertRejected(cand, "requires error")

    def test_waiting_nongit_task_stays_waiting_when_cwd_frees(self):
        nongit_task(self.current, "T-0005", "w-0006", "/Users/handlename/notes", "terminated", "idle")
        find(self.current["tasks"], "T-0005")["artifacts"] = [{"kind": "file", "path": "/Users/handlename/notes/a.txt"}]
        cand = self.candidate()
        find(cand["workers"], "w-0006")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        task = find(new["tasks"], "T-0004")
        self.assertEqual((task["status"], task["user_actions"]), ("waiting", []))
        # The "can start now" action an earlier version added goes with the next commit.
        for lang in st.WAITING_START:
            task["user_actions"] = [{"id": "UA-0009", "description": st.waiting_start_description("T-0004", lang), "since": NOW}]
            again = find(st.next_state(new, copy.deepcopy(new), NOW)["tasks"], "T-0004")
            self.assertEqual((again["status"], again["user_actions"]), ("waiting", []))

    def test_note_lang_and_reserved_prefixes_in_both_languages(self):
        self.assertEqual([st.note_lang(t) for t in ("README を直して", "Fix the README", "", None, "漢字")],
                         ["ja", "en", "en", "en", "ja"])
        for lang in st.WAITING_START:
            self.assertEqual(st._ua_add_op("T-0004", {"id": "UA-0001", "description": st.waiting_start_description("T-0004", lang)})
                             ["ua"]["detector"], "start_possible")
        state = fixture_state()
        add_project(state)
        task = find(state["tasks"], "T-0003")
        task["project_id"] = "P-0001"
        worker = find(state["workers"], "w-0004")
        worker.update(observed_state="idle", awaiting_since="2026-10-17T09:00:00+09:00",
                      last_report={"message_ref": "m1", "status": "awaiting_manager", "summary": "s", "next_action": "", "at": NOW},
                      review={"id": "R-0001", "state": "requested", "at": "2026-10-15T09:00:00+09:00"})
        kinds = lambda: sorted(e["kind"] for e in st.waits(state, NOW))
        self.assertEqual(kinds(), ["hub", "review"])
        task["user_actions"] = [{"id": "UA-0101", "description": "マネージャーの回答待ち w-0004 (T-0003 x)", "since": NOW},
                                {"id": "UA-0102", "description": "レビュー待ち w-0004 (T-0003 x)", "since": NOW}]
        self.assertEqual(kinds(), [])

    def test_waiting_task_starts_and_archives(self):
        nongit_task(self.current, "T-0005", "w-0006", "/Users/handlename/notes", "terminated", "idle")
        find(self.current["tasks"], "T-0005")["artifacts"] = [{"kind": "file", "path": "/Users/handlename/notes/a.txt"}]
        cand = self.candidate()
        find(cand["tasks"], "T-0005")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0006")["observed_state"] = "terminated"
        state = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(state["tasks"], "T-0004")["status"], "waiting")

        cand = copy.deepcopy(state)
        w7 = find(cand["workers"], "w-0007")
        w7.update(session_id="sess_7", intended_state="running", observed_state="running")
        state = st.next_state(state, cand, NOW)
        task = find(state["tasks"], "T-0004")
        self.assertEqual(task["user_actions"], [])
        self.assertEqual(task["status"], "running")

        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0004")["artifacts"] = [{"kind": "file", "path": "/Users/handlename/notes/b.txt"}]
        find(cand["workers"], "w-0007")["intended_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0004")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0007")["observed_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        self.assertNotIn("T-0004", [t["id"] for t in state["tasks"]])
        self.assertEqual(state["history"][0]["id"], "T-0004")

    def test_malformed_shapes_rejected_without_exceptions(self):
        mutations = [
            lambda c: find(c["tasks"], "T-0003")["artifacts"].append("oops"),
            lambda c: find(c["tasks"], "T-0003")["user_actions"].append(["x"]),
            lambda c: find(c["tasks"], "T-0003")["user_actions"][0].update(description=["x"]),
            lambda c: find(c["workers"], "w-0004").update(kind=["git"]),
            lambda c: find(c["workers"], "w-0004").update(cwd=None),
            lambda c: c["workers"].append(7),
            lambda c: c["tasks"][0].update(id=["T"]),
            lambda c: c["tasks"][0].update(worker_ids="w-0004"),
            lambda c: c["supervisor"].update(termination_consent="yes"),
            lambda c: c["history"][0].update(artifacts={"kind": "pr"}),
        ]
        for mutate in mutations:
            cand = self.candidate()
            mutate(cand)
            with self.assertRaises(st.StateError):
                st.next_state(self.current, cand, NOW)

    def test_no_start_action_while_cwd_still_busy(self):
        nongit_task(self.current, "T-0005", "w-0006", "/Users/handlename/notes", "running", "idle")
        cand = self.candidate()
        find(cand["tasks"], "T-0005")["artifacts"] = [{"kind": "file", "path": "/Users/handlename/notes/a.txt"}]
        find(cand["workers"], "w-0006")["intended_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0004")["user_actions"], [])
        self.assertTrue(st.cwd_busy(new, "/Users/handlename/notes"))

    def test_worktree_refused_git_task_needs_user_then_waits(self):
        git_task(self.current, "T-0050", "w-0050", intended="queued", observed="none")
        w = find(self.current["workers"], "w-0050")
        w["session_id"] = None
        cand = self.candidate()
        find(cand["tasks"], "T-0050")["user_actions"].append(
            {"id": "UA-0050", "description": "Open the repo /repo/a once in the app, then tell the supervisor", "since": NOW}
        )
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0050")["status"], "needs_user")
        cand2 = copy.deepcopy(new)
        find(cand2["tasks"], "T-0050")["user_actions"] = []
        self.assertEqual(find(st.next_state(new, cand2, NOW)["tasks"], "T-0050")["status"], "waiting")

    def test_unknown_observed_state_rejected(self):
        cand = self.candidate()
        find(cand["workers"], "w-0004")["observed_state"] = "unknown"
        self.assertRejected(cand, "invalid observed_state")

    def test_continues_validated(self):
        cand = self.candidate()
        find(cand["workers"], "w-0004")["continues"] = 2
        st.next_state(self.current, cand, NOW)
        for bad in (-1, "1", 1.5, True, None):
            cand = self.candidate()
            find(cand["workers"], "w-0004")["continues"] = bad
            self.assertRejected(cand, "continues must be a non-negative integer")

    def test_nested_nongit_cwds_conflict(self):
        cand = self.candidate()
        nongit_task(cand, "T-0010", "w-0010", "/Users/handlename/notes/sub", "running", "running")
        w7 = find(cand["workers"], "w-0007")
        w7["intended_state"], w7["observed_state"], w7["session_id"] = "running", "running", "sess_7"
        self.assertRejected(cand, "nested.*held by more than one worker")

    def test_sibling_prefix_cwds_do_not_conflict(self):
        cand = self.candidate()
        nongit_task(cand, "T-0010", "w-0010", "/Users/handlename/notesx", "running", "running")
        w7 = find(cand["workers"], "w-0007")
        w7["intended_state"], w7["observed_state"], w7["session_id"] = "running", "running", "sess_7"
        st.next_state(self.current, cand, NOW)

    def test_external_archive_without_user_action_keeps_task_needs_user(self):
        # Reviewer scenario: a commit-delivery worker is archived by hand and reconciliation
        # records observed archived without a user action or artifacts.
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="idle")
        cand = self.candidate()
        find(cand["workers"], "w-0020")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")
        self.assertIn("w-0020", [w["id"] for w in new["workers"]])
        self.assertNotIn("T-0020", [s["id"] for s in new["history"]])

        cand = copy.deepcopy(new)
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        commit_artifacts(cand, "T-0020")
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(new, cand, NOW)
        self.assertIn("push-decision", str(ctx.exception))
        push_decision(cand, "T-0020")
        verified = st.next_state(new, cand, NOW)
        self.assertEqual(find(verified["tasks"], "T-0020")["status"], "needs_user")

        cand = copy.deepcopy(verified)
        find(cand["tasks"], "T-0020").update(user_actions=[], confirmed={"at": NOW})
        done = st.next_state(verified, cand, NOW)
        self.assertEqual(done["history"][0]["id"], "T-0020")
        self.assertEqual(done["history"][0]["artifacts"], [])
        self.assertEqual(done["history"][0]["branches"], [{"ref": "/repo/a#claude/license-x1", "head": "abc1234", "pushed": False}])

    def test_external_archive_of_pending_worker_is_not_done(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "queued", "none", session_id=None)
        cand = self.candidate()
        find(cand["tasks"], "T-0030")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0030")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0030")["status"], "needs_user")

    def test_cancel_shape_validated(self):
        for bad in ("yes", {"at": NOW}, {"at": NOW, "reason": ""}, {"at": 1, "reason": "x"}):
            cand = self.candidate()
            find(cand["tasks"], "T-0004")["cancel"] = bad
            self.assertRejected(cand, "cancel must be")

    def test_cancel_rejected_while_worker_intended_running(self):
        cand = self.candidate()
        find(cand["tasks"], "T-0003")["cancel"] = {"at": NOW, "reason": "no longer needed"}
        self.assertRejected(cand, "cancelled but worker w-0004 is still intended running")

    def test_cancel_unstarted_task_archives_immediately(self):
        cand = self.candidate()
        find(cand["tasks"], "T-0004")["cancel"] = {"at": NOW, "reason": "no longer needed"}
        new = st.next_state(self.current, cand, NOW)
        self.assertNotIn("T-0004", [t["id"] for t in new["tasks"]])
        self.assertNotIn("w-0007", [w["id"] for w in new["workers"]])
        self.assertEqual(new["history"][0], {"id": "T-0004", "title": "Tidy notes folder", "request": "~/notes の重複ファイルを整理して",
                                              "artifacts": [], "archived_at": NOW, "cancelled": True, "reason": "no longer needed"})

    def test_cancel_waits_for_archive_observed_without_artifact_or_push_checks(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="idle")
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        for tid, wid in (("T-0020", "w-0020"), ("T-0030", "w-0030")):
            find(cand["tasks"], tid)["cancel"] = {"at": NOW, "reason": "failed"}
            find(cand["tasks"], tid)["user_actions"].append({"id": "UA-0" + wid[-3:], "description": "Answer the approval", "since": NOW})
            find(cand["workers"], wid)["intended_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")
        self.assertTrue(st.cwd_busy(new, "/data/x"))
        cand = copy.deepcopy(new)
        for wid in ("w-0020", "w-0030"):
            find(cand["workers"], wid)["observed_state"] = "terminated"
        done = st.next_state(new, cand, NOW)
        self.assertEqual([t["id"] for t in done["tasks"]], ["T-0003", "T-0004"])
        self.assertEqual({s["id"] for s in done["history"][:2]}, {"T-0020", "T-0030"})
        self.assertTrue(all(s["cancelled"] and s["reason"] == "failed" for s in done["history"][:2]))

    def test_cancel_still_requires_termination_consent(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        cand["supervisor"]["termination_consent"] = None
        find(cand["tasks"], "T-0030")["cancel"] = {"at": NOW, "reason": "x"}
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        self.assertRejected(cand, "termination_consent")

    def test_cancelled_waiting_task_gets_no_start_action(self):
        nongit_task(self.current, "T-0005", "w-0006", "/Users/handlename/notes", "terminated", "idle")
        find(self.current["tasks"], "T-0005")["artifacts"] = [{"kind": "file", "path": "/Users/handlename/notes/a.txt"}]
        nongit_task(self.current, "T-0006", "w-0008", "/Users/handlename/notes", "running", "idle")
        cand = self.candidate()
        find(cand["tasks"], "T-0005")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0006")["observed_state"] = "terminated"
        state = st.next_state(self.current, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0008")["intended_state"] = "terminated"
        find(cand["tasks"], "T-0006")["cancel"] = {"at": NOW, "reason": "x"}
        find(cand["tasks"], "T-0004")["cancel"] = {"at": NOW, "reason": "x"}
        find(cand["tasks"], "T-0004")["user_actions"] = [
            {"id": "UA-0009", "description": st.waiting_start_description("T-0004"), "since": NOW}]
        state = st.next_state(state, cand, NOW)
        self.assertNotIn("T-0004", [t["id"] for t in state["tasks"]])
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0008")["observed_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        self.assertEqual([t["id"] for t in state["tasks"]], ["T-0003"])


    def test_cancel_with_missing_worker_completes(self):
        # Re-review D: a cancelled task whose session vanished must not stay running.
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "missing")
        cand = self.candidate()
        find(cand["tasks"], "T-0030")["cancel"] = {"at": NOW, "reason": "session lost"}
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertNotIn("T-0030", [t["id"] for t in new["tasks"]])
        self.assertEqual(new["history"][0]["id"], "T-0030")
        self.assertTrue(new["history"][0]["cancelled"])
        self.assertFalse(st.cwd_busy(new, "/data/x"))

    def test_replacement_worker_finishes_task_with_missing_worker(self):
        # Re-review C3: the old missing worker is given up (intended archived) and a new worker completes.
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "missing")
        cand = self.candidate()
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        cand["workers"].append(dict(find(cand["workers"], "w-0030"), id="w-0031", session_id="sess_31",
                                    intended_state="running", observed_state="running"))
        find(cand["tasks"], "T-0030")["worker_ids"].append("w-0031")
        find(cand["tasks"], "T-0030")["artifacts"] = [{"kind": "file", "path": "/data/x/out.txt"}]
        state = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(state["tasks"], "T-0030")["status"], "running")
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0031")["intended_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0030")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0031")["observed_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        self.assertNotIn("T-0030", [t["id"] for t in state["tasks"]])
        self.assertEqual(state["history"][0]["id"], "T-0030")

    def test_verifying_external_archive_needs_no_termination_consent(self):
        # Re-review A2: the user archived the worker; recording it needs no consent.
        self.current["supervisor"]["termination_consent"] = None
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="terminated")
        cand = self.candidate()
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        commit_artifacts(cand, "T-0020")
        push_decision(cand, "T-0020")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")

    def test_cancel_after_external_archive_needs_no_termination_consent(self):
        # Re-review B: cancel a task whose worker the user archived in the app.
        self.current["supervisor"]["termination_consent"] = None
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="terminated")
        cand = self.candidate()
        find(cand["tasks"], "T-0020")["cancel"] = {"at": NOW, "reason": "abandoned"}
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(new["history"][0]["id"], "T-0020")
        self.assertTrue(new["history"][0]["cancelled"])

    def test_replace_missing_commit_worker_without_artifacts(self):
        # Re-review 2 C2: the missing worker is given up in the same candidate that adds its replacement.
        self.current["supervisor"]["termination_consent"] = None
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="missing")
        cand = self.candidate()
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        cand["workers"].append(dict(find(cand["workers"], "w-0020"), id="w-0021", session_id="sess_21",
                                    intended_state="running", observed_state="running"))
        find(cand["tasks"], "T-0020")["worker_ids"].append("w-0021")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "running")

    def test_replace_missing_nongit_worker_without_artifacts(self):
        # Re-review 2 C2b.
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "missing")
        cand = self.candidate()
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        cand["workers"].append(dict(find(cand["workers"], "w-0030"), id="w-0031", session_id="sess_31",
                                    intended_state="running", observed_state="running"))
        find(cand["tasks"], "T-0030")["worker_ids"].append("w-0031")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0030")["status"], "running")
        self.assertTrue(st.cwd_busy(new, "/data/x"))

    def test_cancel_missing_worker_without_termination_consent(self):
        # Re-review 2 D.
        self.current["supervisor"]["termination_consent"] = None
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "missing")
        cand = self.candidate()
        find(cand["tasks"], "T-0030")["cancel"] = {"at": NOW, "reason": "session lost"}
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertTrue(new["history"][0]["cancelled"])

    def test_running_worker_archive_still_requires_consent_and_artifacts(self):
        self.current["supervisor"]["termination_consent"] = None
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        self.assertRejected(cand, "lacks files artifacts")
        find(cand["tasks"], "T-0030")["artifacts"] = [{"kind": "file", "path": "/data/x/out.txt"}]
        self.assertRejected(cand, "termination_consent")

    def test_only_missing_archived_workers_do_not_finish_task(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "missing")
        cand = self.candidate()
        find(cand["workers"], "w-0030")["intended_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0030")["status"], "needs_user")
        self.assertNotIn("T-0030", [s["id"] for s in new["history"]])
        self.assertFalse(st.cwd_busy(new, "/data/x"))

    def test_missing_archived_plus_archived_replacement_completes(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "terminated", "missing")
        cand = self.candidate()
        cand["workers"].append(dict(find(cand["workers"], "w-0030"), id="w-0031", session_id="sess_31",
                                    intended_state="terminated", observed_state="idle"))
        find(cand["tasks"], "T-0030")["worker_ids"].append("w-0031")
        find(cand["tasks"], "T-0030")["artifacts"] = [{"kind": "file", "path": "/data/x/out.txt"}]
        state = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(state["tasks"], "T-0030")["status"], "running")
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0030")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0031")["observed_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        self.assertEqual(state["history"][0]["id"], "T-0030")
        self.assertNotIn("cancelled", state["history"][0])

    def pending_push(self):
        git_task(self.current, "T-0020", "w-0020", intended="terminated", observed="terminated")
        commit_artifacts(self.current, "T-0020")
        push_decision(self.current, "T-0020")

    def push_worker_candidate(self, text="push して PR を作って", message="claude/license-x1 を push して PR を作って"):
        cand = self.candidate()
        task = find(cand["tasks"], "T-0020")
        task["push_consent"] = {"text": text, "at": NOW}
        if message is not None:
            task["push_consent"]["message"] = message
        task["user_actions"] = []
        cand["workers"].append(dict(find(cand["workers"], "w-0020"), id="w-0021", session_id=None, delivery="push_pr",
                                    worktree_path=None, intended_state="queued", observed_state="none"))
        task["worker_ids"].append("w-0021")
        return cand

    def test_consent_message_accepted_while_resolving_push_decision(self):
        self.pending_push()
        new = st.next_state(self.current, self.push_worker_candidate(), NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "waiting")

    def test_consent_message_without_pending_push_decision_rejected(self):
        cand = self.candidate()
        find(cand["tasks"], "T-0003")["push_consent"]["message"] = "もう一度 push して PR を作ってよい"
        self.assertRejected(cand, "T-0003: push_consent.message may be set only while resolving a pending push decision")

    def test_consent_message_with_push_decision_kept_rejected(self):
        self.pending_push()
        cand = self.push_worker_candidate()
        push_decision(cand, "T-0020")
        self.assertRejected(cand, "only while resolving a pending push decision")

    def test_consent_text_not_in_message_rejected(self):
        self.pending_push()
        self.assertRejected(self.push_worker_candidate(text="PR は不要"), "push_consent.text quoted from push_consent.message")

    def test_consent_text_not_in_request_without_message_rejected(self):
        self.pending_push()
        self.assertRejected(self.push_worker_candidate(message=None), "push_consent.text quoted")

    def test_non_string_consent_message_rejected(self):
        self.pending_push()
        for bad in (["push"], 1, ""):
            self.assertRejected(self.push_worker_candidate(message=bad), "push_consent.message must be a non-empty string")

    def action_consent(self, cand, message="lint を直して push して", texts=None, action="AA-0050"):
        task = find(cand["tasks"], "T-0020")
        task["push_consent"] = {"text": "push して", "at": NOW, "message": message, "action": action}
        task["agent_actions"] = [{"id": "AA-0050", "description": "lint", "since": NOW,
                                  "texts": [message] if texts is None else texts}]
        return task

    def test_consent_from_agent_action_reuses_worker_without_push_decision(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="idle")
        cand = self.candidate()
        commit_artifacts(cand, "T-0020")
        self.action_consent(cand)
        find(cand["workers"], "w-0020")["delivery"] = "push_pr"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["push_consent"]["action"], "AA-0050")

    def test_consent_from_agent_action_with_new_push_worker_keeps_original(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="idle")
        cand = self.candidate()
        commit_artifacts(cand, "T-0020")
        task = self.action_consent(cand)
        task["kept"] = ["w-0020"]
        find(cand["workers"], "w-0020")["last_report"] = {"message_ref": "m1", "status": "done", "summary": "s",
                                                           "next_action": "", "at": NOW}
        cand["workers"].append(dict(find(cand["workers"], "w-0020"), id="w-0021", session_id=None, delivery="push_pr",
                                    worktree_path=None, intended_state="queued", observed_state="none"))
        task["worker_ids"].append("w-0021")
        st.next_state(self.current, cand, NOW)

    def test_consent_from_agent_action_must_quote_its_text(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="idle")
        for kw in ({"texts": ["lint を直して"]}, {"action": "AA-0051"}):
            cand = self.candidate()
            commit_artifacts(cand, "T-0020")
            self.action_consent(cand, **kw)
            find(cand["workers"], "w-0020")["delivery"] = "push_pr"
            self.assertRejected(cand, "only while resolving a pending push decision")

    def test_consent_action_must_be_an_agent_action_id(self):
        cand = self.candidate()
        find(cand["tasks"], "T-0003")["push_consent"].update(message="push して", action="UA-0001")
        self.assertRejected(cand, "push_consent.action must be an AA-NNNN id")

    def test_switching_running_commit_worker_with_message_rejected(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="running")
        cand = self.candidate()
        find(cand["tasks"], "T-0020")["push_consent"] = {"text": "push して", "at": NOW, "message": "push して"}
        find(cand["workers"], "w-0020")["delivery"] = "push_pr"
        self.assertRejected(cand, "only while resolving a pending push decision")

    def test_new_push_worker_flow_archives_task(self):
        self.pending_push()
        state = st.next_state(self.current, self.push_worker_candidate(), NOW)
        w = find(state["workers"], "w-0021")
        self.assertEqual((w["branch"], w["base_branch"]), ("claude/license-x1", "main"))
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0021").update(session_id="sess_21", intended_state="running", observed_state="running")
        state = st.next_state(state, cand, NOW)
        self.assertEqual(find(state["tasks"], "T-0020")["status"], "running")
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0020")["artifacts"].append({"kind": "pr", "url": "https://github.com/org/a/pull/7"})
        find(cand["workers"], "w-0021")["intended_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0020")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0021")["observed_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        self.assertNotIn("T-0020", [t["id"] for t in state["tasks"]])
        self.assertEqual(state["history"][0]["id"], "T-0020")

    def test_reuse_push_worker_flow(self):
        git_task(self.current, "T-0020", "w-0020", intended="terminated", observed="idle")
        commit_artifacts(self.current, "T-0020")
        push_decision(self.current, "T-0020")
        find(self.current["tasks"], "T-0020")["user_actions"].append(
            {"id": "UA-0101", "description": "Close w-0020 from the screen or unpin it", "since": NOW})
        cand = self.candidate()
        task = find(cand["tasks"], "T-0020")
        task["push_consent"] = {"text": "push して", "at": NOW, "message": "やっぱり push して"}
        task["user_actions"] = []
        find(cand["workers"], "w-0020").update(delivery="push_pr", intended_state="running", continues=0)
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "running")

    def test_archived_stub_push_flow(self):
        self.current["history"].insert(0, {"id": "T-0019", "title": "old", "archived_at": NOW, "artifacts": [
            {"kind": "branch", "label": "a", "ref": "/repo/a#claude/license-x1"},
            {"kind": "commit", "label": "a", "ref": "abc123"},
        ]})
        cand = self.candidate()
        git_task(cand, "T-0060", "w-0060", delivery="push_pr", intended="queued", observed="none")
        task = find(cand["tasks"], "T-0060")
        task["request"] = "T-0019 の claude/license-x1 を push して PR を作ってよい"
        task["push_consent"] = {"text": "push して PR を作ってよい", "at": NOW}
        task["artifacts"] = copy.deepcopy(cand["history"][0]["artifacts"])
        find(cand["workers"], "w-0060")["session_id"] = None
        state = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(state["tasks"], "T-0060")["status"], "waiting")
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0060").update(session_id="sess_60", intended_state="terminated", observed_state="idle")
        with self.assertRaisesRegex(st.StateError, "lacks push_pr artifacts"):
            st.next_state(state, cand, NOW)
        find(cand["tasks"], "T-0060")["artifacts"].append({"kind": "pr", "url": "https://github.com/org/a/pull/8"})
        state = st.next_state(state, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0060")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0060")["observed_state"] = "terminated"
        state = st.next_state(state, cand, NOW)
        self.assertEqual(state["history"][0]["id"], "T-0060")

    def test_followups_field_is_rejected(self):
        for owner in ("task", "stub"):
            with self.subTest(owner=owner):
                cand = self.candidate()
                (find(cand["tasks"], "T-0004") if owner == "task" else cand["history"][0])["followups"] = [{"text": "a", "at": NOW}]
                self.assertRejected(cand, "followups was removed in schema_version 3")
        cand = self.candidate()
        cand["history"][0]["request"] = ["x"]
        self.assertRejected(cand, "history T-0002: request must be a string")

    def test_request_change_accepted(self):
        # The request is the note's 概要, which the user may edit; it is no longer compared across commits.
        cand = self.candidate()
        find(cand["tasks"], "T-0004")["request"] = "~/notes を整理して"
        st.next_state(self.current, cand, NOW)

    def stub(self, task_id="T-0019", request="fix the LICENSE year", **extra):
        stub = {"id": task_id, "title": "old", "request": request, "archived_at": NOW, "artifacts": [
            {"kind": "branch", "label": "a", "ref": "/repo/a#claude/license-old"},
            {"kind": "commit", "label": "a", "ref": "old111"},
            {"kind": "pr", "url": PR42},
        ]}
        stub.update(extra)
        return stub

    def revived(self, state):
        git_task(state, "T-0019", "w-0019", intended="queued", observed="none")
        find(state["workers"], "w-0019")["session_id"] = None
        return find(state["tasks"], "T-0019")

    def test_revive_stub_with_same_request(self):
        self.current["history"].insert(0, self.stub())
        cand = self.candidate()
        self.revived(cand)
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0019")["status"], "waiting")
        self.assertEqual(new["history"][0]["id"], "T-0019")

    def test_revive_rejected_unless_non_cancelled_stub_with_same_uid(self):
        for stub, uid in ((self.stub(uid="20261101_000000"), "20261102_000000"), (self.stub(uid="20261101_000000"), None),
                          (self.stub(cancelled=True, reason="x", uid="u"), "u")):
            with self.subTest(stub=stub, uid=uid):
                self.current = fixture_state()
                self.current["history"].insert(0, stub)
                cand = self.candidate()
                self.revived(cand)["uid"] = uid
                self.assertRejected(cand, "T-0019: id is a history stub; revive only a non-cancelled stub with the same uid")
        self.current = fixture_state()
        self.current["history"].insert(0, self.stub(request="別の依頼", uid="u"))
        cand = self.candidate()
        self.revived(cand)["uid"] = "u"
        st.next_state(self.current, cand, NOW)

    def test_rearchive_replaces_stub_and_concatenates_artifacts(self):
        self.current["history"].insert(0, self.stub())
        task = self.revived(self.current)
        find(self.current["workers"], "w-0019").update(session_id="sess_19", intended_state="terminated", observed_state="idle")
        task["artifacts"] = [{"kind": "branch", "label": "a", "ref": "/repo/a#claude/license-new"},
                             {"kind": "commit", "label": "a", "ref": "new222"}]
        cand = self.candidate()
        find(cand["tasks"], "T-0019")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0019")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertNotIn("T-0019", [t["id"] for t in new["tasks"]])
        stubs = [s for s in new["history"] if s["id"] == "T-0019"]
        self.assertEqual(len(stubs), 1)
        self.assertIs(new["history"][0], stubs[0])
        refs = [a.get("ref") or a.get("url") for a in stubs[0]["artifacts"]]
        self.assertEqual(refs, ["/repo/a#claude/license-old", "old111", PR42, "/repo/a#claude/license-new", "new222"])
        self.assertEqual([a["ref"] for a in stubs[0]["artifacts"] if a["kind"] == "branch"][-1], "/repo/a#claude/license-new")
        self.assertEqual(stubs[0]["request"], "fix the LICENSE year")
        self.assertNotIn("followups", stubs[0])

    def test_revived_task_new_pr_urls_returns_only_new_pr(self):
        self.current["history"].insert(0, self.stub())
        cand = self.candidate()
        self.revived(cand)["artifacts"] = [{"kind": "branch", "label": "a", "ref": "/repo/a#claude/license-new"},
                                           {"kind": "commit", "label": "a", "ref": "new222"},
                                           {"kind": "pr", "url": PR43}]
        self.assertEqual(st.new_pr_urls(self.current, cand), [("T-0019", PR43)])
        state = st.next_state(self.current, cand, NOW)
        self.assertEqual(st.new_pr_urls(state, copy.deepcopy(state)), [])

    def replace(self, cand, old_id, new_id, **successor):
        old = find(cand["workers"], old_id)
        fresh = dict(old, id=new_id, session_id=None, intended_state="queued", observed_state="none", observed_at=None,
                     last_report=None)
        fresh.update(successor)
        old.update(intended_state="terminated", replaced_by=new_id)
        cand["workers"].append(fresh)
        find(cand["tasks"], old["task_id"])["worker_ids"].append(new_id)
        return fresh

    def test_replace_missing_nongit_worker_gets_no_waiting_action(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "missing")
        cand = self.candidate()
        self.replace(cand, "w-0030", "w-0031")
        new = st.next_state(self.current, cand, NOW)
        task = find(new["tasks"], "T-0030")
        self.assertEqual(task["user_actions"], [])
        self.assertEqual(task["status"], "waiting")

    def test_replace_missing_git_worker_gets_no_waiting_action(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="missing")
        cand = self.candidate()
        self.replace(cand, "w-0020", "w-0021")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["user_actions"], [])
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "waiting")

    def test_replace_external_archive_of_commit_worker_needs_no_push_decision_or_artifacts(self):
        self.current["supervisor"]["termination_consent"] = None
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="terminated")
        cand = self.candidate()
        self.replace(cand, "w-0020", "w-0021")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "waiting")

    def test_replace_still_requires_termination_consent_for_a_live_worker(self):
        self.current["supervisor"]["termination_consent"] = None
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="idle")
        cand = self.candidate()
        self.replace(cand, "w-0020", "w-0021")
        self.assertRejected(cand, "termination requested without supervisor.termination_consent")

    def test_replace_push_only_worker(self):
        self.pending_push()
        state = st.next_state(self.current, self.push_worker_candidate(), NOW)
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0021").update(session_id="sess_21", intended_state="running", observed_state="running")
        state = st.next_state(state, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0021")["observed_state"] = "terminated"
        fresh = self.replace(cand, "w-0021", "w-0022")
        self.assertEqual((fresh["delivery"], fresh["branch"]), ("push_pr", "claude/license-x1"))
        state = st.next_state(state, cand, NOW)
        self.assertEqual(find(state["tasks"], "T-0020")["status"], "waiting")

    def test_replacement_keeps_inherited_base_branch(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="missing")
        find(self.current["workers"], "w-0020")["base_branch"] = "origin/claude/license-x0"
        cand = self.candidate()
        self.replace(cand, "w-0020", "w-0021", branch=None, worktree_path=None)
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["workers"], "w-0021")["base_branch"], "origin/claude/license-x0")
        self.assertEqual(find(new["workers"], "w-0020")["replaced_by"], "w-0021")

    def test_invalid_replaced_by_rejected(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="missing")
        git_task(self.current, "T-0021", "w-0030", intended="running", observed="running")
        cases = [
            ("w-0030", "terminated", "replaced_by w-0030 must name another worker of the same task"),
            ("w-0020", "terminated", "replaced_by w-0020 must name another worker of the same task"),
            ("w-9999", "terminated", "replaced_by w-9999 must name another worker of the same task"),
            ("w-0021", "running", "w-0020: replaced_by requires intended_state terminated"),
            (7, "terminated", "replaced_by must be a string"),
        ]
        for target, intended, pattern in cases:
            with self.subTest(target=target, intended=intended):
                cand = self.candidate()
                self.replace(cand, "w-0020", "w-0021")
                find(cand["workers"], "w-0020").update(replaced_by=target, intended_state=intended)
                self.assertRejected(cand, pattern)

    def test_replaced_by_cycle_rejected(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="missing")
        cand = self.candidate()
        self.replace(cand, "w-0020", "w-0021")
        find(cand["workers"], "w-0021").update(intended_state="terminated", observed_state="missing", replaced_by="w-0020")
        self.assertRejected(cand, "replaced_by chain loops")

    def test_replace_worker_already_archived_with_result_rejected(self):
        for observed in ("terminated", "missing"):
            with self.subTest(observed=observed):
                self.setUp()
                git_task(self.current, "T-0020", "w-0020", intended="terminated", observed=observed)
                commit_artifacts(self.current, "T-0020")
                push_decision(self.current, "T-0020")
                cand = self.candidate()
                self.replace(cand, "w-0020", "w-0021")
                self.assertRejected(cand, "w-0020: replaced_by cannot be added to a worker already intended terminated")

    def test_replaced_external_archive_and_given_up_successor_need_user(self):
        git_task(self.current, "T-0020", "w-0020", intended="running", observed="terminated")
        cand = self.candidate()
        self.replace(cand, "w-0020", "w-0021", session_id="sess_21", intended_state="terminated", observed_state="missing")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")
        self.assertNotIn("T-0020", [s["id"] for s in new["history"]])

    def test_reappeared_replaced_nongit_worker_must_stay_missing(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "missing")
        cand = self.candidate()
        self.replace(cand, "w-0030", "w-0031", session_id="sess_31", intended_state="running", observed_state="running")
        state = st.next_state(self.current, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["workers"], "w-0030")["observed_state"] = "idle"
        with self.assertRaisesRegex(st.StateError, "held by more than one worker"):
            st.next_state(state, cand, NOW)
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0030")["next_action"] = "w-0030 reappeared; archive it"
        st.next_state(state, cand, NOW)


GUARD_TAIL = "The supervisor does not change repositories"

BASH_BLOCK = [
    "git commit -m x",
    "git -C /repo push origin b",
    "cd /repo && git push",
    "FOO=1 git add .",
    "/usr/bin/git reset --hard",
    "echo a#b; git push",
    "git status\ngit push",
    "git status &&\n git push",
    "git status;\ngit push",
    "git status\n\ngit push",
    "git -C /repo \\\n push",
    "echo ok\ngit push",
    "git worktree add ../w",
    "git tag v1",
    "git branch -D b",
    "git symbolic-ref -d HEAD",
    "git symbolic-ref HEAD refs/heads/x",
    "git config set user.name x",
    "git config --unset user.name",
    "git config user.name x",
    "git diff --output=/tmp/x",
    "git log --output /tmp/x",
    "git reflog expire --all",
    "git fetch",
    "jj commit -m x",
    "jj describe -m x",
    "jj -R ~/supervisor git push",
    "gh pr create --title t --body b",
    "gh pr merge 1",
    "gh issue create",
    "gh api -X POST repos/o/r/issues",
    "gh api repos/o/r/issues -f title=x",
    "bash -c 'git push'",
    "bash -lc 'git push'",
    "sh -ec 'git commit -m x'",
    "echo $(git push)",
    'echo "$(git push)"',
    "echo `git commit`",
    'echo "unbalanced git push',
    "git tag -d v1",
    "git tag -a v1 --contains x",
    "git branch --format=x newb",
    "git branch --format x newb",
    "jj ci -m x",
    "jj b set main",
    "jj operation restore x",
    "gh pr -R o/r merge 5",
    "gh pr --repo o/r merge 5",
    "gh pr --repo=o/r merge 5",
    "gh pr new",
    "gh issue -R o/r comment 1 --body x",
    "gh api -XDELETE repos/o/r/issues/1",
    "gh api -X=DELETE repos/o/r/issues/1",
    "gh api -iXDELETE repos/o/r/issues/1",
    "gh api -iX DELETE repos/o/r/issues/1",
    "gh api --method=DELETE repos/o/r/issues/1",
    "gh api -X GET -X DELETE repos/o/r/issues/1",
    "gh api repos/o/r/issues -ftitle=x",
    "gh api repos/o/r/issues -Fn=1",
]

BASH_ALLOW = [
    "git -C /repo status --porcelain",
    "git status\ngit log -1",
    "git -C /repo \\\n status --porcelain",
    "git rev-parse @{u}",
    "git log --format=%H -1",
    "git diff --output-indicator-new=+ HEAD",
    "git rev-list --count main..HEAD",
    "git ls-remote origin refs/heads/b",
    "git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null",
    "git remote -v 2>&1",
    "git remote get-url origin",
    "git branch --list b",
    "git stash show",
    "git config get user.email",
    "git config user.email",
    "git config --get user.email",
    "git log --grep=push",
    "gh pr view 1 --json state | grep MERGED",
    "gh api repos/o/r/pulls/1",
    "gh api -X GET search/issues -f q=x",
    "jj st",
    "jj -R ~/supervisor log",
    'echo "git push"',
    "git ci -m x",
    'echo "unbalanced',
    "git tag",
    "git tag -l 'v*'",
    "git tag --contains abc",
    "git branch --format '%(refname)'",
    "git branch --sort committerdate --format '%(refname)' --list 'a*'",
    "jj b list",
    "jj operation log",
    "gh pr -R o/r view 5",
    "gh pr --repo o/r list",
    "gh api --method=GET search/issues -f q=x",
    "gh api -XGET search/issues -fq=x",
    "gh api -i repos/o/r/pulls/1",
]


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.dir = root / "sup"
        self.config = root / "config"
        self.outside = root / "outside"
        for d in (self.dir / ".supervisor", self.config, self.outside):
            d.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def path(self, path, cwd=None, tmp_dirs=()):
        return st.path_violation(str(path), str(cwd or self.dir), str(self.dir), str(self.config), list(tmp_dirs))

    def decide(self, tool, value, env=None, **extra):
        key = st.GUARD_INPUT_KEYS.get(tool, "file_path")
        payload = dict({"tool_name": tool, "tool_input": {key: value}, "cwd": str(self.dir)}, **extra)
        return st.guard_decision(payload, str(self.dir), env or {"CLAUDE_CONFIG_DIR": str(self.config)})

    def test_bash_block(self):
        for command in BASH_BLOCK:
            with self.subTest(command=command):
                self.assertTrue(st.bash_violations(command))
                message = self.decide("Bash", command)
                self.assertTrue(message.startswith("[session-supervisor guard] blocked: "), message)
                self.assertIn(GUARD_TAIL, message)

    def test_bash_allow(self):
        commands = BASH_ALLOW + [
            f"python3 {self.dir}/.supervisor/state_tool.py commit --state {self.dir}/state.json --candidate {self.dir}/state.next.json",
            f"cp {self.dir}/state.json {self.dir}/state.next.json",
            f"zed '{self.dir}'",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(st.bash_violations(command), [])
                self.assertIsNone(self.decide("Bash", command))

    def test_prepare_dir_commands_are_allowed(self):
        script = self.dir / ".supervisor" / "state_tool.py"
        for url in ("https://github.com/org/repo-a", "git@github.com:org/repo-a.git", "https://github.com/org/git"):
            command = f"python3 {script} prepare-dir --claude-md {self.dir}/CLAUDE.md --clone {url}"
            with self.subTest(command=command):
                self.assertEqual(st.bash_violations(command), [])
                self.assertIsNone(self.decide("Bash", command))
        self.assertIsNone(self.decide("Bash", f"python3 {script} prepare-dir --claude-md {self.dir}/CLAUDE.md --work T-0001-notes"))

    def test_block_message_names_the_subcommand(self):
        self.assertIn("blocked: git push (", self.decide("Bash", "git -C /repo push origin b"))
        self.assertIn("gh pr create (", self.decide("Bash", "gh pr create"))

    def test_path_block(self):
        link = self.dir / "link"
        link.symlink_to(self.outside, target_is_directory=True)
        cases = [
            (self.outside / "x.txt", None),
            ("../x", self.dir),
            (link / "x.txt", None),
            (self.dir / ".claude" / "settings.json", None),
            (self.dir / "state.json", None),
            (self.dir / ".supervisor" / "state_tool.py", None),
            (self.dir / ".supervisor" / "svctl", None),
            (self.config / "plans" / "p.md", None),
            (self.config / "settings.json", None),
        ]
        for path, cwd in cases:
            with self.subTest(path=str(path)):
                self.assertIsNotNone(self.path(path, cwd))

    def test_path_allow(self):
        cases = [
            (self.dir / "state.next.json", ()),
            (self.dir / ".supervisor" / "observations" / "verify-w-0001.json", ()),
            ("state.next.json", ()),
            (self.config / "projects" / "x" / "memory" / "m.md", ()),
            (self.outside / "scratch" / "n.txt", (str(self.outside),)),
        ]
        for path, tmp_dirs in cases:
            with self.subTest(path=str(path)):
                self.assertIsNone(self.path(path, tmp_dirs=tmp_dirs))

    def test_tool_routing(self):
        outside = "/nonexistent-sv-guard/x.ipynb"
        for tool in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.assertIn(f"blocked: {tool} /nonexistent-sv-guard/x.ipynb (outside", self.decide(tool, outside))
        self.assertIsNone(self.decide("Edit", str(self.dir / "state.next.json")))
        self.assertIsNone(self.decide("Write", "/tmp/sv-guard-scratch.txt"))

    def test_memory_dir_with_and_without_config_env(self):
        self.assertIsNone(self.decide("Write", str(self.config / "projects" / "x" / "memory" / "m.md")))
        self.assertIsNotNone(self.decide("Write", str(self.config / "plans" / "p.md")))
        home = self.config.parent / "home"
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertIsNone(self.decide("Write", str(home / ".claude" / "projects" / "x" / "memory" / "m.md"), env={"TMPDIR": ""}))
            self.assertIsNotNone(self.decide("Write", str(home / ".claude" / "plans" / "p.md"), env={"TMPDIR": ""}))

    def test_unknown_tool_missing_fields_and_agent_id(self):
        self.assertIsNone(self.decide("Read", "/etc/hosts"))
        self.assertIsNone(st.guard_decision({"tool_name": "Bash"}, str(self.dir), {}))
        self.assertIsNone(st.guard_decision({"tool_name": "Edit", "tool_input": "x"}, str(self.dir), {}))
        self.assertIsNone(self.decide("Bash", "git status", agent_id="a1", agent_type="observer"))
        self.assertIsNotNone(self.decide("Bash", "git push", agent_id="a1", agent_type="observer"))

    def installed_command(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(self.dir)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        settings = json.loads((self.dir / ".claude" / "settings.json").read_text(encoding="utf-8"))
        return settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

    def run_hook(self, command, stdin):
        return subprocess.run(command, shell=True, input=stdin, capture_output=True, text=True)

    def test_wrapper_blocks_with_exit_2(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": str(self.dir)})
        proc = self.run_hook(self.installed_command(), payload)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("[session-supervisor guard] blocked: git push", proc.stderr)
        allowed = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(self.dir)})
        self.assertEqual(self.run_hook(self.installed_command(), allowed).returncode, 0)

    def test_wrapper_fails_open(self):
        command = self.installed_command()
        proc = self.run_hook(command, "{not json")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("[session-supervisor guard] warning:", proc.stderr)
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push"}})
        script = self.dir / ".supervisor" / "state_tool.py"
        script.write_text("import argparse\np = argparse.ArgumentParser()\np.add_subparsers(required=True).add_parser('digest')\np.parse_args()\n", encoding="utf-8")
        self.assertEqual(self.run_hook(command, payload).returncode, 0)
        script.unlink()
        self.assertEqual(self.run_hook(command, payload).returncode, 0)


class CommitCliTest(unittest.TestCase):
    def setUp(self):
        self.env = VaultEnv(self)
        self.env.add_task("T-0003", "w-0004", U1)
        self.env.save()
        self.dir = self.env.dir
        self.state = self.env.state_path
        self.cand = self.dir / "state.next.json"

    def run_commit(self, candidate):
        self.cand.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(["commit", "--state", str(self.state), "--candidate", str(self.cand)])
        return code, out.getvalue(), err.getvalue()

    def current(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def test_commit_writes_and_leaves_no_temp_files(self):
        code, out, err = self.run_commit(self.current())
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["rev"], 1)
        self.assertEqual(self.current()["rev"], 1)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".tmp-")], [])

    def test_one_of_two_concurrent_commits_fails(self):
        self.cand.write_text(st.serialize(self.current()), encoding="utf-8")
        argv = [sys.executable, st.__file__, "commit", "--state", str(self.state), "--candidate", str(self.cand)]
        lock = os.open(self.dir, os.O_RDONLY)
        fcntl.flock(lock, fcntl.LOCK_EX)
        procs = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        time.sleep(1)
        self.assertEqual([p.poll() for p in procs], [None, None])
        os.close(lock)
        errors = [p.communicate(timeout=30)[1] for p in procs]
        self.assertEqual(sorted(p.returncode for p in procs), [0, 1], errors)
        self.assertIn("rev", "".join(errors))
        self.assertEqual(self.current()["rev"], 1)

    def test_legacy_dashboard_record_is_dropped(self):
        cand = self.current()
        cand["supervisor"]["dashboard"] = {"url": "https://claude.ai/artifact/x", "path": str(self.dir / "dashboard.html")}
        self.state.write_text(st.serialize(cand), encoding="utf-8")
        code, _, err = self.run_commit(self.current())
        self.assertEqual(code, 0, err)
        self.assertNotIn("dashboard", self.current()["supervisor"])

    def test_failure_leaves_files_unchanged(self):
        self.run_commit(self.current())
        before_state = self.state.read_bytes()
        cand = self.current()
        cand["rev"] = 99
        code, out, err = self.run_commit(cand)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("error:", err)
        self.assertEqual(self.state.read_bytes(), before_state)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".tmp-")], [])

    def test_malformed_candidate_is_an_error_line(self):
        cand = self.current()
        cand["tasks"][0]["worker_ids"] = "oops"
        code, out, err = self.run_commit(cand)
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("error:"), err)
        self.assertNotIn("Traceback", err)
        for bad in ([], "x", None):
            code, _, err = self.run_commit(bad)
            self.assertEqual(code, 1)
            self.assertTrue(err.startswith("error:"), err)


def no_result(worker_id, summary="investigated only, nothing kept"):
    return {"worker_id": worker_id, "summary": summary, "at": NOW}


class NoResultTest(unittest.TestCase):
    def setUp(self):
        self.current = fixture_state()

    def candidate(self):
        return copy.deepcopy(self.current)

    def assertRejected(self, candidate, pattern):
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(self.current, candidate, NOW)
        self.assertRegex(str(ctx.exception), pattern)

    def archive_with_no_result(self, cand, task_id, worker_id):
        find(cand["workers"], worker_id)["intended_state"] = "terminated"
        find(cand["tasks"], task_id)["no_result"] = [no_result(worker_id)]

    def second_git_worker(self, state, task_id, worker_id, branch="claude/license-x2"):
        first = find(state["workers"], find(state["tasks"], task_id)["worker_ids"][0])
        state["workers"].append(dict(first, id=worker_id, session_id="sess_" + worker_id, handle=worker_id,
                                     title=worker_id, branch=branch))
        find(state["tasks"], task_id)["worker_ids"].append(worker_id)

    def test_commit_no_result_archive_accepted(self):
        git_task(self.current, "T-0020", "w-0020")
        cand = self.candidate()
        self.archive_with_no_result(cand, "T-0020", "w-0020")
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "running")
        cand = copy.deepcopy(new)
        find(cand["tasks"], "T-0020")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0020")["observed_state"] = "terminated"
        new = st.next_state(new, cand, NOW)
        self.assertNotIn("T-0020", [t["id"] for t in new["tasks"]])
        self.assertEqual(new["history"][0]["no_result"], [no_result("w-0020")])

    def test_files_no_result_archive_accepted(self):
        nongit_task(self.current, "T-0030", "w-0030", "/data/x", "running", "idle")
        cand = self.candidate()
        self.archive_with_no_result(cand, "T-0030", "w-0030")
        st.next_state(self.current, cand, NOW)

    def test_push_pr_no_result_archive_accepted(self):
        git_task(self.current, "T-0020", "w-0020", delivery="push_pr")
        find(self.current["tasks"], "T-0020")["push_consent"] = {"text": "fix", "at": NOW}
        cand = self.candidate()
        self.archive_with_no_result(cand, "T-0020", "w-0020")
        st.next_state(self.current, cand, NOW)

    def test_archive_without_artifacts_or_no_result_rejected(self):
        git_task(self.current, "T-0020", "w-0020")
        cand = self.candidate()
        push_decision(cand, "T-0020")
        find(cand["workers"], "w-0020")["intended_state"] = "terminated"
        self.assertRejected(cand, "lacks commit artifacts")

    def test_no_result_of_other_worker_does_not_exempt(self):
        git_task(self.current, "T-0020", "w-0020")
        self.second_git_worker(self.current, "T-0020", "w-0021")
        cand = self.candidate()
        self.archive_with_no_result(cand, "T-0020", "w-0020")
        find(cand["workers"], "w-0021")["intended_state"] = "terminated"
        self.assertRejected(cand, "w-0021: termination requested but task lacks commit artifacts")
        find(cand["tasks"], "T-0020")["artifacts"] = [
            {"kind": "branch", "label": "a", "ref": "/repo/a#claude/license-x2"},
            {"kind": "commit", "label": "a", "ref": "abc123"},
        ]
        self.assertRejected(cand, "w-0021: commit delivery termination requires a push-decision user_action")

    def test_no_result_requires_archived_non_replaced_worker(self):
        git_task(self.current, "T-0020", "w-0020")
        self.second_git_worker(self.current, "T-0020", "w-0021")
        cases = {
            "running": lambda c: None,
            "replaced": lambda c: find(c["workers"], "w-0020").update(intended_state="terminated", replaced_by="w-0021"),
            "unknown": lambda c: find(c["tasks"], "T-0020").update(no_result=[no_result("w-0099")]),
            "duplicate": lambda c: find(c["tasks"], "T-0020").update(no_result=[no_result("w-0020"), no_result("w-0020")]),
            "other task": lambda c: find(c["tasks"], "T-0020").update(no_result=[no_result("w-0004")]),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                cand = self.candidate()
                find(cand["tasks"], "T-0020")["no_result"] = [no_result("w-0020")]
                if name != "running":
                    find(cand["workers"], "w-0020")["intended_state"] = "terminated"
                mutate(cand)
                self.assertRejected(cand, "no_result w-00[0-9]+ must name a terminated, non-replaced worker of the task once")

    def test_no_result_shape_validated(self):
        for bad in ("x", [1], [{"worker_id": "w-0004", "summary": "", "at": NOW}], [{"worker_id": "w-0004", "at": NOW}],
                    [{"worker_id": "w-0004", "summary": "s", "at": 1}]):
            for owner in ("task", "stub"):
                with self.subTest(bad=bad, owner=owner):
                    cand = self.candidate()
                    (find(cand["tasks"], "T-0004") if owner == "task" else cand["history"][0])["no_result"] = bad
                    self.assertRejected(cand, "no_result must be a list of")

    def test_no_result_carried_into_stub_and_concatenated_on_revival(self):
        git_task(self.current, "T-0020", "w-0020", intended="terminated", observed="idle")
        find(self.current["tasks"], "T-0020")["no_result"] = [no_result("w-0020", "first")]
        cand = self.candidate()
        find(cand["tasks"], "T-0020")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0020")["observed_state"] = "terminated"
        state = st.next_state(self.current, cand, NOW)
        self.assertEqual(state["history"][0]["no_result"], [no_result("w-0020", "first")])
        cand = copy.deepcopy(state)
        git_task(cand, "T-0020", "w-0020", intended="terminated", observed="terminated")
        find(cand["tasks"], "T-0020").update(no_result=[no_result("w-0020", "second")], confirmed={"at": NOW})
        state = st.next_state(state, cand, NOW)
        stubs = [s for s in state["history"] if s["id"] == "T-0020"]
        self.assertEqual(len(stubs), 1)
        self.assertEqual([n["summary"] for n in stubs[0]["no_result"]], ["first", "second"])
        self.assertNotIn("w-0020", [w["id"] for w in state["workers"]])
        self.assertEqual(st.validate(state), [])
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0004")["cancel"] = {"at": NOW, "reason": "x"}
        state = st.next_state(state, cand, NOW)
        self.assertNotIn("no_result", find(state["history"], "T-0004"))

class DigestTest(unittest.TestCase):
    def test_contents(self):
        text = st.digest(fixture_state(), "/Users/handlename/supervisor/state.json")
        self.assertLessEqual(len(text), 10000)
        for needle in ("/Users/handlename/supervisor/state.json",
                       "sess_sup_01", "sess_sup_02", "UA-0002", "T-0004", "w-0004 idle"):
            self.assertIn(needle, text)
        self.assertNotIn("sess_abc123", text)

    def test_limit(self):
        state = fixture_state()
        state["tasks"][0]["next_action"] = "x" * 20000
        text = st.digest(state, "/s/state.json")
        self.assertLessEqual(len(text), 10000)
        self.assertIn("/s/state.json", text)
        self.assertIn("truncated", text)

    def test_limit_cuts_at_a_line_and_names_the_tasks_not_shown(self):
        state = fixture_state()
        base = dict(state["tasks"][0], user_actions=[])
        for count, named in ((60, None), (2000, st.DIGEST_OMITTED_IDS)):
            state["tasks"] = [dict(base, id=f"T-{i:04d}", next_action="x" * 300) for i in range(1, count + 1)]
            with self.subTest(count=count):
                full = st.digest(state, "/s/state.json", limit=10 ** 9).split("\n")
                text = st.digest(state, "/s/state.json")
                self.assertLessEqual(len(text), 10000)
                *kept, last = text.split("\n")
                self.assertEqual(kept, full[:len(kept)])
                omitted = [re.search(r"T-\d{4}", line).group() for line in full[len(kept):]]
                self.assertEqual(re.findall(r"T-\d{4}", last), omitted[:named])
                self.assertEqual(", ...;" in last, named is not None)
                self.assertTrue(last.endswith("read /s/state.json)"), last)

    def test_broken_or_missing_state_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "state.json"
            broken.write_text("{not json", encoding="utf-8")
            for path in (broken, Path(tmp) / "missing.json"):
                proc = subprocess.run([sys.executable, str(SCRIPT), "digest", "--state", str(path)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(len(proc.stdout.strip().splitlines()), 1)


def criterion(text, result="met", evidence="checked"):
    return {"text": text, "result": result, "evidence": evidence}


class CriteriaTest(unittest.TestCase):
    NOTE = "\n- テストが通る\n- PR がマージされている\n"
    ALL = [criterion("テストが通る"), criterion("PR がマージされている", "user_check", "マージはユーザーが行う")]

    def check(self, criteria=None, note=NOTE, status="done", others=(), subtasks=(), task=None, worker=None, **report):
        me = {"id": "w-1", "task_id": "T-1", "delivery": "commit", "branch": "hn/fix", "title": "fix", **(worker or {})}
        report = {"status": status, **({} if criteria is None else {"criteria": criteria}), **report}
        return st.criteria_check(note, report, {"id": "T-1", **(task or {})}, me, [me, *others], subtasks)

    def failures(self, *args, **kw):
        return self.check(*args, **kw)["failures"]

    def test_done_criteria_lines(self):
        body = ("\n以下を満たす\n\n### 必須\n- [ ] テストが通る\n  - 入れ子の条件\n1. 折り返した\n   条件\n<!-- メモ -->\n"
                "```\n- 例\n```\n---\n-\n")
        self.assertEqual(st.done_criteria(body), ["以下を満たす", "テストが通る", "入れ子の条件", "折り返した 条件"])
        for empty in (None, "", "\n \n", "<!-- - x -->"):
            self.assertEqual(st.done_criteria(empty), [])

    def test_a_complete_report_passes_with_a_criterion_left_to_the_user(self):
        self.assertEqual(self.check(self.ALL), {"failures": [], "left_out": [], "unmatched": []})

    def test_a_missing_criterion_fails(self):
        self.assertEqual(self.failures(self.ALL[:1]), ["done criterion is not reported in `criteria`: PR がマージされている"])
        # A worker started before the field existed reports none.
        self.assertEqual(len(self.failures(None)), 2)

    def test_not_met_missing_evidence_and_unknown_results_fail(self):
        for entry, needle in ((criterion("テストが通る", "not_met"), "is reported as not_met"),
                              (criterion("テストが通る", evidence=" "), "has no evidence"),
                              ({"text": "テストが通る", "result": "met"}, "has no evidence"),
                              (criterion("テストが通る", "user_check", ""), "has no evidence"),
                              (criterion("テストが通る", "ok"), "has the result 'ok'")):
            with self.subTest(entry=entry):
                self.assertEqual(self.failures([entry, self.ALL[1]]),
                                 [f"done criterion {needle}" + (", not one of met, not_met, user_check" if "'ok'" in needle else "")
                                  + ": テストが通る"])

    def test_spelling_differences_do_not_count(self):
        self.assertEqual(self.failures([criterion("- テストが 通る"), criterion("ＰＲがマージされている")]), [])

    def test_criteria_edited_while_the_worker_runs(self):
        result = self.check(self.ALL, note="- テストが 10 秒以内に通る\n- PR がマージされている\n- 文書を直す")
        self.assertEqual(result["failures"], ["done criterion is not reported in `criteria`: テストが 10 秒以内に通る",
                                              "done criterion is not reported in `criteria`: 文書を直す"])
        self.assertEqual(result["unmatched"], ["テストが通る"])
        self.assertEqual(self.failures(self.ALL, note="- テストが通る"), [])

    def test_nothing_to_check(self):
        self.assertIsNone(self.check(None, note="\n"))
        self.assertIsNone(self.check(None, status="needs_input"))
        for title in ("push hn/fix", "push hn/f…", "push …fix"):
            self.assertIsNone(self.check(None, worker={"title": title, "delivery": "push_pr"}), title)
        branch = "claude/t0003-push-notifications-for-the-mobile-app-ab12"
        self.assertIsNone(self.check(None, worker={"title": f"push {branch}"[:52], "delivery": "push_pr", "branch": branch}))
        self.assertIsNotNone(self.check(None, worker={"title": "push notifications", "delivery": "push_pr", "branch": branch}))
        self.assertIsNotNone(self.check(None, worker={"title": "push hn/fix", "delivery": "commit"}))

    def test_several_workers_cover_the_criteria_together(self):
        done = {"message_ref": "m", "status": "done", "criteria": self.ALL[1:]}
        other = {"id": "w-2", "task_id": "T-1", "delivery": "commit", "intended_state": "running", "observed_state": "idle",
                 "last_report": done}
        open_ = self.check(self.ALL[:1], others=[other])
        self.assertEqual((open_["failures"], open_["left_out"]), ([], ["PR がマージされている"]))
        # What a worker does report has to hold, also while others work.
        self.assertEqual(len(self.failures([criterion("テストが通る", "not_met")], others=[other])), 1)
        settled = ({"task": {"kept": ["w-2"]}}, {"others": [{**other, "intended_state": "terminated", "observed_state": "terminated"}]},
                   {"others": [{**other, "review": {"state": "requested", "message_ref": "m"}}]})
        for kw in settled:
            with self.subTest(kw=kw):
                kw = {"others": [other], **kw}
                self.assertEqual(self.check(self.ALL[:1], **kw), {"failures": [], "left_out": [], "unmatched": []})
                self.assertEqual(self.failures([], **kw), ["done criterion is not reported in `criteria`: テストが通る"])
        # A worker reused for the push keeps covering what it verified before; one without criteria keeps nothing open.
        pushing = {**other, "title": "push hn/a", "branch": "hn/a", "delivery": "push_pr"}
        self.assertEqual(self.check(self.ALL[:1], others=[pushing]), {"failures": [], "left_out": [], "unmatched": []})
        self.assertEqual(len(self.failures(self.ALL[:1], others=[{**pushing, "last_report": None}])), 1)
        # Replaced and other tasks' workers neither cover a criterion nor keep it open.
        for change in ({"replaced_by": "w-1"}, {"task_id": "T-2"}):
            with self.subTest(change=change):
                self.assertEqual(len(self.failures(self.ALL[:1], others=[{**other, **change}], task={"kept": ["w-2"]})), 1)

    def test_a_done_for_one_subtask_may_leave_criteria_to_the_next(self):
        subtasks = st.parse_subtasks("- [ ] [ST-0001] @agent a\n- [ ] [ST-0002] @agent b\n- [ ] [ST-0003] @user c")
        self.assertEqual(self.check([], subtasks=subtasks, subtasks_done=["ST-0001"])["failures"], [])
        self.assertEqual(len(self.failures([], subtasks=subtasks, subtasks_done=["ST-0001", "ST-0002"])), 2)
        self.assertEqual(len(self.failures([], subtasks=subtasks)), 2)
        # The worker's own last step, which the note shows as done only after this report.
        self.assertEqual(len(self.failures([], subtasks=subtasks, subtasks_done=["ST-0001"],
                                           subtasks_plan=[{"text": "b", "done": True}])), 2)

    def test_malformed_and_contradicting_entries_fail(self):
        for bad in ({}, {"text": 1}, {"text": ["テストが通る"], "result": "met", "evidence": "x"}):
            self.assertEqual(len(self.failures([bad, self.ALL[1]])), 1, bad)
        self.assertEqual(len(self.failures([criterion("テストが通る", ["met"]), self.ALL[1]])), 1)
        self.assertEqual(len(self.failures([*self.ALL, criterion("テストが通る", "not_met")])), 1)

    def test_criteria_not_in_a_completion_report(self):
        note = "- テストが通る\n- E2E テストが通る"
        self.assertEqual(st.criteria_not_in(note, "- E2E テストが通る: CI"), ["テストが通る"])
        self.assertEqual(st.criteria_not_in(note, "### テストが通る\nCI\n\n### E2E テストが通る\nCI"), [])

    def test_last_report_keeps_only_settled_criteria(self):
        report = {"message_ref": "m", "status": "done", "summary": "", "next_action": ""}
        self.assertEqual(st._validate_last_report("w", {**report, "criteria": self.ALL}), [])
        for bad in ("x", [criterion("a", "not_met")], [criterion("a", evidence="")], ["a"], [criterion("")]):
            self.assertEqual(len(st._validate_last_report("w", {**report, "criteria": bad})), 1, bad)
            self.assertEqual(len(st._validate_last_report("w", {"message_ref": "m", "status": "unparsed", "error": "e", "at": NOW,
                                                                "criteria": bad})), 1, bad)

    def test_cli_checks_the_report_against_the_note(self):
        for runtime in ("herdr", "cloud"):
            with self.subTest(runtime=runtime):
                env, uid = VaultEnv(self), "20261120_090000"
                env.add_task("T-0020", "w-0020", uid)
                find(env.state["workers"], "w-0020").update(runtime=runtime, handle="w-0020", session_id=SID, title="fix")
                env.save()
                message = env.dir / "last-message.txt"
                base = {"task_id": "T-0020", "worker_id": "w-0020", "status": "done", "summary": "s", "artifacts": {},
                        "blockers": [], "next_action": ""}

                def parse(*more, **fields):
                    message.write_text("```supervisor-report\n" + json.dumps({**base, **fields}) + "\n```", encoding="utf-8")
                    code, out, err = env.run("parse-report", "--file", str(message), *more)
                    self.assertEqual(err, "")
                    return code, json.loads(out)

                state = ("--state", str(env.state_path))
                self.assertNotIn("criteria", parse(*state)[1])
                env.put(uid, env.text(uid).replace("## 完了条件\n", "## 完了条件\n" + self.NOTE))
                self.assertNotIn("criteria", parse()[1])
                code, out = parse(*state)
                self.assertEqual((code, len(out["criteria"]["failures"]), out["criteria"]["format"]), (0, 2, st.CRITERIA_RULE))
                self.assertEqual(parse(*state, criteria=self.ALL)[1]["criteria"], {"failures": [], "left_out": [], "unmatched": []})
                self.assertEqual(parse(*state, criteria=["x"]),
                                 (1, {"ok": False, "error": "criteria must be a list of {text, result, evidence}"}))
                env.path(uid).unlink()
                code, out, err = env.run("parse-report", "--file", str(message), *state)
                self.assertEqual(code, 1)
                message.write_text("```supervisor-report\n" + json.dumps(base) + "\n```", encoding="utf-8")
                code, out, err = env.run("parse-report", "--file", str(message), *state)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("is not in the vault", err)


class ParseReportTest(unittest.TestCase):
    def setUp(self):
        self.events = (FIXTURES / "events_with_reports.txt").read_text(encoding="utf-8")

    def test_last_block_wins(self):
        result = st.parse_report(self.events, "T-0003", "w-0004")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["report"]["status"], "done")
        self.assertEqual(result["report"]["artifacts"]["pr"], "https://github.com/org/repo-a/pull/42")

    def test_no_block(self):
        self.assertFalse(st.parse_report("just text")["ok"])

    def test_invalid_json(self):
        result = st.parse_report("```supervisor-report\n{bad}\n```")
        self.assertFalse(result["ok"])
        self.assertIn("invalid JSON", result["error"])

    def test_missing_fields(self):
        result = st.parse_report('```supervisor-report\n{"task_id": "T-1", "status": "done"}\n```')
        self.assertIn("missing fields", result["error"])

    def test_id_mismatch(self):
        self.assertIn("task_id", st.parse_report(self.events, expect_task="T-9999")["error"])
        self.assertIn("worker_id", st.parse_report(self.events, expect_worker="w-9999")["error"])

    def test_answered(self):
        base = {"task_id": "T-1", "worker_id": "w-1", "status": "in_progress", "summary": "", "artifacts": {}, "blockers": [],
                "next_action": ""}
        ok = dict(base, answered=[{"question": "米国式と英国式のどちらですか", "answer": "米国式"}])
        result = st.parse_report("```supervisor-report\n" + json.dumps(ok, ensure_ascii=False) + "\n```")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["report"]["answered"], ok["answered"])
        for bad in ({"question": "q"}, [{"question": "q", "answer": 1}], [{"question": " ", "answer": "a"}], ["q"]):
            with self.subTest(bad=bad):
                result = st.parse_report("```supervisor-report\n" + json.dumps(dict(base, answered=bad)) + "\n```")
                self.assertEqual(result["error"], "answered must be a list of {question, answer} with non-empty strings")

    def test_blocked_requires_blockers(self):
        report = {"task_id": "T-1", "worker_id": "w-1", "status": "blocked", "summary": "", "artifacts": {}, "blockers": [], "next_action": ""}
        result = st.parse_report("```supervisor-report\n" + json.dumps(report) + "\n```")
        self.assertIn("blocker", result["error"])

    def test_unhashable_status(self):
        report = {"task_id": "T-1", "worker_id": "w-1", "status": ["done"], "summary": "", "artifacts": {}, "blockers": [], "next_action": ""}
        self.assertFalse(st.parse_report("```supervisor-report\n" + json.dumps(report) + "\n```")["ok"])

    def test_field_types_checked(self):
        base = {"task_id": "T-1", "worker_id": "w-1", "status": "done", "summary": "s", "next_action": "n",
                "artifacts": {"branch": "", "commit": "", "pr": "", "ci": "", "files": []}, "blockers": []}
        cases = [
            ({"summary": None}, "summary"),
            ({"next_action": 3}, "next_action"),
            ({"task_id": 1}, "task_id"),
            ({"status": "finished"}, "invalid status"),
            ({"blockers": [1]}, "blockers"),
            ({"blockers": "x"}, "blockers"),
            ({"artifacts": []}, "artifacts must be an object"),
            ({"artifacts": {"pr": None}}, "artifacts.pr"),
            ({"artifacts": {"files": ["a", 2]}}, "artifacts.files"),
            ({"artifacts": {"files": "a"}}, "artifacts.files"),
        ]
        for change, needle in cases:
            report = dict(base, **change)
            result = st.parse_report("```supervisor-report\n" + json.dumps(report) + "\n```")
            self.assertFalse(result["ok"], change)
            self.assertIn(needle, result["error"])
        self.assertTrue(st.parse_report("```supervisor-report\n" + json.dumps(base) + "\n```")["ok"])

    def test_cli_exit_codes(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "parse-report", "--file", str(FIXTURES / "events_with_reports.txt"),
                               "--expect-task", "T-0003", "--expect-worker", "w-0004"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(json.loads(proc.stdout)["ok"])
        proc = subprocess.run([sys.executable, str(SCRIPT), "parse-report", "--file", "-"], input="nothing", capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(json.loads(proc.stdout)["ok"])


class CheckCwdTest(unittest.TestCase):
    def test_busy_and_free(self):
        state = fixture_state()
        nongit_task(state, "T-0010", "w-0010", "/Users/handlename/notes", "running", "running")
        self.assertTrue(st.cwd_busy(state, "/Users/handlename/notes/"))
        self.assertFalse(st.cwd_busy(state, "/Users/handlename/other"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(st.serialize(state), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), "check-cwd", "--state", str(path), "--cwd", "/Users/handlename/notes"], capture_output=True, text=True)
            self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "busy"))

    def test_nested_cwds_are_busy(self):
        state = fixture_state()
        nongit_task(state, "T-0010", "w-0010", "/Users/handlename/notes", "running", "running")
        self.assertTrue(st.cwd_busy(state, "/Users/handlename/notes/sub"))
        self.assertTrue(st.cwd_busy(state, "/Users/handlename"))
        self.assertFalse(st.cwd_busy(state, "/Users/handlename/notesx"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(st.serialize(state), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), "check-cwd", "--state", str(path), "--cwd", "/Users/handlename/notes/sub"], capture_output=True, text=True)
            self.assertEqual(proc.stdout.strip(), "busy")


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def setup_dir(self, target):
        env = dict(os.environ, HOME=str(self.root / "home"))
        return subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True, env=env)

    def files(self, target):
        return sorted(str(p.relative_to(target)) for p in target.rglob("*") if p.is_file())

    def hooks(self, target, event="SessionStart"):
        return json.loads((target / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"][event]

    def test_creates_nine_files_with_matcher(self):
        target = self.root / "sup"
        proc = self.setup_dir(target)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.files(target), [".claude/settings.json", ".supervisor/core-rules.md", ".supervisor/state_tool.py", "CLAUDE.md",
                                              "chat/.claude/settings.json", "chat/CLAUDE.md", "state.json", "sv.sh",
                                              "vault/Supervisor.md"])
        entries = self.hooks(target)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["matcher"], "startup|resume|clear|compact")
        state = json.loads((target / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st._storage_errors(state, {}), [])
        self.assertEqual(st.validate(st.join_view(state, {})), [])
        self.assertEqual(state["rev"], 0)

    def test_idempotent(self):
        target = self.root / "sup"
        self.setup_dir(target)
        proc = self.setup_dir(target)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(self.hooks(target)), 1)
        self.assertEqual(len(self.hooks(target, "PreToolUse")), 1)
        self.assertTrue(all(line.startswith("exists:") for line in proc.stdout.splitlines()), proc.stdout)

    def test_installs_guard_hook(self):
        target = self.root / "sup"
        self.assertEqual(self.setup_dir(target).returncode, 0)
        entries = self.hooks(target, "PreToolUse")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["matcher"], "Edit|MultiEdit|Write|NotebookEdit|Bash")
        self.assertEqual(entries[0]["hooks"][0]["command"],
                         f"python3 {target / '.supervisor' / 'state_tool.py'} guard --dir {target}; [ $? -eq 3 ] && exit 2; exit 0")
        self.assertIn("svctl guard", (target / "CLAUDE.md").read_text(encoding="utf-8"))

    def test_adds_guard_to_existing_setup(self):
        target = self.root / "sup"
        self.setup_dir(target)
        settings_path = target / ".claude" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        del settings["hooks"]["PreToolUse"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        proc = self.setup_dir(target)
        self.assertIn(f"updated: {settings_path}", proc.stdout)
        self.assertEqual(len(self.hooks(target)), 1)
        self.assertEqual(len(self.hooks(target, "PreToolUse")), 1)

    def test_preserves_existing_pre_tool_use(self):
        target = self.root / "sup"
        (target / ".claude").mkdir(parents=True)
        user_entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
        (target / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [user_entry]}}), encoding="utf-8")
        self.assertEqual(self.setup_dir(target).returncode, 0)
        entries = self.hooks(target, "PreToolUse")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0], user_entry)

    def test_guard_entry_predicate_matches_quoted_and_unquoted(self):
        for name in ("sup", "my sup"):
            target = self.root / name
            self.assertEqual(self.setup_dir(target).returncode, 0)
            commands = [h["command"] for e in self.hooks(target, "PreToolUse") for h in e["hooks"]]
            self.assertTrue(any("state_tool.py" in c and " guard --dir" in c for c in commands), commands)

    def test_preserves_existing_keys(self):
        target = self.root / "sup"
        (target / ".claude").mkdir(parents=True)
        (target / ".claude" / "settings.json").write_text(json.dumps({
            "permissions": {"allow": ["Bash(ls)"]},
            "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "echo hi"}]}]},
        }), encoding="utf-8")
        self.assertEqual(self.setup_dir(target).returncode, 0)
        settings = json.loads((target / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["permissions"], {"allow": ["Bash(ls)"]})
        self.assertEqual(len(settings["hooks"]["SessionStart"]), 2)

    def settings(self, target):
        return json.loads((target / ".claude" / "settings.json").read_text(encoding="utf-8"))

    def test_new_setup_runs_supervisor_on_opus(self):
        target = self.root / "sup"
        self.assertEqual(self.setup_dir(target).returncode, 0)
        self.assertEqual(self.settings(target)["model"], "opus")

    def test_adds_missing_settings_to_existing_setup(self):
        target = self.root / "sup"
        self.setup_dir(target)
        settings_path = target / ".claude" / "settings.json"
        settings = self.settings(target)
        del settings["model"], settings["disableClaudeAiConnectors"], settings["autoCompactWindow"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        proc = self.setup_dir(target)
        self.assertIn(f"updated: {settings_path}", proc.stdout)
        self.assertEqual(self.settings(target)["model"], "opus")
        self.assertIs(self.settings(target)["disableClaudeAiConnectors"], True)
        self.assertEqual(self.settings(target)["autoCompactWindow"], 300_000)
        self.assertEqual(len(self.hooks(target)), 1)

    def test_keeps_settings_chosen_by_user(self):
        target = self.root / "sup"
        (target / ".claude").mkdir(parents=True)
        (target / ".claude" / "settings.json").write_text(json.dumps({"model": "sonnet", "disableClaudeAiConnectors": False, "autoCompactWindow": 500_000}), encoding="utf-8")
        self.assertEqual(self.setup_dir(target).returncode, 0)
        self.assertEqual(self.settings(target)["model"], "sonnet")
        self.assertIs(self.settings(target)["disableClaudeAiConnectors"], False)
        self.assertEqual(self.settings(target)["autoCompactWindow"], 500_000)
        proc = self.setup_dir(target)
        self.assertTrue(all(line.startswith("exists:") for line in proc.stdout.splitlines()), proc.stdout)

    def test_invalid_settings_json_aborts(self):
        target = self.root / "sup"
        (target / ".claude").mkdir(parents=True)
        (target / ".claude" / "settings.json").write_text("{oops", encoding="utf-8")
        proc = self.setup_dir(target)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not valid JSON", proc.stderr)
        self.assertFalse((target / "state.json").exists())

    def test_malformed_hooks_abort(self):
        for settings in ({"hooks": []}, {"hooks": {"SessionStart": {}}}, {"hooks": {"SessionStart": ["x"]}},
                         {"hooks": {"PreToolUse": {}}}, {"hooks": {"PreToolUse": ["x"]}}):
            target = self.root / "sup"
            (target / ".claude").mkdir(parents=True, exist_ok=True)
            (target / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            proc = self.setup_dir(target)
            self.assertEqual(proc.returncode, 1)
            self.assertTrue(proc.stderr.startswith("error:"), proc.stderr)
            self.assertFalse((target / "state.json").exists())

    def test_inside_git_aborts(self):
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        proc = self.setup_dir(repo / "sup")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("git repository", proc.stderr)
        self.assertFalse((repo / "sup").exists())

    def test_quotes_paths_with_spaces(self):
        target = self.root / "my sup"
        self.assertEqual(self.setup_dir(target).returncode, 0)
        command = self.hooks(target)[0]["hooks"][0]["command"]
        self.assertIn(f"'{target / '.supervisor' / 'state_tool.py'}'", command)
        self.assertIn(f"'{target / 'state.json'}'", command)
        proc = subprocess.run(command, shell=True, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("rev 0", proc.stdout)
        guard = self.hooks(target, "PreToolUse")[0]["hooks"][0]["command"]
        self.assertIn(f"'{target / '.supervisor' / 'state_tool.py'}' guard --dir '{target}'", guard)
        payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": "/nonexistent-sv-guard/x"}, "cwd": str(target)})
        proc = subprocess.run(guard, shell=True, input=payload, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("outside the supervisor directory", proc.stderr)

    def test_new_claude_md_has_default_locations(self):
        target = self.root / "sup"
        self.assertEqual(self.setup_dir(target).returncode, 0)
        text = (target / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertEqual(st.parse_locations(text), ({"clone_root": "~/src", "work_root": str(self.root / "sup-work"), "worktree_root": "~/.claude-worktrees"}, []))
        self.assertIn("prepare-dir` and `prepare-worktree` are the only commands that write outside", text)
        self.assertEqual(st.parse_herdr(text), ({"max_workers": 8}, []))
        self.assertIn("The allowed exceptions are `svctl prepare-dir`, `prepare-worktree`, and `remove-worktree`", text)

    def test_appends_locations_to_existing_claude_md(self):
        target = self.root / "sup"
        target.mkdir()
        body = "# My supervisor\n\nKeep this text.\n"
        (target / "CLAUDE.md").write_text(body, encoding="utf-8")
        proc = self.setup_dir(target)
        self.assertIn(f"updated: {target / 'CLAUDE.md'}", proc.stdout)
        text = (target / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith(body + "\n## Locations\n"), text)
        self.assertEqual(st.parse_locations(text)[0], {"clone_root": "~/src", "work_root": str(self.root / "sup-work"), "worktree_root": "~/.claude-worktrees"})

    def test_keeps_custom_values_and_adds_only_missing_keys(self):
        target = self.root / "sup"
        target.mkdir()
        body = "# Mine\n\n## Locations\n\n- clone_root: /code\n\n## Follow-ups\n"
        (target / "CLAUDE.md").write_text(body, encoding="utf-8")
        self.assertEqual(self.setup_dir(target).returncode, 0)
        text = (target / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith(f"# Mine\n\n## Locations\n\n- clone_root: /code\n- work_root: {self.root / 'sup-work'}\n"
                                        "- worktree_root: ~/.claude-worktrees\n\n## Follow-ups\n"), text)
        mine = "## Locations\n- work_root: ~/work\n- clone_root: ~/code\n- worktree_root: ~/trees\n\n## Herdr\n- max_workers: 3\n"
        (target / "CLAUDE.md").write_text(mine, encoding="utf-8")
        proc = self.setup_dir(target)
        self.assertIn(f"exists: {target / 'CLAUDE.md'}", proc.stdout)
        self.assertEqual((target / "CLAUDE.md").read_text(encoding="utf-8"), mine)

    def test_second_run_keeps_claude_md_bytes(self):
        target = self.root / "sup"
        target.mkdir()
        (target / "CLAUDE.md").write_text("# Mine\n", encoding="utf-8")
        self.setup_dir(target)
        before = (target / "CLAUDE.md").read_bytes()
        proc = self.setup_dir(target)
        self.assertIn(f"exists: {target / 'CLAUDE.md'}", proc.stdout)
        self.assertEqual((target / "CLAUDE.md").read_bytes(), before)

    def test_invalid_locations_abort(self):
        target = self.root / "sup"
        target.mkdir()
        (target / "CLAUDE.md").write_text("## Locations\n- clone_root: src\n", encoding="utf-8")
        proc = self.setup_dir(target)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error: CLAUDE.md:2: clone_root must be an absolute path or start with ~", proc.stderr)
        self.assertFalse((target / "state.json").exists())

    def test_version_matches_copy(self):
        target = self.root / "sup"
        self.setup_dir(target)
        bundled = subprocess.run([sys.executable, str(SCRIPT), "version"], capture_output=True, text=True).stdout
        copied = subprocess.run([sys.executable, str(target / ".supervisor" / "state_tool.py"), "version"], capture_output=True, text=True).stdout
        self.assertRegex(bundled.strip(), r"^[0-9a-f]{12}$")
        self.assertEqual(bundled, copied)


class AdvisorBriefTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.sup, self.adv = self.root / "sup", self.root / "adv"
        self.sup.mkdir()
        self.adv.mkdir()

    def write(self, lines):
        (self.sup / "CLAUDE.md").write_text("## Locations\n" + lines, encoding="utf-8")

    def test_brief_names_the_terminals_and_the_read_commands(self):
        self.write(f"- name_prefix: work-\n- advisor: {self.adv}\n")
        brief = st.advisor_brief(str(self.sup))
        self.assertIn(f"terminal `work-sv-advisor`, started by `sv.sh` in `{self.adv}`", brief)
        self.assertIn(f"{self.sup}/.supervisor/svctl digest --state {self.sup}/state.json", brief)
        self.assertIn("Workers (`work-w-NNNN`) do not ask you", brief)
        self.assertNotRegex(brief, r"\{[a-z_.]+\}")

    def test_advisor_errors(self):
        self.write("")
        self.assertRaisesRegex(st.StateError, "no advisor", st.advisor_brief, str(self.sup))
        self.write(f"- advisor: {self.root / 'missing'}\n")
        self.assertRaisesRegex(st.StateError, "is not a directory", st.advisor_brief, str(self.sup))
        self.write(f"- advisor: {self.sup}\n")
        self.assertRaisesRegex(st.StateError, "outside the supervisor directory", st.advisor_brief, str(self.sup))
        self.write("- advisor: wiki\n")
        self.assertRaisesRegex(st.StateError, "advisor must be an absolute path", st.advisor_brief, str(self.sup))

    def test_locations_prints_the_resolved_advisor(self):
        self.write("- advisor: ~/wiki\n")
        out = subprocess.run([sys.executable, str(SCRIPT), "locations", "--dir", str(self.sup), "--key", "advisor"],
                             capture_output=True, text=True, env=dict(os.environ, HOME=str(self.root)))
        self.assertEqual(out.stdout, f"{self.root / 'wiki'}\n")


class LocationsTest(unittest.TestCase):
    def test_parse(self):
        text = "# T\n\n## Locations\n\nprose line\n- clone_root: ~/code\n- work_root: /w <!-- x -->\n\n## Other\n- clone_root: x\n"
        self.assertEqual(st.parse_locations(text), ({"clone_root": "~/code", "work_root": "/w"}, []))
        self.assertEqual(st.parse_locations("# T\n"), ({}, []))
        self.assertEqual(st.parse_locations("```\n## Locations\n- clone_root: x\n```\n"), ({}, []))

    def test_errors_carry_line_numbers(self):
        cases = [
            ("## Locations\n- clone_root: src\n", "CLAUDE.md:2: clone_root must be an absolute path or start with ~"),
            ("## Locations\n- work_root: ~user/w\n", "CLAUDE.md:2: work_root must be an absolute path or start with ~"),
            ("## Locations\n- clone_root: /a\n- clone_root: /b\n", "CLAUDE.md:3: duplicate key 'clone_root'"),
            ("## Locations\n- cache_root: /a\n", "CLAUDE.md:2: unknown key 'cache_root'"),
            ("## Locations\n## Locations\n", "CLAUDE.md:2: duplicate '## Locations' heading"),
        ]
        for text, expected in cases:
            with self.subTest(expected=expected):
                values, errors = st.parse_locations(text)
                self.assertEqual(values, {})
                self.assertTrue(any(e.startswith(expected) for e in errors), errors)

    def test_defaults(self):
        self.assertEqual(st.default_locations("/Users/me/supervisor/"),
                         {"clone_root": "~/src", "work_root": "/Users/me/supervisor-work", "worktree_root": "~/.claude-worktrees"})

    def test_add_missing_locations_is_idempotent(self):
        once = st.add_missing_locations(st.CLAUDE_MD, "/x/sup")
        self.assertEqual(st.add_missing_locations(once, "/x/sup"), once)
        self.assertTrue(once.startswith(st.CLAUDE_MD))

    def test_clone_url_parts(self):
        ok = {
            "https://github.com/org/repo": ("github.com", "org", "repo"),
            "https://github.com/org/repo.git": ("github.com", "org", "repo"),
            "https://github.com/org/repo/": ("github.com", "org", "repo"),
            "git@github.com:org/repo.git": ("github.com", "org", "repo"),
            "git@ghe.example.com:team/my.repo": ("ghe.example.com", "team", "my.repo"),
        }
        for url, parts in ok.items():
            self.assertEqual(st.clone_url_parts(url), parts, url)
        for url in ("file:///tmp/repo", "http://github.com/o/r", "ssh://git@github.com/o/r", "https://github.com/../r",
                    "https://github.com/o/..", "https://github.com/o/r/extra", "https://u@github.com/o/r", "git@github.com:o/-r",
                    "https://github.com/o/.git", "-u https://github.com/o/r", "https://github.com/o/r?x=1"):
            self.assertIsNone(st.clone_url_parts(url), url)


def fake_git(responses, clone=None):
    """subprocess.run stand-in: responses maps an argv prefix tuple (after "git") to (returncode, stdout)."""
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[:2] == ["git", "clone"]:
            if clone is not None:
                return clone(argv, **kwargs)
            return subprocess.CompletedProcess(argv, 0, "", "")
        for prefix, (code, out) in responses.items():
            if tuple(a for a in argv[1:] if a != "-C" and not a.startswith("/"))[:len(prefix)] == prefix:
                return subprocess.CompletedProcess(argv, code, out, "")
        return subprocess.CompletedProcess(argv, 1, "", "")
    return run, calls


class PrepareDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.sup = self.root / "sup"
        self.sup.mkdir()
        self.md = self.sup / "CLAUDE.md"
        self.clones = self.root / "clones"
        self.work = self.root / "work"
        self.write_locations(f"- clone_root: {self.clones}\n- work_root: {self.work}\n")

    def tearDown(self):
        self.tmp.cleanup()

    def write_locations(self, body):
        self.md.write_text("# Supervisor\n\n## Locations\n\n" + body, encoding="utf-8")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(["prepare-dir", "--claude-md", str(self.md), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_show_expands_and_marks_defaults(self):
        trees = st._real("~/.claude-worktrees")
        self.assertEqual(self.run_cli("--show"),
                         (0, f"clone_root: {self.clones}\nwork_root: {self.work}\nworktree_root: {trees} (default)\n", ""))
        home = self.root / "home"
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            trees = home / ".claude-worktrees"
            self.write_locations("- clone_root: ~/code\n")
            self.assertEqual(self.run_cli("--show")[1], f"clone_root: {home / 'code'}\nwork_root: {self.root / 'sup-work'} (default)\n"
                             f"worktree_root: {trees} (default)\n")
            self.md.write_text("# Supervisor\n", encoding="utf-8")
            self.assertEqual(self.run_cli("--show")[1], f"clone_root: {home / 'src'} (default)\nwork_root: {self.root / 'sup-work'} (default)\n"
                             f"worktree_root: {trees} (default)\n")
            self.md.unlink()
            self.assertEqual(self.run_cli("--show")[0], 0)

    def test_work_creates_directory(self):
        code, out, _ = self.run_cli("--work", "T-0012-notes-tidy")
        self.assertEqual((code, out), (0, f"created: {self.work / 'T-0012-notes-tidy'}\n"))
        self.assertTrue((self.work / "T-0012-notes-tidy").is_dir())
        self.assertEqual(self.run_cli("--work", "T-0012-notes-tidy")[1], f"exists: {self.work / 'T-0012-notes-tidy'}\n")

    def test_work_rejects_bad_name(self):
        for name in ("notes", "T-12-x", "T-0012-Notes", "T-0012-../x", "T-0012-" + "a" * 41, "../T-0012-x"):
            with self.subTest(name=name):
                code, _, err = self.run_cli("--work", name)
                self.assertEqual(code, 1)
                self.assertIn("must match T-<number>-<slug>", err)
        self.assertFalse(self.work.exists())

    def test_rejects_roots_inside_supervisor_git_or_each_other(self):
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        cases = [
            (f"- clone_root: {self.clones}\n- work_root: {self.sup / 'work'}\n", "work_root .* is inside the supervisor directory"),
            (f"- clone_root: {self.sup}\n- work_root: {self.work}\n", "clone_root .* is inside the supervisor directory"),
            (f"- clone_root: {self.clones}\n- work_root: {repo / 'work'}\n", "work_root .* is inside a git repository"),
            (f"- clone_root: {self.clones}\n- work_root: {self.clones / 'work'}\n", "are nested"),
            (f"- clone_root: {self.work / 'src'}\n- work_root: {self.work}\n", "are nested"),
        ]
        for body, pattern in cases:
            with self.subTest(pattern=pattern):
                self.write_locations(body)
                for argv in (("--show",), ("--work", "T-0001-x"), ("--clone", "https://github.com/o/r")):
                    code, _, err = self.run_cli(*argv)
                    self.assertEqual(code, 1)
                    self.assertRegex(err, pattern)
        self.assertFalse((self.sup / "work").exists())
        self.assertFalse((repo / "work").exists())

    def test_work_rejects_symlink_out_of_root(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.work.mkdir()
        (self.work / "T-0001-x").symlink_to(outside, target_is_directory=True)
        code, _, err = self.run_cli("--work", "T-0001-x")
        self.assertEqual(code, 1)
        self.assertIn("resolves outside", err)

    def test_clone_paths(self):
        for url, dest in (("https://github.com/org/repo-a", "github.com/org/repo-a"),
                          ("git@github.com:org/repo-b.git", "github.com/org/repo-b")):
            with self.subTest(url=url):
                run, calls = fake_git({})
                with mock.patch.object(st.subprocess, "run", run):
                    code, out, err = self.run_cli("--clone", url)
                self.assertEqual((code, out), (0, f"cloned: {self.clones / dest}\n"), err)
                clone = [c for c in calls if c[0][:2] == ["git", "clone"]]
                self.assertEqual(clone[0][0], ["git", "clone", "--", url, str(self.clones / dest)])

    def test_clone_rejects_unsafe_urls(self):
        run, calls = fake_git({})
        for url in ("file:///etc", "https://github.com/../x", "https://github.com/o/..", "ext::sh -c touch% /tmp/x", "--upload-pack=x"):
            with self.subTest(url=url), mock.patch.object(st.subprocess, "run", run):
                code, _, err = self.run_cli(f"--clone={url}")
                self.assertEqual(code, 1)
                self.assertIn("must be https://<host>/<owner>/<repo>", err)
        self.assertEqual(calls, [])

    def test_clone_rejects_symlinked_destination(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.clones / "github.com").mkdir(parents=True)
        (self.clones / "github.com" / "org").symlink_to(outside, target_is_directory=True)
        run, calls = fake_git({})
        with mock.patch.object(st.subprocess, "run", run):
            code, _, err = self.run_cli("--clone", "https://github.com/org/repo")
        self.assertEqual(code, 1)
        self.assertIn("resolves outside", err)
        self.assertEqual(calls, [])

    def existing_repo(self):
        dest = self.clones / "github.com" / "org" / "repo"
        (dest / ".git").mkdir(parents=True)
        return dest

    def test_existing_clone_with_matching_origin_and_head(self):
        dest = self.existing_repo()
        run, calls = fake_git({("remote", "get-url", "origin"): (0, "git@github.com:Org/repo.git\n"),
                               ("rev-parse", "--verify", "HEAD"): (0, "abc\n")})
        with mock.patch.object(st.subprocess, "run", run):
            self.assertEqual(self.run_cli("--clone", "https://github.com/org/repo")[:2], (0, f"exists: {dest}\n"))
        self.assertFalse(any(c[0][:2] == ["git", "clone"] for c in calls))

    def test_existing_clone_with_other_origin_or_no_head(self):
        self.existing_repo()
        cases = [
            ({("remote", "get-url", "origin"): (0, "https://github.com/fork/repo\n"), ("rev-parse", "--verify", "HEAD"): (0, "abc")},
             "already exists with origin 'https://github.com/fork/repo'"),
            ({("rev-parse", "--verify", "HEAD"): (0, "abc")}, "already exists with origin None"),
            ({("remote", "get-url", "origin"): (0, "https://github.com/org/repo")}, "has no HEAD"),
        ]
        for responses, pattern in cases:
            with self.subTest(pattern=pattern):
                run, calls = fake_git(responses)
                with mock.patch.object(st.subprocess, "run", run):
                    code, _, err = self.run_cli("--clone", "https://github.com/org/repo")
                self.assertEqual(code, 1)
                self.assertIn(pattern, err)
                self.assertFalse(any(c[0][:2] == ["git", "clone"] for c in calls))
        self.assertTrue((self.clones / "github.com" / "org" / "repo" / ".git").is_dir())

    def test_non_empty_non_repo_destination_rejected(self):
        dest = self.clones / "github.com" / "org" / "repo"
        dest.mkdir(parents=True)
        (dest / "file.txt").write_text("x", encoding="utf-8")
        run, calls = fake_git({})
        with mock.patch.object(st.subprocess, "run", run):
            code, _, err = self.run_cli("--clone", "https://github.com/org/repo")
        self.assertEqual(code, 1)
        self.assertIn("is neither an empty directory nor a clone", err)
        self.assertTrue((dest / "file.txt").exists())

    def failing_clone(self, exc=None):
        def clone(argv, **kwargs):
            os.makedirs(os.path.join(argv[-1], ".git"))
            if exc:
                raise exc
            return subprocess.CompletedProcess(argv, 128, "", "fatal: could not read Username")
        return clone

    def test_failed_or_timed_out_clone_removes_destination(self):
        dest = self.clones / "github.com" / "org" / "repo"
        for exc, pattern in ((None, "git clone exited with 128: fatal: could not read Username"),
                             (subprocess.TimeoutExpired(["git"], 300), "git clone timed out after 300 seconds")):
            with self.subTest(pattern=pattern):
                run, _ = fake_git({}, clone=self.failing_clone(exc))
                with mock.patch.object(st.subprocess, "run", run):
                    code, out, err = self.run_cli("--clone", "https://github.com/org/repo")
                self.assertEqual((code, out), (1, ""))
                self.assertIn(f"error: {pattern}", err)
                self.assertFalse(dest.exists())

    def test_failed_clone_keeps_preexisting_empty_destination(self):
        dest = self.clones / "github.com" / "org" / "repo"
        dest.mkdir(parents=True)
        run, _ = fake_git({}, clone=lambda argv, **kw: subprocess.CompletedProcess(argv, 128, "", "fatal"))
        with mock.patch.object(st.subprocess, "run", run):
            self.assertEqual(self.run_cli("--clone", "https://github.com/org/repo")[0], 1)
        self.assertTrue(dest.is_dir())

    def clone_kwargs(self, responses, environ):
        run, calls = fake_git(responses)
        with mock.patch.object(st.subprocess, "run", run), mock.patch.dict(os.environ, environ, clear=False):
            if "GIT_SSH_COMMAND" not in environ:
                os.environ.pop("GIT_SSH_COMMAND", None)
            self.assertEqual(self.run_cli("--clone", "git@github.com:org/repo.git")[0], 0)
        return next(kw for argv, kw in calls if argv[:2] == ["git", "clone"])

    def test_clone_is_non_interactive_and_keeps_ssh_settings(self):
        kwargs = self.clone_kwargs({}, {})
        self.assertEqual(kwargs["timeout"], 300)
        self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(kwargs["env"]["GIT_SSH_COMMAND"], "ssh -o BatchMode=yes")
        kwargs = self.clone_kwargs({("config", "--get", "core.sshCommand"): (0, "ssh -i ~/.ssh/work\n")}, {})
        self.assertEqual(kwargs["env"]["GIT_SSH_COMMAND"], "ssh -i ~/.ssh/work -o BatchMode=yes")
        kwargs = self.clone_kwargs({("config", "--get", "core.sshCommand"): (0, "ssh -i ~/.ssh/work\n")},
                                   {"GIT_SSH_COMMAND": "ssh -F /etc/sv"})
        self.assertEqual(kwargs["env"]["GIT_SSH_COMMAND"], "ssh -F /etc/sv -o BatchMode=yes")


RULES_MD = """# Session supervisor directory

## Follow-ups

### review-pr
- on: pr
- text: Review {label}
- close_on: pr_closed

### check-deploy
- on: pr
- text: Check the deploy of {url}
- close_on: manual
"""

PR42 = "https://github.com/org/repo-a/pull/42"
PR43 = "https://github.com/org/repo-a/pull/43"
COMMIT_URL = "https://github.com/org/a/commit/abc123"


def follow_up_ua(ua_id, url, rule="review-pr", close_on="pr_closed", description="Review it"):
    return {"id": ua_id, "description": description, "since": NOW, "follow_up": {"rule": rule, "url": url, "close_on": close_on}}


def pr_task(state, task_id="T-0040", worker_id="w-0040", intended="terminated", observed="terminated"):
    git_task(state, task_id, worker_id, delivery="push_pr", intended=intended, observed=observed)
    task = find(state["tasks"], task_id)
    task["request"] = "LICENSE の年を直して。push して PR を作ってよい"
    task["push_consent"] = {"text": "push して PR を作ってよい", "at": NOW}
    commit_artifacts(state, task_id)
    task["artifacts"].append({"kind": "pr", "url": PR43})
    return task


class ParseFollowUpsTest(unittest.TestCase):
    def test_valid(self):
        rules, errors = st.parse_follow_ups(RULES_MD)
        self.assertEqual(errors, [])
        self.assertEqual(rules, [
            {"id": "review-pr", "on": "pr", "text": "Review {label}", "close_on": "pr_closed"},
            {"id": "check-deploy", "on": "pr", "text": "Check the deploy of {url}", "close_on": "manual"},
        ])

    def test_no_section(self):
        self.assertEqual(st.parse_follow_ups("# Title\n\n## Sources\n"), ([], []))

    def test_setup_claude_md_has_no_rules(self):
        self.assertEqual(st.parse_follow_ups(st.add_missing_locations(st.CLAUDE_MD, "/x/sup")), ([], []))

    def test_fenced_block_and_comment_are_ignored(self):
        text = ("# T\n\n```markdown\n## Follow-ups\n### x\n- on: ci\n```\n"
                "<!--\n## Follow-ups\n-->\n## Follow-ups\n\n### a\n- on: pr <!-- inline -->\n- text: Review {label}\n- close_on: manual\n")
        rules, errors = st.parse_follow_ups(text)
        self.assertEqual(errors, [])
        self.assertEqual([r["id"] for r in rules], ["a"])

    def test_section_ends_at_next_heading(self):
        text = "## Follow-ups\n\n### a\n- on: pr\n- text: t\n- close_on: manual\n\n## Other\n\nfree text\n"
        self.assertEqual(len(st.parse_follow_ups(text)[0]), 1)

    def test_errors_carry_line_numbers(self):
        cases = [
            ("## Follow-ups\n## Follow-ups\n", "CLAUDE.md:2: duplicate '## Follow-ups' heading"),
            ("## Follow-ups\n- on: pr\n", "CLAUDE.md:2: the first entry under '## Follow-ups' must be a '### <rule-id>' heading"),
            ("## Follow-ups\n### Bad_Id\n- on: pr\n- text: t\n- close_on: manual\n", "CLAUDE.md:2: invalid rule id 'Bad_Id'"),
            ("## Follow-ups\n### a\n- on: pr\n- text: t\n- close_on: manual\n### a\n- on: pr\n- text: t\n- close_on: manual\n", "CLAUDE.md:6: duplicate rule id 'a'"),
            ("## Follow-ups\n### a\n- on: ci\n- text: t\n- close_on: manual\n", "CLAUDE.md:3: on must be one of ['pr']"),
            ("## Follow-ups\n### a\n- on: pr\n- text: t\n- close_on: later\n", "CLAUDE.md:5: close_on must be one of ['pr_closed', 'manual']"),
            ("## Follow-ups\n### a\n- on: pr\n- text:\n- close_on: manual\n", "CLAUDE.md:4: text must not be empty"),
            ("## Follow-ups\n### a\n- on: pr\n- text: " + "x" * 201 + "\n- close_on: manual\n", "CLAUDE.md:4: text must be at most 200 characters"),
            ("## Follow-ups\n### a\n- on: pr\n- text: Review {title}\n- close_on: manual\n", "CLAUDE.md:4: text may use only {label} and {url}"),
            ("## Follow-ups\n### a\n- on: pr\n- on: pr\n- text: t\n- close_on: manual\n", "CLAUDE.md:4: duplicate key 'on'"),
            ("## Follow-ups\n### a\n- on: pr\n- when: now\n- text: t\n- close_on: manual\n", "CLAUDE.md:4: unknown key 'when'"),
            ("## Follow-ups\n### a\n- on: pr\n- text: t\n", "CLAUDE.md:2: rule 'a' is missing 'close_on'"),
            ("## Follow-ups\n### a\n- on: pr\nfree text\n- text: t\n- close_on: manual\n", "CLAUDE.md:4: expected '- <key>: <value>'"),
        ]
        for text, expected in cases:
            with self.subTest(expected=expected):
                rules, errors = st.parse_follow_ups(text)
                self.assertEqual(rules, [])
                self.assertTrue(any(e.startswith(expected) for e in errors), errors)

    def test_any_error_drops_every_rule(self):
        text = RULES_MD + "\n### bad\n- on: ci\n"
        rules, errors = st.parse_follow_ups(text)
        self.assertEqual(rules, [])
        self.assertEqual(len(errors), 3, errors)


class FollowUpCoreTest(unittest.TestCase):
    def setUp(self):
        self.state = fixture_state()
        self.rules = st.parse_follow_ups(RULES_MD)[0]

    def test_new_pr_urls_returns_only_new_urls(self):
        cand = copy.deepcopy(self.state)
        find(cand["tasks"], "T-0003")["artifacts"].append({"kind": "pr", "url": PR43})
        pr_task(cand, "T-0040", "w-0040")
        self.assertEqual(st.new_pr_urls(self.state, cand), [("T-0003", PR43), ("T-0040", PR43)])
        self.assertEqual(st.new_pr_urls(cand, cand), [])

    def test_new_pr_urls_includes_commit_delivery_pr(self):
        cand = copy.deepcopy(self.state)
        git_task(cand, "T-0020", "w-0020")
        find(cand["tasks"], "T-0020")["artifacts"].append({"kind": "pr", "url": PR43})
        self.assertIn(("T-0020", PR43), st.new_pr_urls(self.state, cand))

    def test_label_from_artifact_then_url_then_raw(self):
        self.assertEqual(st.follow_up_label({"label": "repo-a#42"}, PR42), "repo-a#42")
        self.assertEqual(st.follow_up_label({"label": ""}, PR42), "org/repo-a#42")
        self.assertEqual(st.follow_up_label(None, "https://ghe.example.com/team/svc/pull/7/"), "team/svc#7")
        self.assertEqual(st.follow_up_label(None, "https://example.com/review/7"), "https://example.com/review/7")

    def test_actions_substitute_and_number(self):
        find(self.state["tasks"], "T-0003")["artifacts"].append({"kind": "pr", "url": PR43})
        actions = st.follow_up_actions(self.state, "T-0003", PR43, self.rules, NOW)
        self.assertEqual(actions, [
            {"id": "UA-0004", "description": "Review org/repo-a#43", "since": NOW,
             "follow_up": {"rule": "review-pr", "url": PR43, "close_on": "pr_closed"}},
            {"id": "UA-0005", "description": f"Check the deploy of {PR43}", "since": NOW,
             "follow_up": {"rule": "check-deploy", "url": PR43, "close_on": "manual"}},
        ])
        self.assertEqual(len(find(self.state["tasks"], "T-0003")["user_actions"]), 2)

    def test_actions_use_artifact_label(self):
        find(self.state["tasks"], "T-0003")["user_actions"] = []
        actions = st.follow_up_actions(self.state, "T-0003", PR42, self.rules[:1], NOW)
        self.assertEqual(actions[0]["description"], "Review repo-a#42")
        self.assertEqual(actions[0]["id"], "UA-0001")

    def test_actions_skip_existing_pair(self):
        actions = st.follow_up_actions(self.state, "T-0003", PR42, self.rules, NOW)
        self.assertEqual([a["follow_up"]["rule"] for a in actions], ["check-deploy"])

    def test_closed_skips_pr_closed_rules(self):
        find(self.state["tasks"], "T-0003")["user_actions"] = []
        actions = st.follow_up_actions(self.state, "T-0003", PR42, self.rules, NOW, closed=True)
        self.assertEqual([a["follow_up"]["close_on"] for a in actions], ["manual"])

    def test_no_rules_no_actions(self):
        self.assertEqual(st.follow_up_actions(self.state, "T-0003", PR42, [], NOW), [])
        self.assertEqual(st.follow_up_actions(self.state, "T-0003", PR42, self.rules[:1], NOW), [])

    def test_unknown_task_raises(self):
        with self.assertRaises(st.StateError):
            st.follow_up_actions(self.state, "T-9999", PR42, self.rules, NOW)

    def test_validate_rejects_bad_follow_ups(self):
        cases = [
            ({"rule": "Bad Rule", "url": PR42, "close_on": "manual"}, None, "follow_up.rule must be a rule id"),
            ({"rule": "x", "url": PR42, "close_on": "later"}, None, "follow_up.close_on must be one of"),
            ({"rule": "x", "url": "ftp://x/1", "close_on": "manual"}, None, "follow_up.url must be http"),
            ({"rule": "x", "url": PR43, "close_on": "manual"}, None, "is not a pr artifact of the task"),
            ({"rule": "review-pr", "url": PR42, "close_on": "manual"}, None, "duplicates rule 'review-pr'"),
            ({"rule": "x", "url": PR42, "close_on": "manual"}, "", "requires a non-empty since"),
            ("review-pr", None, "follow_up must be an object or absent"),
        ]
        for follow_up, since, pattern in cases:
            with self.subTest(pattern=pattern):
                state = fixture_state()
                ua = {"id": "UA-0009", "description": "x", "since": NOW if since is None else since, "follow_up": follow_up}
                find(state["tasks"], "T-0003")["user_actions"].append(ua)
                self.assertTrue(any(re.search(pattern, e) for e in st.validate(state)), st.validate(state))

    def test_is_push_decision_excludes_follow_ups(self):
        worker = {"branch": "claude/license-x1"}
        ua = {"id": "UA-1", "description": "Decide whether to push branch claude/license-x1"}
        self.assertTrue(st._is_push_decision(ua, worker))
        self.assertFalse(st._is_push_decision(dict(ua, follow_up={"rule": "r", "url": PR43, "close_on": "manual"}), worker))


class FollowUpStateTest(unittest.TestCase):
    def setUp(self):
        self.current = fixture_state()

    def test_follow_up_keeps_task_needs_user_then_archives(self):
        task = pr_task(self.current)
        task["user_actions"].append(follow_up_ua("UA-0040", PR43))
        cand = copy.deepcopy(self.current)
        state = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(state["tasks"], "T-0040")["status"], "needs_user")
        self.assertIn("w-0040", [w["id"] for w in state["workers"]])
        cand = copy.deepcopy(state)
        find(cand["tasks"], "T-0040").update(user_actions=[], confirmed={"at": NOW})
        state = st.next_state(state, cand, NOW)
        self.assertNotIn("T-0040", [t["id"] for t in state["tasks"]])
        self.assertEqual(state["history"][0]["id"], "T-0040")

    def test_pr_waits_do_not_stop_a_worker_sent_work(self):
        # A kept worker sent a follow-up leaves kept but is still observed idle: the note stays with the agent.
        task = pr_task(self.current, intended="running", observed="idle")
        task["user_actions"] += [follow_up_ua("UA-0040", PR43),
                                 {"id": "UA-0041", "description": "Merge #43", "since": NOW, "detector": "pr_closed"}]
        state = st.next_state(self.current, copy.deepcopy(self.current), NOW)
        self.assertEqual(find(state["tasks"], "T-0040")["status"], "running")
        workers = {w["id"]: w for w in state["workers"]}
        self.assertEqual(st.note_props("task", task, workers), ("in progress", "agent"))
        # Once its work is verified (kept again) the PR waits are the user's turn.
        kept = dict(task, kept=["w-0040"])
        self.assertEqual(st.note_props("task", kept, workers), ("in progress", "user"))

    def test_pr_waits_do_not_stop_a_working_worker(self):
        task = pr_task(self.current, intended="running", observed="running")
        task["user_actions"] += [follow_up_ua("UA-0040", PR43),
                                 {"id": "UA-0041", "description": "Merge #44", "since": NOW, "detector": "pr_closed"}]
        state = st.next_state(self.current, copy.deepcopy(self.current), NOW)
        self.assertEqual(find(state["tasks"], "T-0040")["status"], "running")
        workers = {w["id"]: w for w in state["workers"]}
        other = {"id": "UA-0042", "description": "Decide whether to push", "since": NOW}
        self.assertEqual(st.derive_status(dict(task, user_actions=task["user_actions"] + [other]), workers), "needs_user")
        kept = dict(task, kept=["w-0040"])
        self.assertEqual(st.derive_status(kept, workers), "needs_user")

    def test_removing_follow_up_does_not_resolve_push_decision(self):
        git_task(self.current, "T-0020", "w-0020", intended="terminated", observed="terminated")
        commit_artifacts(self.current, "T-0020")
        find(self.current["tasks"], "T-0020")["artifacts"].append({"kind": "pr", "url": PR43})
        find(self.current["tasks"], "T-0020")["user_actions"].append(
            follow_up_ua("UA-0100", PR43, description="Decide whether to push branch claude/license-x1 again"))
        cand = copy.deepcopy(self.current)
        task = find(cand["tasks"], "T-0020")
        task["user_actions"] = []
        task["push_consent"] = {"text": "push して", "at": NOW, "message": "claude/license-x1 を push して"}
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(self.current, cand, NOW)
        self.assertIn("only while resolving a pending push decision", str(ctx.exception))

    def test_replacing_pr_artifact_requires_removing_old_follow_up(self):
        cand = copy.deepcopy(self.current)
        task = find(cand["tasks"], "T-0003")
        task["artifacts"] = [a for a in task["artifacts"] if a["kind"] != "pr"] + [{"kind": "pr", "url": PR43}]
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(self.current, cand, NOW)
        self.assertIn("UA-0003", str(ctx.exception))
        task["user_actions"] = [ua for ua in task["user_actions"] if not ua.get("follow_up")]
        st.next_state(self.current, cand, NOW)

    def test_digest_marks_follow_ups(self):
        text = st.digest(fixture_state(), "/s/state.json")
        self.assertIn(f"- T-0003 UA-0003: Review repo-a#42 [follow-up review-pr pr_closed] {PR42}", text)
        self.assertIn("- T-0003 UA-0002: repo-b の PR をレビュー\n", text)
        state = fixture_state()
        find(state["tasks"], "T-0003")["user_actions"][1]["description"] = f"Review {PR42}"
        self.assertIn(f"Review {PR42} [follow-up review-pr pr_closed]\n", st.digest(state, "/s/state.json"))


class FollowUpsCliTest(unittest.TestCase):
    def setUp(self):
        self.env = VaultEnv(self)
        self.dir = self.env.dir
        (self.dir / ".supervisor").mkdir()
        self.env.add_task("T-0003", "w-0004", U1, delivery="push_pr",
                          groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2), {"n": 3, "kind": "pr", "label": "repo-a#42", "url": PR42}]],
                          uas=[ua(2, "repo-b の PR をレビュー"),
                               {"id": "UA-0003", "kind": "auto", "detector": "pr_closed", "description": "Review repo-a#42",
                                "since": NOW, "rule": "review-pr", "url": PR42}])
        self.env.state["tasks"][0]["push_consent"] = {"text": "fix", "at": NOW}
        self.env.save()
        self.state = self.env.state_path
        self.cand = self.dir / "state.next.json"
        self.ops = self.dir / "notes.ops.json"
        self.md = self.dir / "CLAUDE.md"
        self.md.write_text(RULES_MD, encoding="utf-8")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def write_candidate(self, ops=None):
        self.cand.write_text(st.serialize(self.env.load()), encoding="utf-8")
        if ops is not None:
            self.ops.write_text(json.dumps(ops, ensure_ascii=False), encoding="utf-8")
        elif self.ops.exists():
            self.ops.unlink()

    def diff(self, *extra):
        return self.run_cli("follow-ups", "--state", str(self.state), "--candidate", str(self.cand), "--notes", str(self.ops), *extra)

    def add_pr43_ops(self):
        return {U1: [{"op": "art_add", "items": [{"kind": "pr", "url": PR43}]}]}

    def drop_user_actions_ops(self):
        return {U1: [{"op": "ua_ack", "id": "UA-0002"}, {"op": "ua_ack", "id": "UA-0003"}]}

    def test_validate_follow_ups(self):
        self.assertEqual(self.run_cli("validate-follow-ups", "--claude-md", str(self.md))[:2], (0, "ok: 2 rules\n"))
        self.assertEqual(self.run_cli("validate-follow-ups", "--claude-md", str(self.dir / "none.md"))[:2], (0, "ok: 0 rules\n"))
        self.md.write_text(RULES_MD + "\n### bad\n- on: ci\n", encoding="utf-8")
        code, _, err = self.run_cli("validate-follow-ups", "--claude-md", str(self.md))
        self.assertEqual(code, 1)
        self.assertIn("error: CLAUDE.md:16: on must be one of", err)

    def test_adds_for_new_pr_once_and_commits(self):
        self.write_candidate(self.add_pr43_ops())
        code, out, err = self.diff()
        self.assertEqual(code, 0, err)
        added = json.loads(out)
        self.assertEqual([(a["task_id"], a["id"], a["description"]) for a in added],
                         [("T-0003", "UA-0004", "Review org/repo-a#43"), ("T-0003", "UA-0005", f"Check the deploy of {PR43}")])
        code, out, _ = self.diff()
        self.assertEqual((code, json.loads(out)), (0, []))
        code, _, err = self.run_cli("commit", "--state", str(self.state), "--candidate", str(self.cand), "--notes", str(self.ops))
        self.assertEqual(code, 0, err)

    def test_existing_pr_artifact_gets_nothing(self):
        self.write_candidate(self.drop_user_actions_ops())
        code, out, err = self.diff()
        self.assertEqual((code, json.loads(out)), (0, []), err)

    def test_rule_errors_leave_candidate_unchanged(self):
        self.write_candidate(self.add_pr43_ops())
        before = self.ops.read_bytes()
        self.md.write_text(RULES_MD + "\n### bad\n- on: ci\n", encoding="utf-8")
        code, out, err = self.diff()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("error: CLAUDE.md:", err)
        self.assertEqual(self.ops.read_bytes(), before)

    def test_no_claude_md_or_section_is_a_no_op(self):
        self.write_candidate(self.add_pr43_ops())
        self.md.unlink()
        self.assertEqual(self.diff()[:2], (0, "[]\n"))
        self.md.write_text("# Session supervisor directory\n", encoding="utf-8")
        self.assertEqual(self.diff()[:2], (0, "[]\n"))

    def test_closed_skips_pr_closed(self):
        self.write_candidate(self.add_pr43_ops())
        code, out, err = self.diff("--closed", PR43)
        self.assertEqual(code, 0, err)
        self.assertEqual([a["follow_up"]["rule"] for a in json.loads(out)], ["check-deploy"])

    def test_manual_mode_re_adds(self):
        self.write_candidate(self.drop_user_actions_ops())
        code, out, err = self.run_cli("follow-ups", "--candidate", str(self.cand), "--notes", str(self.ops),
                                      "--task", "T-0003", "--url", PR42)
        self.assertEqual(code, 0, err)
        self.assertEqual([a["description"] for a in json.loads(out)], ["Review repo-a#42", f"Check the deploy of {PR42}"])
        self.write_candidate(self.drop_user_actions_ops())
        code, out, err = self.run_cli("follow-ups", "--candidate", str(self.cand), "--notes", str(self.ops),
                                      "--task", "T-0003", "--url", PR42, "--closed")
        self.assertEqual(code, 0, err)
        self.assertEqual([a["follow_up"]["close_on"] for a in json.loads(out)], ["manual"])

    def test_manual_mode_rejects_unknown_pr_and_mixed_flags(self):
        self.write_candidate({})
        code, _, err = self.run_cli("follow-ups", "--candidate", str(self.cand), "--notes", str(self.ops),
                                    "--task", "T-0003", "--url", PR43)
        self.assertEqual(code, 1)
        self.assertIn("is not a pr artifact of task T-0003", err)
        code, _, err = self.run_cli("follow-ups", "--state", str(self.state), "--candidate", str(self.cand),
                                    "--notes", str(self.ops), "--task", "T-0003", "--url", PR42)
        self.assertEqual(code, 1)
        self.assertIn("--state cannot be combined", err)
        self.assertEqual(self.run_cli("follow-ups", "--candidate", str(self.cand))[0], 1)

    def test_refuses_state_file_or_outside_candidate(self):
        before = self.state.read_bytes()
        code, _, err = self.run_cli("follow-ups", "--state", str(self.state), "--candidate", str(self.state))
        self.assertEqual(code, 1)
        self.assertIn("is the state file", err)
        code, _, err = self.run_cli("follow-ups", "--candidate", str(self.state), "--task", "T-0003", "--url", PR42)
        self.assertEqual(code, 1)
        self.assertIn("is the state file", err)
        self.assertEqual(self.state.read_bytes(), before)
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "state.next.json"
            outside.write_text(st.serialize(self.env.load()), encoding="utf-8")
            outside_before = outside.read_bytes()
            code, _, err = self.run_cli("follow-ups", "--state", str(self.state), "--candidate", str(outside))
            self.assertEqual(code, 1)
            self.assertIn("is not in a supervisor directory", err)
            self.assertEqual(outside.read_bytes(), outside_before)

    def test_guard_allows_follow_ups_and_read_only_gh(self):
        script = self.dir / ".supervisor" / "state_tool.py"
        commands = [
            f"python3 {script} follow-ups --state {self.state} --candidate {self.cand} --closed {PR42}",
            f"python3 {script} validate-follow-ups --claude-md {self.md}",
            f'gh pr view "{PR42}" --json url,state',
            "gh auth status",
        ]
        for command in commands:
            with self.subTest(command=command):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.dir)}
                self.assertIsNone(st.guard_decision(payload, str(self.dir), {}))
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(self.dir / ".supervisor/observations/pr-state-follow-ups.json")},
                   "cwd": str(self.dir)}
        self.assertIsNone(st.guard_decision(payload, str(self.dir), {}))
        payload = {"tool_name": "Bash", "tool_input": {"command": f"gh pr merge {PR42}"}, "cwd": str(self.dir)}
        self.assertIsNotNone(st.guard_decision(payload, str(self.dir), {}))


class WorkerModelTest(unittest.TestCase):
    def state_with(self, **fields):
        state = fixture_state()
        find(state["workers"], "w-0005").update(fields)
        return state

    def test_model_is_optional(self):
        state = fixture_state()
        self.assertNotIn("model", find(state["workers"], "w-0005"))
        self.assertEqual(st.validate(state), [])
        self.assertEqual(st.validate(self.state_with(model=None)), [])

    def test_accepts_each_family(self):
        for model in st.MODELS:
            with self.subTest(model=model):
                self.assertEqual(st.validate(self.state_with(model=model)), [])

    def test_rejects_unknown_model(self):
        for model in ("gpt", "claude-sonnet-5-5", 3, True):
            with self.subTest(model=model):
                errors = st.validate(self.state_with(model=model))
                self.assertTrue(any("w-0005: model must be one of" in e for e in errors), errors)

class CliSurfaceTest(unittest.TestCase):
    def test_init_and_render_are_gone(self):
        for command in ("init", "render"):
            proc = subprocess.run([sys.executable, str(SCRIPT), command, "--state", "/nonexistent"], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("invalid choice", proc.stderr)


class SchemaDocTest(unittest.TestCase):
    def test_no_agent_specific_field_names(self):
        doc = SKILL / "references" / "state-schema.md"
        if not doc.exists():
            self.skipTest("references/state-schema.md not written yet")
        hits = re.findall(r'"(?:claude|desktop|anthropic)[a-z_]*"', doc.read_text(encoding="utf-8"), re.I)
        self.assertEqual(hits, [])


class StdlibOnlyTest(unittest.TestCase):
    def test_imports_are_stdlib(self):
        source = SCRIPT.read_text(encoding="utf-8")
        modules = set(re.findall(r"^(?:import|from) ([a-zA-Z_]+)", source, re.M))
        self.assertTrue(modules <= set(sys.stdlib_module_names), modules - set(sys.stdlib_module_names))



PROJECT_DIR = "/Users/handlename/supervisor-work/P-0001-work-mcp"


def add_project(state, pid="P-0001", name="Work MCP", directory=PROJECT_DIR, last_review=0):
    state["supervisor"]["last_project_number"] = max(state["supervisor"].get("last_project_number", 0), int(pid[2:]))
    state.setdefault("projects", []).append({
        "id": pid, "name": name, "context_doc_url": "https://github.com/org/repo/issues/1", "dir": directory,
        "created_at": NOW, "last_review_number": last_review, "user_actions": [],
        "manager": {
            "session_id": f"sess_mgr_{pid}", "started_by": "sess_sup_01", "handle": f"{pid.lower().replace('-', '')}-manager",
            "title": f"{pid} {name}", "intended_state": "running", "observed_state": "idle", "observed_at": NOW,
            "last_report": None, "previous_session_ids": [], "replacements": 0,
        },
    })
    return state["projects"][-1]


def project_worker(state, task_id="T-0020", worker_id="w-0020", pid="P-0001", **kw):
    git_task(state, task_id, worker_id, **kw)
    find(state["tasks"], task_id)["project_id"] = pid
    return find(state["workers"], worker_id)


def rep(ref, status="done"):
    return {"message_ref": ref, "status": status, "summary": "s", "next_action": ""}


def review(rid="R-0001", state="requested", ref="m1", **extra):
    return dict({"id": rid, "state": state, "at": NOW, "message_ref": ref, "ref": "abc123"}, **extra)


class ProjectStateTest(unittest.TestCase):
    def setUp(self):
        self.current = fixture_state()
        add_project(self.current, last_review=1)
        w = project_worker(self.current)
        w["last_report"], w["review"] = rep("m1"), review()

    def cand(self):
        return copy.deepcopy(self.current)

    def assertRejected(self, candidate, pattern, current=None):
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(current or self.current, candidate, NOW)
        self.assertRegex(str(ctx.exception), pattern)

    def archive(self, cand, wid="w-0020", tid="T-0020"):
        find(cand["workers"], wid)["intended_state"] = "terminated"
        commit_artifacts(cand, tid)
        push_decision(cand, tid)
        return find(cand["workers"], wid)

    def test_states_without_projects_pass(self):
        state = fixture_state()
        self.assertNotIn("projects", state)
        self.assertEqual(st.validate(state), [])
        empty = st.empty_state("/sup")
        self.assertEqual((empty["projects"], empty["supervisor"]["last_project_number"]), ([], 0))
        self.assertEqual(st._storage_errors(empty, {}), [])
        self.assertEqual(st.validate(st.join_view(empty, {})), [])
        self.assertEqual(st.validate(self.current), [])

    def test_project_shape_errors(self):
        for mutate, pattern in (
            (lambda p: p.update(context_doc_url="file:///x"), "context_doc_url must be http"),
            (lambda p: p.update(dir="relative/dir"), "dir must be an absolute path"),
            (lambda p: p.update(id="P-0009"), "exceeds supervisor.last_project_number"),
            (lambda p: p["manager"].update(intended_state="gone"), "invalid intended_state"),
            (lambda p: p["manager"].update(last_report={"message_ref": "x", "status": "done", "summary": "", "at": NOW}), "manager.last_report"),
            (lambda p: p.update(user_actions=[{"id": "UA-0900", "description": "x", "proposal": {"title": "t"}}]), "proposal must be"),
        ):
            state = self.cand()
            mutate(state["projects"][0])
            self.assertRegex("; ".join(st.validate(state)), pattern)
        state = self.cand()
        state["projects"].append(copy.deepcopy(state["projects"][0]))
        self.assertRegex("; ".join(st.validate(state)), "duplicate project ids")

    def test_project_id_must_name_an_open_project(self):
        state = self.cand()
        find(state["tasks"], "T-0020")["project_id"] = "P-0002"
        self.assertIn("task T-0020: project_id P-0002 must name an open project", st.validate(state))
        state = self.cand()
        state["projects"][0]["close"] = {"at": NOW, "reason": "done"}
        state["projects"][0]["manager"]["intended_state"] = "terminated"
        self.assertIn("task T-0020: project_id P-0001 must name an open project", st.validate(state))
        state = self.cand()
        find(state["tasks"], "T-0020")["proposal"] = {"title": "t", "text": "x", "from": "P-0002", "message_ref": "m"}
        self.assertRegex("; ".join(st.validate(state)), "proposal.from must equal project_id")
        state = self.cand()
        find(state["tasks"], "T-0003")["redos"] = [{"text": "again", "at": NOW, "from": "P-0001"}]
        self.assertRegex("; ".join(st.validate(state)), "redos belong to a project task")

    def test_user_action_numbers_are_shared(self):
        state = self.cand()
        state["projects"][0]["user_actions"] = [{"id": "UA-0002", "description": "x", "since": NOW}]
        self.assertRegex("; ".join(st.validate(state)), "duplicate user_action ids")
        state["projects"][0]["user_actions"][0]["id"] = "UA-0950"
        self.assertEqual(st.validate(state), [])
        self.assertEqual(st._next_ua_number(state), 951)
        state["supervisor"]["last_action_number"] = 980
        self.assertEqual(st._next_ua_number(state), 981)
        state["supervisor"]["last_action_number"] = 10
        actions = st.follow_up_actions(state, "T-0020", "https://github.com/o/r/pull/1",
                                       [{"id": "review-pr", "text": "Review {label}", "close_on": "pr_closed"}], NOW)
        self.assertEqual(actions[0]["id"], "UA-0951")

    def test_automatic_action_avoids_project_numbers(self):
        current = fixture_state()
        add_project(current)["user_actions"] = [{"id": "UA-0950", "description": "x", "since": NOW}]
        nongit_task(current, "T-0005", "w-0006", "/Users/handlename/notes", "terminated", "idle")
        find(current["tasks"], "T-0005")["artifacts"] = [{"kind": "file", "path": "/Users/handlename/notes/a.txt"}]
        cand = copy.deepcopy(current)
        find(cand["workers"], "w-0006")["observed_state"] = "terminated"
        new = st.next_state(current, cand, NOW)
        ids = [ua["id"] for ua in find(new["tasks"], "T-0005")["user_actions"]]
        self.assertEqual(ids, ["UA-0951"])

    def test_approval_gate(self):
        for state_, ok in (("requested", False), ("rejected", False), ("superseded", False), ("approved", True)):
            cand = self.cand()
            w = self.archive(cand)
            w["review"]["state"] = state_
            if ok:
                st.next_state(self.current, cand, NOW)
            else:
                self.assertRejected(cand, r"worker w-0020: terminated project worker needs an approved review of its latest report")
        cand = self.cand()
        self.archive(cand)["review"] = review("R-0001", "waived", reason="the user said no review")
        st.next_state(self.current, cand, NOW)
        cand = self.cand()
        del self.archive(cand)["review"]
        self.assertRejected(cand, "needs an approved review")

    def test_gate_holds_for_archived_or_missing_sessions(self):
        for observed in ("terminated", "missing"):
            cand = self.cand()
            w = self.archive(cand)
            w["observed_state"] = observed
            del w["review"]
            self.assertRejected(cand, "needs an approved review")

    def test_cancel_and_replaced_by_are_exempt(self):
        cand = self.cand()
        find(cand["tasks"], "T-0020")["cancel"] = {"at": NOW, "reason": "stop"}
        w = find(cand["workers"], "w-0020")
        w["intended_state"] = "terminated"
        del w["review"]
        st.next_state(self.current, cand, NOW)
        cand = self.cand()
        w = find(cand["workers"], "w-0020")
        succ = copy.deepcopy(w)
        succ.update(id="w-0021", session_id=None, intended_state="queued", observed_state="none", last_report=None)
        del succ["review"]
        cand["workers"].append(succ)
        find(cand["tasks"], "T-0020")["worker_ids"].append("w-0021")
        w.update(intended_state="terminated", replaced_by="w-0021")
        st.next_state(self.current, cand, NOW)

    def test_gate_is_not_applied_outside_projects(self):
        cand = self.cand()
        find(cand["workers"], "w-0004")["intended_state"] = "terminated"
        self.assertNotRegex("; ".join(st.validate(cand)), "approved review")

    def test_approval_binds_to_the_latest_report(self):
        current = self.cand()
        w = find(current["workers"], "w-0020")
        w["review"]["state"] = "approved"
        commit_artifacts(current, "T-0020")
        push_decision(current, "T-0020")
        w["intended_state"] = "terminated"
        self.assertEqual(st.validate(current), [])
        cand = copy.deepcopy(current)
        find(cand["workers"], "w-0020")["last_report"] = rep("m2", "in_progress")
        self.assertRejected(cand, "needs an approved review of its latest report", current)
        cand_w = find(cand["workers"], "w-0020")
        cand_w["intended_state"], cand_w["review"]["state"] = "running", "superseded"
        st.next_state(current, cand, NOW)
        ext = copy.deepcopy(current)
        ext_w = find(ext["workers"], "w-0020")
        ext_w.update(last_report=None, observed_state="terminated")
        ext_w["review"]["message_ref"] = "external:" + NOW
        self.assertEqual(st.validate(ext), [])

    def test_push_only_waived(self):
        cand = self.cand()
        cand["projects"][0]["last_review_number"] = 2
        find(cand["tasks"], "T-0020")["push_consent"] = {"text": "fix the LICENSE"}
        w = find(cand["workers"], "w-0020")
        w.update(delivery="push_pr")
        w["review"] = {"id": "R-0002", "state": "waived", "at": NOW, "reason": "push-only after R-0001"}
        st.next_state(self.current, cand, NOW)
        bad = copy.deepcopy(cand)
        del find(bad["workers"], "w-0020")["review"]["at"]
        self.assertRegex("; ".join(st.validate(bad)), "review.at")
        bad = copy.deepcopy(cand)
        del find(bad["workers"], "w-0020")["review"]["id"]
        self.assertRegex("; ".join(st.validate(bad)), "review.id")

    def test_reuse_push_after_approval(self):
        current = self.cand()
        w = find(current["workers"], "w-0020")
        w["review"]["state"], w["intended_state"] = "approved", "terminated"
        commit_artifacts(current, "T-0020")
        push_decision(current, "T-0020")
        find(current["tasks"], "T-0020")["push_consent"] = {"text": "push it", "message": "push it please"}
        reuse = copy.deepcopy(current)
        rw = find(reuse["workers"], "w-0020")
        rw.update(delivery="push_pr", intended_state="running")
        reuse["projects"][0]["last_review_number"] = 2
        rw["review"] = {"id": "R-0002", "state": "waived", "at": NOW, "reason": "push-only after R-0001"}
        reused = st.next_state(current, reuse, NOW)
        done = copy.deepcopy(reused)
        dw = find(done["workers"], "w-0020")
        dw["last_report"], dw["intended_state"] = rep("m3"), "terminated"
        find(done["tasks"], "T-0020")["branches"][0]["pushed"] = True
        st.next_state(reused, done, NOW)
        kept = copy.deepcopy(done)
        find(kept["workers"], "w-0020")["review"] = review("R-0001", "approved")
        self.assertRegex("; ".join(st.validate(kept)), "needs an approved review")

    def test_pending_verdict(self):
        state = self.cand()
        w = find(state["workers"], "w-0020")
        w["review"]["pending_verdict"] = {"verdict": "approve", "message_ref": "m1", "at": NOW}
        self.assertEqual(st.validate(state), [])
        w["review"]["pending_verdict"]["message_ref"] = "m0"
        self.assertRegex("; ".join(st.validate(state)), "pending_verdict")
        w["review"]["pending_verdict"]["message_ref"] = "m1"
        w["review"]["state"] = "rejected"
        self.assertRegex("; ".join(st.validate(state)), "pending_verdict")

    def test_review_shape_and_numbers(self):
        state = self.cand()
        find(state["workers"], "w-0004")["review"] = review()
        self.assertRegex("; ".join(st.validate(state)), "w-0004: review belongs to a project task worker")
        state = self.cand()
        del find(state["workers"], "w-0020")["review"]["message_ref"]
        self.assertRegex("; ".join(st.validate(state)), "requested review requires message_ref")
        state = self.cand()
        find(state["workers"], "w-0020")["review"] = {"id": "R-0001", "state": "waived", "at": NOW}
        self.assertRegex("; ".join(st.validate(state)), "waived review requires reason")
        state = self.cand()
        project_worker(state, "T-0021", "w-0021")["review"] = review()
        self.assertRegex("; ".join(st.validate(state)), "R-0001 is also used by w-0020")
        add_project(state, "P-0002", directory="/Users/handlename/supervisor-work/P-0002-other", last_review=1)
        find(state["tasks"], "T-0021")["project_id"] = "P-0002"
        self.assertEqual(st.validate(state), [])
        state = self.cand()
        find(state["workers"], "w-0020")["review"]["id"] = "R-0002"
        self.assertRegex("; ".join(st.validate(state)), "exceeds last_review_number 1")
        cand = self.cand()
        project_worker(cand, "T-0021", "w-0021")
        find(cand["workers"], "w-0020")["review"]["id"] = "R-0001"
        find(cand["workers"], "w-0021")["review"] = review("R-0001")
        del find(cand["workers"], "w-0020")["review"]
        self.assertRejected(cand, "w-0021: a new review id must be above last_review_number 1")

    def test_awaiting_manager(self):
        state = self.cand()
        w = find(state["workers"], "w-0020")
        w["last_report"] = rep("m2", "awaiting_manager")
        w["review"]["state"] = "superseded"
        self.assertRegex("; ".join(st.validate(state)), "awaiting_since is required")
        w["awaiting_since"] = NOW
        self.assertEqual(st.validate(state), [])
        other = find(state["workers"], "w-0004")
        other["last_report"], other["awaiting_since"] = rep("m9", "awaiting_manager"), NOW
        self.assertRegex("; ".join(st.validate(state)), "w-0004: awaiting_manager is reported only by project task workers")
        state = self.cand()
        find(state["workers"], "w-0020")["awaiting_since"] = NOW
        self.assertRegex("; ".join(st.validate(state)), "awaiting_since is required exactly")

    def test_nongit_cwd_must_not_overlap_project_dir(self):
        state = self.cand()
        nongit_task(state, "T-0030", "w-0030", PROJECT_DIR + "/sub", "queued", "none", session_id=None)
        self.assertRegex("; ".join(st.validate(state)), "w-0030: cwd overlaps the directory of project P-0001")
        self.assertTrue(st.cwd_busy(self.current, PROJECT_DIR))
        self.assertTrue(st.cwd_busy(self.current, PROJECT_DIR + "/x"))
        self.assertFalse(st.cwd_busy(self.current, "/Users/handlename/elsewhere"))

    def test_project_removal_and_numbering(self):
        cand = self.cand()
        cand["projects"] = []
        del find(cand["tasks"], "T-0020")["project_id"]
        del find(cand["workers"], "w-0020")["review"]
        self.assertRejected(cand, "project P-0001 was removed")
        cand = self.cand()
        cand["projects"][0]["last_review_number"] = 0
        find(cand["workers"], "w-0020")["review"]["id"] = "R-0000"
        self.assertRejected(cand, "last_review_number must not decrease")
        cand = self.cand()
        cand["supervisor"]["last_project_number"] = 0
        cand["projects"][0]["id"] = "P-0000"
        find(cand["tasks"], "T-0020")["project_id"] = "P-0000"
        self.assertRejected(cand, "last_project_number must not decrease")
        current = fixture_state()
        current["supervisor"]["last_project_number"] = 1
        cand = copy.deepcopy(current)
        add_project(cand)
        self.assertRejected(cand, "a new project id must be above last_project_number 1", current)

    def test_closed_project_is_dropped_when_finished(self):
        current = fixture_state()
        add_project(current)
        cand = copy.deepcopy(current)
        p = cand["projects"][0]
        p["close"] = {"at": NOW, "reason": "close it"}
        p["manager"]["intended_state"] = "terminated"
        new = st.next_state(current, cand, NOW)
        self.assertEqual(len(new["projects"]), 1)
        cand = copy.deepcopy(new)
        cand["projects"][0]["manager"]["observed_state"] = "terminated"
        newer = st.next_state(new, cand, NOW)
        self.assertEqual(newer["projects"], [])
        self.assertEqual(newer["supervisor"]["last_project_number"], 1)

    def test_manager_archive_needs_close_or_gone(self):
        cand = self.cand()
        cand["projects"][0]["manager"]["intended_state"] = "terminated"
        self.assertRejected(cand, "the manager is terminated only when")
        cand["projects"][0]["manager"]["observed_state"] = "missing"
        st.next_state(self.current, cand, NOW)

    def test_stub_carries_project_proposal_and_redos(self):
        cand = self.cand()
        t = find(cand["tasks"], "T-0020")
        t["proposal"] = {"title": "t", "text": "x", "from": "P-0001", "message_ref": "m0"}
        t["redos"] = [{"text": "again", "at": NOW, "from": "P-0001", "review_id": "R-0001"}]
        w = self.archive(cand)
        w["review"]["state"], w["observed_state"] = "approved", "terminated"
        t["user_actions"] = []
        t["confirmed"] = {"at": NOW}
        t["branches"][0]["pushed"] = True
        new = st.next_state(self.current, cand, NOW)
        stub = find(new["history"], "T-0020")
        self.assertEqual(stub["project"], {"id": "P-0001", "name": "Work MCP"})
        self.assertEqual(stub["proposal"]["title"], "t")
        self.assertEqual(stub["redos"][0]["text"], "again")

    def test_reviewing_worker_gone_keeps_task_open(self):
        cand = self.cand()
        find(cand["workers"], "w-0020")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "needs_user")
        cand = self.cand()
        find(cand["workers"], "w-0020")["observed_state"] = "missing"
        new = st.next_state(self.current, cand, NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["status"], "running")


PROJECT_REPORT = """done.

```project-report
{body}
```
"""


def project_report(**overrides):
    body = {"project_id": "P-0001", "status": "idle", "summary": "ok", "reviews": [], "plans": [], "questions": []}
    body.update(overrides)
    return PROJECT_REPORT.format(body=json.dumps(body))


class ProjectCliTest(unittest.TestCase):
    def setUp(self):
        self.state = fixture_state()
        add_project(self.state, last_review=1)
        w = project_worker(self.state)
        w["last_report"], w["review"] = rep("m1"), review()

    def actions(self, report, running=(), state=None):
        parsed = st.parse_project_report(report, "P-0001")
        self.assertTrue(parsed["ok"], parsed)
        return st.plan_actions(state or self.state, "P-0001", parsed["report"], running)

    def test_parse_report_awaiting_manager(self):
        text = "```supervisor-report\n" + json.dumps({
            "task_id": "T-0020", "worker_id": "w-0020", "status": "awaiting_manager", "summary": "asked",
            "artifacts": {}, "blockers": ["which API?"], "next_action": ""}) + "\n```"
        self.assertEqual(st.parse_report(text)["error"], "invalid status 'awaiting_manager'")
        self.assertTrue(st.parse_report(text, allow_awaiting_manager=True)["ok"])
        self.assertIn("requires at least one blocker",
                      st.parse_report(text.replace('["which API?"]', "[]"), allow_awaiting_manager=True)["error"])

    def test_parse_project_report(self):
        self.assertTrue(st.parse_project_report(project_report(), "P-0001")["ok"])
        for report, pattern in (
            (project_report(reviews=[{"review_id": "R-0001", "verdict": "reject", "comment": ""}]), "reject requires a non-empty redo"),
            (project_report(status="needs_input"), "needs_input requires at least one question"),
            (project_report(project_id="P-0002"), "does not match"),
            ("no block", "no project-report block"),
            (project_report(plans=[{"kind": "redo", "text": "x"}]), "redo plan needs"),
        ):
            result = st.parse_project_report(report, "P-0001")
            self.assertFalse(result["ok"])
            self.assertRegex(result["error"], pattern)

    def test_task_questions_go_to_the_task_note(self):
        find(self.state["tasks"], "T-0020")["uid"] = "20261119_100000"
        self.state["projects"][0]["uid"] = "20261119_090000"
        questions = ["プロジェクト全体の方針は?", {"task_id": "T-0020", "text": "Muse を含める?"},
                     {"task_id": "T-0999", "text": "どこの話?"}]
        result = self.actions(project_report(status="needs_input", questions=questions))
        self.assertEqual(result, [
            {"kind": "question", "uid": "20261119_090000", "text": "プロジェクト全体の方針は?"},
            {"kind": "question", "task_id": "T-0020", "uid": "20261119_100000", "text": "Muse を含める?"},
            {"kind": "question", "uid": "20261119_090000", "text": "T-0999: どこの話?"}])
        self.assertEqual(self.actions(project_report(questions=questions)), [])
        ua = {"id": "UA-0001", "kind": "auto", "detector": "manager_report", "description": "マネージャーへの回答待ち P-0001",
              "body": "Muse を含める?", "since": NOW}
        self.assertIn(st.UA_THREAD_HEAD, st.render_ua_block(ua))
        for bad in ({"task_id": "T-20", "text": "x"}, {"task_id": "T-0020", "text": ""}, {"text": "x"}, ""):
            result = st.parse_project_report(project_report(status="needs_input", questions=[bad]), "P-0001")
            self.assertFalse(result["ok"])
            self.assertIn("questions must be", result["error"])

    def kinds(self, actions):
        return [a["kind"] for a in actions]

    def test_review_verdicts(self):
        approve = project_report(reviews=[{"review_id": "R-0001", "verdict": "approve", "comment": "good"}])
        reject = project_report(reviews=[{"review_id": "R-0001", "verdict": "reject", "comment": "", "redo": "fix x"}])
        self.assertEqual(self.kinds(self.actions(approve)), ["approve_ok"])
        self.assertEqual(self.kinds(self.actions(reject)), ["reject_ok"])
        self.assertEqual(self.kinds(self.actions(approve, running=["w-0020"])), ["stale_notify"])
        w = find(self.state["workers"], "w-0020")
        w["review"]["stale_notified"] = "m1"
        self.assertEqual(self.kinds(self.actions(approve, running=["w-0020"])), ["stale_silent"])
        del w["review"]["stale_notified"]
        w["last_report"] = rep("m2", "in_progress")
        self.assertEqual(self.kinds(self.actions(approve)), ["stale_notify"])
        w["observed_state"] = "terminated"
        self.assertEqual(self.kinds(self.actions(approve)), ["approve_ok"])
        for state_ in ("superseded", "rejected", "approved", "waived"):
            w["review"]["state"] = state_
            self.assertEqual(self.kinds(self.actions(approve)), ["stale_silent"])
        w["review"]["state"], w["replaced_by"] = "requested", "w-0099"
        self.assertEqual(self.kinds(self.actions(approve)), ["stale_silent"])
        unknown = project_report(reviews=[{"review_id": "R-0007", "verdict": "approve"}])
        self.assertEqual(self.kinds(self.actions(unknown)), ["stale_silent"])

    def test_superseded_review_drops_out(self):
        w = find(self.state["workers"], "w-0020")
        w["last_report"], w["awaiting_since"] = rep("m2", "awaiting_manager"), NOW
        w["review"]["state"] = "superseded"
        self.assertEqual(st.validate(self.state), [])
        approve = project_report(reviews=[{"review_id": "R-0001", "verdict": "approve"}])
        self.assertEqual(self.kinds(self.actions(approve)), ["stale_silent"])
        self.assertIn("(none)", st.roster(self.state, "P-0001").split("### Open reviews")[1])
        self.assertEqual([x for x in st.waits(self.state, "2026-10-17T15:00:00+09:00") if x["kind"] == "review"], [])

    def test_same_review_id_in_another_project_does_not_match(self):
        add_project(self.state, "P-0002", directory="/Users/handlename/supervisor-work/P-0002-other", last_review=1)
        w = project_worker(self.state, "T-0021", "w-0021", pid="P-0002")
        w["last_report"], w["review"] = rep("m5"), review(ref="m5")
        result = st.plan_actions(self.state, "P-0002", st.parse_project_report(
            project_report(project_id="P-0002", reviews=[{"review_id": "R-0001", "verdict": "approve"}]))["report"])
        self.assertEqual([(a["kind"], a["worker_id"]) for a in result], [("approve_ok", "w-0021")])

    def test_redo_plans(self):
        plan = lambda **kw: project_report(plans=[dict({"kind": "redo", "task_id": "T-0020", "text": "redo it"}, **kw)])
        self.assertEqual([(a["kind"], a.get("worker_id")) for a in self.actions(plan())], [("redo_send", "w-0020")])
        w2 = project_worker(self.state, "T-0022", "w-0022")
        task = find(self.state["tasks"], "T-0020")
        task["worker_ids"].append("w-0022")
        w2["task_id"] = "T-0020"
        self.state["tasks"].remove(find(self.state["tasks"], "T-0022"))
        self.assertEqual(self.kinds(self.actions(plan())), ["redo_ambiguous"])
        self.assertEqual([(a["kind"], a.get("worker_id")) for a in self.actions(plan(worker_id="w-0022"))], [("redo_send", "w-0022")])
        for w in (find(self.state["workers"], "w-0020"), w2):
            w["observed_state"] = "missing"
        self.assertEqual(self.kinds(self.actions(plan())), ["redo_start"])
        task["redos"] = [{"text": "redo it", "at": NOW, "from": "P-0001"}]
        self.assertEqual(self.kinds(self.actions(plan())), ["redo_dup"])
        self.assertEqual(self.kinds(self.actions(plan(task_id="T-0003"))), ["redo_foreign"])
        self.state["history"].insert(0, {"id": "T-0040", "title": "old", "request": "r", "artifacts": [], "archived_at": NOW,
                                          "project": {"id": "P-0001", "name": "Work MCP"}})
        self.assertEqual(self.kinds(self.actions(plan(task_id="T-0040"))), ["redo_archived"])
        self.assertEqual(self.kinds(self.actions(plan(task_id="T-9999"))), ["redo_foreign"])

    def test_proposals(self):
        new = project_report(plans=[{"kind": "new", "title": "Add docs", "text": "write docs"},
                                    {"kind": "new", "title": "Add docs", "text": "again"}])
        self.assertEqual(self.kinds(self.actions(new)), ["proposal_add", "proposal_dup"])
        self.state["projects"][0]["user_actions"] = [{"id": "UA-0900", "description": "Approve", "since": NOW,
                                                      "proposal": {"title": "Add docs", "text": "x", "message_ref": "m"}}]
        self.assertEqual(self.kinds(self.actions(new)), ["proposal_dup", "proposal_dup"])

    def test_roster(self):
        text = st.roster(self.state, "P-0001")
        self.assertIn("| w-0020 | T-0020 |", text)
        self.assertIn("| R-0001 | w-0020 | T-0020 | abc123 |", text)
        find(self.state["workers"], "w-0020")["review"]["state"] = "rejected"
        self.assertIn("(none)", st.roster(self.state, "P-0001").split("### Open reviews")[1])
        add_project(self.state, "P-0002", directory="/Users/handlename/supervisor-work/P-0002-other")
        self.assertIn("(no workers)", st.roster(self.state, "P-0002"))

    def test_waits(self):
        w = find(self.state["workers"], "w-0020")
        w["review"]["state"] = "superseded"
        w["last_report"], w["awaiting_since"] = rep("m2", "awaiting_manager"), "2026-10-17T11:00:00+09:00"
        self.assertEqual(st.waits(self.state, "2026-10-17T11:29:00+09:00"), [])
        found = st.waits(self.state, "2026-10-17T11:31:00+09:00")
        self.assertEqual([(x["kind"], x["worker_id"]) for x in found], [("hub", "w-0020")])
        w["observed_state"] = "running"
        self.assertEqual(st.waits(self.state, "2026-10-17T11:31:00+09:00"), [])
        w["observed_state"] = "idle"
        find(self.state["tasks"], "T-0020")["user_actions"].append(
            {"id": "UA-0900", "description": "Hub wait w-0020 (T-0020 `w-0020`): no answer", "since": NOW})
        self.assertEqual(st.waits(self.state, "2026-10-17T11:31:00+09:00"), [])
        find(self.state["tasks"], "T-0020")["user_actions"] = []
        w["last_report"], w["review"] = rep("m3"), review(ref="m3")
        del w["awaiting_since"]
        w["review"]["at"] = "2026-10-17T11:00:00+09:00"
        self.assertEqual(st.waits(self.state, "2026-10-17T12:59:00+09:00"), [])
        self.assertEqual([x["kind"] for x in st.waits(self.state, "2026-10-17T13:01:00+09:00")], ["review"])
        for state_ in ("rejected", "superseded"):
            w["review"]["state"] = state_
            self.assertEqual(st.waits(self.state, "2026-10-17T15:00:00+09:00"), [])

    def test_manager_reconcile(self):
        m = self.state["projects"][0]["manager"]
        row = {"session_id": "sess_mgr_P-0001", "started_by": "sess_sup_01", "running": False, "archived": False}
        decide = lambda rows, events=None, manager=m: [d["decision"] for d in st.manager_reconcile(manager, rows, events)]
        self.assertEqual(decide([row]), ["update"])
        self.assertEqual(decide([row], {"last_message_ref": "mm1", "pending_approval": False}), ["update", "handle_turn"])
        m["last_report"] = {"message_ref": "mm1", "status": "idle", "summary": "", "at": NOW}
        self.assertEqual(decide([row], {"last_message_ref": "mm1"}), ["update"])
        self.assertEqual(decide([row], {"pending_approval": True}), ["pending_approval", "update"])
        self.assertEqual(decide([]), ["replace"])
        self.assertEqual(decide([dict(row, archived=True)]), ["replace"])
        m["previous_session_ids"] = ["sess_old"]
        self.assertEqual(decide([row, {"session_id": "sess_old", "started_by": "sess_sup_01", "archived": False}]),
                         ["stale_previous", "update"])
        self.assertEqual(decide([row, {"session_id": "sess_rogue", "started_by": "sess_mgr_P-0001"}]),
                         ["foreign_session", "update"])
        self.assertEqual(decide([dict(row, running=True)], {"last_message_ref": "mm9"}), ["update"])

    def test_cli_commands(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            path.write_text(json.dumps(self.state), encoding="utf-8")
            msg = Path(d) / "msg.txt"
            msg.write_text(project_report(reviews=[{"review_id": "R-0001", "verdict": "approve"}]), encoding="utf-8")
            run = lambda *a: subprocess.run([sys.executable, str(SCRIPT), *a], capture_output=True, text=True)
            proc = run("plan-actions", "--state", str(path), "--project", "P-0001", "--file", str(msg), "--running", "w-0020")
            self.assertEqual(json.loads(proc.stdout)[0]["kind"], "stale_notify")
            proc = run("parse-project-report", "--file", str(msg), "--expect-project", "P-0001")
            self.assertEqual(proc.returncode, 0)
            self.assertIn("| w-0020 |", run("roster", "--state", str(path), "--project", "P-0001").stdout)
            self.assertEqual(json.loads(run("stale-waits", "--state", str(path), "--now", NOW).stdout), [])
            hc_ls = Path(d) / "hc-ls.json"
            hc_ls.write_text(json.dumps({"terminals": []}), encoding="utf-8")
            proc = run("manager-reconcile", "--state", str(path), "--project", "P-0001", "--from", str(hc_ls))
            self.assertEqual(json.loads(proc.stdout), [{"decision": "replace", "session_id": "sess_mgr_P-0001", "terminal": "gone"}])
            # Without --last-message-ref it reads the transcript itself.
            m = self.state["projects"][0]["manager"]
            m.update(runtime="herdr", session_id=SID, handle="p-0001")
            path.write_text(json.dumps(self.state), encoding="utf-8")
            folder = Path(d) / "cfg" / "projects" / "x"
            folder.mkdir(parents=True)
            shutil.copy(FIXTURES / "transcript_small.jsonl", folder / f"{SID}.jsonl")
            with mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(Path(d) / "cfg")):
                proc = run("manager-reconcile", "--state", str(path), "--project", "P-0001", "--from", str(hc_ls))
            self.assertEqual(json.loads(proc.stdout)[0]["decision"], "resume")
            self.assertEqual(run("roster", "--state", str(path), "--project", "P-0009").returncode, 1)


class ProjectReviewFixesTest(unittest.TestCase):
    def setUp(self):
        self.state = fixture_state()
        add_project(self.state, last_review=1)
        w = project_worker(self.state)
        w["last_report"], w["review"] = rep("m1"), review()

    def test_project_id_must_not_change(self):
        cand = copy.deepcopy(self.state)
        t = find(cand["tasks"], "T-0020")
        del t["project_id"]
        del find(cand["workers"], "w-0020")["review"]
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(self.state, cand, NOW)
        self.assertIn("task T-0020: project_id must not change", str(ctx.exception))

    def test_cancelled_task_verdicts_are_silent(self):
        find(self.state["tasks"], "T-0020")["cancel"] = {"at": NOW, "reason": "stop"}
        report = st.parse_project_report(project_report(reviews=[{"review_id": "R-0001", "verdict": "approve"}]))["report"]
        self.assertEqual([a["kind"] for a in st.plan_actions(self.state, "P-0001", report)], ["stale_silent"])
        self.assertIn("(none)", st.roster(self.state, "P-0001").split("### Open reviews")[1])

    def test_malformed_values_are_rejected_cleanly(self):
        with self.assertRaises(st.StateError):
            st.waits(self.state, "not a time")
        bad = copy.deepcopy(self.state)
        bad["projects"][0]["id"] = 5
        self.assertRegex("; ".join(st.validate(bad)), "projects\\[0\\] must be an object with an id")
        bad = copy.deepcopy(self.state)
        find(bad["workers"], "w-0020")["review"]["id"] = 7
        self.assertRegex("; ".join(st.validate(bad)), "review.id must be R-NNNN")
        bad = copy.deepcopy(self.state)
        find(bad["workers"], "w-0020")["last_report"] = "oops"
        self.assertIn("last_report must be an object or null", "; ".join(st.validate(bad)))
        bad = copy.deepcopy(self.state)
        bad["projects"][0]["user_actions"] = [{"id": "UA-0900"}]
        self.assertIn("user_action requires id and a description string", "; ".join(st.validate(bad)))
        result = st.parse_project_report(project_report(reviews=[{"review_id": 3, "verdict": "approve"}]))
        self.assertFalse(result["ok"])

    def test_archived_foreign_session_is_not_reported(self):
        m = self.state["projects"][0]["manager"]
        rows = [{"session_id": m["session_id"], "running": False, "archived": False},
                {"session_id": "sess_rogue", "started_by": m["session_id"], "archived": True}]
        self.assertEqual([d["decision"] for d in st.manager_reconcile(m, rows)], ["update"])


class ProjectGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.sup = self.root / "sup"
        self.sup.mkdir()
        self.md = self.sup / "CLAUDE.md"
        self.work = self.root / "work"
        self.md.write_text(f"# Supervisor\n\n## Locations\n\n- clone_root: {self.root / 'clones'}\n- work_root: {self.work}\n", encoding="utf-8")
        (self.sup / ".supervisor").mkdir()
        shutil.copyfile(SCRIPT, self.sup / ".supervisor" / "state_tool.py")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(["prepare-dir", "--claude-md", str(self.md), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_hook_command(self):
        cmd = st.guard_hook_command("/s/state_tool.py", "/p dir", "manager")
        self.assertEqual(cmd, "python3 /s/state_tool.py guard --dir '/p dir' --role manager; [ $? -eq 3 ] && exit 2; exit 0")

    def test_prepare_project_dir_and_guard_exit_codes(self):
        dest = self.work / "P-0001-work-mcp"
        settings = dest / ".claude" / "settings.json"
        code, out, _ = self.run_cli("--project", "P-0001-work-mcp")
        self.assertEqual((code, out), (0, f"created: {dest}\ncreated: {settings}\n"))
        command = json.loads(settings.read_text())["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("--role manager", command)
        commit = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}, "cwd": str(dest)})
        proc = subprocess.run(["sh", "-c", command], input=commit, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("The project manager only reads", proc.stderr)
        read = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git log -1"}, "cwd": str(dest)})
        self.assertEqual(subprocess.run(["sh", "-c", command], input=read, capture_output=True, text=True).returncode, 0)
        self.assertEqual(self.run_cli("--project", "P-0001-work-mcp")[1], f"exists: {dest}\nexists: {settings}\n")

    def test_existing_hooks_are_kept(self):
        dest = self.work / "P-0002-x"
        settings = dest / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}]}}))
        code, out, _ = self.run_cli("--project", "P-0002-x")
        self.assertEqual((code, out), (0, f"exists: {dest}\nupdated: {settings}\n"))
        entries = json.loads(settings.read_text())["hooks"]["PreToolUse"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["hooks"][0]["command"], "true")

    def test_invalid_names_and_outside_root(self):
        self.assertEqual(self.run_cli("--project", "T-0001-x")[0], 1)
        self.assertEqual(self.run_cli("--project", "P-0001-Bad")[0], 1)
        link = self.work / "P-0003-out"
        self.work.mkdir()
        link.symlink_to(self.root)
        code, _, err = self.run_cli("--project", "P-0003-out")
        self.assertEqual(code, 1)
        self.assertIn("resolves outside", err)

    def test_manager_block_message(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": "/p"}
        self.assertIn("The project manager only reads", st.guard_decision(payload, "/p", {}, "manager"))
        self.assertIn("The supervisor does not change repositories", st.guard_decision(payload, "/p", {}))


class SubcommandSurfaceTest(unittest.TestCase):
    def test_project_subcommands_exist(self):
        parser = st.build_parser()
        names = set(next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices)
        self.assertTrue({"setup", "commit", "digest", "parse-report", "guard", "prepare-dir", "check-cwd", "follow-ups",
                         "validate-follow-ups", "version", "parse-project-report", "plan-actions", "roster", "stale-waits",
                         "manager-reconcile"} <= names, names)
        self.assertEqual(names & {"waits", "migrate-v2", "export-v1", "retag-notes"}, set())


class ProjectDigestTest(unittest.TestCase):
    def test_digest_projects(self):
        plain = st.digest(fixture_state(), "/s/state.json")
        self.assertNotIn("projects:", plain)
        state = fixture_state()
        add_project(state, last_review=1)["user_actions"] = [{"id": "UA-0900", "description": "Answer it", "since": NOW}]
        w = project_worker(state)
        w["last_report"], w["review"] = rep("m1"), review()
        text = st.digest(state, "/s/state.json")
        self.assertIn("- P-0001 Work MCP | manager sess_mgr_P-0001 idle | doc https://github.com/org/repo/issues/1 | open reviews: R-0001 | tasks: T-0020", text)
        self.assertIn("- P-0001 UA-0900: Answer it", text)
        self.assertIn("- [P-0001] T-0020 [", text)
        self.assertLess(text.index("\nprojects:"), text.index("\ntasks:"))



def investigation_task(state, task_id, worker_id, kind="non-git", cwd="/data/inv"):
    if kind == "git":
        git_task(state, task_id, worker_id)
    else:
        nongit_task(state, task_id, worker_id, cwd, "running", "idle", session_id="sess_" + worker_id)
    task = find(state["tasks"], task_id)
    task["investigation"] = True
    return task


def finding(wid, ref="m1", summary="Cause: retry is skipped on 429"):
    return {"worker_id": wid, "session_id": "sess_" + wid, "title": f"T-0090|{wid} survey",
            "summary": summary, "message_ref": ref, "at": NOW}


class InvestigationTest(unittest.TestCase):
    def setUp(self):
        self.current = fixture_state()

    def assertRejected(self, candidate, pattern, current=None):
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(current or self.current, candidate, NOW)
        self.assertRegex(str(ctx.exception), pattern)

    def assertInvalid(self, state, pattern):
        errors = st.validate(state)
        self.assertTrue(any(re.search(pattern, e) for e in errors), errors)

    def investigated(self, kind="non-git"):
        """An investigation worker whose findings are recorded, still running."""
        state = fixture_state()
        task = investigation_task(state, "T-0090", "w-0090", kind)
        w = find(state["workers"], "w-0090")
        if kind == "git":
            commit_artifacts(state, "T-0090")
            w["session_id"] = "sess_w-0090"
        else:
            task["artifacts"] = [{"kind": "file", "label": "notes", "path": "/data/inv/report.md"}]
        w["last_report"] = rep("m1")
        task["findings"] = [finding("w-0090")]
        return state

    # Stage 1: recording and carry-over

    def test_findings_invariants(self):
        state = fixture_state()
        investigation_task(state, "T-0090", "w-0090")["findings"] = [finding("w-0090")]
        self.assertEqual(st.validate(state), [])
        named = "findings w-0090 must name a worker of an investigation task by its session_id, once"
        shape = "findings must be a list of"
        for mutate, pattern in (
            (lambda t: t.pop("investigation"), named),
            (lambda t: t["findings"][0].update(session_id="sess_other"), named),
            (lambda t: t["findings"][0].update(worker_id="w-0999"), "findings w-0999 must name"),
            (lambda t: t["findings"].append(finding("w-0090")), named),
            (lambda t: t["findings"][0].pop("message_ref"), shape),
            (lambda t: t["findings"][0].update(summary=""), shape),
            (lambda t: t.update(findings="x"), shape),
            (lambda t: t.update(investigation="yes"), "investigation must be true when present"),
        ):
            bad = copy.deepcopy(state)
            mutate(find(bad["tasks"], "T-0090"))
            self.assertInvalid(bad, pattern)
        stub = {"id": "T-0091", "title": "old", "request": "x", "artifacts": [], "archived_at": NOW,
                "investigation": True, "findings": [finding("w-0999")]}
        state["history"].insert(0, stub)
        self.assertEqual(st.validate(state), [])
        stub["findings"][0]["title"] = ""
        self.assertInvalid(state, r"history T-0091: findings must be a list of")

    def test_interactive_worker_flag_is_true_when_present(self):
        state = fixture_state()
        worker = state["workers"][0]
        worker["interactive"] = True
        self.assertEqual(st.validate(state), [])
        worker["interactive"] = "yes"
        self.assertInvalid(state, rf"worker {worker['id']}: interactive must be true when present")

    def test_findings_and_investigation_carried_into_stub_and_concatenated(self):
        investigation_task(self.current, "T-0090", "w-0090")
        cand = copy.deepcopy(self.current)
        task = find(cand["tasks"], "T-0090")
        task.update(no_result=[no_result("w-0090")], findings=[finding("w-0090")], confirmed={"at": NOW})
        find(cand["workers"], "w-0090").update(intended_state="terminated", observed_state="terminated")
        new = st.next_state(self.current, cand, NOW)
        stub = find(new["history"], "T-0090")
        self.assertEqual((stub["investigation"], stub["findings"]), (True, [finding("w-0090")]))

        investigation_task(new, "T-0090", "w-0091")
        cand = copy.deepcopy(new)
        task = find(cand["tasks"], "T-0090")
        task.update(no_result=[no_result("w-0091")], findings=[finding("w-0091", "m2")], confirmed={"at": NOW})
        find(cand["workers"], "w-0091").update(intended_state="terminated", observed_state="terminated")
        new = st.next_state(new, cand, NOW)
        self.assertEqual(find(new["history"], "T-0090")["findings"], [finding("w-0090"), finding("w-0091", "m2")])

        nongit_task(self.current, "T-0092", "w-0092", "/data/plain", "running", "idle")
        cand = copy.deepcopy(self.current)
        find(cand["tasks"], "T-0092").update(no_result=[no_result("w-0092")], confirmed={"at": NOW})
        find(cand["workers"], "w-0092").update(intended_state="terminated", observed_state="terminated")
        stub = find(st.next_state(self.current, cand, NOW)["history"], "T-0092")
        self.assertNotIn("findings", stub)
        self.assertNotIn("investigation", stub)

    def test_derived_from_shape(self):
        state = fixture_state()
        nongit_task(state, "T-0093", "w-0093", "/data/fix", "running", "idle")
        task = find(state["tasks"], "T-0093")
        task["derived_from"] = {"task_id": "T-0001-gone", "context": "Investigated: retry is skipped on 429"}
        self.assertEqual(st.validate(state), [])
        for value in ({"task_id": "T-0090"}, {"task_id": "", "context": "c"}, "T-0090", []):
            task["derived_from"] = value
            self.assertInvalid(state, "task T-0093: derived_from must be {task_id, context} with non-empty strings")

    def test_missing_worker_with_findings_finishes_task(self):
        current = self.investigated()
        cand = copy.deepcopy(current)
        find(cand["tasks"], "T-0090")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0090").update(intended_state="terminated", observed_state="missing")
        new = st.next_state(current, cand, NOW)
        self.assertNotIn("T-0090", [t["id"] for t in new["tasks"]])
        self.assertEqual(find(new["history"], "T-0090")["findings"], [finding("w-0090")])

        cand = copy.deepcopy(current)
        task = find(cand["tasks"], "T-0090")
        task["findings"] = []
        find(cand["workers"], "w-0090").update(intended_state="terminated", observed_state="missing")
        self.assertEqual(find(st.next_state(current, cand, NOW)["tasks"], "T-0090")["status"], "needs_user")



NOTES = FIXTURES / "notes"
NOTE_NOW = "2026-11-10T09:00:00+09:00"


def note(name):
    return (NOTES / f"{name}.md").read_text(encoding="utf-8")


def note_section(text, title):
    return st.parse_sections(st.parse_frontmatter(text)[1])[title]


def note_uas(text):
    return {ua["id"]: ua for ua in st.parse_user_actions(note_section(text, "アクション"))}


def apply_twice(test, text, ops, rev=13):
    once, ids, problems = st.apply_note_ops(text, ops, NOTE_NOW, rev)
    twice, ids2, _ = st.apply_note_ops(once, ops, NOTE_NOW, rev)
    test.assertEqual(twice, once)
    test.assertEqual(ids2, [])
    return once, ids, problems


class FrontmatterTest(unittest.TestCase):
    def test_reads_obsidian_reserialized_shapes(self):
        props, body, errors = st.parse_frontmatter(note("task_obsidian"))
        self.assertEqual(errors, [])
        self.assertEqual(props["uid"], "20250418_081420")
        self.assertIsNone(props["aliases"])
        self.assertIsNone(props["archived_at"])
        self.assertEqual(props["tags"], ["task", "hobby"])
        self.assertIsNone(props["due_date"])
        self.assertEqual(props["completed_at"], "2025-05-24T16:36:00")
        self.assertEqual(props["status"], "done")
        self.assertEqual(props["parent"], ["2025/04/20250418_080000.md"])
        self.assertTrue(body.startswith("## 概要\n"))

    def test_reads_json_shapes(self):
        props, _, errors = st.parse_frontmatter(note("task_managed"))
        self.assertEqual(errors, [])
        self.assertEqual(list(props), [k for k in st.NOTE_KEYS if k not in ("agent_cost_estimated", "waiting_for", "summary", "subtasks", "task_id", "project_id", "proposed_by", "follows")])
        self.assertEqual((props["uid"], props["aliases"], props["tags"]), ("20261109_221500", [], ["task", "oss"]))
        self.assertEqual((props["status"], props["assignee"], props["parent"]), ("in progress", "user", "[[20261101_090000]]"))
        self.assertEqual(props["created_at"], "2026-11-09 22:15:00")

    def test_only_a_newline_ends_a_line(self):
        for title in ("a\u2028b", "a\u2029b", "a\u0085b", "a\x0bb"):
            for nl in ("\n", "\r\n"):
                with self.subTest(title=title, nl=nl):
                    text = nl.join(["---", f"title: {title}", 'status: "backlog"', "---", "本文", ""])
                    self.assertEqual(st.parse_frontmatter(text), ({"title": title, "status": "backlog"}, f"本文{nl}", []))
                    self.assertEqual(st.set_props(text, {"status": "done"}), text.replace("backlog", "done"))
                    self.assertEqual(st.parse_frontmatter(st.set_props(text, {"title": title + "c"}))[0]["title"], title + "c")
        self.assertEqual(st.parse_frontmatter("")[2], ["missing frontmatter"])

    def test_outside_the_subset_is_an_error_and_never_written(self):
        text = note("note_unsupported")
        _, _, errors = st.parse_frontmatter(text)
        self.assertEqual(len(errors), 3, errors)
        with self.assertRaises(st.StateError):
            st.set_props(text, {"status": "done"})
        self.assertEqual(st.parse_frontmatter("## 概要\n")[2], ["missing frontmatter"])
        self.assertEqual(st.parse_frontmatter("---\ntitle: x\n")[2], ["frontmatter is not closed"])
        self.assertTrue(st.parse_frontmatter('---\nuid: "a"\nuid: "b"\n---\n')[2])

    def test_set_props_changes_only_the_target_lines(self):
        text = note("task_obsidian")
        out = st.set_props(text, {"status": "in progress", "assignee": "agent"})
        self.assertEqual(out, text.replace("status: done\n", 'status: "in progress"\nassignee: "agent"\n'))

    def test_set_props_keeps_equal_values_byte_identical(self):
        text = note("task_obsidian")
        self.assertEqual(st.set_props(text, {"status": "done", "tags": ["task", "hobby"], "archived_at": None}), text)

    def test_set_props_inserts_missing_keys_in_note_key_order(self):
        text = note("task_obsidian")
        out = st.set_props(text, {"follows": "[[20250101_000000]]", "pending_until": "2026-01-01"})
        lines = out.splitlines()
        self.assertEqual(lines[lines.index("due_date:") + 1], 'pending_until: "2026-01-01"')
        self.assertEqual(lines[lines.index("  - 2025/04/20250418_080000.md") + 1], 'follows: "[[20250101_000000]]"')
        self.assertEqual(lines[lines.index('follows: "[[20250101_000000]]"') + 1], "")
        self.assertEqual(st.parse_frontmatter(out)[2], [])

    def test_set_props_replaces_a_block_list_and_writes_raw_and_json_values(self):
        text = note("task_obsidian")
        out = st.set_props(text, {"tags": ["task"], "archived_at": "2026-11-10 09:00:00", "completed_at": "2026-11-10"})
        self.assertIn('tags: ["task"]\n\ndue_date:', out)
        self.assertIn("archived_at: 2026-11-10 09:00:00\n", out)
        self.assertIn('completed_at: "2026-11-10"\n', out)
        self.assertNotIn("  - hobby", out)
        self.assertEqual(st.parse_frontmatter(out)[0]["archived_at"], "2026-11-10 09:00:00")
        with self.assertRaises(st.StateError):
            st.set_props(text, {"owner": "x"})

    def test_parse_sections_ignores_fenced_headings_and_keeps_h3(self):
        sections = st.parse_sections(st.parse_frontmatter(note("task_obsidian"))[1])
        self.assertEqual(list(sections), ["概要", "サブタスク", "関連ノート", "関連資料", "ログ"])
        self.assertIn("## not a heading inside a fence", sections["サブタスク"])
        self.assertIn("### メモ", note_section(note("task_managed"), "アクション"))


class NoteTemplateTest(unittest.TestCase):
    def test_task_note_follows_the_create_task_format(self):
        text = st.new_note_text("20261110_090000", "README の typo を直す", "task", "in progress", "agent", NOTE_NOW,
                                "typo を直してください。\n\n- README.md", parent="20261101_090000")
        self.assertTrue(text.startswith('---\nuid: "20261110_090000"\ntitle: "README の typo を直す"\npara: "Project"\n'
                                        "aliases: []\ncreated_at: 2026-11-10 09:00:00\narchived_at: null\n"
                                        'tags: ["supervised"]\n'))
        props, body, errors = st.parse_frontmatter(text)
        self.assertEqual(errors, [])
        self.assertEqual(list(props), [k for k in st.NOTE_KEYS if k not in ("agent_cost_estimated", "waiting_for", "subtasks", "task_id", "project_id", "proposed_by", "follows")])
        self.assertEqual((props["status"], props["assignee"], props["parent"]), ("in progress", "agent", "[[20261101_090000]]"))
        self.assertFalse(re.search(r"^# ", body, re.M))
        sections = st.parse_sections(body)
        self.assertEqual(list(sections), [n for n in st.NOTE_SECTIONS if n != st.KN_SECTION])
        self.assertEqual(sections["概要"].strip(), "typo を直してください。\n\n- README.md")

    def test_project_note_and_optional_links(self):
        text = st.new_note_text("20261110_090001", "Work MCP", "project", "backlog", "user", NOTE_NOW)
        props = st.parse_frontmatter(text)[0]
        self.assertEqual(props["tags"], ["supervised", "project", "task"])
        self.assertNotIn("parent", props)
        self.assertNotIn("follows", props)
        self.assertNotIn("agent_cost", props)
        sections = st.parse_sections(st.parse_frontmatter(text)[1])
        self.assertEqual(list(sections), ["概要", "タスク", "知見", "関連ノート", "関連資料", "ログ"])
        self.assertIn("    - 'parent == this'\n", sections["タスク"])
        self.assertNotIn("inFolder", sections["タスク"])
        self.assertEqual(sections["タスク"].count(st.TASK_SORT + "\n"), 2)
        self.assertEqual(sections["タスク"].count(st.PRIORITY_FORMULA + "\n"), 2)
        self.assertIn("summary, priority,", sections["タスク"])
        user, agent = sections["タスク"].split("### エージェントの番")
        self.assertTrue(user.lstrip("\n").startswith("### ユーザーの番\n"))
        self.assertIn("""    - assignee.containsAny("user", "external")\n""", user)
        self.assertIn("order: [formula.title, waiting_for, summary, priority, task_id, subtasks]\n", user)
        self.assertNotIn("waiting", agent)
        self.assertIn("""    - 'assignee == "agent"'\n""", agent)
        self.assertNotIn("assignee]", sections["タスク"])
        follows = st.parse_frontmatter(st.new_note_text("u", "t", "task", "backlog", "agent", NOTE_NOW, follows="20261101_000000"))[0]
        self.assertEqual(follows["follows"], "[[20261101_000000]]")
        for args in (("u", "t", "memo", "backlog", "agent"), ("u", "t", "task", "new", "agent"), ("u", "t", "task", "backlog", "bot")):
            with self.assertRaises(st.StateError):
                st.new_note_text(*args, NOTE_NOW)

    def test_create_op_writes_only_into_an_empty_note(self):
        op = {"op": "create", "uid": "20261110_090000", "title": "t", "kind": "task", "status": "in progress",
              "assignee": "agent", "request": "依頼"}
        text, ids, problems = apply_twice(self, "", [op, {"op": "log", "text": "受領しました"}])
        self.assertEqual(problems, [])
        self.assertEqual(ids, ["sv-log-r13-1"])
        self.assertTrue(text.startswith(st.new_note_text("20261110_090000", "t", "task", "in progress", "agent", NOTE_NOW, "依頼")[:200]))
        self.assertIn("- 2026-11-10 09:00 受領しました ^sv-log-r13-1", note_section(text, "ログ"))
        existing = note("task_managed")
        self.assertEqual(st.apply_note_ops(existing, [op], NOTE_NOW, 13)[0], existing)

    def test_assign_uid_only_when_missing(self):
        text = note("note_without_uid")
        out, _, problems = apply_twice(self, text, [{"op": "assign_uid", "uid": "20261110_090000"}])
        self.assertEqual(problems, [])
        self.assertEqual(out, text.replace("---\n", '---\nuid: "20261110_090000"\n', 1))
        managed = note("task_managed")
        self.assertEqual(st.apply_note_ops(managed, [{"op": "assign_uid", "uid": "x"}], NOTE_NOW, 13)[0], managed)
        _, _, problems = st.apply_note_ops(note("note_unsupported").replace('uid: "20261109_230000"\n', ""),
                                           [{"op": "assign_uid", "uid": "x"}], NOTE_NOW, 13)
        self.assertEqual(len(problems), 1)

    def test_summary_op_sets_one_short_line(self):
        text = note("task_managed")
        out, ids, problems = apply_twice(self, text, [{"op": "summary", "text": "w-0120 が実装中。\n push 判断待ち"}])
        self.assertEqual((ids, problems), ([], []))
        self.assertEqual(out, text.replace('assignee: "user"\n', 'assignee: "user"\nsummary: "w-0120 が実装中。 push 判断待ち"\n', 1))
        long = st.apply_note_ops(text, [{"op": "summary", "text": "あ" * 100}], NOTE_NOW, 13)[0]
        self.assertEqual(st.parse_frontmatter(long)[0]["summary"], "あ" * 79 + "…")
        replaced = st.apply_note_ops(out, [{"op": "summary", "text": "完了"}], NOTE_NOW, 14)[0]
        self.assertEqual(st.parse_frontmatter(replaced)[0]["summary"], "完了")
        for bad in ("", " \n", None):
            with self.assertRaises(st.StateError):
                st.apply_note_ops(text, [{"op": "summary", "text": bad}], NOTE_NOW, 13)

    def test_log_entries_append_once_and_keep_the_rest(self):
        text = note("task_obsidian")
        out, ids, _ = apply_twice(self, text, [{"op": "log", "text": "検証しました\n詳細"}, {"op": "log", "id": "sv-log-x", "text": "次"}])
        self.assertEqual(ids, ["sv-log-r13-0", "sv-log-x"])
        self.assertEqual(out, text + "- 2026-11-10 09:00 検証しました ^sv-log-r13-0\n    詳細\n- 2026-11-10 09:00 次 ^sv-log-x\n")
        with self.assertRaises(st.StateError):
            st.apply_note_ops(text, [{"op": "nope"}], NOTE_NOW, 13)


def section_of(lines):
    return "\n".join(["## アクション", ""] + lines + ["", "## ログ", ""])


def actions_note(lines):
    return f"---\nuid: \"u\"\ntags: [\"supervised\"]\n---\n{section_of(lines)}"


TRICKY = "見出しのような行:\n## 二段\n### 三段\n#### やりとり\n> [!done]- 完了 (1)\n\n  先頭の空白"


class ActionSectionTest(unittest.TestCase):
    def test_kinds_and_open_state(self):
        uas = st.parse_user_actions(note_section(note("task_managed"), "アクション"))
        self.assertEqual([u["id"] for u in uas], ["UA-0160", "UA-0161", "UA-0164", None, "UA-0163"])
        by_id = {u["id"]: u for u in uas}
        self.assertEqual((by_id["UA-0160"]["kind"], by_id["UA-0160"]["answer_required"]), ("ask", True))
        self.assertEqual((by_id["UA-0161"]["kind"], by_id["UA-0161"]["detector"]), ("auto", "pr_closed"))
        self.assertEqual(by_id["UA-0161"]["url"], "https://github.com/org/repo-a/pull/42")
        self.assertEqual((by_id[None]["kind"], by_id[None]["assignee"], by_id[None]["description"]), ("req", "agent", "CHANGELOG も直す"))
        self.assertEqual({k: st.ua_open(v) for k, v in by_id.items()},
                         {"UA-0160": True, "UA-0161": True, "UA-0164": True, None: True, "UA-0163": False})
        self.assertEqual((by_id["UA-0163"]["done"], by_id["UA-0163"]["done_rev"], by_id["UA-0163"]["answer"]),
                         ("2026-11-09T22:40:00+09:00", 12, "待ちます"))
        self.assertEqual(by_id["UA-0160"]["body"], "typo を 3 か所直した。")
        self.assertEqual(by_id["UA-0160"]["answer"], "push してください\n\nmain への PR も作ってください")
        self.assertEqual((by_id["UA-0161"]["body"], by_id["UA-0161"]["answer"]), ("[repo-a#42](https://github.com/org/repo-a/pull/42)", ""))
        self.assertEqual((by_id["UA-0164"]["body"], by_id["UA-0164"]["answer"]), ("", ""))

    def test_sample_note(self):
        uas = st.parse_user_actions(note_section(note("task_sample"), "アクション"))
        self.assertEqual([(u["id"], u["assignee"], u["kind"], bool(u["done"])) for u in uas], [
            ("UA-0240", "user", "ask", False), ("UA-0241", "user", "auto", False), ("AA-0242", "agent", "req", False),
            (None, "agent", "req", False), ("UA-0238", "user", "ask", True), ("UA-0239", "user", "auto", True)])
        by_id = {u["id"]: u for u in uas}
        self.assertEqual(by_id["UA-0241"]["body"], "「Compatibilty」の表記は表の見出しにも使われています。\n見出しも含めてすべて「Compatibility」に直してよいですか。\n\n"
                         "(1) すべて直す (2) 本文だけ直す\n\n[w-0130 の報告](https://github.com/handlename/agent-skills/blob/main/README.md)")
        self.assertIn("## のような行が原文にあっても", by_id["AA-0242"]["body"])
        self.assertEqual([by_id[i]["answer"] for i in ("UA-0240", "UA-0241", "AA-0242")], ["", "", ""])
        self.assertEqual((by_id["UA-0238"]["body"], by_id["UA-0238"]["answer"]),
                         ("どのリポジトリ (owner/repo) の README ですか。", "handlename/agent-skills"))
        self.assertEqual((by_id["UA-0239"]["answer"], by_id["UA-0239"]["done_rev"]), ("米国式(w-0130 のセッションで回答)", 905))
        self.assertEqual(by_id[None]["description"], "docs/ 配下の Markdown も同じ typo がないか見る")

    def test_render_round_trip(self):
        for ua in st.parse_user_actions(note_section(note("task_sample"), "アクション")):
            if ua["id"] is None or ua["done"]:
                continue
            with self.subTest(ua=ua["id"]):
                self.assertEqual(st.parse_user_actions("\n".join(st.render_ua_block(ua))), [ua])
        self.assertEqual(st.render_ua_block(note_uas(note("task_sample"))["UA-0240"])[:4], [
            "### [UA-0240] @user Decide whether to push branch `claude/t0999-readme-typo-1a2b3c` of `agent-skills` (and whether to open a PR)",
            "", "<!-- sv ask answer since=2026-11-11T22:40:00+09:00 -->", ""])

    def test_layout_rules(self):
        lines = [
            "### [UA-0001] @user メタデータの無い番号つき見出し",
            "",
            "### [UA-0002] @user 空行なしメタデータは拾わない",
            "<!-- sv ask since=s -->",
            "本文",
            "#### やりとり",
            "答え",
            "### [UA-0003] @user 空行あり",
            "",
            "<!-- sv ask since=s -->",
            "",
            "本文",
            "",
            "#### やりとり",
            "",
            "答え",
            "",
            "### @user 番号なしの user は拾わない",
            "### 自由な見出し",
            "ユーザーのメモ",
            "### [UA-0004] @user フェンス",
            "",
            "<!-- sv auto=worker_started since=s -->",
            "```",
            "### [UA-0009] @user フェンスの中",
            "#### やりとり",
            "```",
            "### @agent 依頼",
            "",
            "ユーザーの文",
        ]
        uas = st.parse_user_actions("\n".join(lines))
        self.assertEqual([(u["id"], u["description"]) for u in uas],
                         [("UA-0003", "空行あり"), ("UA-0004", "フェンス"), (None, "依頼")])
        self.assertEqual((uas[0]["body"], uas[0]["answer"]), ("本文", "答え"))
        self.assertEqual((uas[1]["body"], uas[1]["answer"]), ("```\n### [UA-0009] @user フェンスの中\n#### やりとり\n```", ""))
        self.assertEqual(uas[2]["body"], "ユーザーの文")

    def test_an_unclosed_comment_in_outside_text_hides_nothing(self):
        text = note("task_managed")
        body = "README の `<!--` が閉じていません\n次の行"
        out, ids, problems = apply_twice(self, text, [{"op": "ua_add", "ua": {"id": "UA-0165", "kind": "ask", "description": "q", "body": body}}])
        sections = st.parse_sections(st.parse_frontmatter(out)[1])
        self.assertEqual(list(sections), list(st.parse_sections(st.parse_frontmatter(text)[1])))
        self.assertEqual(st.parse_artifacts(sections["成果物"])[0], st.parse_artifacts(note_section(text, "成果物"))[0])
        self.assertEqual((note_uas(out)["UA-0165"]["body"], len(st.parse_user_actions(sections["アクション"]))), (body, 6))
        create = {"op": "create", "uid": "u", "title": "t", "kind": "task", "status": "in progress", "assignee": "agent",
                  "request": "整形した依頼", "original": "原文 <!-- 閉じない\n続き"}
        created, _, problems = st.apply_note_ops("", [create, {"op": "ua_add", "ua": {"id": "UA-0001", "kind": "ask", "description": "q"}},
                                                      {"op": "log", "text": "受領"}], NOTE_NOW, 1)
        self.assertEqual(problems, [])
        self.assertEqual(list(st.parse_sections(st.parse_frontmatter(created)[1])), [n for n in st.NOTE_SECTIONS if n != st.KN_SECTION])
        self.assertEqual(st._request_text(note_section(created, "概要")), "原文 <!-- 閉じない\n続き")
        self.assertEqual(list(note_uas(created)), ["UA-0001"])

    def test_a_comment_mark_in_a_code_span_hides_nothing(self):
        for text in ("`<!-- sv` 行の解析", "`` a`<!-- `` b", "`x` と `<!--` と `-->`"):
            with self.subTest(text=text):
                self.assertEqual(st._strip_ignored([text, "## ログ"]), [text, "## ログ"])
        self.assertEqual(st._strip_ignored(["a `b` <!-- `c", "## 隠れる", "--> d", "` <!--", "x"]), ["a `b` ", "", " d", "` ", ""])
        out, _, _ = apply_twice(self, note("task_managed"), [{"op": "st_add", "st": {"id": "ST-0099", "text": "`<!-- sv` 行の解析を直す"}}])
        self.assertIn("`<!-- sv` 行の解析を直す", [i["text"] for i in st.parse_subtasks(note_section(out, "サブタスク"))])
        self.assertEqual(st._hidden_sections(note("task_managed"), out), [])

    def test_a_section_that_stays_hidden_is_an_error(self):
        for opener in ("<!-- 閉じない", "```"):
            with self.subTest(opener=opener), self.assertRaisesRegex(st.StateError, "`## ログ` cannot be written"):
                st.apply_note_ops(f"## 概要\n\n{opener}\n\n## ログ\n", [{"op": "log", "text": "x"}], NOTE_NOW, 1)

    def test_a_quoted_callout_heading_is_not_the_callout(self):
        text = note("task_sample")
        op = {"op": "ua_add", "ua": {"id": "UA-0300", "kind": "ask", "description": "q", "body": "[!done]- 完了 (1)\n書式の説明"}}
        out, _, _ = apply_twice(self, text, [op])
        uas = note_uas(out)
        self.assertEqual(uas["UA-0300"]["body"], "[!done]- 完了 (1)\n書式の説明")
        self.assertTrue(uas["UA-0238"]["done"] and uas["UA-0239"]["done"])
        acked = st.apply_note_ops(out, [{"op": "ua_ack", "id": "UA-0300"}], NOTE_NOW, 14)[0]
        section = note_section(acked, "アクション")
        self.assertIn("> [!done]- 完了 (3)\n", section)
        self.assertNotIn("### [UA-0300]", section)
        self.assertTrue(section.rstrip().endswith(f"> - [UA-0300] @user q <!-- sv ask since={NOTE_NOW} done={NOTE_NOW} r14 -->\n"
                                                  ">     > [!sv-agent] 2026-11-10 09:00\n>     > [!done]- 完了 (1)\n>     > 書式の説明\n>     >\n>\n>     #### やりとり"))
        self.assertEqual(note_uas(acked)["UA-0300"]["body"], "[!done]- 完了 (1)\n書式の説明")

    def test_a_request_below_the_callout_is_read_and_adopted(self):
        text = note("task_sample").replace("\n## サブタスク", "\n### @agent 最後に足した依頼\n\n本文\n\n## サブタスク")
        uas = st.parse_user_actions(note_section(text, "アクション"))
        self.assertIn((None, "最後に足した依頼", "本文"), [(u["id"], u["description"], u["body"]) for u in uas])
        out, ids, problems = apply_twice(self, text, [{"op": "ua_adopt", "ua": {"id": "AA-0250", "description": "最後に足した依頼"}}])
        self.assertEqual((ids, problems), (["aa-0250"], []))
        acked = st.apply_note_ops(out, [{"op": "ua_ack", "id": "AA-0250"}], NOTE_NOW, 14)[0]
        self.assertEqual((note_uas(acked)["AA-0250"]["done"], note_uas(acked)["AA-0250"]["body"]), (NOTE_NOW, "本文"))
        self.assertIn("> [!done]- 完了 (3)\n", acked)

    def test_quoted_text_keeps_the_section_layout(self):
        text = note("task_managed")
        ops = [{"op": "ua_add", "ua": {"id": "UA-0165", "kind": "auto", "detector": "worker_report", "description": "Answer w-0120",
                                       "body": TRICKY}},
               {"op": "ua_answer", "id": "UA-0165", "text": TRICKY}, {"op": "ua_answer", "id": "UA-0164", "text": TRICKY}]
        out, ids, problems = apply_twice(self, text, ops)
        self.assertEqual((ids, problems), (["ua-0165"], []))
        sections = st.parse_sections(st.parse_frontmatter(out)[1])
        self.assertEqual(list(sections), list(st.parse_sections(st.parse_frontmatter(text)[1])))
        uas = note_uas(out)
        self.assertEqual(len(st.parse_user_actions(sections["アクション"])), 6)
        self.assertEqual((uas["UA-0165"]["body"], uas["UA-0165"]["answer"], uas["UA-0164"]["answer"]), (TRICKY, TRICKY, TRICKY))
        acked = st.apply_note_ops(out, [{"op": "ua_ack", "id": "UA-0165"}], NOTE_NOW, 14)[0]
        self.assertEqual((note_uas(acked)["UA-0165"]["body"], note_uas(acked)["UA-0165"]["answer"]), (TRICKY, TRICKY))
        self.assertEqual(len(st.parse_user_actions(note_section(acked, "アクション"))), 6)

    def test_ua_add_goes_before_the_callout_once(self):
        text = note("task_managed")
        op = {"op": "ua_add", "ua": {"id": "UA-0165", "kind": "auto", "detector": "worker_report", "description": "Answer w-0120 in Herdr",
                                     "body": "which file?\n\n[w-0120](https://example.com)"}}
        out, ids, _ = apply_twice(self, text, [op])
        self.assertEqual(ids, ["ua-0165"])
        block = "\n".join(st.render_ua_block(note_uas(out)["UA-0165"]))
        self.assertEqual(block, "### [UA-0165] @user Answer w-0120 in Herdr\n\n<!-- sv auto=worker_report since=2026-11-10T09:00:00+09:00 -->\n\n"
                                "> [!sv-agent] 2026-11-10 09:00\n> which file?\n>\n> [w-0120](https://example.com)\n>\n\n#### やりとり\n\n- [ ] 完了にする")
        self.assertIn("- [ ] 自分用のチェック(メタデータなし)\n\n" + block + "\n\n\n\n> [!done]- 完了 (1)\n", out)
        self.assertEqual(out.replace(block + "\n\n\n\n", ""), text)
        for bad in ({"id": "UA-0166", "kind": "auto", "detector": "nope", "description": "x"},
                    {"id": "UA-0166", "kind": "ask", "description": "a\nb"}, {"id": "166", "kind": "ask", "description": "x"},
                    {"id": "UA-0166", "kind": "slot", "description": "x"}, {"id": "UA-0166", "kind": "ask", "description": "x", "body": 1},
                    {"id": "UA-0166", "kind": "req", "description": "x"}, {"id": "AA-0166", "kind": "ask", "description": "x"},
                    {"id": "AA-0166", "kind": "req", "detector": "worker_report", "description": "x"}):
            with self.subTest(bad=bad), self.assertRaises(st.StateError):
                st.apply_note_ops(text, [{"op": "ua_add", "ua": bad}], NOTE_NOW, 13)
        # A number already used by the other prefix is the same item.
        self.assertEqual(st.apply_note_ops(text, [{"op": "ua_add", "ua": {"id": "AA-0160", "kind": "req", "description": "x"}}], NOTE_NOW, 13)[0], text)

    def test_ua_add_creates_the_section_in_template_order(self):
        text = note("task_obsidian")
        out, _, _ = apply_twice(self, text, [{"op": "ua_add", "ua": {"id": "UA-0001", "kind": "ask", "description": "どちらにしますか"}}])
        self.assertEqual(list(st.parse_sections(st.parse_frontmatter(out)[1]))[:3], ["概要", "サブタスク", "アクション"])
        self.assertEqual(list(note_uas(out)), ["UA-0001"])
        self.assertIn("```\n\n## アクション\n\n### [UA-0001] @user どちらにしますか\n", out)

    def test_ack_moves_the_item_into_the_callout(self):
        text = note("task_managed")
        out, _, problems = apply_twice(self, text, [{"op": "ua_ack", "id": "UA-0160"}])
        self.assertEqual(problems, [])
        ua = note_uas(out)["UA-0160"]
        self.assertEqual((ua["done"], ua["done_rev"], ua["body"], ua["answer"]),
                         (NOTE_NOW, 13, "typo を 3 か所直した。", "push してください\n\nmain への PR も作ってください"))
        self.assertFalse(st.ua_open(ua))
        section = note_section(out, "アクション")
        self.assertTrue(section.startswith("\n### [UA-0161] "))
        self.assertIn("> [!done]- 完了 (2)\n", section)
        self.assertTrue(section.rstrip().endswith(
            "> - [UA-0160] @user Decide whether to push branch `claude/t0120-fix-typo` of `repo-a` "
            f"<!-- sv ask answer since=2026-11-09T22:30:00+09:00 done={NOTE_NOW} r13 -->\n>     > typo を 3 か所直した。\n>\n"
            ">     #### やりとり\n>\n>     push してください\n>\n>     main への PR も作ってください"))
        self.assertTrue(st.journal_reflected(out, {"new_ids": []}, 13))
        self.assertEqual(st.apply_note_ops(text, [{"op": "ua_ack", "id": "UA-0163"}], NOTE_NOW, 13)[0], text)

    def test_ack_creates_the_callout(self):
        text = actions_note(["### [UA-0001] @user q", "", "<!-- sv ask since=s -->", "", "### メモ", "", "自由な文"])
        out, _, _ = apply_twice(self, text, [{"op": "ua_ack", "id": "UA-0001"}])
        self.assertEqual(out, actions_note(["### メモ", "", "自由な文", "", "> [!done]- 完了 (1)",
                                            f"> - [UA-0001] @user q <!-- sv ask since=s done={NOTE_NOW} r13 -->"]))

    def test_answer_writes_into_open_and_done_items(self):
        text = note("task_managed")
        out, _, _ = apply_twice(self, text, [{"op": "ua_answer", "id": "UA-0164", "text": "~/notes"},
                                             {"op": "ua_answer", "id": "UA-0161", "text": "マージ済み"}])
        self.assertIn("#### やりとり\n\n~/notes\n\n\n### @agent", out)
        self.assertIn("[repo-a#42](https://github.com/org/repo-a/pull/42)\n\n#### やりとり\n\nマージ済み\n\n### [UA-0164]", out)
        self.assertEqual((note_uas(out)["UA-0164"]["answer"], note_uas(out)["UA-0161"]["answer"]), ("~/notes", "マージ済み"))
        # ua_ack before ua_answer keeps the answer as well.
        acked = st.apply_note_ops(text, [{"op": "ua_ack", "id": "UA-0164"}, {"op": "ua_answer", "id": "UA-0164", "text": "~/notes"}], NOTE_NOW, 13)[0]
        self.assertEqual(note_uas(acked)["UA-0164"]["answer"], "~/notes")
        self.assertIn("r13 -->\n>     #### やりとり\n>\n>     ~/notes\n", acked)

    def test_answer_appends_once(self):
        cases = (
            ("plain", ["### [UA-0001] @user q", "", "<!-- sv ask since=s -->", "", "#### やりとり", "A", "", "### メモ"], "B(w-0001 のセッションで回答)",
             "A\n\nB(w-0001 のセッションで回答)"),
            ("quoted", ["### [UA-0001] @user q", "", "<!-- sv ask since=s -->", "", "#### やりとり", "> A1", "> A2"], "B",
             "A1\nA2\n\nB"),
            ("callout", ["> [!done]- 完了 (1)", "> - [UA-0001] @user q <!-- sv ask since=s done=d r1 -->", ">     #### やりとり",
                         ">     A"], "B1\nB2", "A\n\nB1\nB2"),
        )
        for name, lines, answer, expected in cases:
            with self.subTest(name):
                out, _, _ = apply_twice(self, actions_note(lines), [{"op": "ua_answer", "id": "UA-0001", "text": answer}])
                self.assertEqual(note_uas(out)["UA-0001"]["answer"], expected)
        out = st.apply_note_ops(actions_note(cases[2][1]), [{"op": "ua_answer", "id": "UA-0001", "text": "B1\nB2"}], NOTE_NOW, 13)[0]
        self.assertIn(">     #### やりとり\n>\n>     A\n>\n>     > B1\n>     > B2\n", out)

    def test_adopt_numbers_the_request_with_the_same_heading(self):
        lines = ["### @agent CHANGELOG も直す", "本文 1", "", "### @agent docs も見る", "", "本文 2"]
        text = actions_note(lines)
        op = {"op": "ua_adopt", "ua": {"id": "AA-0010", "description": "docs も見る"}}
        out, ids, problems = apply_twice(self, text, [op])
        self.assertEqual((ids, problems), (["aa-0010"], []))
        self.assertEqual(out, actions_note(lines[:3] + ["### [AA-0010] @agent docs も見る", "", f"<!-- sv req since={NOTE_NOW} -->", "", "本文 2"]))
        uas = st.parse_user_actions(note_section(out, "アクション"))
        self.assertEqual([(u["id"], u["body"]) for u in uas], [(None, "本文 1"), ("AA-0010", "本文 2")])
        self.assertTrue(st.journal_reflected(out, {"new_ids": ids}, 99))
        self.assertFalse(st.journal_reflected(text, {"new_ids": ids}, 99))
        adopted = st.apply_note_ops(text, [op, {"op": "ua_adopt", "ua": {"id": "AA-0011", "description": "CHANGELOG も直す"}}], NOTE_NOW, 13)[0]
        self.assertEqual([u["id"] for u in st.parse_user_actions(note_section(adopted, "アクション"))], ["AA-0011", "AA-0010"])
        self.assertIn("### [AA-0011] @agent CHANGELOG も直す\n\n<!-- sv req since=2026-11-10T09:00:00+09:00 -->\n\n本文 1", adopted)
        missing = st.apply_note_ops(text, [{"op": "ua_adopt", "ua": {"id": "AA-0012", "description": "直した見出し"}}], NOTE_NOW, 13)
        self.assertEqual(missing[0], text)
        self.assertEqual(missing[2], ["ua_adopt AA-0012: no unnumbered @agent request '直した見出し'"])
        with self.assertRaises(st.StateError):
            st.apply_note_ops(text, [{"op": "ua_adopt", "ua": {"id": "UA-0012", "description": "docs も見る"}}], NOTE_NOW, 13)

    def test_agent_reply_goes_under_the_request_and_keeps_the_users_text(self):
        lines = ["### @agent docs も見る", "", "本文 1", "", "##### 補足", "本文 2"]
        text = actions_note(lines)
        adopt = {"op": "ua_adopt", "ua": {"id": "AA-0010", "description": "docs も見る"}, "reply": "w-0141 に送りました"}
        out, ids, problems = apply_twice(self, text, [adopt])
        self.assertEqual((ids, problems), (["aa-0010"], []))
        self.assertEqual(out, actions_note(["### [AA-0010] @agent docs も見る", "", f"<!-- sv req since={NOTE_NOW} -->"] + lines[1:]
                                          + ["", "#### やりとり", "", f"> [!sv-agent] {NOTE_NOW[:10]} {NOTE_NOW[11:16]}", "> w-0141 に送りました", ">", "", "- [ ] 完了にする", "", ""]))
        finish = [{"op": "ua_ack", "id": "AA-0010"}, {"op": "ua_answer", "id": "AA-0010", "text": "完了: 2 件直しました\nhttps://example.com/c/1"}]
        done, _, problems = apply_twice(self, out, finish, rev=14)
        self.assertEqual(problems, [])
        ua = note_uas(done)["AA-0010"]
        self.assertEqual((ua["done"], ua["body"]), (NOTE_NOW, "本文 1\n\n##### 補足\n本文 2"))
        self.assertEqual(ua["answer"], "")
        self.assertEqual([(m["from"], m["text"]) for m in ua["thread"]],
                         [("agent", "w-0141 に送りました"), ("agent", "完了: 2 件直しました\nhttps://example.com/c/1")])
        added = st.apply_note_ops(actions_note([]), [{"op": "ua_add", "ua": {"id": "AA-0011", "kind": "req", "description": "r", "body": "b"},
                                                      "reply": "T-0200 として受け付けました"}], NOTE_NOW, 13)[0]
        self.assertEqual((note_uas(added)["AA-0011"]["body"], note_uas(added)["AA-0011"]["answer"]), ("b", ""))
        self.assertEqual(note_uas(added)["AA-0011"]["thread"], [{"from": "agent", "text": "T-0200 として受け付けました", "at": "2026-11-10 09:00"}])
        with self.assertRaises(st.StateError):
            st.apply_note_ops(text, [{"op": "ua_add", "ua": {"id": "UA-0012", "kind": "ask", "description": "q"}, "reply": "x"}], NOTE_NOW, 13)

    def test_thread_follow_up_question_and_options(self):
        at = f"{NOTE_NOW[:10]} {NOTE_NOW[11:16]}"
        add = {"op": "ua_add", "ua": {"id": "UA-0001", "kind": "ask", "answer_required": True, "description": "q", "body": "どれ?"},
               "options": ["案A", "案B"]}
        out, _, _ = apply_twice(self, actions_note([]), [add])
        self.assertIn("#### やりとり\n\n- [ ] 案A\n- [ ] 案B\n- [ ] 完了にする\n\n\n\n\n## ログ", out)
        self.assertEqual((note_uas(out)["UA-0001"]["answer"], note_uas(out)["UA-0001"]["thread"]), ("", []))
        # A later item keeps the blank lines of a waiting one.
        more = st.apply_note_ops(out, [{"op": "ua_add", "ua": {"id": "UA-0002", "kind": "ask", "description": "q2"}}], NOTE_NOW, 14)[0]
        self.assertIn("- [ ] 完了にする\n\n\n\n\n### [UA-0002] @user q2\n", more)
        checked = out.replace("- [ ] 案B", "- [x] 案B")
        self.assertEqual(note_uas(checked)["UA-0001"]["answer"], "- [x] 案B")
        # The supervisor asks again in the same item: the user's answer is the text after its last message.
        ask = {"op": "ua_answer", "id": "UA-0001", "from": "agent", "text": "B のどちらの版ですか", "options": ["v1", "v2"]}
        asked, _, _ = apply_twice(self, checked, [ask])
        self.assertIn(f"#### やりとり\n\n- [x] 案B\n\n> [!sv-agent] {at}\n> B のどちらの版ですか\n>\n\n- [ ] v1\n- [ ] v2\n- [ ] 完了にする\n\n\n\n## ログ", asked)
        self.assertNotIn("案A", asked)
        ua = note_uas(asked)["UA-0001"]
        self.assertEqual((ua["answer"], [m["from"] for m in ua["thread"]]), ("", ["user", "agent"]))
        replied = asked.replace("- [ ] 完了にする\n\n\n", "- [ ] 完了にする\n\nv2 で。**急ぎ**です\n")
        self.assertEqual(note_uas(replied)["UA-0001"]["answer"], "v2 で。**急ぎ**です")
        acked = st.apply_note_ops(replied, [{"op": "ua_ack", "id": "UA-0001"}], NOTE_NOW, 14)[0]
        self.assertNotIn("- [ ] v1", acked)
        self.assertNotIn("- [ ] 完了にする", acked)
        self.assertEqual(note_uas(acked)["UA-0001"]["thread"], ua["thread"] + [{"from": "user", "text": "v2 で。**急ぎ**です", "at": None}])
        for bad in ({"options": "a"}, {"options": ["a\nb"]}, {"from": "worker"}):
            with self.subTest(bad=bad), self.assertRaises(st.StateError):
                st.apply_note_ops(out, [dict({"op": "ua_answer", "id": "UA-0001", "text": "x"}, **bad)], NOTE_NOW, 13)

    def test_done_option_marks_the_users_explicit_completion(self):
        add = {"op": "ua_add", "ua": {"id": "UA-0001", "kind": "ask", "description": "q", "body": "どれ?"}, "options": ["案A", "完了にする"]}
        out = st.apply_note_ops(actions_note([]), [add], NOTE_NOW, 13)[0]
        self.assertIn("#### やりとり\n\n- [ ] 案A\n- [ ] 完了にする\n\n", out)
        self.assertFalse(note_uas(out)["UA-0001"]["done_marked"])
        checked = out.replace("- [ ] 完了にする", "- [x] 完了にする")
        ua = note_uas(checked)["UA-0001"]
        self.assertEqual((ua["answer"], ua["done_marked"]), ("- [x] 完了にする", True))
        self.assertTrue(note_uas(checked.replace("- [x] 完了にする", "- [X] 完了にする\n\nB でお願いします"))["UA-0001"]["done_marked"])
        # A mark the supervisor has replied to is history, not the current answer.
        asked = st.apply_note_ops(checked, [{"op": "ua_answer", "id": "UA-0001", "from": "agent", "text": "どちらですか"}], NOTE_NOW, 14)[0]
        self.assertFalse(note_uas(asked)["UA-0001"]["done_marked"])
        self.assertEqual(asked.count("完了にする"), 2)
        # Under an agent action the done option appears with the supervisor's reply.
        req = actions_note(["### [AA-0002] @agent r", "", "<!-- sv req since=s -->", "", "> 本文"])
        replied = st.apply_note_ops(req, [{"op": "ua_answer", "id": "AA-0002", "text": "直しました"}], NOTE_NOW, 13)[0]
        self.assertIn("> 直しました\n>\n\n- [ ] 完了にする\n", replied)
        self.assertTrue(note_uas(replied.replace("- [ ] 完了にする", "- [x] 完了にする"))["AA-0002"]["done_marked"])
        self.assertFalse(note_uas(req)["AA-0002"]["done_marked"])

    def test_agent_action_follow_up_in_the_thread(self):
        req = ["### [AA-0001] @agent r", "", "<!-- sv req since=s -->", "", "本文", "", "#### やりとり", "", "> [!sv-agent] 2026-11-10 08:00", "> w-0001 に送りました。", ">"]
        ua = note_uas(actions_note(req))["AA-0001"]
        self.assertEqual((ua["answer"], ua["thread"]), ("", [{"from": "agent", "text": "w-0001 に送りました。", "at": "2026-11-10 08:00"}]))
        out, _, _ = apply_twice(self, actions_note(req), [{"op": "ua_answer", "id": "AA-0001", "text": "直しました"}])
        self.assertIn("> 直しました\n>\n\n- [ ] 完了にする\n\n\n\n## ログ", out)
        follow = out.replace("- [ ] 完了にする\n\n\n", "- [ ] 完了にする\n\nテストも足してください\n")
        ua = note_uas(follow)["AA-0001"]
        self.assertEqual(ua["answer"], "テストも足してください")
        self.assertEqual([m["from"] for m in ua["thread"]], ["agent", "agent", "user"])
        sent, _, _ = apply_twice(self, follow, [{"op": "ua_answer", "id": "AA-0001", "text": "w-0001 に送りました。"}])
        self.assertEqual(note_uas(sent)["AA-0001"]["answer"], "")
        # The body of an agent action is the user's request: quoted, not a callout of the supervisor.
        added = st.apply_note_ops(actions_note([]), [{"op": "ua_add", "ua": {"id": "AA-0002", "kind": "req", "description": "r", "body": "b"}}],
                                  NOTE_NOW, 13)[0]
        self.assertIn(f"<!-- sv req since={NOTE_NOW} -->\n\n> b\n", added)

    def test_ua_check_is_gone_and_missing_items_are_problems(self):
        text = note("task_managed")
        with self.assertRaises(st.StateError):
            st.apply_note_ops(text, [{"op": "ua_check", "id": "UA-0160"}], NOTE_NOW, 13)
        for name in ("ua_ack", "ua_answer"):
            out, _, problems = st.apply_note_ops(text, [{"op": name, "id": "UA-0999", "text": "x"}], NOTE_NOW, 13)
            self.assertEqual(out, text)
            self.assertEqual(problems, [f"{name} UA-0999: item not found"])

    def test_text_outside_managed_sections_is_kept(self):
        text = note("task_managed")
        ops = [{"op": "ua_add", "ua": {"id": "UA-0165", "kind": "ask", "answer_required": True, "description": "q"}},
               {"op": "ua_ack", "id": "UA-0161"}, {"op": "log", "text": "済"},
               {"op": "art_add", "items": [{"n": 4, "kind": "ci", "url": "https://ci.example.com/4"}]}]
        out = st.apply_note_ops(text, ops, NOTE_NOW, 13)[0]
        before, after = st.parse_frontmatter(text), st.parse_frontmatter(out)
        self.assertEqual(after[0], before[0])
        self.assertTrue(after[1].startswith("ユーザーが見出しの外に書いたメモ。\n\n## 概要\n"))
        for title in ("概要", "サブタスク", "関連ノート", "関連資料"):
            self.assertEqual(st.parse_sections(after[1])[title], st.parse_sections(before[1])[title])
        self.assertIn("### メモ\n\nユーザーの小見出し。\n\n- [ ] 自分用のチェック(メタデータなし)\n", out)
        self.assertEqual(note_uas(out)["UA-0160"]["answer"], note_uas(text)["UA-0160"]["answer"])


class ActionNumberTest(unittest.TestCase):
    def test_number_note_ops_uses_one_counter_for_both_prefixes(self):
        ops = {"u": [{"op": "ua_add", "ua": {"kind": "ask", "description": "q"}},
                     {"op": "ua_add", "ua": {"kind": "req", "description": "r", "body": "b"}},
                     {"op": "ua_adopt", "ua": {"description": "d"}},
                     {"op": "ua_add", "ua": {"kind": "auto", "detector": "worker_report", "description": "a"}}]}
        out = st.number_note_ops(ops, 7, {})
        self.assertEqual([op["ua"]["id"] for op in out["u"]], ["UA-0007", "AA-0008", "AA-0009", "UA-0010"])
        self.assertNotIn("id", ops["u"][0]["ua"])

    def test_view_and_counter(self):
        state, notes = v2_state()
        task = v2_git_task(state, notes, "T-0020", "w-0020", "u1", uas=[ua(1, "q", answer_required=True), ua(2, "r", kind="req")])
        notes["u1"] = st.apply_note_ops(notes["u1"], [{"op": "ua_add", "ua": ua(5, "s", kind="req")}], NOTE_NOW, 2)[0]
        view = st.join_view(state, notes)
        vt = find(view["tasks"], "T-0020")
        self.assertEqual([u["id"] for u in vt["user_actions"]], ["UA-0001"])
        self.assertEqual([u["id"] for u in vt["agent_actions"]], ["AA-0002", "AA-0005"])
        self.assertEqual((view["supervisor"]["last_action_number"], st._next_ua_number(view)), (5, 6))
        self.assertEqual(st.validate(view), [])
        self.assertNotIn("AA-", st.digest(view, "/Users/example/supervisor/state.json"))
        self.assertIn("UA-0001", st.digest(view, "/Users/example/supervisor/state.json"))
        # Requests never count as waiting for the user.
        only_req = copy.deepcopy(state)
        notes2 = dict(notes)
        notes2["u1"] = st.apply_note_ops(notes["u1"], [{"op": "ua_ack", "id": "UA-0001"}], NOTE_NOW, 3)[0]
        vt2 = find(st.join_view(only_req, notes2)["tasks"], "T-0020")
        self.assertEqual((vt2["user_actions"], vt2["status"] == "needs_user"), ([], False))
        unnumbered = st.apply_note_ops(notes["u1"], [], NOTE_NOW, 3)[0].replace("## サブタスク", "### @agent 番号なし\n\n## サブタスク")
        self.assertEqual([u["id"] for u in find(st.join_view(state, dict(notes, u1=unnumbered))["tasks"], "T-0020")["agent_actions"]],
                         ["AA-0002", "AA-0005"])
        follow = st.apply_note_ops(notes["u1"], [{"op": "ua_answer", "id": "AA-0002", "text": "受けました"}], NOTE_NOW, 3)[0]
        follow = follow.replace("受けました\n>\n", "受けました\n>\n\npush もして\n", 1)
        texts = find(find(st.join_view(state, dict(notes, u1=follow))["tasks"], "T-0020")["agent_actions"], "AA-0002")["texts"]
        self.assertEqual(texts, ["r", "push もして"])
        self.assertTrue(st.journal_reflected(notes["u1"], {"new_ids": ["aa-0005"]}, 99))
        self.assertIs(task["uid"], "u1")


BRANCH_REF = "/Users/example/src/github.com/org/repo-a#claude/t0120-fix-typo"
COMMIT_SHA = "0123456789abcdef0123456789abcdef01234567"


class ArtifactSectionTest(unittest.TestCase):
    def section(self, text):
        return note_section(text, "成果物")

    def test_reads_metadata_in_g_n_order_and_skips_user_lines(self):
        items, problems = st.parse_artifacts(self.section(note("task_managed")))
        self.assertEqual(problems, [])
        self.assertEqual([(i["g"], i["n"], i["kind"]) for i in items], [(1, 1, "branch"), (1, 2, "commit"), (3, 3, "pr")])
        self.assertEqual(items[0]["ref"], BRANCH_REF)
        self.assertEqual(st.artifacts_view(items), [
            {"kind": "branch", "ref": BRANCH_REF, "url": "https://github.com/org/repo-a/tree/claude/t0120-fix-typo",
             "label": "repo-a claude/t0120-fix-typo"},
            {"kind": "commit", "ref": COMMIT_SHA, "url": f"https://github.com/org/repo-a/commit/{COMMIT_SHA}", "label": "repo-a 0123456789"},
            {"kind": "pr", "url": "https://github.com/org/repo-a/pull/42", "label": "repo-a#42"},
        ])

    def test_reordering_lines_and_editing_display_text_do_not_change_meaning(self):
        section = self.section(note("task_managed"))
        items = st.parse_artifacts(section)[0]
        lines = section.split("\n")
        art = [l for l in lines if "sv-art" in l]
        reordered = "\n".join(reversed(art))
        self.assertEqual(st.parse_artifacts(reordered)[0], items)
        edited = section.replace("[repo-a#42](", "[マージ待ちの PR](")
        self.assertEqual(st.art_sha(st.parse_artifacts(edited)[0]), st.art_sha(items))
        relabeled = [dict(i, label="x") for i in items]
        self.assertEqual(st.art_sha(relabeled), st.art_sha(items))
        self.assertNotEqual(st.art_sha(items[:2]), st.art_sha(items))

    def test_problems_leave_lines_out(self):
        good = st.render_artifact_line({"n": 1, "g": 1, "kind": "pr", "url": "https://github.com/org/repo-a/pull/1"})
        cases = {
            "- x <!-- sv-art {\"n\":2,\"g\":2,\"kind\": --> ^sv-art-2": "invalid sv-art JSON",
            st.render_artifact_line({"n": 2, "g": 2, "kind": "tag", "ref": "v1"}): "unknown kind",
            "- x <!-- sv-art {\"n\":2,\"g\":2,\"kind\":\"pr\"} --> ^sv-art-2": "pr requires an http(s) url",
            st.render_artifact_line({"n": 2, "g": 2, "kind": "file", "path": "rel/path"}): "absolute path",
            st.render_artifact_line({"n": 2, "g": 2, "kind": "doc"}): "doc requires an http(s) url",
            st.render_artifact_line({"n": 2, "g": 2, "kind": "doc", "url": "https://claude.ai/artifact/abc", "path": "/a"}): "doc must not have path",
            st.render_artifact_line({"n": 0, "g": 2, "kind": "ci", "url": "https://ci"}): "n must be a positive integer",
            "- x <!-- sv-art [1] -->": "must be an object",
        }
        for line, message in cases.items():
            items, problems = st.parse_artifacts(f"{good}\n{line}")
            self.assertEqual([i["n"] for i in items], [1], line)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn(message, problems[0])
        items, problems = st.parse_artifacts(f"{good}\n{good}\n" + st.render_artifact_line({"n": 2, "g": 2, "kind": "ci", "url": "https://ci"}))
        self.assertEqual([i["n"] for i in items], [2])
        self.assertEqual(problems, ["lines 1, 2: duplicate n 1"])

    def test_doc_row_round_trips_as_a_link(self):
        item = {"n": 5, "g": 5, "kind": "doc", "url": "https://claude.ai/artifact/abc", "r": 1}
        line = st.render_artifact_line(item)
        self.assertTrue(line.startswith("- [doc https://claude.ai/artifact/abc](https://claude.ai/artifact/abc) "), line)
        self.assertEqual(st.parse_artifacts(line), ([item], []))
        self.assertTrue(st._delivery_artifacts_ok("files", {"artifacts": [item]}))

    def test_explainer_row_links_the_vault_page_and_is_no_delivery(self):
        item = {"n": 5, "g": 5, "kind": "explainer", "path": "ex/u1/report.html", "label": "調査 [結果]", "r": 1}
        self.assertIn("label must not contain", str(st._art_errors(item)))
        item["label"] = "調査結果"
        line = st.render_artifact_line(item)
        self.assertTrue(line.startswith("- [[ex/u1/report.html|調査結果]] <!-- sv-art "), line)
        self.assertEqual(st.parse_artifacts(line), ([item], []))
        self.assertIn("[[ex/u1/report.html|report.html]]", st.render_artifact_line({k: v for k, v in item.items() if k != "label"}))
        # The page lies in the vault, outside every worker's cwd.
        self.assertEqual(st._validate_artifact("a", {"kind": "explainer", "path": item["path"]}, ["/w"]), [])
        self.assertFalse(st._delivery_artifacts_ok("files", {"artifacts": [item]}))
        for bad in ({"path": "/abs/a.html"}, {"path": "../a.html"}, {"path": "a.txt"}, {"path": "/abs/a.md"}, {"path": "a|b.html"}, {"path": None},
                    {"url": "https://x"}):
            with self.subTest(bad=bad):
                self.assertTrue(st._art_errors({**item, **bad}))
        text, _, _ = apply_twice(self, note("task_obsidian"), [{"op": "art_add", "items": [
            {"n": 90, "kind": "explainer", "path": "ex/u1/report.html", "label": "調査結果", "desc": "w-0001 の調査"}]}])
        self.assertIn("^sv-art-90\n  - w-0001 の調査\n", text)
        text, _, _ = apply_twice(self, text, [{"op": "art_set", "n": 90, "fields": {"path": "ex/u1/report-2.html"}}], rev=99)
        self.assertIn("- [[ex/u1/report-2.html|調査結果]] <!-- sv-art ", text)
        self.assertNotIn("report.html", text)

    def test_render_escapes_comment_breakers_and_round_trips(self):
        item = {"n": 4, "g": 4, "kind": "pr", "url": "https://github.com/org/repo-a/pull/43?a=1&b=2",
                "label": "<b>--> [x] & y", "r": 3}
        line = st.render_artifact_line(item)
        comment = line[line.index("<!-- sv-art ") + 12:line.rindex(" -->")]
        self.assertNotIn("<", comment)
        self.assertNotIn(">", comment)
        self.assertNotIn("&", comment)
        self.assertTrue(line.endswith(" ^sv-art-4"))
        self.assertTrue(line.startswith("- [<b>--> \\[x\\] & y](https://github.com/org/repo-a/pull/43?a=1&b=2) "))
        self.assertEqual(st.parse_artifacts(line), ([item], []))
        file_line = st.render_artifact_line({"n": 5, "g": 5, "kind": "file", "path": "/w/report.md"})
        self.assertTrue(file_line.startswith("- `/w/report.md` <!-- sv-art "))
        commit_line = st.render_artifact_line({"n": 6, "g": 6, "kind": "commit", "ref": COMMIT_SHA})
        self.assertTrue(commit_line.startswith("- commit 0123456789 <!-- "))

    def test_art_add_is_idempotent_and_creates_the_section(self):
        text = note("task_obsidian")
        items = [{"n": 1, "kind": "pr", "url": "https://github.com/org/repo-a/pull/1"}, {"n": 2, "kind": "ci", "url": "https://ci/2"}]
        out, ids, _ = apply_twice(self, text, [{"op": "art_add", "items": items}])
        self.assertEqual(ids, ["sv-art-1", "sv-art-2"])
        self.assertEqual(list(st.parse_sections(st.parse_frontmatter(out)[1]))[-4:], ["成果物", "関連ノート", "関連資料", "ログ"])
        parsed = st.parse_artifacts(self.section(out))[0]
        self.assertEqual([(i["n"], i["g"], i["r"]) for i in parsed], [(1, 1, 13), (2, 1, 13)])
        with self.assertRaises(st.StateError):
            st.apply_note_ops(text, [{"op": "art_add", "items": [{"n": 3, "kind": "pr"}]}], NOTE_NOW, 13)

    def test_art_ops_refuse_work_branches_and_commits(self):
        text = note("task_obsidian")
        for op in ("art_add", "art_replace_group"):
            for kind, extra in (("branch", {"ref": BRANCH_REF}), ("commit", {"ref": COMMIT_SHA})):
                with self.subTest(op=op, kind=kind), self.assertRaisesRegex(st.StateError, "is no artifact"):
                    st.apply_note_ops(text, [{"op": op, "g": 1, "items": [{"n": 1, "kind": kind, **extra}]}], NOTE_NOW, 13)

    def test_art_set_updates_data_and_keeps_user_link_text(self):
        text = note("task_managed").replace("[repo-a 0123456789](", "[直したコミット](")
        pushed = f"https://github.com/org/repo-a/commit/{COMMIT_SHA}?pushed"
        out, _, problems = apply_twice(self, text, [{"op": "art_set", "n": 2, "fields": {"url": pushed, "label": None}}])
        self.assertEqual(problems, [])
        line = next(l for l in out.split("\n") if l.endswith("^sv-art-2"))
        self.assertTrue(line.startswith(f"- [直したコミット]({pushed}) "))
        item = next(i for i in st.parse_artifacts(self.section(out))[0] if i["n"] == 2)
        self.assertEqual((item["url"], item["r"], "label" in item), (pushed, 13, False))
        moved = text.replace(f"[直したコミット](https://github.com/org/repo-a/commit/{COMMIT_SHA})", "[直したコミット](https://example.com/mine)")
        line = next(l for l in st.apply_note_ops(moved, [{"op": "art_set", "n": 2, "fields": {"url": pushed}}], NOTE_NOW, 13)[0].split("\n")
                    if l.endswith("^sv-art-2"))
        self.assertTrue(line.startswith("- [直したコミット](https://example.com/mine) "))
        out, _, problems = st.apply_note_ops(text, [{"op": "art_set", "n": 9, "fields": {"url": pushed}}], NOTE_NOW, 13)
        self.assertEqual((out, problems), (text, ["art_set 9: artifact line not found"]))

    def test_art_replace_group_keeps_position_and_user_lines(self):
        text = note("task_managed")
        items = [{"n": 4, "kind": "pr", "url": "https://github.com/org/repo-a/pull/44"},
                 {"n": 5, "kind": "ci", "url": "https://ci/5"}]
        out, ids, _ = apply_twice(self, text, [{"op": "art_replace_group", "g": 1, "items": items}])
        self.assertEqual(ids, ["sv-art-4", "sv-art-5"])
        section = self.section(out)
        self.assertIn("- 自分用のメモ(メタデータの無い行)", section)
        self.assertNotIn("^sv-art-1", section)
        parsed = st.parse_artifacts(section)[0]
        self.assertEqual([(i["g"], i["n"], i["kind"]) for i in parsed], [(1, 4, "pr"), (1, 5, "ci"), (3, 3, "pr")])
        self.assertLess(section.index("^sv-art-5"), section.index("^sv-art-3"))

    def test_non_git_file_group_is_replaced_per_cwd(self):
        text = note("task_obsidian")
        files = [{"n": 1, "kind": "file", "path": "/work/T-0088/a.md"}, {"n": 2, "kind": "file", "path": "/work/T-0088/b.md"}]
        out, _, _ = apply_twice(self, text, [{"op": "art_add", "items": files},
                                             {"op": "art_add", "items": [{"n": 3, "kind": "ci", "url": "https://ci/3"}]}])
        self.assertEqual([(i["g"], i["n"]) for i in st.parse_artifacts(self.section(out))[0]], [(1, 1), (1, 2), (3, 3)])
        out, _, _ = apply_twice(self, out, [{"op": "art_replace_group", "g": 1, "items": [{"n": 4, "kind": "file", "path": "/work/T-0088/c.md"}]}])
        self.assertEqual(st.artifacts_view(st.parse_artifacts(self.section(out))[0]),
                         [{"kind": "file", "path": "/work/T-0088/c.md"}, {"kind": "ci", "url": "https://ci/3"}])

    def test_art_from_splits_generations(self):
        items = [{"n": 1, "g": 1, "kind": "pr", "url": "https://github.com/o/r/pull/1"},
                 {"n": 2, "g": 2, "kind": "branch", "ref": "/r#b"}, {"n": 3, "g": 2, "kind": "commit", "ref": "abc"},
                 {"n": 4, "g": 4, "kind": "pr", "url": "https://github.com/o/r/pull/2"}]
        self.assertEqual([a.get("url") or a["ref"] for a in st.artifacts_view(items, 2)], ["/r#b", "abc", "https://github.com/o/r/pull/2"])
        self.assertEqual(len(st.artifacts_view(items, 5)), 0)
        self.assertEqual(len(st.artifacts_view(items)), 4)

    def test_incomplete_groups_are_left_out_of_the_view(self):
        cwd, branch = "/Users/example/src/github.com/org/repo-a", "claude/t0120-fix-typo"
        worker = {"cwd": cwd, "branch": branch}
        old = [{"n": 1, "g": 1, "kind": "branch", "ref": f"{cwd}#{branch}"},
               {"n": 2, "g": 1, "kind": "commit", "ref": "aaa", "url": "https://github.com/org/repo-a/commit/aaa"}]
        newer_branch = {"n": 3, "g": 3, "kind": "branch", "ref": f"{cwd}#{branch}"}
        view = st.artifacts_view(old + [newer_branch])
        self.assertEqual(view, st.artifacts_view(old))
        self.assertTrue(st._pushed_at_head({"artifacts": view}, worker))
        self.assertFalse(st._pushed_at_head({"artifacts": st.artifacts_view(old + [newer_branch, {"n": 4, "g": 3, "kind": "commit", "ref": "bbb"}])}, worker))
        self.assertEqual(st.artifacts_view([{"n": 2, "g": 1, "kind": "commit", "ref": "aaa"}]), [{"kind": "commit", "ref": "aaa"}])



PUSH_DESC = "Decide whether to push branch claude/license-x1 of /repo/a (and open a PR)"
BRANCH_A = {"kind": "branch", "ref": "/repo/a#claude/license-x1"}
COMMIT_A = {"kind": "commit", "ref": "abc123"}


def v2_state():
    state = st.empty_state("/Users/example/supervisor")
    state["schema_version"] = st.SCHEMA_VERSION
    return state, {}


def legacy_rows(text, groups):
    """A note written before work branches left ## 成果物: its rows (branch / commit included) as that version wrote them."""
    lines = text.split("\n")
    st._insert_in_section(lines, st.ART_SECTION, [st.render_artifact_line({**item, "g": items[0]["n"], "r": 1})
                                                  for items in groups for item in items])
    return "\n".join(lines)


def v2_note(notes, uid, kind="task", uas=(), groups=(), request="fix the LICENSE year"):
    ops = [{"op": "ua_add", "ua": ua} for ua in uas]
    legacy = [items for items in groups if any(i["kind"] in st.LEGACY_ARTIFACT_KINDS for i in items)]
    ops += [{"op": "art_add", "g": items[0]["n"], "items": items} for items in groups if items not in legacy]
    text = st.new_note_text(uid, f"{kind} {uid}", kind, "in progress", "agent", NOTE_NOW, request)
    notes[uid] = st.apply_note_ops(legacy_rows(text, legacy) if legacy else text, ops, NOTE_NOW, 1)[0]


def to_v2(item, key, uid):
    for k in st.NOTE_MOVED_KEYS[key]:
        item.pop(k, None)
    item["uid"] = uid
    return item


def v2_git_task(state, notes, task_id, worker_id, uid, uas=(), groups=(), **kw):
    git_task(state, task_id, worker_id, **kw)
    v2_note(notes, uid, uas=uas, groups=groups)
    return to_v2(find(state["tasks"], task_id), "tasks", uid)


def ua(num, description, kind="ask", **extra):
    return dict({"id": f"{'AA' if kind == 'req' else 'UA'}-{num:04d}", "kind": kind, "description": description}, **extra)


def drop_line(text, block):
    return "\n".join(l for l in text.split("\n") if not l.endswith(f"^{block}"))


class ViewTest(unittest.TestCase):
    def setUp(self):
        self.state, self.notes = v2_state()
        self.task = v2_git_task(self.state, self.notes, "T-0020", "w-0020", "20261110_090000", uas=[
            ua(1, "where should this run?", answer_required=True), ua(2, "CHANGELOG も直す", kind="req"),
            ua(3, "Review repo-a#42", kind="auto", detector="pr_closed", rule="review-pr", url="https://github.com/org/repo-a/pull/42"),
        ], groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2)], [{"n": 3, "kind": "pr", "url": "https://github.com/org/repo-a/pull/42"}]])

    def test_join_view_builds_the_v1_task(self):
        self.assertEqual(st._storage_errors(self.state, self.notes), [])
        view = st.join_view(self.state, self.notes)
        self.assertEqual(st.validate(view), [])
        task = find(view["tasks"], "T-0020")
        self.assertEqual((task["title"], task["request"]), ("task 20261110_090000", "fix the LICENSE year"))
        self.assertEqual([ua["id"] for ua in task["user_actions"]], ["UA-0001", "UA-0003"])
        self.assertEqual(task["agent_actions"], [{"id": "AA-0002", "description": "CHANGELOG も直す", "since": NOTE_NOW,
                                                    "texts": ["CHANGELOG も直す"]}])
        self.assertTrue(task["user_actions"][0]["needs_answer"])
        self.assertEqual(task["user_actions"][1]["follow_up"],
                         {"rule": "review-pr", "url": "https://github.com/org/repo-a/pull/42", "close_on": "pr_closed"})
        # The branch / commit rows of an older note read as the task's work branch, not as artifacts.
        self.assertEqual([a["kind"] for a in task["artifacts"]], ["pr"])
        self.assertEqual(task["branches"], [{"ref": "/repo/a#claude/license-x1", "head": "abc123", "pushed": False}])
        self.assertEqual((task["status"], task["last_artifact_number"]), ("needs_user", 3))
        self.assertEqual(view["supervisor"]["last_action_number"], 3)
        self.assertEqual(st._next_ua_number(view), 4)

    def test_missing_note_falls_back_to_uid_and_path(self):
        self.task["note"] = "2026/11/20261110_090000.md"
        view = st.join_view(self.state, {})
        self.assertEqual(find(view["tasks"], "T-0020")["title"], "20261110_090000 (2026/11/20261110_090000.md)")
        self.assertIn("20261110_090000 (2026/11/20261110_090000.md)", st.digest(view, "/Users/example/supervisor/state.json"))

    def test_split_view_round_trip(self):
        view = st.join_view(self.state, self.notes)
        new = st.next_state(view, copy.deepcopy(view), NOW)
        state, ops = st.split_view(view, new)
        self.assertEqual(ops, {})
        self.assertEqual(st._storage_errors(state, self.notes), [])
        self.assertEqual(dict(state, rev=0, updated_at=None),
                         dict(self.state, tasks=[dict(self.task, last_artifact_number=3, branches=[{"ref": "/repo/a#claude/license-x1", "head": "abc123", "pushed": False}])],
                              supervisor=dict(self.state["supervisor"], last_action_number=3)))
        self.assertEqual(state["supervisor"]["last_action_number"], 3)

    def test_cancel_acks_every_open_action(self):
        view = st.join_view(self.state, self.notes)
        cand = copy.deepcopy(view)
        find(cand["tasks"], "T-0020")["cancel"] = {"at": NOW, "reason": "Obsidian で archived"}
        find(cand["workers"], "w-0020").update(intended_state="terminated", observed_state="terminated")
        new = st.next_state(view, cand, NOW)
        state, ops = st.split_view(cand, new)
        self.assertEqual(ops, {"20261110_090000": [{"op": "ua_ack", "id": "UA-0001"}, {"op": "ua_ack", "id": "UA-0003"},
                                                   {"op": "ua_ack", "id": "AA-0002"}]})
        acked = st.apply_note_ops(self.notes["20261110_090000"], ops["20261110_090000"], NOTE_NOW, 2)[0]
        self.assertEqual(find(st.join_view(dict(self.state), {"20261110_090000": acked})["tasks"], "T-0020")["agent_actions"], [])
        self.assertEqual(state["history"][0]["uid"], "20261110_090000")
        self.assertNotIn("title", state["history"][0])
        self.assertEqual(st._storage_errors(state, self.notes), [])

    def test_completion_ask_follows_the_finished_state(self):
        state, notes = v2_state()
        nongit_task(state, "T-0005", "w-0006", "/Users/example/notes", "terminated", "idle")
        v2_note(notes, "u5", groups=[[{"n": 1, "kind": "file", "path": "/Users/example/notes/a.txt"}]], request="メモを整理して")
        to_v2(find(state["tasks"], "T-0005"), "tasks", "u5")
        view = st.join_view(state, notes)
        cand = copy.deepcopy(view)
        find(cand["workers"], "w-0006")["observed_state"] = "terminated"
        new = st.next_state(view, cand, NOW)
        task = find(new["tasks"], "T-0005")
        self.assertEqual((task["status"], [(u["description"], u["detector"]) for u in task["user_actions"]]),
                         ("needs_user", [(st.COMPLETION_ASK["ja"], "task_done")]))
        self.assertEqual(st.note_props("task", task, {w["id"]: w for w in new["workers"]}), ("in progress", "user"))
        self.assertEqual(st.next_state(new, copy.deepcopy(new), NOW)["tasks"][0]["user_actions"], task["user_actions"])
        follow = copy.deepcopy(new)
        nongit_task(follow, "T-0009", "w-0009", "/tmp/x", "queued", "none", session_id=None)
        follow["tasks"] = [t for t in follow["tasks"] if t["id"] != "T-0009"]
        w = find(follow["workers"], "w-0009")
        w["task_id"] = "T-0005"
        find(follow["tasks"], "T-0005")["worker_ids"].append("w-0009")
        self.assertEqual(find(st.next_state(new, follow, NOW)["tasks"], "T-0005")["user_actions"], [])
        for key, value in (("confirmed", {"at": NOW}), ("cancel", {"at": NOW, "reason": "やめる"})):
            done = copy.deepcopy(new)
            find(done["tasks"], "T-0005")[key] = value
            after = st.next_state(new, done, NOW)
            self.assertEqual(([t["id"] for t in after["tasks"]], after["history"][0]["id"]), ([], "T-0005"), key)

    def test_a_finished_task_keeps_one_completion_ask(self):
        state, notes = v2_state()
        nongit_task(state, "T-0005", "w-0006", "/Users/example/notes", "terminated", "terminated")
        asks = [ua(n, st.COMPLETION_ASK["ja"], "auto", detector="task_done") for n in (3, 4)]
        v2_note(notes, "u5", uas=asks, groups=[[{"n": 1, "kind": "file", "path": "/Users/example/notes/a.txt"}]])
        to_v2(find(state["tasks"], "T-0005"), "tasks", "u5")
        view = st.join_view(state, notes)
        cand = copy.deepcopy(view)
        new = st.next_state(view, cand, NOW)
        self.assertEqual([u["id"] for u in find(new["tasks"], "T-0005")["user_actions"]], ["UA-0003"])
        self.assertEqual(st.split_view(cand, new)[1], {"u5": [{"op": "ua_ack", "id": "UA-0004"}]})

    def test_text_typed_under_a_completion_ask_keeps_it_readable(self):
        # The user types a request between the heading of the completion ask and its sv line: the ask stays an open
        # task_done action, so it is acked when the work resumes instead of being left behind as plain text.
        state, notes = v2_state()
        v2_note(notes, "u5", uas=[ua(3, st.COMPLETION_ASK["ja"], "auto", detector="task_done")])
        head = f"### [UA-0003] @user {st.COMPLETION_ASK['ja']}"
        for typed in ("\n### @agent もう一つ直して\n\n詳しくはこう。\n", "\nこれも見て\n"):
            text = notes["u5"].replace(head + "\n", head + "\n" + typed)
            uas = st.parse_user_actions(note_section(text, "アクション"))
            self.assertEqual([(u["id"], u["detector"]) for u in uas if st.ua_open(u)][:1], [("UA-0003", "task_done")])
            if typed.startswith("\n###"):
                self.assertEqual([(u["description"], u["body"]) for u in uas if u["id"] is None],
                                 [("もう一つ直して", "詳しくはこう。")])
                ops = [{"op": "ua_adopt", "ua": ua(4, "もう一つ直して", "req", since=NOW)}, {"op": "ua_ack", "id": "UA-0003"}]
                done = st.parse_user_actions(note_section(st.apply_note_ops(text, ops, NOW, 2)[0], "アクション"))
                self.assertEqual([(u["id"], u["detector"], st.ua_open(u)) for u in done],
                                 [("AA-0004", None, True), ("UA-0003", "task_done", False)])
                self.assertNotIn("<!--", done[0]["body"])

    def test_waiting_start_action_of_an_earlier_version_is_acked(self):
        state, notes = v2_state()
        nongit_task(state, "T-0007", "w-0007", "/Users/example/notes", "queued", "none", session_id=None)
        v2_note(notes, "u7")
        to_v2(find(state["tasks"], "T-0007"), "tasks", "u7")
        state["supervisor"]["last_action_number"] = 41
        ua = {"id": "UA-0041", "description": st.waiting_start_description("T-0007"), "kind": "auto",
              "detector": "start_possible", "since": NOW}
        notes["u7"] = st.apply_note_ops(notes["u7"], [{"op": "ua_add", "ua": ua}], NOW, 2)[0]
        view = st.join_view(state, notes)
        self.assertEqual(find(view["tasks"], "T-0007")["user_actions"][0]["id"], "UA-0041")
        cand = copy.deepcopy(view)
        ops = st.split_view(cand, st.next_state(view, cand, NOW))[1]
        self.assertEqual(ops["u7"], [{"op": "ua_ack", "id": "UA-0041"}])
        done = st.parse_user_actions(note_section(st.apply_note_ops(notes["u7"], ops["u7"], NOW, 3)[0], "アクション"))
        self.assertEqual([(u["id"], u["detector"], st.ua_open(u)) for u in done], [("UA-0041", "start_possible", False)])

    def test_task_waiting_for_its_location_needs_no_worker(self):
        view = st.join_view(self.state, self.notes)
        task = find(view["tasks"], "T-0020")
        view["workers"], task["worker_ids"] = [], []
        self.assertEqual(st.validate(view), [])
        task["user_actions"] = [u for u in task["user_actions"] if not u.get("needs_answer")]
        self.assertIn("task T-0020: worker_ids must not be empty", st.validate(view))

    def test_storage_errors(self):
        cases = [
            (lambda s: self.task.__setitem__("title", "x"), "['title'] belong to the note"),
            (lambda s: self.task.__setitem__("uid", "nope"), "note nope not found"),
            (lambda s: self.task.__setitem__("user_hold", {"at": NOW, "reason": "later"}), "user_hold must be"),
            (lambda s: self.task.__setitem__("note_seen", {"status": 1}), "note_seen must be"),
            (lambda s: s["history"].append({"id": "T-0020", "uid": "20261110_090000", "archived_at": NOW}),
             "a revived task needs art_from"),
            (lambda s: s["supervisor"].__setitem__("note_journal", {"rev": -1}), "note_journal must be"),
        ]
        for mutate, message in cases:
            with self.subTest(message=message):
                self.setUp()
                mutate(self.state)
                self.assertIn(message, "; ".join(st._storage_errors(self.state, self.notes)))
        self.setUp()
        git_task(self.state, "T-0021", "w-0021")
        to_v2(find(self.state["tasks"], "T-0021"), "tasks", "20261110_090000")
        self.assertIn("is also used by", "; ".join(st._storage_errors(self.state, self.notes)))


def item(**kw):
    return dict({"id": "T-0020", "worker_ids": ["w-0020"], "user_actions": []}, **kw)


def wk(intended="running", observed="idle", **kw):
    return {"w-0020": dict({"id": "w-0020", "intended_state": intended, "observed_state": observed}, **kw)}


class NotePropsTest(unittest.TestCase):
    def test_task_rows(self):
        ask = {"id": "UA-0002", "description": "r", "since": NOW}
        rows = [
            (item(confirmed={"at": NOW}), wk(), ("done", "user")),
            (item(cancel={"at": NOW, "reason": "x"}), wk("terminated", "idle"), ("archived", None)),
            (item(user_hold={"at": NOW, "reason": "pause"}), wk(), None),
            (item(user_hold={"at": NOW, "reason": "pause"}, artifacts_quarantine={"at": NOW, "ua": "UA-0001"},
                  user_actions=[{"id": "UA-0001", "description": "q", "since": NOW}]), wk(), None),
            (item(), wk("terminated", "terminated"), ("done", "user")),
            (item(user_actions=[ask]), wk(), ("in progress", "user")),
            (item(user_actions=[ask, {"id": "UA-0001", "description": "q", "since": NOW}]), wk(), ("in progress", "user")),
            (item(artifacts_quarantine={"at": NOW, "ua": "UA-0001"},
                  user_actions=[{"id": "UA-0001", "description": "q", "since": NOW}]), wk(), ("in progress", "user")),
            (item(), wk("terminated", "terminated", **{"intended_state": "running"}), ("in progress", "user")),
            (item(), wk("queued", "none"), ("in progress", "agent")),
            (item(), wk(), ("in progress", "agent")),
        ]
        for task, workers, expected in rows:
            with self.subTest(task=task, workers=workers):
                self.assertEqual(st.note_props("task", task, workers), expected)
        self.assertIsNone(st.note_props("stub", item(), wk()))

    def test_project_rows(self):
        rows = [
            ({"confirmed": {"at": NOW}, "close": {"at": NOW, "reason": "x"}}, ("done", "user")),
            ({"close": {"at": NOW, "reason": "x"}}, ("archived", None)),
            ({"user_hold": {"at": NOW, "reason": "pause"}, "done_proposed": {"at": NOW, "summary": "s"}}, None),
            ({"done_proposed": {"at": NOW, "summary": "s"}}, ("in progress", "user")),
            ({"user_actions": [{"id": "UA-0001", "description": "q", "since": NOW}]}, ("in progress", "user")),
            ({}, ("in progress", "agent")),
        ]
        for project, expected in rows:
            with self.subTest(project=project):
                self.assertEqual(st.note_props("project", dict({"id": "P-0001", "user_actions": []}, **project), {}), expected)

    def test_archived_is_kept_once_confirmed_is_cleared(self):
        # #17 / #18 clear confirmed, so a cancel whose worker is still stopping, or a close, stays archived.
        cancelled = item(cancel={"at": NOW, "reason": "x"})
        self.assertEqual(st.note_props("task", cancelled, wk("archived", "idle")), ("archived", None))
        self.assertEqual(st.note_props("task", dict(cancelled, confirmed={"at": NOW}), wk("archived", "idle")), ("done", "user"))
        self.assertEqual(st.note_props("project", {"close": {"at": NOW, "reason": "x"}}, {}), ("archived", None))

    def project_state(self):
        current = fixture_state()
        project = add_project(current)
        project_worker(current, "T-0020", "w-0020")
        project_worker(current, "T-0021", "w-0021")
        project["confirmed"] = {"at": NOW}
        project["user_actions"] = [{"id": "UA-0900", "description": "配下の T-0020 が稼働中です", "since": NOW,
                                    "detector": "children_closed"}]
        return current

    def cancel(self, state, task_id, worker_id):
        find(state["tasks"], task_id)["cancel"] = {"at": NOW, "reason": "Obsidian で archived"}
        find(state["workers"], worker_id).update(intended_state="terminated", observed_state="terminated")

    def test_confirmed_project_closes_with_its_last_task(self):
        current = self.project_state()
        cand = copy.deepcopy(current)
        self.cancel(cand, "T-0020", "w-0020")
        new = st.next_state(current, cand, NOW)
        project = find(new["projects"], "P-0001")
        self.assertNotIn("close", project)
        self.assertEqual(len(project["user_actions"]), 1)
        cand = copy.deepcopy(new)
        self.cancel(cand, "T-0021", "w-0021")
        new = st.next_state(new, cand, NOW)
        project = find(new["projects"], "P-0001")
        self.assertEqual(project["close"], {"at": NOW, "reason": st.AUTO_CLOSE_REASON})
        self.assertEqual(project["manager"]["intended_state"], "terminated")
        self.assertEqual(project["user_actions"], [])
        self.assertEqual(st.validate(new), [])


class ExternalWaitTest(unittest.TestCase):
    """Tasks that wait for someone other than the user and the agents (references/queues-batches-prs.md 6.20)."""
    WAIT = {"at": NOW, "for": "A 社の\n回答"}

    def test_recorded_wait_shows_once_no_worker_is_at_work(self):
        ask = {"id": "UA-0001", "description": "q", "since": NOW}
        rows = [
            (item(external_wait=self.WAIT, user_actions=[ask]), wk(), ("waiting", "external")),
            (item(external_wait=self.WAIT), wk(), ("in progress", "agent")),
            (item(external_wait=self.WAIT, user_actions=[ask], user_hold={"at": NOW, "reason": "pause"}), wk(), None),
        ]
        for task, workers, expected in rows:
            with self.subTest(task=task):
                self.assertEqual(st.note_props("task", task, workers), expected)
        self.assertEqual(st.external_wait(rows[0][0], wk()), "A 社の 回答")

    def test_review_wait_gives_way_to_anything_else_that_is_open(self):
        ask = lambda n, **kw: dict({"id": f"UA-000{n}", "description": "q", "since": NOW}, **kw)
        done = ask(1, detector="task_done")
        task = item(kept=["w-0020"], review_prs=["o/r#1"], user_actions=[done])
        waits = lambda **kw: st.external_wait(dict(task, **kw), wk())
        self.assertEqual(waits(), "Review of o/r#1")
        self.assertEqual(waits(request="直して"), "PR のレビュー: o/r#1")
        self.assertIsNotNone(waits(user_actions=[done, ask(2, detector="pr_closed")]))
        for kw in ({"user_actions": [done, ask(2)]}, {"user_actions": [ask(2, follow_up={"rule": "r"})]},
                   {"user_actions": [ask(2, detector="pr_ready")]}, {"subtasks": [{"id": "ST-0001", "done": False}]},
                   {"batch": "T-0020"}, {"review_prs": []}, {"kept": []}):
            with self.subTest(kw=kw):
                self.assertIsNone(waits(**kw))

    def test_user_wait_through_scan_commit_and_a_new_action(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1, uas=[{"id": "UA-0001", "kind": "ask", "description": "どうしますか", "since": NOW}])
        env.save()
        code, _, err = env.commit()
        self.assertEqual(code, 0, err)
        env.put(U1, st.set_props(env.text(U1), {"status": "waiting", "assignee": "user", "waiting_for": "A 社の回答"}))
        event, = env.scan()["events"]
        self.assertEqual((event["event"], event["row"], event["waiting_for"]), ("wait", 28, "A 社の回答"))
        cand = env.load()
        cand["tasks"][0].update(note_seen=event["ack"], external_wait={"at": NOW, "for": event["waiting_for"]})
        code, _, err = env.commit(cand)
        self.assertEqual(code, 0, err)
        props = lambda: tuple(st.parse_frontmatter(env.text(U1))[0].get(k) for k in ("status", "assignee", "waiting_for"))
        self.assertEqual(props(), ("waiting", "external", "A 社の回答"))
        self.assertEqual(env.scan()["events"], [])
        # A new question is the user's turn: it ends the wait.
        code, _, err = env.commit(ops={U1: [{"op": "ua_add", "ua": {"kind": "ask", "description": "別の質問"}}]})
        self.assertEqual(code, 0, err)
        self.assertEqual(props(), ("in progress", "user", None))
        self.assertNotIn("external_wait", env.load()["tasks"][0])

    def test_card_dragged_out_of_waiting_gets_a_valid_pair(self):
        for status in ("backlog", "in progress", "pending"):
            with self.subTest(status=status):
                env = VaultEnv(self)
                env.add_task("T-0020", "w-0020", U1, uas=[{"id": "UA-0001", "kind": "ask", "description": "どうしますか", "since": NOW}])
                env.state["tasks"][0]["external_wait"] = {"at": NOW, "for": "A 社の回答"}
                env.save()
                self.assertEqual(env.commit()[0], 0)
                props = lambda: tuple(st.parse_frontmatter(env.text(U1))[0].get(k) for k in ("status", "assignee", "waiting_for"))
                self.assertEqual(props(), ("waiting", "external", "A 社の回答"))
                env.put(U1, st.set_props(env.text(U1), {"status": status}))
                # A commit before the drag is handled leaves it alone.
                self.assertEqual(env.commit()[0], 0)
                self.assertEqual(props(), (status, "external", "A 社の回答"))
                event, = env.scan()["events"]
                self.assertEqual(event["event"], "pause")
                cand = env.load()
                task = cand["tasks"][0]
                task.update(note_seen=event["ack"], user_hold={"at": NOW, "status": status, "assignee": "external", "reason": "pause"})
                del task["external_wait"]
                code, _, err = env.commit(cand)
                self.assertEqual(code, 0, err)
                self.assertEqual(props(), (status, "user", None))
                self.assertEqual(env.scan()["events"], [])

    def test_drag_of_a_held_card_survives_a_commit_that_writes_its_note(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1, uas=[{"id": "UA-0001", "kind": "ask", "description": "どうしますか", "since": NOW}])
        env.save()
        self.assertEqual(env.commit()[0], 0)
        env.put(U1, st.set_props(env.text(U1), {"status": "pending"}))
        event, = env.scan()["events"]
        cand = env.load()
        cand["tasks"][0].update(note_seen=event["ack"], user_hold={"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"})
        self.assertEqual(env.commit(cand)[0], 0)
        env.put(U1, st.set_props(env.text(U1), {"status": "waiting"}))
        code, _, err = env.commit(ops={U1: [{"op": "log", "text": "x"}]})
        self.assertEqual(code, 0, err)
        event, = env.scan()["events"]
        self.assertEqual(event["event"], "wait")

    def test_card_dragged_from_waiting_to_archived_gets_a_valid_pair(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1, uas=[{"id": "UA-0001", "kind": "ask", "description": "どうしますか", "since": NOW}])
        env.state["tasks"][0]["external_wait"] = {"at": NOW, "for": "A 社の回答"}
        env.save()
        self.assertEqual(env.commit()[0], 0)
        env.put(U1, st.set_props(env.text(U1), {"status": "archived"}))
        event, = env.scan()["events"]
        self.assertEqual(event["event"], "cancel")
        cand = env.load()
        cand["tasks"][0].update(note_seen=event["ack"], cancel={"at": NOW, "reason": "不要"})
        cand["workers"][0].update(intended_state="terminated", observed_state="terminated")
        code, _, err = env.commit(cand)
        self.assertEqual(code, 0, err)
        props = st.parse_frontmatter(env.text(U1))[0]
        self.assertEqual((props["status"], props["assignee"], props.get("waiting_for")), ("archived", "user", None))

    def test_shape(self):
        for bad in ({"at": NOW}, {"at": NOW, "for": ""}, "x"):
            self.assertTrue(st._runtime_shape_errors("tasks T-0020", {"external_wait": bad}))


def nv(status, assignee, ua="u0", art="a0", doc=None):
    return {"status": status, "assignee": assignee, "ua_sha": ua, "art_sha": art, "doc_shas": doc}


IPA, IPU, PU, BU, BA = nv("in progress", "agent"), nv("in progress", "user"), nv("pending", "user"), nv("backlog", "user"), nv("backlog", "agent")
WE, WU = nv("waiting", "external"), nv("waiting", "user")
DA, DU, AR, PA = nv("done", "agent"), nv("done", "user"), nv("archived", "agent"), nv("pending", "agent")
LIVE = {"tracked": True, "live": True, "kind": "task"}
PROJ = {"tracked": True, "live": True, "kind": "project"}
STUB = {"tracked": True, "live": False, "kind": "task"}
PAUSED = dict(LIVE, hold="pause")


class UserTransitionTest(unittest.TestCase):
    ROWS = [
        # (seen, cur, ctx, event, row)
        (None, BA, {}, "pickup", 1),
        (None, BU, {}, "none", 2),
        (None, nv("new", "user"), {}, "none", 2),
        (None, nv("todo", None), {}, "none", 2),
        (None, None, {}, "none", 2),
        (None, IPA, {}, "invalid", 3),
        (None, PA, {}, "invalid", 3),
        (None, nv("new", "agent"), {}, "invalid", 3),
        (IPA, PA, LIVE, "invalid", 4),
        (IPA, nv("new", "agent"), LIVE, "invalid", 4),
        (IPA, nv("in progress", "bot"), LIVE, "invalid", 4),
        (IPA, None, LIVE, "invalid", 4),
        (IPA, IPA, dict(LIVE, duplicate=True), "invalid", 4),
        (IPA, IPU, dict(LIVE, active=True), "pause", 5),
        (IPA, BU, dict(LIVE, active=True), "pause", 5),
        (IPA, PU, dict(LIVE, active=True), "pause", 5),
        (IPU, PU, dict(LIVE, active=True, open_ua=True), "pause", 6),
        (IPU, BU, dict(LIVE, active=True, open_ua=True), "pause", 6),
        (IPA, IPU, LIVE, "pause", 7),
        (IPA, BU, LIVE, "pause", 7),
        (IPU, PU, dict(LIVE, open_ua=True), "pause", 7),
        (PU, IPA, PAUSED, "resume", 8),
        (BU, BA, PAUSED, "resume", 8),
        (PU, BU, PAUSED, "none", 9),
        (IPU, PU, PAUSED, "none", 9),
        (IPU, nv("in progress", "user", ua="u1"), dict(LIVE, open_ua=True), "none", 10),
        (IPU, IPA, dict(LIVE, open_ua=True), "resume", 11),
        (IPU, BA, dict(LIVE, open_ua=True), "resume", 11),
        (IPA, BA, LIVE, "restore", 12),
        (DA, DU, LIVE, "confirm", 13),
        (DA, DU, STUB, "confirm", 13),
        (IPU, DU, dict(LIVE, open_ua=True, confirmable=True), "confirm", 13),
        (DA, DU, PROJ, "confirm", 14),
        (IPA, DU, PROJ, "confirm", 14),
        (IPU, DU, PROJ, "confirm", 14),
        (IPA, DU, LIVE, "cancel", 15),
        (IPA, DA, LIVE, "cancel", 15),
        (IPU, DU, dict(LIVE, open_ua=True), "cancel", 15),
        (PU, DU, PAUSED, "cancel", 15),
        (DA, BA, LIVE, "reopen", 16),
        (DU, BA, STUB, "reopen", 16),
        (IPA, AR, dict(LIVE, active=True), "cancel", 17),
        (DU, nv("archived", "user"), STUB, "cancel", 17),
        (IPU, AR, PROJ, "close", 18),
        (AR, BA, STUB, "invalid", 19),
        (AR, IPA, LIVE, "invalid", 19),
        (DU, DA, LIVE, "restore", 20),
        (DU, DA, STUB, "restore", 20),
        (DA, IPA, PROJ, "reject_done", 21),
        (DA, IPU, PROJ, "reject_done", 21),
        (IPU, IPA, dict(PROJ, open_ua=True, done_proposed=True), "reject_done", 24),
        (IPU, BA, dict(PROJ, open_ua=True, done_proposed=True), "resume", 11),
        (IPA, DU, dict(LIVE, confirmable=True), "confirm", 13),
        (IPA, DA, dict(LIVE, confirmable=True), "cancel", 15),
        (IPA, nv("in progress", "agent", art="a1"), dict(LIVE, artifacts_ok=True), "artifacts_edit", 22),
        (DU, nv("done", "user", art="a1"), dict(STUB, artifacts_ok=False), "artifacts_edit", 22),
        (IPA, nv("in progress", "agent", art="a1"), dict(LIVE, artifacts_ok=False), "artifacts_broken", 23),
        (IPA, IPA, LIVE, "none", 0),
        (IPA, nv("in progress", "agent", ua="u1"), LIVE, "none", 0),
        (nv("in progress", "agent", doc='{"知見": "a"}'), nv("in progress", "agent", doc='{"知見": "b"}'), PROJ, "project_edit", 26),
        (nv("in progress", "user", doc='{"概要": "a"}'), nv("in progress", "user", doc='{"概要": "a", "メモ": "b"}'), dict(PROJ, hold="pause"), "project_edit", 26),
        # Waiting for someone else: entered from the user's or the agent's turn, or from a pause.
        (IPU, WE, dict(LIVE, open_ua=True), "wait", 28),
        (IPU, WU, LIVE, "wait", 28),
        (IPA, WE, dict(LIVE, active=True), "wait", 28),
        (PU, WE, PAUSED, "wait", 28),
        (WE, IPU, LIVE, "pause", 7),
        (WE, PU, dict(LIVE, active=True), "pause", 5),
        (WE, IPA, LIVE, "resume", 11),
        (WE, BA, LIVE, "resume", 11),
        (WE, DU, dict(LIVE, confirmable=True), "confirm", 13),
        (WE, nv("done", "external"), dict(LIVE, confirmable=True), "confirm", 13),
        (WE, DU, LIVE, "cancel", 15),
        (WE, nv("archived", "external"), LIVE, "cancel", 17),
        # Dragged on the user's kanban: only the status changes, and the card becomes the user's.
        (WE, nv("in progress", "external"), LIVE, "pause", 7),
        (WE, nv("backlog", "external"), LIVE, "pause", 7),
        (WE, nv("pending", "external"), dict(LIVE, active=True), "pause", 5),
        (WE, nv("done", "external"), LIVE, "cancel", 15),
        (nv("in progress", "external"), nv("pending", "external"), PAUSED, "none", 9),
        (nv("in progress", "external"), nv("in progress", "external"), PAUSED, "none", 0),
        (PU, WU, PAUSED, "wait", 28),
        (None, WU, {}, "none", 2),
        (IPU, nv("in progress", "external"), LIVE, "invalid", 4),
        (IPA, nv("pending", "external"), LIVE, "invalid", 4),
        (IPA, nv("waiting", "agent"), LIVE, "invalid", 4),
        (IPA, WE, PROJ, "invalid", 4),
        # A note_seen written before doc_shas existed reports no edit.
        (IPA, nv("in progress", "agent", doc='{"知見": "b"}'), PROJ, "none", 0),
    ]

    def test_table(self):
        for seen, cur, ctx, event, row in self.ROWS:
            with self.subTest(seen=seen, cur=cur, ctx=ctx):
                got = st.user_transition(seen, cur, ctx)
                self.assertEqual((got["event"], got["row"]), (event, row))
        rows = {row for *_, row in self.ROWS}
        # Row 25 (ua_done) is set by notes_scan, not user_transition.
        expected = set(range(1, 25)) | {26, 28}
        self.assertTrue(expected <= rows, expected - rows)

    def test_unlisted_combinations_are_invalid(self):
        for seen, cur, ctx in ((DU, IPU, LIVE), (DU, WE, LIVE), (DU, WE, STUB), (DU, PU, LIVE), (DA, IPA, LIVE), (IPA, DA, PROJ), (BU, IPA, LIVE),
                               (PU, PA, PAUSED), (BU, DU, dict(PROJ, hold="pause"))):
            with self.subTest(seen=seen, cur=cur, ctx=ctx):
                got = st.user_transition(seen, cur, ctx)
                self.assertEqual(got["event"], "invalid")
                self.assertEqual(got["ack"], seen)

    def test_write_lost_regressions(self):
        # A UA answered and handed back is a resume; an agent value turned to user is a pause (v1 write_lost removed).
        self.assertEqual(st.user_transition(IPU, IPA, dict(LIVE, open_ua=True))["event"], "resume")
        self.assertEqual(st.user_transition(IPA, IPU, dict(LIVE, active=True))["event"], "pause")

    def test_acks(self):
        cur = nv("in progress", "user", art="a1")
        got = st.user_transition(IPA, cur, dict(LIVE, active=True))
        self.assertEqual(got["ack"], dict(cur, art_sha="a0"))
        self.assertEqual(st.user_transition(IPU, nv("in progress", "user", ua="u9"), LIVE)["ack"]["ua_sha"], "u9")
        self.assertEqual(st.user_transition(None, BA, {})["ack"], BA)
        self.assertIsNone(st.user_transition(None, IPA, {})["ack"])
        self.assertFalse(st.user_transition(DA, IPA, PROJ)["pause"])
        self.assertTrue(st.user_transition(DA, IPU, PROJ)["pause"])

    def test_a_stub_handed_to_the_agent_is_a_reopen(self):
        for prev in (PU, IPU, IPA, DA, DU):
            for cur in (IPA, BA):
                with self.subTest(prev=prev, cur=cur):
                    got = st.user_transition(prev, cur, STUB)
                    self.assertEqual((got["event"], got["row"]), ("none", 0) if prev == cur else ("reopen", 16))
        self.assertEqual(st.user_transition(IPU, IPA, LIVE)["row"], 11)
        self.assertEqual(st.user_transition(PU, IPA, PAUSED)["row"], 8)

    def test_fixing_an_invalid_value_clears_the_hold(self):
        ctx = dict(LIVE, hold="invalid", active=True)
        self.assertFalse(st.user_transition(IPA, PA, ctx)["clear_invalid"])
        self.assertTrue(st.user_transition(IPA, IPU, ctx)["clear_invalid"])
        self.assertTrue(st.user_transition(IPA, IPA, ctx)["clear_invalid"])


class ArtifactDependencyTest(unittest.TestCase):
    UID = "20261110_090000"

    def setUp(self):
        self.state, self.notes = v2_state()
        self.task = v2_git_task(self.state, self.notes, "T-0020", "w-0020", self.UID, intended="terminated", observed="terminated",
                                uas=[ua(1, PUSH_DESC), ua(2, "Review repo-a#42", kind="auto", detector="pr_closed",
                                                         rule="review-pr", url="https://github.com/org/repo-a/pull/42")],
                                groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2)],
                                        [{"n": 3, "kind": "pr", "url": "https://github.com/org/repo-a/pull/42"}],
                                        [{"n": 4, "kind": "ci", "url": "https://ci.example.com/4"}]])
        self.state["workers"].append(dict(find(self.state["workers"], "w-0020"), id="w-0021", session_id="sess_w-0021",
                                          intended_state="running", observed_state="idle",
                                          branch="claude/license-x2", worktree_path="/repo/a/.claude/worktrees/license-x2"))
        self.task["worker_ids"].append("w-0021")

    def needs(self, text=None):
        notes = dict(self.notes, **({self.UID: text} if text else {}))
        view = st.join_view(self.state, notes)
        items = st.parse_artifacts(note_section(notes[self.UID], "成果物"))[0]
        return st.artifact_needs(find(view["tasks"], "T-0020"), view["workers"], items)

    def test_intact_rows_satisfy_every_need(self):
        self.assertEqual(st.validate(st.join_view(self.state, self.notes)), [])
        self.assertEqual(self.needs(), [])

    def test_missing_rows_are_reported(self):
        text = self.notes[self.UID]
        # (1) the commit of the push decision's group, (2) the branch an archived worker delivered, (3) the follow-up PR.
        cases = {
            "sv-art-2": ["w-0020 の完了の記録(commit の成果物)", "UA-0001 の対象 w-0020 の branch claude/license-x1 の記録",
                         "グループ 1 の branch の直後の commit"],
            "sv-art-1": ["w-0020 の完了の記録(commit の成果物)", "UA-0001 の対象 w-0020 の branch claude/license-x1 の記録"],
            "sv-art-3": ["UA-0002 の PR https://github.com/org/repo-a/pull/42"],
        }
        for block, expected in cases.items():
            with self.subTest(block=block):
                self.assertEqual(self.needs(drop_line(text, block)), expected)
        broken = text.replace('"kind":"pr"', '"kind":"pull"')
        self.assertEqual(self.needs(broken), ["UA-0002 の PR https://github.com/org/repo-a/pull/42"])
        # A row nothing depends on can go: that is an artifacts_edit.
        self.assertEqual(self.needs(drop_line(text, "sv-art-4")), [])
        seen, cur = nv("in progress", "user", art="a0"), nv("in progress", "user", art="a1")
        self.assertEqual(st.user_transition(seen, cur, dict(LIVE, artifacts_ok=False))["event"], "artifacts_broken")
        self.assertEqual(st.user_transition(seen, cur, dict(LIVE, artifacts_ok=True))["event"], "artifacts_edit")

    def quarantined(self, quarantine=True):
        self.notes[self.UID] = drop_line(self.notes[self.UID], "sv-art-1")
        if quarantine:
            self.task["artifacts_quarantine"] = {"at": NOW, "ua": "UA-0005"}
        return st.join_view(self.state, self.notes)

    def test_quarantine_relieves_only_what_current_already_has(self):
        self.assertIn("w-0020: termination requested but task lacks commit artifacts", "; ".join(st.validate(self.quarantined(False))))
        current = self.quarantined()
        cand = copy.deepcopy(current)
        find(cand["tasks"], "T-0020")["next_action"] = "wait for the user"
        st.next_state(current, cand, NOW)
        cand = copy.deepcopy(current)
        find(cand["workers"], "w-0021").update(intended_state="terminated", observed_state="terminated")
        with self.assertRaises(st.StateError) as ctx:
            st.next_state(current, cand, NOW)
        self.assertIn("w-0021: termination requested but task lacks commit artifacts", str(ctx.exception))
        self.assertNotIn("w-0020", str(ctx.exception))

    def test_follow_up_url_is_relieved_while_quarantined(self):
        self.notes[self.UID] = drop_line(self.notes[self.UID], "sv-art-3")
        self.assertIn("is not a pr artifact of the task", "; ".join(st.validate(st.join_view(self.state, self.notes))))
        self.task["artifacts_quarantine"] = {"at": NOW, "ua": "UA-0005"}
        current = st.join_view(self.state, self.notes)
        st.next_state(current, copy.deepcopy(current), NOW)

    def test_delete_answer_resolves_the_quarantine(self):
        current = self.quarantined()
        cand = copy.deepcopy(current)
        task = find(cand["tasks"], "T-0020")
        task["no_result"] = [{"worker_id": "w-0020", "summary": "成果物の記録をユーザーが削除(UA-0005)", "at": NOW}]
        task["user_actions"] = [u for u in task["user_actions"] if u["id"] != "UA-0001"]
        del task["artifacts_quarantine"]
        self.assertEqual(st.validate(cand), [])
        st.next_state(current, cand, NOW)

    def test_revived_stub_keeps_only_rows_before_art_from(self):
        state, notes = v2_state()
        task = v2_git_task(state, notes, "T-0019", "w-0019", "u19", intended="queued", observed="none",
                           groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2)], [dict(BRANCH_A, n=3), dict(COMMIT_A, n=4, ref="def456")]])
        task["art_from"] = 3
        state["history"].append({"id": "T-0019", "uid": "u19", "archived_at": NOW, "last_artifact_number": 2})
        self.assertEqual(st._storage_errors(state, notes), [])
        view = st.join_view(state, notes)
        self.assertEqual([b["head"] for b in view["history"][0]["branches"]], ["abc123"])
        self.assertEqual([b["head"] for b in find(view["tasks"], "T-0019")["branches"]], ["def456"])
        self.assertEqual(find(view["tasks"], "T-0019")["artifacts"], [])
        self.assertEqual(find(view["tasks"], "T-0019")["last_artifact_number"], 4)
        self.assertEqual(st.validate(view), [])

    def test_stub_row_deletion_falls_back_to_an_older_group(self):
        state, notes = v2_state()
        v2_note(notes, "u19", groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2)], [dict(BRANCH_A, n=3), dict(COMMIT_A, n=4, ref="def456")]])
        state["history"].append({"id": "T-0019", "uid": "u19", "archived_at": NOW})
        notes["u19"] = drop_line(notes["u19"], "sv-art-4")
        stub = st.join_view(state, notes)["history"][0]
        self.assertEqual([b["head"] for b in stub["branches"]], ["abc123"])
        # Once a commit stored the folded entries, the rows no longer matter: the stored entry wins for its ref.
        state["history"][0]["branches"] = [{"ref": "/repo/a#claude/license-x1", "head": "def456"}]
        self.assertEqual(st.join_view(state, notes)["history"][0]["branches"], [{"ref": "/repo/a#claude/license-x1", "head": "def456"}])
        got = st.user_transition(nv("done", "user"), nv("done", "user", art="a1"), dict(STUB, artifacts_ok=False))
        self.assertEqual(got["event"], "artifacts_edit")



REPORT_OP = {"op": "report_set", "text": "- 依頼の LICENSE の年を直した (abc123 を確認)\n- テストは通っている"}


def confirm_finished(test, env, uid, task_id):
    """A finished task waits in progress / user with the completion ask; the user's done / user confirms it."""
    test.assertEqual(st._pair(env.values(uid)), ("in progress", "user"))
    asks = [u for u in st.parse_user_actions(note_section(env.text(uid), "アクション")) if u["detector"] == "task_done"]
    test.assertEqual([(u["kind"], st.ua_open(u)) for u in asks], [("auto", True)])
    env.put(uid, env.text(uid).replace('status: "in progress"', 'status: "done"'))
    event = env.scan()["events"][0]
    test.assertEqual((event["event"], event["row"]), ("confirm", 13))
    cand = env.load()
    find(cand["tasks"], task_id).update(note_seen=event["ack"], confirmed={"at": NOW})
    code, out, err = env.commit(cand)
    test.assertEqual(code, 0, err)
    test.assertEqual(st._pair(env.values(uid)), ("done", "user"))
    test.assertFalse(any(st.ua_open(u) for u in st.parse_user_actions(note_section(env.text(uid), "アクション"))))


class Crash(BaseException):
    """Stands for the process being killed: nothing catches it."""


U1, U2, U3 = "20261110_090001", "20261110_090002", "20261110_090003"


class VaultEnv:
    def __init__(self, test, dir=None):
        if dir is None:
            tmp = tempfile.TemporaryDirectory()
            test.addCleanup(tmp.cleanup)
            dir = tmp.name
        self.dir = Path(dir)
        self.vault = self.dir / "vault"
        self.state_path = self.dir / "state.json"
        self.state = st.empty_state(str(self.dir))

    def add_task(self, task_id, worker_id, uid, uas=(), groups=(), **kw):
        notes = {}
        task = v2_git_task(self.state, notes, task_id, worker_id, uid, uas=uas, groups=groups, **kw)
        notes[uid] = st.set_props(notes[uid], {"task_id": task_id})
        self.put(uid, notes[uid])
        task.update(note=st._new_note_path(uid), note_seen=st.note_values(notes[uid]))
        return task

    def path(self, uid):
        return self.vault / st._new_note_path(uid)

    def put(self, uid, text, rel=None):
        path = self.vault / rel if rel else self.path(uid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def text(self, uid):
        return self.path(uid).read_text(encoding="utf-8")

    def values(self, uid):
        return st.note_values(self.text(uid))

    def herdr(self, state):
        """commit takes no running session without a runtime; the task and project helpers above set none."""
        sessions = [(w, w["id"]) for w in state["workers"]] + [(p["manager"], p["id"].lower()) for p in state.get("projects", [])]
        for session, handle in sessions:
            if session["intended_state"] == "running" and "runtime" not in session:
                session.update(runtime="herdr", handle=handle, session_id=str(uuid.uuid5(uuid.NAMESPACE_OID, handle)))
        return state

    def save(self):
        self.state_path.write_text(st.serialize(self.herdr(self.state)), encoding="utf-8")

    def load(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def commit(self, cand=None, ops=None):
        (self.dir / "state.next.json").write_text(st.serialize(self.herdr(cand if cand is not None else self.load())), encoding="utf-8")
        argv = ["commit", "--state", str(self.state_path), "--candidate", str(self.dir / "state.next.json")]
        if ops is not None:
            (self.dir / "state.next.notes.json").write_text(json.dumps(ops, ensure_ascii=False), encoding="utf-8")
            argv += ["--notes", str(self.dir / "state.next.notes.json")]
        code, out, err = self.run(*argv)
        return code, (json.loads(out) if code == 0 else None), err

    def scan(self):
        code, out, err = self.run("notes-scan", "--state", str(self.state_path))
        assert code == 0, err
        return json.loads(out)


def failing_writes(fail_on, exc=Crash):
    """Patch _write_note so that its calls numbered in fail_on (1-based) raise exc."""
    real, calls = st._write_note, []

    def write(path, text):
        calls.append(path)
        if len(calls) in fail_on:
            raise exc("stopped")
        return real(path, text)
    return mock.patch.object(st, "_write_note", write), calls


class NoteCommitTest(unittest.TestCase):
    def setUp(self):
        self.env = VaultEnv(self)
        self.env.add_task("T-0020", "w-0020", U1)
        self.env.add_task("T-0021", "w-0021", U2)
        find(self.env.state["workers"], "w-0021").update(cwd="/repo/b", branch="claude/b-x1", worktree_path="/repo/b/.claude/worktrees/b-x1")
        self.env.save()

    def test_an_op_that_hides_a_section_is_rejected(self):
        before, state = self.env.text(U1), self.env.state_path.read_bytes()
        code, _, err = self.env.commit(None, {U1: [{"op": "done_when_set", "text": "```\n閉じないフェンス"}]})
        self.assertNotEqual(code, 0)
        self.assertIn("the text of an op hides `## ", err)
        self.assertIn("close the code fence", err)
        self.assertEqual((self.env.text(U1), self.env.state_path.read_bytes()), (before, state))
        code, _, err = self.env.commit(None, {U1: [{"op": "st_add", "st": {"text": "`<!-- sv` 行の解析を直す"}}]})
        self.assertEqual(code, 0, err)
        code, _, err = self.env.commit(None, {U1: [{"op": "ua_add", "ua": {"kind": "ask", "description": "続けますか"}}]})
        self.assertEqual(code, 0, err)
        self.assertIn("続けますか", self.env.text(U1))

    def test_chat_task_note_is_created_with_the_state(self):
        code, out, err = self.env.run("new-note", "--state", str(self.env.state_path), "--kind", "task")
        reserved = json.loads(out)
        self.assertEqual(reserved["path"], st._new_note_path(reserved["uid"]))
        cand = self.env.load()
        git_task(cand, "T-0022", "w-0022")
        find(cand["workers"], "w-0022").update(cwd="/repo/c", intended_state="queued", observed_state="none", session_id=None)
        to_v2(find(cand["tasks"], "T-0022"), "tasks", reserved["uid"])
        code, out, err = self.env.commit(cand, {reserved["uid"]: [
            {"op": "create", "uid": reserved["uid"], "title": "README の typo", "kind": "task", "status": "in progress",
             "assignee": "agent", "request": "README の typo を直して"}]})
        self.assertEqual(code, 0, err)
        self.assertEqual(out["notes_written"], [reserved["path"]])
        text = (self.env.vault / reserved["path"]).read_text(encoding="utf-8")
        self.assertEqual(note_section(text, "概要").strip(), "README の typo を直して")
        task = find(self.env.load()["tasks"], "T-0022")
        self.assertEqual((task["note"], task["note_seen"]), (reserved["path"], st.note_values(text)))
        self.assertEqual(self.env.scan(), {"events": [], "warnings": []})

    def test_chat_task_and_its_new_project_are_created_in_one_commit(self):
        code, out, err = self.env.run("new-note", "--state", str(self.env.state_path), "--kind", "project", "--count", "2")
        project_note, task_note = json.loads(out)
        cand = self.env.load()
        to_v2(add_project(cand), "projects", project_note["uid"])["manager"].update(intended_state="queued", observed_state="none")
        git_task(cand, "T-0022", "w-0022")
        find(cand["workers"], "w-0022").update(cwd="/repo/c", intended_state="queued", observed_state="none", session_id=None)
        to_v2(find(cand["tasks"], "T-0022"), "tasks", task_note["uid"])["project_id"] = "P-0001"
        code, out, err = self.env.commit(cand, {
            project_note["uid"]: [{"op": "create", "uid": project_note["uid"], "title": "Work MCP", "kind": "project",
                                   "status": "in progress", "assignee": "agent", "request": "Work MCP を作る https://github.com/org/repo/issues/1"}],
            task_note["uid"]: [{"op": "create", "uid": task_note["uid"], "title": "README の typo", "kind": "task",
                                "status": "in progress", "assignee": "agent", "request": "README の typo を直して",
                                "parent": project_note["uid"]}]})
        self.assertEqual(code, 0, err)
        state = self.env.load()
        self.assertEqual(sorted(out["notes_written"]), sorted([project_note["path"], task_note["path"]]))
        props = st.parse_frontmatter((self.env.vault / task_note["path"]).read_text(encoding="utf-8"))[0]
        self.assertEqual((props["project_id"], st.parent_project_id(state, props["parent"])), ("P-0001", "P-0001"))
        self.assertEqual(props["parent"], f"[[{project_note['uid']}|Work MCP]]")
        self.assertEqual(self.env.scan(), {"events": [], "warnings": []})

    def test_a_candidate_with_a_removed_form_is_refused_and_can_be_repaired(self):
        last = {"message_ref": "m1", "status": "done", "summary": "s", "next_action": "", "at": NOW}
        project = add_project({"supervisor": {}})
        cases = [
            (lambda s, t, w: t.update(awaiting_read=["w-0020"]), "task T-0020: awaiting_read was removed after version 0.3.0; remove the key"),
            (lambda s, t, w: w.pop("runtime"), "worker w-0020: a running session without runtime"),
            (lambda s, t, w: s.update(projects=[project]), "project P-0001: manager: a running session without runtime"),
            (lambda s, t, w: w.update(last_report=dict(last, read_confirmed=True)), "worker w-0020: last_report.read_confirmed was removed"),
            (lambda s, t, w: t.update(pr_comment_watch={"action": "AA-0005", "at": NOW}), "pr_comment_watch must be false or absent"),
            (lambda s, t, w: t.update(pr_comments_seen={PRW: {"inline": 1}}), "pr_comments_seen must map PR urls to a time"),
        ]
        for mutate, message in cases:
            with self.subTest(message=message):
                old = self.env.load()
                mutate(old, find(old["tasks"], "T-0020"), find(old["workers"], "w-0020"))
                self.env.state_path.write_text(st.serialize(old), encoding="utf-8")
                before, note_before = self.env.state_path.read_bytes(), self.env.text(U1)
                with mock.patch.object(self.env, "herdr", lambda state: state):
                    code, _, err = self.env.commit(old)
                self.assertEqual(code, 1)
                self.assertIn(message, err)
                self.assertEqual((self.env.state_path.read_bytes(), self.env.text(U1)), (before, note_before))
                self.env.save()
        # What the message says to do is accepted, also when the current state still has the form.
        old = self.env.load()
        find(old["tasks"], "T-0020").update(awaiting_read=["w-0020"], no_result=[{"worker_id": "w-0020", "summary": "s", "at": NOW}])
        find(old["workers"], "w-0020")["last_report"] = last
        self.env.state_path.write_text(st.serialize(old), encoding="utf-8")
        task = find(old["tasks"], "T-0020")
        del task["awaiting_read"]
        task["kept"] = ["w-0020"]
        code, _, err = self.env.commit(old, {U1: [{"op": "report_set", "text": "ok"}]})
        self.assertEqual(code, 0, err)

    def test_an_open_read_action_in_a_note_is_refused_until_it_is_acked(self):
        read = [{"op": "ua_add", "ua": ua(90, "Read the result of w-0020 (held)", since=NOW)}]
        before = self.env.text(U1)
        code, _, err = self.env.commit(ops={U1: read})
        self.assertEqual(code, 1)
        self.assertIn("UA-0090 asks to read a held worker's result, which was removed after version 0.3.0", err)
        self.assertEqual(self.env.text(U1), before)
        self.env.put(U1, st.apply_note_ops(before, read, NOW, 1)[0])
        self.assertEqual(self.env.commit()[0], 1)
        code, _, err = self.env.commit(ops={U1: [{"op": "ua_ack", "id": "UA-0090"}]})
        self.assertEqual(code, 0, err)

    def test_the_completion_report_holds_every_done_criterion(self):
        self.env.put(U1, self.env.text(U1).replace("## 完了条件\n", "## 完了条件\n\n- テストが通る\n- PR がマージされている\n"))
        cand = self.env.load()
        find(cand["workers"], "w-0020")["last_report"] = {"message_ref": "m1", "status": "done", "summary": "s",
                                                           "next_action": "", "at": NOW}
        find(cand["tasks"], "T-0020").update(kept=["w-0020"], no_result=[{"worker_id": "w-0020", "summary": "s", "at": NOW}])
        report = lambda text: {U1: [{"op": "report_set", "text": text}]}
        before = self.env.state_path.read_bytes()
        code, _, err = self.env.commit(cand, report("- テストが通る: 満たした (CI が成功)"))
        self.assertEqual(code, 1)
        self.assertIn("report_set of T-0020 lacks these done criteria", err)
        self.assertIn("error:   PR がマージされている", err)
        self.assertNotIn("error:   テストが通る", err)
        self.assertEqual(self.env.state_path.read_bytes(), before)
        code, _, err = self.env.commit(cand, report("- テストが通る: 満たした (CI が成功)\n- PRがマージされている: ユーザーの確認が必要"))
        self.assertEqual(code, 0, err)

    def test_a_finished_session_without_runtime_and_session_ids_still_commit(self):
        old = self.env.load()
        old["supervisor"]["session_ids"] = ["sess_sup_01", "sess_sup_02"]
        w = find(old["workers"], "w-0020")
        w.update(intended_state="terminated", observed_state="terminated", session_id="sess_x")
        del w["runtime"]
        find(old["tasks"], "T-0020")["cancel"] = {"at": NOW, "reason": "x"}
        self.env.state_path.write_text(st.serialize(old), encoding="utf-8")
        code, _, err = self.env.commit(old)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.env.load()["supervisor"]["session_ids"], ["sess_sup_01", "sess_sup_02"])

    def test_kept_task_gets_the_completion_ask_and_done_user_confirms(self):
        cand = self.env.load()
        find(cand["workers"], "w-0020")["last_report"] = {"message_ref": "m1", "status": "done", "summary": "s",
                                                           "next_action": "", "at": NOW}
        find(cand["tasks"], "T-0020").update(kept=["w-0020"], no_result=[{"worker_id": "w-0020", "summary": "s", "at": NOW}])
        before = self.env.state_path.read_bytes()
        code, _, err = self.env.commit(cand)
        self.assertEqual(code, 1)
        self.assertIn("the work of T-0020 is finished: add report_set", err)
        self.assertEqual(self.env.state_path.read_bytes(), before)
        code, _, err = self.env.commit(cand, {U1: [REPORT_OP]})
        self.assertEqual(code, 0, err)
        self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "user"))
        self.assertIn(st.COMPLETION_ASK["en"], self.env.text(U1))
        self.assertEqual(note_section(self.env.text(U1), "完了報告").strip(), REPORT_OP["text"])
        self.env.put(U1, self.env.text(U1).replace('status: "in progress"', 'status: "done"'))
        events = self.env.scan()["events"]
        self.assertEqual([(e["uid"], e["event"], e["row"]) for e in events], [(U1, "confirm", 13)])

    def test_commit_writes_the_id_props_once(self):
        self.env.put(U1, "\n".join(l for l in self.env.text(U1).split("\n") if not l.startswith("task_id:")))
        code, out, err = self.env.commit()
        self.assertEqual(code, 0, err)
        self.assertEqual(out["notes_written"], [st._new_note_path(U1)])
        props = st.parse_frontmatter(self.env.text(U1))[0]
        self.assertEqual((props["task_id"], "project_id" in props), ("T-0020", False))
        self.assertEqual(self.env.commit()[1]["notes_written"], [])
        self.assertEqual(self.env.scan(), {"events": [], "warnings": []})

    def test_pickup_writes_the_derived_props_with_the_ack(self):
        text = st.new_note_text(U3, "思いつき", "task", "backlog", "agent", NOTE_NOW, "やって")
        self.env.put(U3, text)
        events = self.env.scan()["events"]
        self.assertEqual([(e["event"], e["uid"], e["request"]) for e in events], [("pickup", U3, "やって")])
        self.assertEqual(events[0]["lang"], "ja")
        cand = self.env.load()
        git_task(cand, "T-0022", "w-0022")
        find(cand["workers"], "w-0022").update(cwd="/repo/c")
        to_v2(find(cand["tasks"], "T-0022"), "tasks", U3)["note_seen"] = events[0]["ack"]
        code, out, err = self.env.commit(cand, {U3: [{"op": "log", "text": "受領しました"}]})
        self.assertEqual(code, 0, err)
        self.assertEqual(st.parse_frontmatter(self.env.text(U3))[0]["status"], "in progress")
        self.assertIn("受領しました", note_section(self.env.text(U3), "ログ"))
        self.assertEqual(self.env.scan()["events"], [])

    def test_pickup_names_the_project_its_parent_links(self):
        project = to_v2(add_project(self.env.state), "projects", U2)
        project["note"] = f"Projects/{U2}.md"
        self.env.save()
        texts = {"linked": st.new_note_text(U3, "思いつき", "task", "backlog", "agent", NOTE_NOW, "やって", parent=U2),
                 "proposal": st.new_note_text(U3, "提案", "task", "backlog", "agent", NOTE_NOW, "やって", parent=U2,
                                              proposed_by="P-0001"),
                 "none": st.new_note_text(U3, "思いつき", "task", "backlog", "agent", NOTE_NOW, "やって")}
        for name, text in texts.items():
            self.env.put(U3, text)
            event = self.env.scan()["events"][0]
            self.assertEqual((event["event"], event["project_id"], event["proposed_by"]),
                             ("pickup", None if name == "none" else "P-0001", "P-0001" if name == "proposal" else None), name)
        self.assertIn('proposed_by: "P-0001"', texts["proposal"])
        self.assertNotIn("proposed_by", texts["linked"])

    def test_uidless_note_gets_its_uid_at_pickup(self):
        text = "---\ntitle: 思いつき\ntags:\n  - supervised\nstatus: backlog\nassignee: agent\n---\n## 概要\n\nやって\n"
        self.env.put(None, text, rel="Untitled.md")
        event = self.env.scan()["events"][0]
        uid = event["proposed_uid"]
        cand = self.env.load()
        git_task(cand, "T-0022", "w-0022")
        find(cand["workers"], "w-0022").update(cwd="/repo/c")
        to_v2(find(cand["tasks"], "T-0022"), "tasks", uid)["note_seen"] = event["ack"]
        code, out, err = self.env.commit(cand, {uid: [{"op": "assign_uid", "uid": uid, "path": "Untitled.md"}]})
        self.assertEqual(code, 0, err)
        props = st.parse_frontmatter((self.env.vault / "Untitled.md").read_text(encoding="utf-8"))[0]
        self.assertEqual((props["uid"], props["status"], props["assignee"]), (uid, "in progress", "agent"))
        self.assertEqual(find(self.env.load()["tasks"], "T-0022")["note"], "Untitled.md")

    def test_a_note_changed_after_the_scan_is_deferred(self):
        self.env.put(U1, self.env.text(U1).replace('status: "in progress"', 'status: "pending"').replace('assignee: "agent"', 'assignee: "user"'))
        code, out, err = self.env.commit(None, {U1: [{"op": "ua_add", "ua": {"kind": "ask", "description": "どちらにしますか"}}]})
        self.assertEqual(code, 0, err)
        self.assertEqual(out["notes_deferred"], [st._new_note_path(U1)])
        self.assertEqual(st._pair(self.env.values(U1)), ("pending", "user"))
        self.assertIn("### [UA-0001] @user どちらにしますか", self.env.text(U1))
        events = self.env.scan()["events"]
        self.assertEqual([(e["uid"], e["event"]) for e in events], [(U1, "pause")])

    def test_ack_of_a_note_changed_after_the_scan_is_rejected(self):
        self.env.put(U1, self.env.text(U1).replace('status: "in progress"', 'status: "backlog"'))
        event = self.env.scan()["events"][0]
        self.assertEqual(event["event"], "restore")
        self.env.put(U1, self.env.text(U1).replace('status: "backlog"', 'status: "pending"'))
        cand = self.env.load()
        find(cand["tasks"], "T-0020")["note_seen"] = event["ack"]
        code, _, err = self.env.commit(cand)
        self.assertEqual(code, 1)
        self.assertIn("changed after notes-scan", err)
        self.env.put(U1, self.env.text(U1).replace('status: "pending"', 'status: "backlog"'))
        self.assertEqual(self.env.commit(cand)[0], 0)
        # #12: the same commit that acks a restore writes the derived in progress back.
        self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "agent"))

    def test_resume_with_an_open_action_left_writes_in_progress_user_at_once(self):
        ops = {U1: [{"op": "ua_add", "ua": {"kind": "ask", "description": "q1"}},
                    {"op": "ua_add", "ua": {"kind": "ask", "description": "q2"}}]}
        self.assertEqual(self.env.commit(None, ops)[0], 0)
        self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "user"))
        answered = re.sub(r"(### \[UA-0001\] .*\n\n.*\n\n#### やりとり\n\n)", r"\1済み\n", self.env.text(U1))
        self.env.put(U1, answered.replace('assignee: "user"', 'assignee: "agent"'))
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"]), ("resume", 11))
        self.assertEqual(next(u for u in event["actions"] if u["id"] == "UA-0001")["answer"], "済み")
        cand = self.env.load()
        find(cand["tasks"], "T-0020")["note_seen"] = event["ack"]
        code, out, err = self.env.commit(cand, {U1: [{"op": "ua_ack", "id": "UA-0001"}, {"op": "log", "text": "q2 が残っています"}]})
        self.assertEqual(code, 0, err)
        self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "user"))
        self.assertEqual(self.env.scan()["events"], [])

    def test_done_mark_is_an_event_while_the_user_holds_the_note_and_must_be_acked(self):
        ops = {U1: [{"op": "ua_add", "ua": {"kind": "ask", "description": "q1"}},
                    {"op": "ua_add", "ua": {"kind": "ask", "description": "q2"}}]}
        self.assertEqual(self.env.commit(None, ops)[0], 0)
        self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "user"))
        self.assertEqual(self.env.scan()["events"], [])
        text = self.env.text(U1)
        k = text.index("### [UA-0001] @user q1")
        marked = text[:k] + text[k:].replace("- [ ] 完了にする", "- [x] 完了にする", 1)
        self.env.put(U1, marked)
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"], st._pair(event["cur"])), ("ua_done", 25, ("in progress", "user")))
        self.assertEqual([u["id"] for u in event["actions"] if u["done_marked"]], ["UA-0001"])
        cand = self.env.load()
        find(cand["tasks"], "T-0020")["note_seen"] = event["ack"]
        code, _, err = self.env.commit(cand, {U1: [{"op": "log", "text": "x"}]})
        self.assertEqual(code, 1)
        self.assertIn("T-0020 UA-0001", err)
        code, _, err = self.env.commit(cand, {U1: [{"op": "ua_ack", "id": "UA-0001"}]})
        self.assertEqual(code, 0, err)
        self.assertIn("> - [UA-0001] @user q1", self.env.text(U1))
        self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "user"))
        self.assertEqual(self.env.scan()["events"], [])

    def test_kanban_done_drag_cancels_and_confirms_in_the_same_commit(self):
        self.env.put(U1, self.env.text(U1).replace('status: "in progress"', 'status: "done"'))
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"]), ("cancel", 15))
        cand = self.env.load()
        task = find(cand["tasks"], "T-0020")
        task.update(note_seen=event["ack"], cancel={"at": NOW, "reason": "Obsidian で done"}, confirmed={"at": NOW})
        find(cand["workers"], "w-0020").update(intended_state="terminated", observed_state="terminated")
        code, out, err = self.env.commit(cand)
        self.assertEqual(code, 0, err)
        props = st.parse_frontmatter(self.env.text(U1))[0]
        self.assertEqual((props["status"], props["assignee"]), ("done", "user"))
        self.assertRegex(props["completed_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        stub = self.env.load()["history"][0]
        self.assertEqual((stub["uid"], stub["note_seen"]["status"]), (U1, "done"))
        self.assertEqual(self.env.scan()["events"], [])

    def test_finished_task_gets_done_user_when_archived(self):
        nongit = self.env.load()
        nongit_task(nongit, "T-0030", "w-0030", "/Users/example/notes", "terminated", "idle")
        v2_note({}, U3)
        notes = {}
        v2_note(notes, U3, groups=[[{"n": 1, "kind": "file", "path": "/Users/example/notes/a.txt"}]])
        self.env.put(U3, notes[U3])
        to_v2(find(nongit["tasks"], "T-0030"), "tasks", U3)["note_seen"] = st.note_values(notes[U3])
        self.env.state = nongit
        self.env.save()
        cand = self.env.load()
        find(cand["workers"], "w-0030")["observed_state"] = "terminated"
        code, out, err = self.env.commit(cand, {U3: [REPORT_OP]})
        self.assertEqual(code, 0, err)
        self.assertEqual(find(self.env.load()["tasks"], "T-0030")["uid"], U3)
        confirm_finished(self, self.env, U3, "T-0030")
        self.assertEqual(self.env.load()["history"][0]["uid"], U3)
        self.assertNotIn("T-0030", [t["id"] for t in self.env.load()["tasks"]])

    def test_explainer_rows_of_html_and_markdown_pages_commit(self):
        paths = ["ex/u1/report.html", "ex/u1/report.md"]
        code, _, err = self.env.commit(None, {U1: [
            {"op": "art_add", "items": [{"kind": "explainer", "path": p, "label": "調査結果"}]} for p in paths]})
        self.assertEqual(code, 0, err)
        for p in paths:
            self.assertIn(f"\n- [[{p}|調査結果]] <!-- sv-art ", self.env.text(U1))
        code, _, err = self.env.commit(None, {U1: [{"op": "log", "text": "次の commit も通る"}]})
        self.assertEqual(code, 0, err)
        code, _, err = self.env.commit(None, {U1: [{"op": "art_add", "items": [{"kind": "explainer", "path": "ex/u1/a.txt"}]}]})
        self.assertEqual(code, 1)
        self.assertIn("explainer page (.html, .md)", err)

    def crash_ops(self):
        return {U1: [{"op": "log", "text": "検証しました"}, {"op": "ua_add", "ua": {"kind": "ask", "description": "push?"}}],
                U2: [{"op": "log", "text": "成果物を記録"}, {"op": "art_add", "items": [
                    {"kind": "pr", "url": "https://github.com/org/repo-b/pull/7"}]}]}

    def assert_replayed_once(self, before_rev):
        self.assertEqual(self.env.scan()["events"], [])
        writes, calls = failing_writes(set())
        with writes:
            code, out, err = self.env.commit()
        self.assertEqual(code, 0, err)
        for uid, needle in ((U1, "検証しました"), (U2, "成果物を記録")):
            self.assertEqual(self.env.text(uid).count(needle), 1, uid)
        self.assertEqual(self.env.text(U1).count("[UA-0001]"), 1)
        self.assertEqual(self.env.text(U2).count("^sv-art-1"), 1)
        self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "user"))
        self.assertEqual(self.env.scan()["events"], [])
        texts = (self.env.text(U1), self.env.text(U2))
        self.assertEqual(self.env.commit()[0], 0)
        self.assertEqual((self.env.text(U1), self.env.text(U2)), texts)
        self.assertEqual(self.env.load()["rev"], before_rev + 3)
        return calls

    def test_crash_after_the_state_write_before_any_note(self):
        before = (self.env.text(U1), self.env.text(U2))
        writes, _ = failing_writes({1})
        with writes, self.assertRaises(Crash):
            self.env.commit(None, self.crash_ops())
        self.assertEqual((self.env.text(U1), self.env.text(U2)), before)
        self.assertEqual(len(self.env.load()["supervisor"]["note_journal"]["entries"]), 2)
        self.assertEqual(self.env.scan()["warnings"], [])
        calls = self.assert_replayed_once(0)
        self.assertEqual(len(calls), 2)

    def test_crash_after_the_first_note(self):
        writes, _ = failing_writes({2})
        with writes, self.assertRaises(Crash):
            self.env.commit(None, self.crash_ops())
        self.assertIn("検証しました", self.env.text(U1))
        self.assertNotIn("成果物を記録", self.env.text(U2))
        calls = self.assert_replayed_once(0)
        self.assertEqual([Path(c).name for c in calls], [f"{U2}.md"])

    def test_replay_does_not_restore_what_the_user_removed(self):
        ops = {U1: [{"op": "ua_add", "ua": {"kind": "ask", "description": "q"}}, {"op": "ua_answer", "id": "UA-0001", "text": "回答した"},
                    {"op": "log", "text": "追記"}]}
        writes, _ = failing_writes({1})
        with writes, self.assertRaises(Crash):
            self.env.commit(None, ops)
        # The user applies an older copy of the write by hand (e.g. sync), then deletes the log line and the answer.
        text = st.apply_note_ops(self.env.text(U1), st.number_note_ops(ops, 1, {})[U1], NOW, 1)[0]
        text = "\n".join(l for l in text.split("\n") if "追記" not in l and l != "回答した")
        self.env.put(U1, text)
        self.assertEqual(self.env.commit()[0], 0)
        self.assertEqual(self.env.text(U1), text)

    def test_a_card_moved_back_after_a_commit_is_the_users_move(self):
        moved = lambda who: re.sub(r"(?m)^assignee: .*$", f"assignee: {who}", self.env.text(U1))
        for old_journal in (False, True):
            with self.subTest(old_journal=old_journal):
                self.setUp()
                self.env.put(U1, moved("user"))
                find(self.env.state["tasks"], "T-0020")["note_seen"] = self.env.values(U1)
                self.env.save()
                self.assertEqual(self.env.commit(None, {U1: [{"op": "summary", "text": "s"}]})[0], 0)
                self.assertEqual(st._pair(self.env.values(U1)), ("in progress", "agent"))
                if old_journal:
                    state = self.env.load()
                    state["supervisor"]["note_journal"]["entries"][0].pop("before_sha")
                    self.env.state_path.write_text(st.serialize(state), encoding="utf-8")
                self.env.put(U1, moved("user"))
                self.assertEqual([e["event"] for e in self.env.scan()["events"]], [] if old_journal else ["pause"])
                self.assertEqual(self.env.commit()[0], 0)
                self.assertEqual(self.env.values(U1)["assignee"], "agent" if old_journal else "user")

    def test_an_unwritten_op_is_replayed_into_a_note_the_user_edited(self):
        writes, _ = failing_writes({1})
        with writes, self.assertRaises(Crash):
            self.env.commit(None, {U1: [{"op": "done_when_set", "text": "- 直っている"}]})
        self.env.put(U1, self.env.text(U1) + "\nユーザーの追記\n")
        self.assertEqual(self.env.commit()[0], 0)
        self.assertIn("- 直っている", self.env.text(U1))
        self.assertIn("ユーザーの追記", self.env.text(U1))

    def test_a_note_deleted_after_a_commit_is_not_written_again(self):
        self.assertEqual(self.env.commit(None, {U1: [{"op": "log", "text": "x"}]})[0], 0)
        self.env.path(U1).unlink()
        self.assertEqual(len(self.env.scan()["warnings"]), 1)
        state, warnings = self.env.load(), []
        _, texts, uids = st._vault_index(str(self.env.state_path))
        self.assertEqual(st._replay_journal(state, str(self.env.vault), texts, uids, warnings), [])
        self.assertRegex(warnings[0], "gone; dropped the unwritten changes of rev 1")
        self.assertFalse(self.env.path(U1).exists())

    def test_a_crashed_create_is_replayed(self):
        writes, _ = failing_writes({1})
        with writes, self.assertRaises(Crash):
            self.env.commit(None, {U3: [{"op": "create", "uid": U3, "title": "t", "kind": "task", "status": "backlog",
                                         "assignee": "user", "request": "依頼"}]})
        self.assertFalse(self.env.path(U3).exists())
        self.assertEqual(self.env.commit()[0], 0)
        self.assertIn("依頼", self.env.text(U3))

    def test_a_note_deleted_during_the_commit_is_reported_as_failed(self):
        real = st._write_state

        def write(*args):
            self.env.path(U1).unlink()
            return real(*args)
        with mock.patch.object(st, "_write_state", write):
            code, out, err = self.env.commit(None, {U1: [{"op": "log", "text": "x"}]})
        self.assertEqual((code, len(out["notes_failed"])), (0, 1), err)
        self.assertFalse(self.env.path(U1).exists())

    def test_failed_replays_are_carried_then_dropped(self):
        writes, _ = failing_writes({1})
        with writes, self.assertRaises(Crash):
            self.env.commit(None, {U1: [{"op": "log", "text": "x"}]})
        for tries, expect_warning in ((1, False), (2, True)):
            writes, _ = failing_writes({1}, OSError)
            with writes:
                code, out, err = self.env.commit()
            self.assertEqual(code, 0, err)
            journal = self.env.load()["supervisor"]["note_journal"]
            self.assertEqual(bool(out.get("warnings")), expect_warning)
            self.assertEqual(journal and [e["tries"] for e in journal["entries"]], None if expect_warning else [tries])
        self.assertEqual(self.env.commit()[0], 0)
        self.assertNotIn("^sv-log-r1-0", self.env.text(U1))

    def test_note_saved_during_the_commit_is_built_upon(self):
        real = st._write_state

        def user_saves(*a, **kw):
            result = real(*a, **kw)
            self.env.put(U1, self.env.text(U1).replace("fix the LICENSE year", "fix the LICENSE year (edited)"))
            return result
        with mock.patch.object(st, "_write_state", user_saves):
            code, out, err = self.env.commit(None, {U1: [{"op": "log", "text": "済"}]})
        self.assertEqual(code, 0, err)
        self.assertIn("(edited)", self.env.text(U1))
        self.assertIn("済 ^sv-log-r1-0", self.env.text(U1))

    def test_summary_op_is_written_by_commit(self):
        code, out, err = self.env.commit(None, {U1: [{"op": "summary", "text": "w-0001 が実装中"}]})
        self.assertEqual(code, 0, err)
        self.assertEqual(st.parse_frontmatter(self.env.text(U1))[0]["summary"], "w-0001 が実装中")

    def test_v2_state_is_refused(self):
        v2 = dict(self.env.load(), schema_version=2)
        self.env.state_path.write_text(st.serialize(v2), encoding="utf-8")
        code, _, err = self.env.commit(v2, {})
        self.assertEqual(code, 1)
        self.assertIn("is not a schema_version 3 state", err)

    def test_artifact_rows_written_before_a_crash_do_not_quarantine(self):
        writes, _ = failing_writes({1})
        with writes, self.assertRaises(Crash):
            self.env.commit(None, {U2: [{"op": "art_add", "items": [{"kind": "pr", "url": "https://github.com/org/repo-b/pull/7"}]}]})
        self.assertEqual(self.env.scan()["events"], [])
        self.assertEqual(self.env.commit()[0], 0)
        self.assertEqual(self.env.scan()["events"], [])
        self.assertEqual(self.env.load()["tasks"][1]["last_artifact_number"], 1)


class NotesScanCliTest(unittest.TestCase):
    def setUp(self):
        self.env = VaultEnv(self)
        self.env.add_task("T-0020", "w-0020", U1)
        self.env.save()

    def test_unmanaged_notes(self):
        self.env.put(None, "---\ntitle: メモ\ntags: [idea]\nstatus: backlog\nassignee: agent\n---\n", rel="memo.md")
        self.env.put(None, "---\ntitle: 自分の\ntags: [supervised]\nstatus: new\nassignee: user\n---\n", rel="mine.md")
        # The user's own task notes are never picked up, whatever their status and assignee.
        self.env.put(None, "---\ntitle: 私用\ntags: [task]\nstatus: backlog\nassignee: agent\n---\n## 概要\n", rel="own.md")
        bad = "---\nuid: \"20261110_100000\"\ntitle: x\ntags: [supervised]\nstatus: \"in progress\"\nassignee: agent\n---\n"
        self.env.put(None, bad, rel="bad.md")
        events = self.env.scan()["events"]
        self.assertEqual([(e["path"], e["event"], e["row"]) for e in events], [("bad.md", "invalid", 3)])
        state = self.env.load()
        state["supervisor"]["note_warnings"] = {events[0]["warning_key"]: events[0]["warning_sha"]}
        self.env.state = state
        self.env.save()
        self.assertEqual(self.env.scan()["events"], [])

    def test_duplicate_uid_and_missing_note(self):
        self.env.put(None, self.env.text(U1), rel="copy.md")
        events = self.env.scan()["events"]
        self.assertEqual([(e["event"], e["row"]) for e in events], [("invalid", 4)])
        for rel in ("copy.md", st._new_note_path(U1)):
            (self.env.vault / rel).unlink()
        self.assertEqual(self.env.scan(), {"events": [], "warnings": [f"T-0020: note {U1} ({st._new_note_path(U1)}) not found"]})

    def test_artifacts_broken_lists_the_needs(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1, intended="terminated", observed="terminated", uas=[ua(1, PUSH_DESC)],
                     groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2)]])
        env.save()
        env.put(U1, drop_line(env.text(U1), "sv-art-2"))
        event = env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"]), ("artifacts_broken", 23))
        self.assertIn("UA-0001 の対象 w-0020 の branch claude/license-x1 の記録", event["needs"])

    def test_answers_while_the_assignee_is_user_print_nothing(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1, uas=[ua(1, "where?", answer_required=True)])
        env.state["tasks"][0]["note_seen"] = st.note_values(env.text(U1).replace('assignee: "agent"', 'assignee: "user"'))
        env.put(U1, env.text(U1).replace('assignee: "agent"', 'assignee: "user"'))
        env.save()
        env.put(U1, env.text(U1).replace("#### やりとり\n", "#### やりとり\n~/notes\n"))
        self.assertEqual(note_uas(env.text(U1))["UA-0001"]["answer"], "~/notes")
        self.assertEqual(env.scan()["events"], [])
        env.put(U1, env.text(U1).replace('assignee: "user"', 'assignee: "agent"'))
        event = env.scan()["events"][0]
        self.assertEqual((event["event"], event["ack"]), ("resume", st.note_values(env.text(U1))))

    def test_a_recorded_invalid_hold_is_not_printed_again(self):
        self.env.put(U1, self.env.text(U1).replace('status: "in progress"', "status: doing"))
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"]), ("invalid", 4))
        state = self.env.load()
        state["tasks"][0]["user_hold"] = {"at": NOW, "status": "doing", "assignee": "agent", "reason": "invalid"}
        self.env.state = state
        self.env.save()
        self.assertEqual(self.env.scan()["events"], [])
        self.env.put(U1, self.env.text(U1).replace("status: doing", "status: todo"))
        self.assertEqual([e["event"] for e in self.env.scan()["events"]], ["invalid"])
        self.env.put(U1, self.env.text(U1).replace("status: todo", 'status: "in progress"'))
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["clear_invalid"]), ("none", True))

    def test_v2_state_is_refused(self):
        v2 = dict(self.env.load(), schema_version=2)
        self.env.state_path.write_text(st.serialize(v2), encoding="utf-8")
        code, _, err = self.env.run("notes-scan", "--state", str(self.env.state_path))
        self.assertEqual(code, 1)
        self.assertIn("is not a schema_version 3 state", err)

    def test_note_show(self):
        self.env.put(U1, self.env.text(U1).replace("## 成果物", "### @agent 追加\n\n本文\n\n## 成果物"))
        code, out, _ = self.env.run("note-show", "--state", str(self.env.state_path), "--uid", U1)
        shown = json.loads(out)
        self.assertEqual((shown["path"], shown["props"]["uid"], shown["sections"]["概要"].strip(), shown["request"]),
                         (st._new_note_path(U1), U1, "fix the LICENSE year", "fix the LICENSE year"))
        self.assertEqual(shown["lang"], "en")
        self.assertEqual([(u["id"], u["description"], u["body"]) for u in shown["requests"]], [(None, "追加", "本文")])

    def test_done_actions_and_the_log_are_printed_short(self):
        state = self.env.load()
        ops = [{"op": "ua_add", "ua": {"kind": "ask", "description": f"q{n}", "body": "本文"}} for n in range(2)]
        code, _, err = self.env.commit(state, {U1: ops})
        self.assertEqual(code, 0, err)
        asks = [u["id"] for u in st.parse_user_actions(note_section(self.env.text(U1), "アクション")) if u["description"] in ("q0", "q1")]
        ops = [{"op": "ua_answer", "id": asks[0], "text": "はい"}, {"op": "ua_ack", "id": asks[0]}]
        code, _, err = self.env.commit(self.env.load(), {U1: ops + [{"op": "log", "text": f"entry {n}"} for n in range(12)]})
        self.assertEqual(code, 0, err)
        show = lambda *flags: json.loads(self.env.run("note-show", "--state", str(self.env.state_path), "--uid", U1, *flags)[1])
        short, full = show(), show("--full")
        by_id = lambda actions: {u["id"]: u for u in actions}
        done = {"id": asks[0], "kind": "ask", "description": "q0", "done": True}
        self.assertEqual(by_id(short["user_actions"])[asks[0]], done)
        self.assertEqual((by_id(full["user_actions"])[asks[0]]["body"], by_id(full["user_actions"])[asks[0]]["answer"]), ("本文", "はい"))
        self.assertEqual(by_id(short["user_actions"])[asks[1]], by_id(full["user_actions"])[asks[1]])
        self.assertEqual(set(full["sections"]) - set(short["sections"]), {"アクション", "成果物", "サブタスク"})
        log = [line for line in full["sections"]["ログ"].split("\n") if line.strip()]
        self.assertGreater(len(log), 10)
        self.assertEqual((short["sections"]["ログ"].split("\n"), short["log_lines"]), (log[-10:], len(log)))
        self.assertNotIn("log_lines", full)
        self.env.put(U1, self.env.text(U1).replace('assignee: "user"', 'assignee: "agent"'))
        self.assertEqual(by_id(self.env.scan()["events"][0]["actions"])[asks[0]], done)

    def test_request_on_a_running_task_is_read_once_settled(self):
        self.env.put(U1, self.env.text(U1).replace("## 成果物", "### @agent CHANGELOG も直す\n\nUnreleased に 1 行\n\n## 成果物"))
        self.assertEqual(self.env.scan()["events"], [])
        os.utime(self.env.path(U1), (time.time() - 120,) * 2)
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"]), ("request", 27))
        self.assertEqual([(u["id"], u["description"]) for u in event["actions"]], [(None, "CHANGELOG も直す")])
        # Left unhandled (the worker is mid-turn), it is printed again; numbered, it is gone.
        self.assertEqual([e["event"] for e in self.env.scan()["events"]], ["request"])
        state = self.env.load()
        state["tasks"][0]["note_seen"] = event["ack"]
        code, _, err = self.env.commit(state, {U1: [{"op": "ua_adopt", "ua": {"description": "CHANGELOG も直す"}, "reply": "w-0020 に送りました"}]})
        self.assertEqual(code, 0, err)
        os.utime(self.env.path(U1), (time.time() - 120,) * 2)
        self.assertEqual(self.env.scan()["events"], [])
        # Paused or handed to the user, the request waits for resume (AC-12).
        self.env.put(U1, self.env.text(U1).replace("## 成果物", "### @agent docs も見る\n\n## 成果物").replace('assignee: "agent"', 'assignee: "user"'))
        os.utime(self.env.path(U1), (time.time() - 120,) * 2)
        self.assertEqual([e["event"] for e in self.env.scan()["events"]], ["pause"])

    def test_events_carry_unnumbered_requests(self):
        request = "### @agent CHANGELOG も直す\n\nUnreleased に 1 行\n\n## 成果物"
        # Writing a request without a status change prints nothing (it is read on the next transition).
        self.env.put(U1, self.env.text(U1).replace("## 成果物", request))
        self.assertEqual(self.env.scan()["events"], [])
        state = self.env.load()
        paused = self.env.text(U1).replace('status: "in progress"', 'status: "pending"').replace('assignee: "agent"', 'assignee: "user"')
        state["tasks"][0].update(note_seen=st.note_values(paused), user_hold={"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"})
        self.env.state = state
        self.env.save()
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"]), ("resume", 8))
        self.assertEqual([(u["id"], u["kind"], u["assignee"], u["description"], u["body"]) for u in event["actions"]],
                         [(None, "req", "agent", "CHANGELOG も直す", "Unreleased に 1 行")])
        self.env.put(U3, st.new_note_text(U3, "新しい依頼", "task", "backlog", "agent", NOTE_NOW, "やって").replace("## 成果物", request))
        pickup = next(e for e in self.env.scan()["events"] if e["uid"] == U3)
        self.assertEqual((pickup["event"], [u["description"] for u in pickup["actions"]]), ("pickup", ["CHANGELOG も直す"]))
        self.assertEqual(self.env.run("note-show", "--state", str(self.env.state_path), "--uid", "nope")[0], 1)


def shortcut_moves():
    return json.loads((SKILL.parent / "src" / "moves.json").read_text(encoding="utf-8"))


def pair_values(value):
    status, assignee = value.split("/")
    return nv(status, assignee)


class StatusShortcutFixtureTest(unittest.TestCase):
    CTX = {"untracked": {"tracked": False}, "active": dict(LIVE, active=True), "idle": LIVE, "paused": PAUSED, "stub": STUB,
           "project": dict(PROJ, active=True), "project_idle": PROJ, "project_paused": dict(PROJ, hold="pause"),
           "held": dict(LIVE, open_ua=True, confirmable=True), "waiting": dict(LIVE, open_ua=True), "not_confirmable": dict(LIVE, open_ua=True, not_confirmable=True), "project_done": dict(PROJ, active=True, open_ua=True, done_proposed=True),
           "project_open": dict(PROJ, active=True, not_proposed=True), "project_open_paused": dict(PROJ, hold="pause", not_proposed=True)}
    CANCEL_FROM = ("backlog/user", "backlog/agent", "in progress/user", "in progress/agent", "pending/user", "pending/agent")
    WAITING = "waiting/external"
    CASES = [
        # (kind, label, from, ctx, event, row)
        ("task", "agent に渡す", "backlog/user", "untracked", "pickup", 1),
        ("task", "agent に渡す", "backlog/user", "paused", "resume", 8),
        ("task", "agent に渡す", "backlog/user", "stub", "reopen", 16),
        ("task", "agent に渡す", "in progress/user", "idle", "resume", 11),
        ("task", "agent に渡す", "in progress/user", "paused", "resume", 8),
        ("task", "agent に渡す", "in progress/user", "stub", "reopen", 16),
        ("task", "agent に渡す", "pending/user", "paused", "resume", 8),
        ("task", "agent に渡す", "pending/user", "stub", "reopen", 16),
        ("task", "agent に渡す", "in progress/user", "untracked", "pickup", 1),
        ("task", "agent に渡す", "pending/user", "untracked", "pickup", 1),
        ("task", "agent に渡す", WAITING, "untracked", "pickup", 1),
        ("task", "agent に渡す", "done/agent", "idle", "reopen", 16),
        ("task", "agent に渡す", "done/user", "idle", "reopen", 16),
        ("task", "agent に渡す", "done/agent", "stub", "reopen", 16),
        ("task", "agent に渡す", "done/user", "stub", "reopen", 16),
        ("task", "自分に引き取る", "in progress/agent", "active", "pause", 5),
        ("task", "自分に引き取る", "in progress/agent", "idle", "pause", 7),
        ("task", "自分に引き取る", "in progress/agent", "untracked", "none", 2),
        ("task", "保留", "in progress/agent", "active", "pause", 5),
        ("task", "保留", "in progress/user", "active", "pause", 6),
        ("task", "保留", "in progress/agent", "idle", "pause", 7),
        ("task", "保留", "in progress/user", "idle", "pause", 7),
        ("task", "保留", "in progress/user", "paused", "none", 9),
        ("task", "保留", "in progress/agent", "untracked", "none", 2),
        ("task", "保留", "backlog/user", "untracked", "none", 2),
        ("task", "保留", "backlog/agent", "untracked", "none", 2),
        ("task", "外部の対応待ちにする", "in progress/user", "idle", "wait", 28),
        ("task", "外部の対応待ちにする", "pending/user", "paused", "wait", 28),
        ("task", "agent に渡す", WAITING, "waiting", "resume", 11),
        ("task", "自分に引き取る", WAITING, "waiting", "pause", 7),
        ("task", "保留", WAITING, "waiting", "pause", 7),
        ("task", "完了確認", WAITING, "held", "confirm", 13),
        ("task", "完了にする(残りの作業は取り消し)", WAITING, "not_confirmable", "cancel", 15),
        ("task", "取り消す", WAITING, "waiting", "cancel", 17),
        ("task", "完了確認", "in progress/user", "held", "confirm", 13),
        ("task", "完了確認", "done/agent", "idle", "confirm", 13),
        ("task", "完了確認", "done/agent", "stub", "confirm", 13),
        ("task", "完了にする(残りの作業は取り消し)", "in progress/user", "not_confirmable", "cancel", 15),
        ("task", "完了にする(残りの作業は取り消し)", "in progress/agent", "active", "cancel", 15),
        ("task", "完了にする(残りの作業は取り消し)", "pending/user", "paused", "cancel", 15),
        *[("task", "取り消す", f, "active", "cancel", 17) for f in CANCEL_FROM],
        ("task", "取り消す", "backlog/agent", "untracked", "none", 2),
        ("project", "agent に渡す", "backlog/user", "untracked", "pickup", 1),
        ("project", "agent に渡す", "in progress/user", "untracked", "pickup", 1),
        ("project", "agent に渡す", "in progress/user", "project", "resume", 11),
        ("project", "agent に渡す", "pending/user", "project_paused", "resume", 8),
        ("project", "agent に渡す", "backlog/user", "project_paused", "resume", 8),
        ("project", "完了を差し戻す", "in progress/user", "project_done", "reject_done", 24),
        ("project", "完了を差し戻す", "done/agent", "project", "reject_done", 21),
        ("project", "自分に引き取る", "in progress/agent", "project", "pause", 5),
        ("project", "自分に引き取る", "in progress/agent", "project_idle", "pause", 7),
        ("project", "保留", "in progress/agent", "project", "pause", 5),
        ("project", "保留", "in progress/user", "project", "pause", 6),
        ("project", "保留", "in progress/user", "project_paused", "none", 9),
        ("project", "保留", "backlog/user", "untracked", "none", 2),
        ("project", "保留", "backlog/agent", "untracked", "none", 2),
        ("project", "完了確認", "in progress/user", "project_done", "confirm", 14),
        ("project", "完了確認", "done/agent", "project", "confirm", 14),
        ("project", "完了", "in progress/agent", "project_open", "confirm", 14),
        ("project", "完了", "in progress/user", "project_open", "confirm", 14),
        ("project", "完了", "in progress/user", "project_open_paused", "confirm", 14),
        ("project", "完了", "pending/user", "project_open_paused", "confirm", 14),
        *[("project", "取り消す", f, "project", "close", 18) for f in CANCEL_FROM],
        ("project", "取り消す", "backlog/agent", "untracked", "none", 2),
    ]

    def test_moves_classify_as_the_table_says(self):
        moves = shortcut_moves()
        covered = set()
        for kind, label, frm, ctx_name, event, row in self.CASES:
            ctx = self.CTX[ctx_name]
            with self.subTest(kind=kind, label=label, frm=frm, ctx=ctx_name):
                tracked = ctx["tracked"]
                offered = [i for i, m in enumerate(moves) if m["kind"] == kind and frm in m["from"] and m.get("tracked") in (None, tracked)
                           and (m.get("when") is None or ctx.get(m["when"])) and m["label"] == label]
                self.assertEqual(len(offered), 1)
                covered.add((offered[0], frm))
                seen = pair_values(frm) if tracked else None
                got = st.user_transition(seen, pair_values(moves[offered[0]]["to"]), dict(ctx, kind=kind) if tracked else ctx)
                self.assertEqual((got["event"], got["row"]), (event, row))
        every = {(i, f) for i, m in enumerate(moves) for f in m["from"]}
        self.assertEqual(every - covered, set())

    def test_moves_fixture(self):
        """The cases for the Go test of the moves (TestMoves); `to` of a case comes from src/moves.json there too."""
        rows = [{"kind": k, "label": label, "from": f, "ctx": self.CTX[c], "event": e, "row": r} for k, label, f, c, e, r in self.CASES]
        check_fixture(self, FIXTURES / "move-events.json", "[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n")

    def test_values_are_note_values(self):
        for m in shortcut_moves():
            for value in m["from"] + [m["to"]]:
                status, assignee = value.split("/")
                self.assertIn(status, st.NOTE_STATUSES)
                self.assertIn(assignee, st.NOTE_ASSIGNEES)

class RequestOriginalTest(unittest.TestCase):
    ORIGINAL = "README の typo を直して。\n> 引用した行\n\n  先頭の空白。push して PR まで"

    def test_view_and_note_show_read_the_original(self):
        op = {"op": "create", "uid": U1, "title": "t", "kind": "task", "status": "in progress", "assignee": "agent",
              "request": "README の typo を直す。\n\n- push して PR を作る", "original": self.ORIGINAL}
        text = st.apply_note_ops("", [op], NOTE_NOW, 1)[0]
        self.assertIn("- push して PR を作る\n\n> [!quote]- 依頼の原文\n> README の typo を直して。\n> > 引用した行\n>\n>   先頭の空白。", text)
        env = VaultEnv(self)
        task = env.add_task("T-0020", "w-0020", U1)
        env.put(U1, st.set_props(text, {"task_id": "T-0020"}))
        task["note_seen"] = env.values(U1)
        env.save()
        self.assertEqual(find(st.join_view(env.state, {U1: env.text(U1)})["tasks"], "T-0020")["request"], self.ORIGINAL)
        code, out, _ = env.run("note-show", "--state", str(env.state_path), "--uid", U1)
        self.assertEqual(json.loads(out)["request"], self.ORIGINAL)
        self.assertEqual(st._request_text("\nそのまま\n"), "そのまま")

    def test_consent_check_is_the_same_before_and_after_formatting(self):
        plain = st.new_note_text(U1, "t", "task", "in progress", "agent", NOTE_NOW, self.ORIGINAL)
        formatted = st.new_note_text(U1, "t", "task", "in progress", "agent", NOTE_NOW, "整形した文。push して PR まで", original=self.ORIGINAL)
        for consent, ok in (("push して PR まで", True), ("整形した文", False)):
            results = []
            for text in (plain, formatted):
                request = st._request_text(note_section(text, "概要"))
                candidate = {"workers": [{"id": "w-1", "task_id": "T-1", "delivery": "push_pr"}],
                             "tasks": [{"id": "T-1", "request": request, "push_consent": {"text": consent, "at": NOW}}]}
                results.append(st._consent_request_errors({"tasks": []}, candidate))
            with self.subTest(consent=consent):
                self.assertEqual(results[0], results[1])
                self.assertEqual(results[0] == [], ok)


class NewNoteCliTest(unittest.TestCase):
    def test_reserves_a_free_uid_without_writing(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", "20261110_090000")
        env.save()

        class Fixed(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 10, 9, 0, 0)
        with mock.patch.object(st, "datetime", Fixed):
            code, out, _ = env.run("new-note", "--state", str(env.state_path), "--kind", "project")
        self.assertEqual(json.loads(out), {"uid": "20261110_090001", "path": "2026/11/20261110_090001.md", "kind": "project"})
        self.assertFalse((env.vault / "2026/11/20261110_090001.md").exists())


class AttachCliTest(unittest.TestCase):
    def setUp(self):
        self.env = VaultEnv(self)
        self.env.add_task("T-0020", "w-0020", "20261110_090000")
        self.env.save()
        self.src = self.env.dir / ".supervisor/figures/w-0020"
        self.src.mkdir(parents=True)

    def attach(self, *names, uid="20261110_090000", worker="w-0020"):
        files = [a for n in names for a in ("--file", str(self.src / n))]
        return self.env.run("attach", "--state", str(self.env.state_path), "--uid", uid, "--worker", worker, *files)

    def test_copies_into_the_note_folder_and_prints_embeds(self):
        (self.src / "flow.svg").write_text("<svg/>", encoding="utf-8")
        (self.src / "Shot.PNG").write_bytes(b"png")
        code, out, _ = self.attach("flow.svg", "Shot.PNG")
        self.assertEqual(code, 0)
        rel = "_attachments/supervisor/20261110_090000"
        self.assertEqual(json.loads(out), [
            {"file": str(self.src / "flow.svg"), "status": "created", "path": f"{rel}/flow.svg", "embed": f"![[{rel}/flow.svg]]"},
            {"file": str(self.src / "Shot.PNG"), "status": "created", "path": f"{rel}/Shot.PNG", "embed": f"![[{rel}/Shot.PNG]]"}])
        self.assertEqual((self.env.vault / rel / "flow.svg").read_text(encoding="utf-8"), "<svg/>")

    def test_same_content_is_reused_and_other_content_gets_a_new_name(self):
        (self.src / "flow.svg").write_text("v1", encoding="utf-8")
        self.attach("flow.svg")
        self.assertEqual(json.loads(self.attach("flow.svg")[1])[0]["status"], "exists")
        (self.src / "flow.svg").write_text("v2", encoding="utf-8")
        result = json.loads(self.attach("flow.svg")[1])[0]
        self.assertEqual((result["status"], result["path"]), ("created", "_attachments/supervisor/20261110_090000/flow-2.svg"))
        self.assertEqual((self.env.vault / "_attachments/supervisor/20261110_090000/flow.svg").read_text(encoding="utf-8"), "v1")

    def test_attachments_key_of_claude_md(self):
        (self.env.dir / "CLAUDE.md").write_text("## Locations\n- attachments: assets/sv\n", encoding="utf-8")
        (self.src / "a.webp").write_bytes(b"w")
        self.assertEqual(json.loads(self.attach("a.webp")[1])[0]["embed"], "![[assets/sv/20261110_090000/a.webp]]")

    def test_plugin_setting_of_the_root_comes_before_claude_md(self):
        (self.env.dir / "CLAUDE.md").write_text("## Locations\n- attachments: assets/sv\n", encoding="utf-8")
        data = self.env.vault / st.PLUGIN_DATA
        data.parent.mkdir(parents=True)
        (self.src / "a.svg").write_text("<svg/>", encoding="utf-8")
        for folders, expected in (({"other": "x/y"}, "assets/sv"), ({"": ""}, "assets/sv"), ({"": "figs/sv"}, "figs/sv")):
            with self.subTest(folders=folders):
                data.write_text(json.dumps({"attachments": folders}), encoding="utf-8")
                self.assertEqual(json.loads(self.attach("a.svg")[1])[0]["path"], f"{expected}/20261110_090000/a.svg")
        for bad in ("../out", "/abs", "a//b"):
            with self.subTest(bad=bad):
                data.write_text(json.dumps({"attachments": {"": bad}}), encoding="utf-8")
                code, _, err = self.attach("a.svg")
                self.assertEqual(code, 1)
                self.assertIn("must be a path relative to the vault", err)

    def test_html_is_linked_into_the_plugins_explainers_folder(self):
        (self.src / "report.html").write_text("<p>x</p>", encoding="utf-8")
        (self.src / "a.png").write_bytes(b"p")
        result = json.loads(self.attach("report.html", "a.png")[1])
        self.assertEqual([r.get("link") or r["embed"] for r in result],
                         ["[[_attachments/supervisor/20261110_090000/report.html]]", "![[_attachments/supervisor/20261110_090000/a.png]]"])
        data = self.env.vault / st.PLUGIN_DATA
        data.parent.mkdir(parents=True)
        data.write_text(json.dumps({"explainers": {"": "explain/sv", "other": "x"}}), encoding="utf-8")
        result = json.loads(self.attach("report.html", "a.png")[1])
        self.assertEqual([r["path"] for r in result],
                         ["explain/sv/20261110_090000/report.html", "_attachments/supervisor/20261110_090000/a.png"])
        self.assertEqual((self.env.vault / "explain/sv/20261110_090000/report.html").read_text(encoding="utf-8"), "<p>x</p>")
        data.write_text(json.dumps({"explainers": {"": "../out"}}), encoding="utf-8")
        code, _, err = self.attach("report.html")
        self.assertEqual(code, 1)
        self.assertIn("explainers of root ''", err)

    def test_markdown_page_goes_to_the_explainers_folder_without_frontmatter(self):
        data = self.env.vault / st.PLUGIN_DATA
        data.parent.mkdir(parents=True)
        data.write_text(json.dumps({"explainers": {"": "explain/sv"}}), encoding="utf-8")
        (self.src / "guide.md").write_text("# Guide\n", encoding="utf-8")
        self.assertEqual(json.loads(self.attach("guide.md")[1])[0]["link"], "[[explain/sv/20261110_090000/guide.md]]")
        (self.src / "note.md").write_text("---\nuid: x\n---\n", encoding="utf-8")
        code, _, err = self.attach("note.md")
        self.assertEqual(code, 1)
        self.assertIn("must not start with frontmatter", err)
        self.assertFalse((self.env.vault / "explain/sv/20261110_090000/note.md").exists())

    def test_rejects_without_writing(self):
        (self.src / "notes.txt").write_text("x", encoding="utf-8")
        (self.src / "a#b.png").write_bytes(b"p")
        (self.src / "ok.png").write_bytes(b"p")
        for names, uid, expected in ((("notes.txt",), "20261110_090000", "not an image"),
                                     (("ok.png", "a#b.png"), "20261110_090000", "must not start with"),
                                     (("missing.png",), "20261110_090000", "not a file"),
                                     (("ok.png",), "20991231_000000", "no note with uid")):
            with self.subTest(names=names, uid=uid):
                code, _, err = self.attach(*names, uid=uid)
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
        self.assertFalse((self.env.vault / "_attachments").exists())

    def test_rejects_files_outside_the_workers_figures_folder(self):
        (self.src / "ok.png").write_bytes(b"p")
        outside = self.env.dir / "elsewhere.png"
        outside.write_bytes(b"p")
        (self.src / "link.png").symlink_to(outside)
        other = self.env.dir / ".supervisor/figures/w-0021"
        other.mkdir()
        (other / "b.png").write_bytes(b"p")
        for names, worker in ((("ok.png", "link.png"), "w-0020"), (("../w-0021/b.png",), "w-0020"), (("ok.png",), "w-0021")):
            with self.subTest(names=names, worker=worker):
                code, _, err = self.attach(*names, worker=worker)
                self.assertEqual(code, 1)
                self.assertIn("not inside", err)
        code, _, err = self.attach("ok.png", worker="..")
        self.assertIn("--worker must be a worker id", err)
        self.assertFalse((self.env.vault / "_attachments").exists())

    def test_parse_report_checks_figures(self):
        base = {"task_id": "T-1", "worker_id": "w-1", "status": "done", "summary": "", "artifacts": {}, "blockers": [],
                "next_action": ""}
        block = lambda r: f"```supervisor-report\n{json.dumps(r)}\n```"
        self.assertTrue(st.parse_report(block({**base, "figures": ["/tmp/a.svg"]}))["ok"])
        for bad in ("/tmp/a.svg", ["a.svg"], [1]):
            self.assertEqual(st.parse_report(block({**base, "figures": bad}))["error"], "figures must be a list of absolute paths")
        self.assertTrue(st.parse_report(block({**base, "explainers": ["/tmp/a.html"]}))["ok"])
        self.assertEqual(st.parse_report(block({**base, "explainers": ["a.html"]}))["error"], "explainers must be a list of absolute paths")

    def test_parse_report_checks_docs(self):
        base = {"task_id": "T-1", "worker_id": "w-1", "status": "done", "summary": "", "blockers": [], "next_action": ""}
        block = lambda r: f"```supervisor-report\n{json.dumps(r)}\n```"
        ok = st.parse_report(block({**base, "artifacts": {"docs": ["https://claude.ai/artifact/abc"]}}))
        self.assertEqual(ok["report"]["artifacts"]["docs"], ["https://claude.ai/artifact/abc"])
        for bad in ("https://claude.ai/artifact/abc", ["claude.ai/artifact/abc"], [1]):
            self.assertEqual(st.parse_report(block({**base, "artifacts": {"docs": bad}}))["error"],
                             "artifacts.docs must be a list of http(s) urls")

    def test_parse_report_checks_result(self):
        base = {"task_id": "T-1", "worker_id": "w-1", "status": "done", "summary": "", "artifacts": {}, "blockers": [],
                "next_action": ""}
        block = lambda r: f"```supervisor-report\n{json.dumps(r)}\n```"
        self.assertTrue(st.parse_report(block({**base, "result": "| a |\n| - |"}))["ok"])
        self.assertEqual(st.parse_report(block({**base, "result": ["x"]}))["error"], "result must be a string")


class ProjectEditTest(unittest.TestCase):
    def setUp(self):
        self.env = VaultEnv(self)
        project = to_v2(add_project(self.env.state), "projects", U2)
        text = st.new_note_text(U2, "Work MCP", "project", "in progress", "agent", NOTE_NOW, "ctx https://github.com/org/repo/issues/1")
        self.env.put(U2, st.set_props(text, {"project_id": "P-0001"}))
        project.update(note=st._new_note_path(U2), note_seen=self.env.values(U2))
        self.env.save()

    def edit(self, old, new, age=120):
        self.env.put(U2, self.env.text(U2).replace(old, new, 1))
        t = time.time() - age
        os.utime(self.env.path(U2), (t, t))

    def ack(self, event):
        cand = self.env.load()
        find(cand["projects"], "P-0001")["note_seen"] = event["ack"]
        code, _, err = self.env.commit(cand)
        self.assertEqual(code, 0, err)

    def test_user_edit_is_reported_once_settled(self):
        self.edit("issues/1", "issues/1\n\n## 知見\n\n- push しない", age=5)
        self.assertEqual(self.env.scan()["events"], [])
        os.utime(self.env.path(U2), (time.time() - 120,) * 2)
        events = self.env.scan()["events"]
        self.assertEqual([(e["event"], e["row"], e["sections"]) for e in events], [("project_edit", 26, ["知見"])])
        self.ack(events[0])
        self.assertEqual(self.env.scan()["events"], [])
        self.edit("- push しない", "- push は PR だけ")
        self.edit("ctx", "目的を変えた")
        self.assertEqual(self.env.scan()["events"][0]["sections"], ["概要", "知見"])

    def test_supervisor_writes_and_its_own_sections_report_nothing(self):
        code, _, err = self.env.commit(None, {U2: [{"op": "kn_set", "key": "push", "text": "push しない"},
                                                   {"op": "log", "text": "知見を追加"}]})
        self.assertEqual(code, 0, err)
        os.utime(self.env.path(U2), (time.time() - 120,) * 2)
        self.assertEqual(self.env.scan()["events"], [])
        self.edit("知見を追加", "知見を足した")
        self.assertEqual(self.env.scan()["events"], [])

    def test_an_edit_made_with_a_status_change_is_reported_after_it(self):
        self.edit("ctx", "目的を変えた")
        self.edit('assignee: "agent"', 'assignee: "user"')
        events = self.env.scan()["events"]
        self.assertEqual([e["event"] for e in events], ["pause"])
        self.ack(events[0])
        os.utime(self.env.path(U2), (time.time() - 120,) * 2)
        self.assertEqual([(e["event"], e["sections"]) for e in self.env.scan()["events"]], [("project_edit", ["概要"])])

    def test_a_hold_reason_is_kept_and_reports_only_the_pause(self):
        self.edit("## 関連ノート", "## 保留理由\n\n返事待ち\n\n## 関連ノート")
        self.edit('status: "in progress"', 'status: "pending"')
        self.edit('assignee: "agent"', 'assignee: "user"')
        self.assertIn("## 保留理由", self.env.text(U2))
        events = self.env.scan()["events"]
        self.assertEqual([e["event"] for e in events], ["pause"])
        self.ack(events[0])
        self.assertEqual(self.env.commit(None, {U2: [{"op": "log", "text": "保留しました"}]})[0], 0)
        self.assertIn("## 保留理由\n\n返事待ち\n", self.env.text(U2))
        os.utime(self.env.path(U2), (time.time() - 120,) * 2)
        self.assertEqual(self.env.scan()["events"], [])

    def test_a_seen_without_doc_shas_gets_them_on_the_next_write(self):
        state = self.env.load()
        del find(state["projects"], "P-0001")["note_seen"]["doc_shas"]
        self.env.state = state
        self.env.save()
        self.edit("ctx", "目的を変えた")
        self.assertEqual(self.env.scan()["events"], [])
        self.assertEqual(self.env.commit(None, {U2: [{"op": "log", "text": "x"}]})[0], 0)
        self.assertEqual(find(self.env.load()["projects"], "P-0001")["note_seen"], self.env.values(U2))
        self.edit("目的を変えた", "目的を戻した")
        self.assertEqual(self.env.scan()["events"][0]["sections"], ["概要"])


class VaultGuardTest(unittest.TestCase):
    def test_vault_writes_are_blocked_and_the_rest_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            sup = os.path.realpath(tmp)
            for tool, key in (("Edit", "file_path"), ("Write", "file_path"), ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")):
                message = st.guard_decision({"tool_name": tool, "tool_input": {key: f"{sup}/vault/2026/11/x.md"}, "cwd": sup}, sup, {})
                self.assertIn("vault notes are written only by svctl commit", message)
            self.assertIn("vault notes are written only by svctl commit",
                          st.guard_decision({"tool_name": "Write", "tool_input": {"file_path": "vault/Supervisor.md"}, "cwd": sup}, sup, {}))
            self.assertIsNone(st.guard_decision({"tool_name": "Write", "tool_input": {"file_path": f"{sup}/notes.md"}, "cwd": sup}, sup, {}))
            self.assertIsNone(st.guard_decision({"tool_name": "Write", "tool_input": {"file_path": f"{sup}/vaults/x.md"}, "cwd": sup}, sup, {}))
            self.assertIn("written only by setup or commit",
                          st.guard_decision({"tool_name": "Write", "tool_input": {"file_path": f"{sup}/state.json"}, "cwd": sup}, sup, {}))


class SetupVaultTest(unittest.TestCase):
    def test_keeps_existing_dashboard_without_overwriting(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sup"
            dashboard = target / "vault" / "Supervisor.md"
            dashboard.parent.mkdir(parents=True, exist_ok=True)
            dashboard.write_text("mine\n", encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(f"exists: {dashboard}", proc.stdout)
            self.assertEqual(dashboard.read_text(encoding="utf-8"), "mine\n")

    def test_dashboard_of_an_earlier_layout_is_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sup"
            board = target / "vault" / "Supervisor.md"
            board.parent.mkdir(parents=True)
            setup = lambda: subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)],
                                           capture_output=True, text=True).stdout
            for waits, problem in ((st.WAITS_OWN, "kanban is retired"), (st.WAITS_NONE, "are not shown")):
                old = st.dashboard_note("_templates", waits=waits)
                board.write_text(old, encoding="utf-8")
                self.assertIn(f"updated: {board}\n", setup())
                self.assertEqual(board.read_text(encoding="utf-8"), st.dashboard_note("_templates"))
                self.assertIn(f"exists: {board}\n", setup())
                # An edited dashboard is only reported.
                board.write_text("mine\n" + old, encoding="utf-8")
                self.assertRegex(setup(), f"outdated: {re.escape(str(board))} .*{problem}")
                self.assertEqual(board.read_text(encoding="utf-8"), "mine\n" + old)

    def test_outdated_kanbans_of_a_dashboard_edited_by_hand(self):
        own = st.dashboard_note("_templates", waits=st.WAITS_OWN)
        # The user showed external waits on their own kanban and kept the separate one.
        edited = own.replace("""'assignee == "user"'""", 'assignee.containsAny("user", "external")')
        self.assertIn("retired", st.outdated_kanbans(edited))
        merged = re.sub(r"## 外部の対応待ち\n.*?(?=## プロジェクト)", "", edited, flags=re.S)
        self.assertIn("waiting_for", st.outdated_kanbans(merged))
        self.assertIsNone(st.outdated_kanbans(merged.replace("[formula.title, summary, priority", "[formula.title, waiting_for, summary, priority", 1)))
        self.assertIsNone(st.outdated_kanbans(st.dashboard_note("_templates")))
        self.assertIsNone(st.outdated_kanbans("mine\n"))

    def test_task_section_of_open_project_notes_is_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sup"
            setup = lambda: subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)],
                                           capture_output=True, text=True).stdout
            setup()
            new = st.new_note_text("20261110_090000", "p", "project", "in progress", "agent", NOTE_NOW, "概要")
            old = {w: new.replace(st.PROJECT_TASKS_SECTION, st.project_tasks_section(w)) for w in (st.WAITS_OWN, st.WAITS_NONE)}
            notes = {
                "own": (old[st.WAITS_OWN], new, "updated"),
                "none": (old[st.WAITS_NONE], new, "updated"),
                "current": (new, new, None),
                "edited": (old[st.WAITS_OWN].replace("name: 外部", "name: x"),) * 2 + ("outdated",),
                "done": (st.set_props(old[st.WAITS_NONE], {"status": "done"}),) * 2 + (None,),
                "end": (old[st.WAITS_NONE][:old[st.WAITS_NONE].index("## 知見")], new[:new.index("## 知見")], "updated"),
            }
            path = lambda name: target / "vault" / f"{name}.md"
            for name, (text, _, _) in notes.items():
                path(name).write_text(text, encoding="utf-8")
            report = setup()
            for name, (text, want, status) in notes.items():
                with self.subTest(name=name):
                    self.assertEqual(path(name).read_text(encoding="utf-8"), want)
                    self.assertEqual(re.findall(rf"(\w+): {re.escape(str(path(name)))}", report), [status] if status else [])
                    # The supervisor's scan does not take the change for an edit of the user's.
                    self.assertEqual(st.note_values(text), st.note_values(want))

    def test_task_kanbans_sort_by_priority_then_last_change(self):
        note = st.dashboard_note("_templates")
        tasks, projects = note.split("## プロジェクト")
        self.assertEqual(tasks.count(st.TASK_SORT + "\n"), 2)
        self.assertEqual(tasks.count(st.PRIORITY_FORMULA + "\n"), 2)
        self.assertEqual(tasks.count(st.TASK_ORDER), 1)
        self.assertNotIn("sort:", projects)
        self.assertNotIn("priority", projects)
        self.assertNotIn("created_at", note)

    def test_creates_the_vault_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sup"
            proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            vault = target / "vault"
            dashboard = (vault / "Supervisor.md").read_text(encoding="utf-8")
            self.assertEqual(dashboard.count("type: kanban"), 3)
            self.assertIn("""- assignee.containsAny("user", "external")\n""", dashboard)
            self.assertIn("groupOrder: [backlog, in progress, waiting, pending, done, archived]", dashboard)
            self.assertIn("order: [formula.title, waiting_for, summary, priority, subtasks, task_id, parent]\n", dashboard)
            self.assertNotIn("外部の対応待ち", dashboard)
            self.assertIn("""'assignee == "agent"'""", dashboard)
            self.assertEqual(dashboard.count("""'!file.hasTag("project")'"""), 2)
            self.assertIn("## プロジェクト", dashboard)
            self.assertIn("order: [formula.title, summary, project_id, assignee]\n", dashboard)
            self.assertIn("groupOrder: [backlog, in progress, pending, done, archived]", (vault / "Supervisor.md").read_text(encoding="utf-8"))
            self.assertEqual(dashboard.count("order: [formula.title, summary, priority, subtasks, task_id, parent]\n"), 1)
            self.assertIn('file.hasTag("supervised")', dashboard)
            self.assertEqual(list(vault.rglob("sv-*")), [])
            self.assertFalse((vault / ".obsidian").exists())
            self.assertIn("vault/", (target / "CLAUDE.md").read_text(encoding="utf-8"))
            (vault / "Supervisor.md").write_text("mine\n", encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True)
            self.assertTrue(all(l.startswith("exists:") for l in proc.stdout.splitlines()), proc.stdout)
            self.assertEqual((vault / "Supervisor.md").read_text(encoding="utf-8"), "mine\n")
            self.assertEqual(st._index_vault(str(vault)), ({}, {}))

class DigestFallbackTest(unittest.TestCase):
    def test_missing_vault_and_held_notes(self):
        env = VaultEnv(self)
        task = env.add_task("T-0020", "w-0020", U1)
        task["user_hold"] = {"at": NOW, "status": "in progress", "assignee": "bot", "reason": "invalid"}
        env.save()
        proc = subprocess.run([sys.executable, str(SCRIPT), "digest", "--state", str(env.state_path)], capture_output=True, text=True)
        self.assertIn(f"task {U1}", proc.stdout)
        self.assertIn("notes on hold (invalid values):", proc.stdout)
        shutil.rmtree(env.vault)
        proc = subprocess.run([sys.executable, str(SCRIPT), "digest", "--state", str(env.state_path)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn(f"{U1} ({st._new_note_path(U1)})", proc.stdout)


class ProjectContextDocTest(unittest.TestCase):
    def test_project_waits_for_its_context_document(self):
        state, notes = v2_state()
        project = to_v2(add_project(state), "projects", U3)
        project["manager"].update(session_id=None, started_by=None, intended_state="queued", observed_state="none", observed_at=None)
        v2_note(notes, U3, kind="project", request="MCP サーバを作る", uas=[ua(1, "context document の URL を教えてください", answer_required=True)])
        view = st.join_view(state, notes)
        self.assertIsNone(view["projects"][0]["context_doc_url"])
        self.assertEqual(st.validate(view), [])
        notes[U3] = st.apply_note_ops(notes[U3], [{"op": "ua_ack", "id": "UA-0001"}], NOW, 2)[0]
        self.assertIn("project P-0001: context_doc_url must be http(s)", st.validate(st.join_view(state, notes)))
        notes[U3] = notes[U3].replace("MCP サーバを作る", "MCP サーバを作る https://github.com/org/repo/issues/1")
        self.assertEqual(st.join_view(state, notes)["projects"][0]["context_doc_url"], "https://github.com/org/repo/issues/1")



class ProjectOverviewConsentTest(unittest.TestCase):
    OVERVIEW = "session-supervisor を育てる。push と PR 作成は事前に許可する"

    def test_view_carries_the_project_overview_and_does_not_store_it(self):
        state, notes = v2_state()
        to_v2(add_project(state), "projects", U3)
        v2_note(notes, U3, kind="project", request=self.OVERVIEW + " https://github.com/org/repo/issues/1")
        view = st.join_view(state, notes)
        self.assertIn(self.OVERVIEW, view["projects"][0]["overview"])
        stored = copy.deepcopy(view)
        for item in stored["projects"]:
            for k in st.NOTE_MOVED_KEYS["projects"]:
                item.pop(k, None)
        self.assertNotIn("overview", stored["projects"][0])

    def candidate(self, consent, overview=OVERVIEW):
        return {"workers": [{"id": "w-1", "task_id": "T-1", "delivery": "push_pr"}],
                "projects": [{"id": "P-0001", "overview": overview}],
                "tasks": [{"id": "T-1", "project_id": "P-0001", "request": "lint を直して", "push_consent": consent}]}

    def test_consent_quoted_from_the_project_overview(self):
        consent = {"text": "push と PR 作成は事前に許可する", "at": NOW, "project": "P-0001"}
        self.assertEqual(st._consent_request_errors({"tasks": []}, self.candidate(consent)), [])
        # Without project the same text must come from the task request, which only asks for work.
        self.assertTrue(st._consent_request_errors({"tasks": []}, self.candidate({"text": consent["text"], "at": NOW})))
        # A phrase that is not in the overview (or an overview without it) is rejected.
        self.assertTrue(st._consent_request_errors({"tasks": []}, self.candidate(consent, overview="session-supervisor を育てる")))

    def test_project_must_be_the_tasks_project(self):
        cand = copy.deepcopy(fixture_state())
        task = find(cand["tasks"], "T-0003")
        for bad in ({"project": "P-0009"}, {"project": None}, {"project": task.get("project_id"), "message": "push して"}):
            with self.subTest(bad=bad):
                t = copy.deepcopy(task)
                t["push_consent"] = dict({"text": "push して", "at": NOW}, **bad)
                state = dict(cand, tasks=[t if x["id"] == "T-0003" else x for x in cand["tasks"]])
                errors = st.validate(state)
                self.assertTrue(any("push_consent.project must be the task's project_id" in e for e in errors), errors)


class DoneCriteriaConsentTest(unittest.TestCase):
    PR = "https://github.com/org/a/pull/7"

    def setUp(self):
        self.env = VaultEnv(self)
        self.env.add_task("T-0020", "w-0020", U1)
        text = st.apply_note_ops(self.env.text(U1), [
            {"op": "done_when_set", "text": "- テストが通る\n- PR が作成されている"},
            {"op": "st_add", "st": {"id": "ST-0001", "text": "push して PR を作る", "assignee": "agent"}},
            {"op": "st_add", "st": {"id": "ST-0002", "text": "PR を作る", "assignee": "user"}}], NOTE_NOW, 1)[0]
        self.env.put(U1, text)
        find(self.env.state["tasks"], "T-0020")["note_seen"] = self.env.values(U1)
        self.env.save()

    def push(self, consent):
        """Commits the reuse of the verified commit worker for the push."""
        cand = self.env.load()
        commit_artifacts(cand, "T-0020")
        find(cand["tasks"], "T-0020")["push_consent"] = dict({"at": NOW}, **consent)
        find(cand["workers"], "w-0020")["delivery"] = "push_pr"
        return self.env.commit(cand)

    def props(self):
        props = st.parse_frontmatter(self.env.text(U1))[0]
        return props["status"], props["assignee"]

    def test_verified_push_worker_is_kept_and_the_note_moves_to_the_user(self):
        code, _, err = self.push({"text": "PR が作成されている", "done_when": True})
        self.assertEqual(code, 0, err)
        self.assertEqual(self.props(), ("in progress", "agent"))
        self.assertNotIn("done_when", find(self.env.load()["tasks"], "T-0020"))
        cand = self.env.load()
        commit_artifacts(cand, "T-0020", pushed=True)
        find(cand["tasks"], "T-0020")["kept"] = ["w-0020"]
        find(cand["workers"], "w-0020")["last_report"] = {"message_ref": "m1", "status": "done", "summary": "s",
                                                           "next_action": "", "at": NOW}
        code, _, err = self.env.commit(cand, {U1: [
            {"op": "art_add", "items": [{"n": 1, "kind": "pr", "url": self.PR}]},
            {"op": "report_set", "text": f"- テストが通る: CI が成功\n- PR が作成されている: {self.PR}"},
            {"op": "st_set", "id": "ST-0001", "done": True}, {"op": "st_set", "id": "ST-0002", "done": True}]})
        self.assertEqual(code, 0, err)
        self.assertEqual(find(self.env.load()["tasks"], "T-0020")["kept"], ["w-0020"])
        self.assertEqual(self.props(), ("in progress", "user"))
        # The user may edit the criteria later: a recorded consent is not checked again.
        self.env.put(U1, self.env.text(U1).replace("- PR が作成されている\n", ""))
        self.assertEqual(self.env.commit()[0], 0)

    def test_consent_quoted_from_an_agent_subtask(self):
        code, _, err = self.push({"text": "push して PR を作る", "subtask": "ST-0001"})
        self.assertEqual(code, 0, err)

    def test_consent_must_quote_its_source(self):
        for consent in ({"text": "PR が作成されている"}, {"text": "push してよい", "done_when": True},
                        {"text": "PR が作成されている", "subtask": "ST-0001"},
                        {"text": "PR を作る", "subtask": "ST-0002"}, {"text": "PR を作る", "subtask": "ST-0009"}):
            with self.subTest(consent=consent):
                code, _, err = self.push(consent)
                self.assertNotEqual(code, 0)
                self.assertIn("push_consent.text quoted", err)

    def test_consent_names_one_source(self):
        for consent, key in (({"done_when": False}, "done_when"), ({"done_when": "PR が作成されている"}, "done_when"),
                             ({"done_when": True, "message": "PR が作成されている"}, "done_when"),
                             ({"done_when": True, "subtask": "ST-0001"}, "done_when"),
                             ({"subtask": "UA-0001"}, "subtask"), ({"subtask": "ST-0001", "message": "PR が作成されている"}, "subtask")):
            with self.subTest(consent=consent):
                code, _, err = self.push(dict({"text": "PR が作成されている"}, **consent))
                self.assertNotEqual(code, 0)
                self.assertIn(f"push_consent.{key} must be", err)


class ParentProjectTest(unittest.TestCase):
    def test_resolves_links_to_open_projects(self):
        state, _ = v2_state()
        project = to_v2(add_project(state), "projects", U2)
        project["note"] = "Projects/Obsidian kanban.md"
        for parent, want in ((f"[[{U2}]]", "P-0001"), ("[[Projects/Obsidian kanban|Obsidian kanban]]", "P-0001"),
                             ("[[Obsidian kanban]]", "P-0001"), ("Projects/Obsidian kanban.md", "P-0001"), (None, None),
                             ("[[Other]]", None), ([f"[[{U1}]]", f"[[{U2}]]"], "P-0001")):
            self.assertEqual(st.parent_project_id(state, parent), want, parent)
        project["close"] = {"at": NOW, "reason": "x"}
        self.assertIsNone(st.parent_project_id(state, f"[[{U2}]]"))

class ProposalNoteTest(unittest.TestCase):
    def setUp(self):
        self.state, self.notes = v2_state()
        self.project = to_v2(add_project(self.state), "projects", U3)
        v2_note(self.notes, U3, kind="project", request="https://github.com/org/repo/issues/1")

    def plan(self, plans=(), titles=(), **extra):
        report = dict({"project_id": "P-0001", "status": "idle", "summary": "s", "reviews": [], "plans": list(plans),
                       "questions": []}, **extra)
        text = "```project-report\n" + json.dumps(report, ensure_ascii=False) + "\n```"
        parsed = st.parse_project_report(text, "P-0001")
        self.assertTrue(parsed["ok"], parsed)
        return st.plan_actions(st.join_view(self.state, self.notes), "P-0001", parsed["report"], (), titles)

    def test_new_task_proposals_become_notes(self):
        actions = self.plan([{"kind": "new", "title": "Add docs", "text": "write docs"},
                             {"kind": "new", "title": "Add docs", "text": "again"}])
        self.assertEqual(actions, [{"kind": "proposal_note", "title": "Add docs", "text": "write docs", "parent": U3},
                                   {"kind": "proposal_dup", "title": "Add docs", "text": "again"}])
        self.assertEqual([a["kind"] for a in self.plan([{"kind": "new", "title": "Add docs", "text": "x"}], {"Add docs"})],
                         ["proposal_dup"])

    def test_a_proposal_carries_its_done_criteria(self):
        actions = self.plan([{"kind": "new", "title": "Add docs", "text": "write docs", "done_when": " - docs exist \n"}])
        self.assertEqual(actions[0]["done_when"], "- docs exist")
        self.assertNotIn("done_when", self.plan([{"kind": "new", "title": "B", "text": "x", "done_when": " "}])[0])
        bad = project_report(plans=[{"kind": "new", "title": "B", "text": "x", "done_when": ["a"]}])
        self.assertIn("done_when", st.parse_project_report(bad, "P-0001")["error"])

    def test_knowledge_entries_become_actions_on_the_project_note(self):
        actions = self.plan(knowledge=[{"key": "apply-steps", "text": " restart-sv.sh で反映する "},
                                       {"key": "old-rule", "text": ""}])
        self.assertEqual(actions, [{"kind": "knowledge", "uid": U3, "key": "apply-steps", "text": "restart-sv.sh で反映する"},
                                   {"kind": "knowledge", "uid": U3, "key": "old-rule", "text": ""}])
        for bad in ([{"key": "Bad Key", "text": "x"}], [{"key": "k", "text": "a\nb"}], {"key": "k"}):
            report = {"project_id": "P-0001", "status": "idle", "summary": "s", "reviews": [], "plans": [],
                      "questions": [], "knowledge": bad}
            self.assertFalse(st.parse_project_report("```project-report\n" + json.dumps(report) + "\n```")["ok"])

    def test_report_set_replaces_the_completion_report(self):
        text = st.new_note_text("u", "t", "task", "in progress", "agent", NOTE_NOW, "x")
        old = text.replace("## 完了報告\n\n", "")
        sections = lambda t: st.parse_sections(st.parse_frontmatter(t)[1])
        for base in (text, old):
            once = st.apply_note_ops(base, [{"op": "report_set", "text": "- 古い根拠"}], NOTE_NOW, 2)[0]
            twice = st.apply_note_ops(once, [REPORT_OP, REPORT_OP], NOTE_NOW, 3)[0]
            self.assertEqual(list(sections(twice))[2:6], ["サブタスク", "アクション", "成果物", "完了報告"])
            self.assertEqual(sections(twice)["完了報告"], "\n" + REPORT_OP["text"] + "\n")
        for bad in ("", "## 見出し", "# 見出し"):
            with self.subTest(bad=bad), self.assertRaises(st.StateError):
                st.apply_note_ops(text, [{"op": "report_set", "text": bad}], NOTE_NOW, 2)

    def test_done_when_set_replaces_the_done_criteria(self):
        text = st.new_note_text("u", "t", "task", "in progress", "agent", NOTE_NOW, "x")
        old = text.replace("## 完了条件\n\n", "")
        sections = lambda t: st.parse_sections(st.parse_frontmatter(t)[1])
        for base in (text, old):
            once = st.apply_note_ops(base, [{"op": "done_when_set", "text": "- 古い条件"}], NOTE_NOW, 2)[0]
            twice = st.apply_note_ops(once, [{"op": "done_when_set", "text": "- テストが通る"}], NOTE_NOW, 3)[0]
            self.assertEqual(list(sections(twice))[:3], ["概要", "完了条件", "サブタスク"])
            self.assertEqual(sections(twice)["完了条件"], "\n- テストが通る\n")
        for bad in ("", "## 見出し"):
            with self.subTest(bad=bad), self.assertRaises(st.StateError):
                st.apply_note_ops(text, [{"op": "done_when_set", "text": bad}], NOTE_NOW, 2)

    def test_bare_comment_marks_and_tags_are_escaped(self):
        cases = {"a %% b": "a `%%` b", "50%%%": "50`%%%`", "`%%` and ``x %% y``": "`%%` and ``x %% y``",
                 "```\n%%\n```\n%%": "```\n%%\n```\n`%%`", "50% only": "50% only"}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(st.escape_comment_marks(raw), want)
                self.assertEqual(st.escape_comment_marks(want), want)
        text = st.new_note_text("u", "t", "task", "in progress", "agent", NOTE_NOW, "x")
        text = apply_twice(self, text, [{"op": "log", "text": "依頼 (%% を含む行)"},
                                        {"op": "report_set", "text": "- %% も隠れる"},
                                        {"op": "log", "text": "<branch> を作った"}])[0]
        self.assertIn("\\<branch\\> を作った", text)
        self.assertIn("依頼 (`%%` を含む行)", text)
        self.assertIn("- `%%` も隠れる", text)
        cases = {"<target> を見る": "\\<target\\> を見る", "a </b> <br/> <a href=\"x\">": "a \\</b\\> \\<br/\\> \\<a href=\"x\"\\>",
                 "`<target>` と\n```\n<target>\n```": "`<target>` と\n```\n<target>\n```",
                 "<https://example.com> <!-- sv --> a < b > c <1>": "<https://example.com> <!-- sv --> a < b > c <1>"}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(st.escape_comment_marks(raw), want)
                self.assertEqual(st.escape_comment_marks(want), want)
        created = st.apply_note_ops("", [{"op": "create", "uid": "u", "title": "t %%", "kind": "task", "status": "backlog",
                                          "assignee": "agent", "request": "r %%", "original": "o %%"}], NOTE_NOW, 1)[0]
        self.assertIn("title: \"t %%\"", created)
        self.assertIn("r `%%`", created)
        self.assertIn("o `%%`", created)

    def test_kn_set_adds_replaces_and_removes_entries(self):
        text = st.new_note_text(U3, "P", "project", "in progress", "agent", NOTE_NOW, "ctx")
        sections = st.parse_sections(st.parse_frontmatter(text)[1])
        self.assertEqual(list(sections)[:3], ["概要", "タスク", "知見"])
        op = {"op": "kn_set", "key": "push", "text": "push はユーザーの指示があるまでしない"}
        text, ids, _ = st.apply_note_ops(text, [op, {"op": "kn_set", "key": "lang", "text": "日本語で書く"}], NOTE_NOW, 5)
        self.assertEqual(ids, ["sv-kn-push", "sv-kn-lang"])
        self.assertEqual(st.apply_note_ops(text, [op], NOTE_NOW, 5)[0], text)
        text = text.replace("日本語で書く ^sv-kn-lang", "日本語で書く(ユーザーが修正) ^sv-kn-lang") + "\n"
        text = text.replace("## 知見\n", "## 知見\n\n- ユーザーの行\n", 1)
        text = st.apply_note_ops(text, [{"op": "kn_set", "key": "push", "text": "push は PR #7 だけ"},
                                        {"op": "kn_set", "key": "lang", "text": ""}], NOTE_NOW, 6)[0]
        kn = st.parse_sections(st.parse_frontmatter(text)[1])["知見"]
        self.assertEqual([l for l in kn.split("\n") if l.strip()], ["- ユーザーの行", "- push は PR #7 だけ ^sv-kn-push"])
        old = "---\nuid: x\n---\n## 概要\n\nctx\n\n## アクション\n\n## ログ\n"
        text = st.apply_note_ops(old, [op], NOTE_NOW, 7)[0]
        self.assertEqual(list(st.parse_sections(st.parse_frontmatter(text)[1])), ["概要", "知見", "アクション", "ログ"])

    def test_proposal_titles_reads_backlog_user_children(self):
        child = st.new_note_text(U1, "Add docs", "task", "backlog", "user", NOTE_NOW, "write docs", parent=U3)
        texts = {"a.md": child,
                 "b.md": st.new_note_text(U2, "Started", "task", "in progress", "agent", NOTE_NOW, "x", parent=U3),
                 "c.md": st.new_note_text("20261110_090009", "Other", "task", "backlog", "user", NOTE_NOW, "x", parent="20261101_000000"),
                 "d.md": child.replace(f'parent: "[[{U3}]]"', f"parent:\n  - 2026/11/{U3}.md")}
        self.assertEqual(st.proposal_titles(texts, U3), {"Add docs"})
        op = {"op": "create", "uid": U1, "title": "Add docs", "kind": "task", "status": "backlog", "assignee": "user",
              "request": "write docs", "parent": U3}
        props = st.parse_frontmatter(st.apply_note_ops("", [op], NOW, 1)[0])[0]
        self.assertEqual((props["parent"], props["status"], props["assignee"]), (f"[[{U3}]]", "backlog", "user"))

    def test_parent_link_shows_the_project_title(self):
        project = st.new_note_text(U3, 'Lock の "Matter" | 対応', "project", "in progress", "agent", NOTE_NOW, "ctx")
        ops = {U1: [{"op": "create", "uid": U1, "title": "a", "kind": "task", "status": "backlog", "assignee": "user",
                     "parent": U3}],
               U2: [{"op": "create", "uid": U2, "title": "b", "kind": "task", "status": "backlog", "assignee": "user",
                     "parent": "20261101_000000"}]}
        st._fill_parent_titles(ops, {U3: project})
        self.assertEqual(ops[U1][0]["parent_title"], 'Lock の "Matter" | 対応')
        self.assertNotIn("parent_title", ops[U2][0])
        props = st.parse_frontmatter(st.apply_note_ops("", ops[U1], NOW, 1)[0])[0]
        self.assertEqual(props["parent"], f"[[{U3}|Lock の  Matter    対応]]")
        self.assertEqual(st.parent_project_id({"projects": [{"id": "P-0001", "uid": U3}]}, props["parent"]), "P-0001")

    def test_task_gets_the_project_tags(self):
        project = st.new_note_text(U3, "P", "project", "in progress", "agent", NOTE_NOW, "ctx").replace(
            "tags:", "project_tag:\n  - home\n  - \"#iot\"\n  - supervised\ntags:", 1)
        ops = {U1: [{"op": "create", "uid": U1, "title": "a", "kind": "task", "status": "backlog", "assignee": "user",
                     "parent": U3}]}
        st._fill_parent_titles(ops, {U3: project})
        self.assertEqual(ops[U1][0]["parent_tags"], ["home", "iot"])
        props = st.parse_frontmatter(st.apply_note_ops("", ops[U1], NOW, 1)[0])[0]
        self.assertEqual(props["tags"], ["supervised", "home", "iot"])
        self.assertEqual(st.project_tags("a, #b a"), ["a", "b"])

    def test_task_from_a_proposal_note_takes_title_and_text_from_it(self):
        task = v2_git_task(self.state, self.notes, "T-0020", "w-0020", U1, intended="queued", observed="none")
        task.update(project_id="P-0001", proposal={"from": "P-0001", "message_ref": f"note:{U1}"})
        view = st.join_view(self.state, self.notes)
        self.assertEqual(find(view["tasks"], "T-0020")["proposal"],
                         {"title": f"task {U1}", "text": "fix the LICENSE year", "from": "P-0001", "message_ref": f"note:{U1}"})
        self.assertEqual(st.validate(view), [])

    def test_done_field_is_a_completion_proposal(self):
        self.assertEqual(self.plan(done="すべて完了しました")[-1], {"kind": "project_done", "summary": "すべて完了しました"})
        self.assertEqual(self.plan(), [])
        for bad in ("", "  ", 1):
            text = "```project-report\n" + json.dumps({"project_id": "P-0001", "status": "idle", "summary": "s", "reviews": [],
                                                      "plans": [], "questions": [], "done": bad}) + "\n```"
            self.assertFalse(st.parse_project_report(text)["ok"])
        self.project["done_proposed"] = {"at": NOW, "summary": "すべて完了しました"}
        self.assertEqual(st.note_props("project", st.join_view(self.state, self.notes)["projects"][0], {}), ("in progress", "user"))


class VerifyFixesTest(unittest.TestCase):
    def setUp(self):
        self.env = VaultEnv(self)
        self.env.add_task("T-0020", "w-0020", U1)
        self.env.save()

    def create(self, uid, title):
        return {"op": "create", "uid": uid, "title": title, "kind": "task", "status": "backlog", "assignee": "user", "request": title}

    def test_new_note_count_reserves_distinct_uids(self):
        class Fixed(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 10, 9, 0, 0)
        with mock.patch.object(st, "datetime", Fixed):
            code, out, _ = self.env.run("new-note", "--state", str(self.env.state_path), "--kind", "task", "--count", "3")
        self.assertEqual([n["uid"] for n in json.loads(out)], ["20261110_090000", "20261110_090002", "20261110_090003"])
        self.assertEqual(self.env.run("new-note", "--state", str(self.env.state_path), "--kind", "task", "--count", "0")[0], 1)

    def test_a_second_create_for_one_uid_is_rejected(self):
        before = self.env.state_path.read_bytes()
        code, _, err = self.env.commit(None, {U3: [self.create(U3, "提案A"), self.create(U3, "提案B")]})
        self.assertEqual(code, 1)
        self.assertIn(f"note {U3}: 2 create ops", err)
        code, _, err = self.env.commit(None, {U1: [self.create(U1, "上書き")]})
        self.assertEqual(code, 1)
        self.assertIn(f"note {U1} already exists", err)
        self.assertEqual(self.env.state_path.read_bytes(), before)
        self.assertFalse(self.env.path(U3).exists())
        self.assertEqual(self.env.commit(None, {U3: [self.create(U3, "提案A")]})[0], 0)
        self.assertIn("提案A", self.env.text(U3))

    def test_a_chat_task_waits_in_backlog_user_until_delegated(self):
        op = dict(self.create(U3, "typo を直す"), original="README の typo を直して")
        bad = dict(op, status="in progress", assignee="agent")
        before = self.env.state_path.read_bytes()
        code, _, err = self.env.commit(None, {U3: [bad]})
        self.assertEqual(code, 1)
        self.assertIn(f"note {U3}: a task note created without a task must be backlog / user", err)
        self.assertEqual(self.env.state_path.read_bytes(), before)
        code, _, err = self.env.commit(None, {U3: [op, {"op": "done_when_set", "text": "- typo がない"}]})
        self.assertEqual(code, 0, err)
        self.assertEqual([t["uid"] for t in self.env.load()["tasks"]], [U1])
        props = st.parse_frontmatter(self.env.text(U3))[0]
        self.assertEqual((props["status"], props["assignee"]), ("backlog", "user"))
        self.assertIn("- typo がない", self.env.text(U3))
        self.assertEqual(self.env.scan()["events"], [])
        self.env.put(U3, self.env.text(U3).replace('assignee: "user"', 'assignee: "agent"'))
        self.assertEqual([e["event"] for e in self.env.scan()["events"]], ["pickup"])

    def finished_note_without_stub(self):
        cand = self.env.load()
        find(cand["workers"], "w-0020").update(intended_state="terminated", observed_state="terminated")
        commit_artifacts(cand, "T-0020", pushed=True)
        commit_ops = {U1: [{"op": "art_add", "items": [{"kind": "pr", "url": "https://github.com/org/repo-a/pull/42"},
                                                       {"kind": "ci", "url": "https://ci.example.com/42"}]}, REPORT_OP]}
        self.assertEqual(self.env.commit(cand, commit_ops)[0], 0)
        confirm_finished(self, self.env, U1, "T-0020")
        state = self.env.load()
        state["history"] = []  # the stub left the ARCHIVED_KEEP window
        self.env.state = state
        self.env.save()

    def test_a_note_whose_stub_aged_out_is_quiet_until_followed_up(self):
        self.finished_note_without_stub()
        self.assertEqual(self.env.scan()["events"], [])
        self.env.put(U1, self.env.text(U1).replace('status: "done"', 'status: "pending"').replace('assignee: "agent"', 'assignee: "user"'))
        self.assertEqual(self.env.scan()["events"], [])
        text = self.env.text(U1).replace('status: "pending"', 'status: "backlog"').replace('assignee: "user"', 'assignee: "agent"')
        self.env.put(U1, text.replace("## 成果物", "### @agent README の別の typo も直して\n\nCHANGELOG も\n\n## 成果物"))
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["row"], event["live"], event["former"]), ("reopen", 16, False, True))
        self.assertEqual(([(u["id"], u["kind"], u["description"], u["body"]) for u in event["actions"] if u["kind"] == "req"],
                          event["last_artifact_number"]), ([(None, "req", "README の別の typo も直して", "CHANGELOG も")], 2))
        cand = self.env.load()
        git_task(cand, "T-0030", "w-0030", intended="queued", observed="none")
        find(cand["workers"], "w-0030")["session_id"] = None
        task = to_v2(find(cand["tasks"], "T-0030"), "tasks", U1)
        task.update(note_seen=event["ack"], art_from=event["last_artifact_number"] + 1, last_artifact_number=event["last_artifact_number"])
        code, out, err = self.env.commit(cand, {U1: [{"op": "ua_adopt", "ua": {"description": "README の別の typo も直して"}}]})
        self.assertEqual(code, 0, err)
        props = st.parse_frontmatter(self.env.text(U1))[0]
        self.assertEqual((props["status"], props["assignee"], props["completed_at"]), ("in progress", "agent", None))
        view = st.join_view(self.env.load(), {U1: self.env.text(U1)})
        self.assertEqual(find(view["tasks"], "T-0030")["artifacts"], [])
        self.assertEqual([u["description"] for u in find(view["tasks"], "T-0030")["agent_actions"]], ["README の別の typo も直して"])
        self.assertEqual(self.env.scan()["events"], [])

    def test_unmarked_unmanaged_notes_are_still_picked_up(self):
        self.env.put(U3, st.new_note_text(U3, "新しい依頼", "task", "backlog", "agent", NOTE_NOW, "やって"))
        self.assertEqual([e["event"] for e in self.env.scan()["events"]], ["pickup"])

    def test_invalid_change_on_a_stub_uses_note_warnings(self):
        self.finished_note_without_stub()
        state = self.env.load()
        state["history"] = [{"id": "T-0020", "uid": U1, "archived_at": NOW, "note_seen": self.env.values(U1)}]
        self.env.state = state
        self.env.save()
        self.env.put(U1, self.env.text(U1).replace('status: "done"', "status: doing"))
        event = self.env.scan()["events"][0]
        self.assertEqual((event["event"], event["warning_key"]), ("invalid", U1))
        state["supervisor"]["note_warnings"] = {U1: event["warning_sha"]}
        self.env.save()
        self.assertEqual(self.env.scan()["events"], [])

    def test_a_carried_entry_replays_under_its_own_rev(self):
        writes, _ = failing_writes({1}, OSError)
        with writes:
            code, out, _ = self.env.commit(None, {U1: [{"op": "log", "text": "最初の記録"}]})
        self.assertEqual(out["notes_failed"], [st._new_note_path(U1)])
        # The next commit cannot write the replay either (carried), but writes its own log on the same note.
        writes, _ = failing_writes({1}, OSError)
        with writes:
            code, out, err = self.env.commit(None, {U1: [{"op": "log", "text": "二回目の記録"}]})
        self.assertEqual(code, 0, err)
        self.assertEqual([e.get("rev") for e in self.env.load()["supervisor"]["note_journal"]["entries"]], [1, 2])
        self.assertEqual(self.env.commit()[0], 0)
        log = note_section(self.env.text(U1), "ログ")
        self.assertEqual((log.count("最初の記録"), log.count("二回目の記録")), (1, 1))


class BatchReviewTest(unittest.TestCase):
    """Tasks delegated together are confirmed through one review task (`batch` / `reviews`, references/queues-batches-prs.md 6.16)."""

    def setUp(self):
        self.env = VaultEnv(self)
        self.env.add_task("T-0020", "w-0020", U1)["batch"] = "T-0020"
        self.env.add_task("T-0021", "w-0021", U2)["batch"] = "T-0020"
        find(self.env.state["workers"], "w-0021").update(cwd="/repo/b", branch="claude/b-x1", worktree_path="/repo/b/.claude/worktrees/b-x1")
        self.env.save()

    def finish(self, cand, task_id, worker_id):
        find(cand["workers"], worker_id)["last_report"] = {"message_ref": "m1", "status": "done", "summary": "s",
                                                            "next_action": "", "at": NOW}
        find(cand["tasks"], task_id).update(kept=[worker_id], no_result=[{"worker_id": worker_id, "summary": "s", "at": NOW}])

    def test_members_wait_as_done_agent_and_one_review_confirms_them(self):
        cand = self.env.load()
        self.finish(cand, "T-0020", "w-0020")
        code, _, err = self.env.commit(cand, {U1: [REPORT_OP]})
        self.assertEqual(code, 0, err)
        # Step 2: commit writes done/agent; T-0021 still works, so no review task yet.
        self.assertEqual(st._pair(self.env.values(U1)), ("done", "agent"))
        self.assertEqual(self.env.scan(), {"events": [], "warnings": []})
        cand = self.env.load()
        self.finish(cand, "T-0021", "w-0021")
        code, _, err = self.env.commit(cand, {U2: [REPORT_OP]})
        self.assertEqual(code, 1)
        self.assertIn("batch T-0020 is finished: create its batch confirmation task", err)
        # Step 3: the supervisor creates the batch confirmation task in the same candidate.
        reserved = json.loads(self.env.run("new-note", "--state", str(self.env.state_path), "--kind", "task")[1])
        uid = reserved["uid"]
        cand["tasks"].append({"id": "T-0022", "title": "成果確認", "request": "T-0020, T-0021 の成果確認",
                              "next_action": "", "worker_ids": [], "user_actions": [], "confirms": ["T-0020", "T-0021"],
                              "status": "waiting"})
        to_v2(find(cand["tasks"], "T-0022"), "tasks", uid)
        create = {"op": "create", "uid": uid, "title": "成果確認", "kind": "task", "status": "in progress",
                  "assignee": "agent", "request": "T-0020, T-0021 の成果確認"}
        code, _, err = self.env.commit(cand, {U2: [REPORT_OP], uid: [create]})
        self.assertEqual(code, 1)
        self.assertIn("add report_set", err)
        code, _, err = self.env.commit(cand, {U2: [REPORT_OP], uid: [create, REPORT_OP]})
        self.assertEqual(code, 0, err)
        self.assertEqual(st._pair(self.env.values(U2)), ("done", "agent"))
        self.assertEqual(st._pair(self.env.values(uid)), ("in progress", "user"))
        self.assertIn(st.BATCH_CONFIRM_ASK["ja"].format(ids="T-0020, T-0021"), self.env.text(uid))
        self.assertIn("confirms T-0020, T-0021", st.digest(self.env.load(), str(self.env.state_path)))
        # Step 4: the user sets the batch confirmation note to done/user.
        self.env.put(uid, self.env.text(uid).replace('status: "in progress"', 'status: "done"'))
        events = self.env.scan()["events"]
        self.assertEqual([(e["uid"], e["event"], e["row"]) for e in events], [(uid, "confirm", 13)])
        # Step 5: the supervisor records confirmed on the members it covers too; commit writes done/user.
        cand = self.env.load()
        find(cand["tasks"], "T-0022").update(confirmed={"at": NOW}, note_seen=events[0]["ack"])
        code, _, err = self.env.commit(cand)
        self.assertEqual(code, 1)
        self.assertIn("record confirmed on T-0020, T-0021 too", err)
        for tid, wid in (("T-0020", "w-0020"), ("T-0021", "w-0021")):
            find(cand["tasks"], tid).update(confirmed={"at": NOW}, kept=[])
            find(cand["workers"], wid).update(intended_state="terminated", observed_state="terminated")
        code, _, err = self.env.commit(cand)
        self.assertEqual(code, 0, err)
        state = self.env.load()
        self.assertEqual((state["tasks"], sorted(s["id"] for s in state["history"])), ([], ["T-0020", "T-0021", "T-0022"]))
        self.assertEqual([st._pair(self.env.values(u)) for u in (U1, U2, uid)], [("done", "user")] * 3)

    def test_a_member_can_still_be_confirmed_or_reopened_alone(self):
        cand = self.env.load()
        self.finish(cand, "T-0020", "w-0020")
        self.assertEqual(self.env.commit(cand, {U1: [REPORT_OP]})[0], 0)
        done = self.env.text(U1)
        self.env.put(U1, done.replace('assignee: "agent"', 'assignee: "user"'))
        self.assertEqual([(e["event"], e["row"]) for e in self.env.scan()["events"]], [("confirm", 13)])
        self.env.put(U1, done.replace('status: "done"', 'status: "backlog"'))
        self.assertEqual([(e["event"], e["row"]) for e in self.env.scan()["events"]], [("reopen", 16)])
        # A member confirmed alone leaves the batch: the rest needs no batch confirmation of it.
        cand = self.env.load()
        find(cand["tasks"], "T-0020")["confirmed"] = {"at": NOW}
        self.finish(cand, "T-0021", "w-0021")
        code, _, err = self.env.commit(cand, {U2: [REPORT_OP]})
        self.assertEqual(code, 1)
        self.assertIn("confirms ['T-0021']", err)

    def test_batch_and_confirms_are_validated(self):
        state = st.join_view(self.env.load(), {u: self.env.text(u) for u in (U1, U2)})
        self.assertEqual(st.validate(state), [])
        for key, bad, needle in (("batch", "x", "batch must be"), ("confirms", [], "confirms must be"),
                                 ("confirms", ["T-0020"], "confirms must be"), ("confirms", ["T-0021", "T-0021"], "confirms must be"),
                                 ("confirms", ["T-0021"], "a batch confirmation task has no batch")):
            bad_state = copy.deepcopy(state)
            find(bad_state["tasks"], "T-0020")[key] = bad
            self.assertTrue(any(needle in e for e in st.validate(bad_state)), (key, bad))


SID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def herdr_worker(state, task_id="T-0030", worker_id="w-0030", **kw):
    git_task(state, task_id, worker_id)
    w = find(state["workers"], worker_id)
    w.update(runtime="herdr", session_id=SID, handle=worker_id, title=f"{task_id}|{worker_id} fix it",
             worktree_path="/trees/a/fix", model="sonnet", **kw)
    return w


class SerialQueueTest(unittest.TestCase):
    """Tasks the user asked to run one after another (`after`, references/queues-batches-prs.md 6.15)."""

    def queue(self, observed="idle"):
        state = fixture_state()
        git_task(state, "T-0030", "w-0030", observed=observed)
        git_task(state, "T-0031", "w-0031", intended="queued", observed="none")
        find(state["tasks"], "T-0031")["after"] = "T-0030"
        return state

    def test_waits_until_the_predecessor_has_finished_its_work(self):
        state = self.queue()
        self.assertEqual(st.serial_status(state, "T-0031", "/repo/a"),
                         {"task": "T-0031", "ready": False, "waiting_for": "T-0030", "base": None})
        # Verified and kept (approved for a project task): the next task starts from its branch.
        commit_artifacts(state, "T-0030")
        find(state["tasks"], "T-0030")["kept"] = ["w-0030"]
        self.assertEqual(st.serial_status(state, "T-0031", "/repo/a"),
                         {"task": "T-0031", "ready": True, "waiting_for": None, "base": "claude/license-x1"})
        # Another repository does not get that branch.
        self.assertIsNone(st.serial_status(state, "T-0031", "/repo/b")["base"])

    def test_cancelled_predecessor_is_skipped_and_archived_one_counts_as_finished(self):
        state = self.queue()
        state["history"].insert(0, {"id": "T-0029", "title": "t", "request": "r", "archived_at": NOW,
                                     "artifacts": [{"kind": "branch", "ref": "/repo/a#claude/prev"},
                                                   {"kind": "commit", "ref": "def456"}]})
        t30 = find(state["tasks"], "T-0030")
        t30.update(after="T-0029", cancel={"at": NOW, "reason": "不要"})
        self.assertEqual(st.serial_status(state, "T-0031", "/repo/a"),
                         {"task": "T-0031", "ready": True, "waiting_for": None, "base": "claude/prev"})
        # A predecessor no longer in the state does not block.
        state["history"].pop(0)
        self.assertEqual(st.serial_status(state, "T-0031", "/repo/a")["ready"], True)

    def test_after_is_validated(self):
        state = self.queue()
        self.assertEqual(st.validate(state), [])
        for bad, needle in (("T-0031", "another task"), ("x", "another task"), (31, "another task")):
            find(state["tasks"], "T-0031")["after"] = bad
            self.assertTrue(any(needle in e for e in st.validate(state)), bad)
        find(state["tasks"], "T-0031")["after"] = "T-0030"
        find(state["tasks"], "T-0030")["after"] = "T-0031"
        self.assertTrue(any("cycle" in e for e in st.validate(state)))

    def test_after_changes_only_before_the_start(self):
        current = self.queue()
        cand = copy.deepcopy(current)
        find(cand["tasks"], "T-0030")["after"] = "T-0003"
        with self.assertRaisesRegex(st.StateError, "after may change only"):
            st.next_state(current, cand, NOW)
        cand = copy.deepcopy(current)
        find(cand["tasks"], "T-0031")["after"] = "T-0003"
        self.assertEqual(find(st.next_state(current, cand, NOW)["tasks"], "T-0031")["after"], "T-0003")
        # Leaving the queue is allowed at any time.
        cand = copy.deepcopy(current)
        find(cand["workers"], "w-0031").update(intended_state="running", observed_state="running")
        current2 = st.next_state(current, cand, NOW)
        cand = copy.deepcopy(current2)
        find(cand["tasks"], "T-0031").pop("after")
        st.next_state(current2, cand, NOW)

    def test_stub_keeps_after(self):
        current = self.queue()
        cand = copy.deepcopy(current)
        find(cand["tasks"], "T-0031")["cancel"] = {"at": NOW, "reason": "やめる"}
        new = st.next_state(current, cand, NOW)
        self.assertEqual(find(new["history"], "T-0031")["after"], "T-0030")

    def test_launch_refuses_before_the_predecessor_finishes(self):
        state = self.queue()
        find(state["workers"], "w-0031").update(runtime="herdr", session_id=SID, handle="w-0031", worktree_path="/trees/b")
        with self.assertRaisesRegex(st.StateError, "T-0031 runs after T-0030"):
            st.launch_argv(state, "w-0031", "Fix it.", {})
        find(state["tasks"], "T-0030")["cancel"] = {"at": NOW, "reason": "不要"}
        self.assertEqual(st.launch_argv(state, "w-0031", "Fix it.", {})[:2], ["hc", "run"])

    def test_digest_shows_the_predecessor(self):
        self.assertIn("| after T-0030 |", st.digest(self.queue(), "/s/state.json"))


class FakeHc:
    """Records hc argv and answers ls / get / send from canned data."""

    def __init__(self, terminals=(), sv_address="t1", spaces=()):
        self.terminals, self.sv_address, self.spaces, self.calls = list(terminals), sv_address, list(spaces), []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[0] == "herdr-app":
            out = {"spaces": self.spaces} if argv[1] == "ls" else {}
            return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")
        out = {"ls": {"terminals": self.terminals}, "get": {"address": self.sv_address}}.get(argv[1], {"started": True})
        return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")

    def sent(self):
        return [c[-1] for c in self.calls if c[1] == "send"]


class HerdrSettingsTest(unittest.TestCase):
    def test_parse_and_defaults(self):
        self.assertEqual(st.parse_herdr("## Herdr\n- max_workers: 3\n- worker_path: /a:/b\n"),
                         ({"max_workers": 3, "worker_path": "/a:/b"}, []))
        self.assertEqual(st.parse_herdr("# T\n"), ({}, []))
        for bad in ("- max_workers: 0\n", "- max_workers: x\n", "- worker_path:\n", "- color: red\n"):
            with self.subTest(bad=bad):
                self.assertTrue(st.parse_herdr("## Herdr\n" + bad)[1])
        self.assertEqual(st.default_herdr("/usr/bin", None), {"max_workers": 8})
        self.assertEqual(st.default_herdr("/usr/bin", "/s"), {"max_workers": 8, "worker_path": "/s:/usr/bin"})
        self.assertEqual(st.default_herdr("/s:/usr/bin", "/s"), {"max_workers": 8})

    def test_add_missing_herdr_keeps_values_and_is_idempotent(self):
        once = st.add_missing_herdr("# T\n", "/usr/bin", "/s")
        self.assertEqual(st.parse_herdr(once), ({"max_workers": 8, "worker_path": "/s:/usr/bin"}, []))
        self.assertEqual(st.add_missing_herdr(once, "/usr/bin", "/s"), once)
        mine = "## Herdr\n- max_workers: 2\n"
        self.assertEqual(st.parse_herdr(st.add_missing_herdr(mine, "/usr/bin", None))[0], {"max_workers": 2})


class HerdrSchemaTest(unittest.TestCase):
    def test_herdr_worker_is_valid(self):
        state = fixture_state()
        herdr_worker(state)
        self.assertEqual(st.validate(state), [])
        find(state["workers"], "w-0030")["session_id"] = None
        self.assertEqual(st.validate(state), [])

    def test_herdr_worker_needs_uuid_and_matching_handle(self):
        for change, needle in (({"session_id": "local_abc"}, "uuid"), ({"handle": "x"}, "handle"),
                               ({"runtime": "tmux"}, "runtime")):
            with self.subTest(change=change):
                state = fixture_state()
                herdr_worker(state).update(change)
                self.assertTrue(any(needle in e for e in st.validate(state)), st.validate(state))

    def test_herdr_manager_handle(self):
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        self.assertEqual(st.validate(state), [])
        for bad in ("P-0001", "m-p-0001", "m-P-0001", "p-0002"):
            state["projects"][0]["manager"]["handle"] = bad
            self.assertTrue(any("handle" in e for e in st.validate(state)), bad)


BRIEF = "Fix it.\n```supervisor-report\n{}\n```"


class LaunchPlanTest(unittest.TestCase):
    def test_worker_argv(self):
        state = fixture_state()
        herdr_worker(state)
        argv = st.launch_argv(state, "w-0030", "Fix it.", {"worker_path": "/s:/usr/bin"})
        self.assertEqual(argv, [
            "hc", "run", "--bg", "--json", "--name", "w-0030", "--cwd", "/trees/a/fix", "--label", "sv=worker",
            "--label", "task=T-0030", "--outlive-parent", "env", "PATH=/s:/usr/bin", "claude", "--session-id", SID,
            "--model", "sonnet", "--permission-mode", "auto", "-n", "T-0030|w-0030 fix it",
            "--allowedTools=Bash(hc send sv:*)", "Fix it."])
        self.assertEqual(argv[-1], "Fix it.")

    def test_worker_gets_its_figures_folder_away_from_the_prompt(self):
        state = fixture_state()
        herdr_worker(state)
        argv = st.launch_argv(state, "w-0030", "Fix it.", {}, figures="/sup/.supervisor/figures/w-0030")
        i = argv.index("--add-dir")
        self.assertEqual(argv[i - 3:i + 2], ["claude", "--session-id", SID, "--add-dir", "/sup/.supervisor/figures/w-0030"])
        self.assertEqual(argv[-2:], ["--allowedTools=Bash(hc send sv:*)", "Fix it."])
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        self.assertNotIn("--add-dir", st.launch_argv(state, "p-0001", "Review.", {}, figures="/sup/x"))

    def test_git_worker_runs_in_its_worktree_and_non_git_in_its_cwd(self):
        state = fixture_state()
        w = herdr_worker(state)
        self.assertNotEqual(w["cwd"], "/trees/a/fix")
        argv = st.launch_argv(state, "w-0030", "Fix it.", {})
        self.assertEqual(argv[argv.index("--cwd") + 1], "/trees/a/fix")
        w["worktree_path"] = None
        with self.assertRaisesRegex(st.StateError, "worktree_path"):
            st.launch_argv(state, "w-0030", "Fix it.", {})
        w.update(kind="non-git", cwd="/work/T-0030-docs")
        argv = st.launch_argv(state, "w-0030", "Fix it.", {})
        self.assertEqual(argv[argv.index("--cwd") + 1], "/work/T-0030-docs")

    def test_manager_argv(self):
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        argv = st.launch_argv(state, "p-0001", "Review.", {})
        self.assertIn("sv=manager", argv)
        self.assertIn("project=P-0001", argv)
        self.assertEqual(argv[argv.index("--cwd") + 1], PROJECT_DIR)
        self.assertNotIn("env", argv)

    def test_manager_prompt_names_the_advisor_when_set(self):
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        with self.assertRaisesRegex(st.StateError, "does not name the advisor `work-sv-advisor`"):
            st.launch_argv(state, "p-0001", "Review.", {}, prefix="work-", advisor=True)
        self.assertTrue(st.launch_argv(state, "p-0001", "Ask `work-sv-advisor`.", {}, prefix="work-", advisor=True))

    def test_resume_manager_argv(self):
        state = fixture_state()
        add_project(state)
        manager = state["projects"][0]["manager"]
        manager.update(runtime="herdr", session_id=SID, handle="p-0001", title="P-0001 Work MCP")
        argv = st.resume_argv(state, "p-0001", {"worker_path": "/s"}, "work-")
        self.assertEqual(argv[:4], ["hc", "run", "--bg", "--json"])
        self.assertEqual(argv[argv.index("--parent") + 1], "work-sv")
        self.assertEqual(argv[argv.index("--name") + 1], "work-p-0001")
        self.assertEqual(argv[argv.index("claude"):argv.index("claude") + 3], ["claude", "--resume", SID])
        self.assertIn("env", argv)
        self.assertEqual(argv[-1], "--allowedTools=Bash(hc send work-sv:*)")
        self.assertEqual(st.resume_command(state, "p-0001", {"worker_path": "/s"}, "work-"),
                         (PROJECT_DIR, argv[argv.index("env"):]))
        manager["intended_state"] = "terminated"
        with self.assertRaises(st.StateError):
            st.resume_argv(state, "p-0001", {})
        herdr_worker(state)
        with self.assertRaises(st.StateError):
            st.resume_argv(state, "w-0030", {})

    def test_cli_resume_needs_no_prompt(self):
        env = VaultEnv(self)
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        env.state_path.write_text(st.serialize(state), encoding="utf-8")
        (env.dir / "CLAUDE.md").write_text("", encoding="utf-8")
        args = ("launch-plan", "--state", str(env.state_path), "--claude-md", str(env.dir / "CLAUDE.md"), "--worker", "p-0001")
        code, out, err = env.run(*args, "--resume")
        self.assertEqual(code, 0, err)
        self.assertIn("--resume", json.loads(out)["argv"])
        code, _, err = env.run(*args)
        self.assertNotEqual(code, 0)
        self.assertIn("--prompt-file is required", err)

    def test_project_worker_starts_under_its_live_manager_without_notes(self):
        state = fixture_state()
        herdr_worker(state)
        hc = lambda live: lambda argv: subprocess.CompletedProcess(
            argv, 0, json.dumps({"address": "t9", "state": "live" if live else "finished"}), "")
        self.assertIsNone(st.project_worker_parent(state, "w-0030", hc(True)))
        add_project(state)
        find(state["tasks"], "T-0030")["project_id"] = "P-0001"
        self.assertEqual(st.project_worker_parent(state, "w-0030", hc(True)), "t9")
        asked = []
        st.project_worker_parent(state, "w-0030", lambda argv: asked.append(argv[2]) or hc(True)(argv))
        self.assertEqual(asked, ["p-0001"])
        self.assertIsNone(st.project_worker_parent(state, "w-0030", hc(False)))
        gone = lambda argv: subprocess.CompletedProcess(argv, 1, "", "not found")
        self.assertIsNone(st.project_worker_parent(state, "w-0030", gone))
        argv = st.launch_argv(state, "w-0030", "Fix it.", {}, "t9")
        self.assertEqual(argv[argv.index("--parent"):argv.index("--parent") + 3], ["--parent", "t9", "--no-notify"])
        self.assertIn("--outlive-parent", argv)
        self.assertEqual(argv[-1], "Fix it.")
        self.assertNotIn("--parent", st.launch_argv(state, "w-0030", "Fix it.", {}))

    def test_refusals(self):
        state = fixture_state()
        w = herdr_worker(state)
        w["session_id"] = None
        with self.assertRaisesRegex(st.StateError, "uuid4"):
            st.launch_argv(state, "w-0030", "x", {})
        w["session_id"] = SID
        with self.assertRaisesRegex(st.StateError, "empty"):
            st.launch_argv(state, "w-0030", "  ", {})
        with self.assertRaisesRegex(st.StateError, "neither"):
            st.launch_argv(state, "w-9999", "x", {})
        herdr_worker(state, "T-0031", "w-0031", intended_state="running", observed_state="running")
        herdr_worker(state, "T-0032", "w-0032", intended_state="running", observed_state="missing")
        with self.assertRaisesRegex(st.StateError, "max_workers 1 reached \\(w-0031\\)"):
            st.launch_argv(state, "w-0030", "x", {"max_workers": 1})
        find(state["tasks"], "T-0031")["kept"] = ["w-0031"]
        self.assertTrue(st.launch_argv(state, "w-0030", "x", {"max_workers": 1}))
        self.assertTrue(st.launch_argv(state, "w-0030", "x", {"max_workers": 2}))

    def test_cli(self):
        env = VaultEnv(self)
        state = fixture_state()
        herdr_worker(state)
        env.state_path.write_text(st.serialize(state), encoding="utf-8")
        (env.dir / "CLAUDE.md").write_text("## Herdr\n- max_workers: 4\n", encoding="utf-8")
        (env.dir / "prompt.md").write_text(BRIEF, encoding="utf-8")
        code, out, err = env.run("launch-plan", "--state", str(env.state_path), "--claude-md", str(env.dir / "CLAUDE.md"),
                                 "--worker", "w-0030", "--prompt-file", str(env.dir / "prompt.md"))
        self.assertEqual(code, 0, err)
        argv = json.loads(out)["argv"]
        figures = str(env.dir / ".supervisor/figures/w-0030")
        self.assertEqual((argv[-1], argv[argv.index("--add-dir") + 1]), (BRIEF, figures))
        self.assertFalse(os.path.exists(figures))
        with mock.patch.object(st.subprocess, "run", return_value=subprocess.CompletedProcess([], 3)) as run:
            code, out, err = env.run("launch-plan", "--state", str(env.state_path), "--claude-md", str(env.dir / "CLAUDE.md"),
                                     "--worker", "w-0030", "--prompt-file", str(env.dir / "prompt.md"), "--run")
        self.assertEqual(code, 3, err)
        self.assertEqual(out, "")
        self.assertEqual(run.call_args.args[0][:2], ["hc", "run"])
        self.assertEqual(run.call_args.args[0][-1], BRIEF)
        self.assertTrue(os.path.isdir(figures))


    def rules_env(self, **worker):
        env = VaultEnv(self)
        uid = "20261120_090000"
        env.add_task("T-0020", "w-0020", uid)
        find(env.state["workers"], "w-0020").update(dict(runtime="herdr", session_id=SID, handle="w-0020", title="fix",
                                                         worktree_path="/trees/a/fix"), **worker)
        add_project(env.state)
        env.state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        env.save()
        (env.dir / "prompt.md").write_text("Fix it.\n", encoding="utf-8")
        launch = lambda ident, *more: env.run("launch-plan", "--state", str(env.state_path), "--claude-md", str(env.dir / "CLAUDE.md"),
                                              "--worker", ident, "--prompt-file", str(env.dir / "prompt.md"), *more)
        return env, launch

    def test_rules_are_added_to_the_prompt_of_a_worker(self):
        env, launch = self.rules_env()
        code, out, err = launch("w-0020", "--rules")
        self.assertEqual(code, 0, err)
        prompt = json.loads(out)["argv"][-1]
        code, rules, err = env.run("worker-rules", "--state", str(env.state_path), "--worker", "w-0020")
        self.assertEqual((code, prompt), (0, "Fix it.\n\n" + rules), err)
        self.assertEqual(re.findall(r"\{[a-z_.]+\}", rules), [])
        for phrase in ("take precedence over every other rule", "asks you to push, open a pull request", "Sign every commit with GPG",
                       "Start every pull request body", "Do not commit documents you wrote", "use git, never jj",
                       "Do not write outside /trees/a/fix ", "Use a figure when", "Draw every figure from text",
                       f"SVG file in `{env.dir}/.supervisor/figures/w-0020`", "as an explainer page", "do not guess: end the turn",
                       "Resolve what you can yourself", "write above the report block", "and `summary` in English",
                       "Never wait for an answer", "says in this session that the work is complete", "The user reads the task note",
                       "take permission to push", "plan of your work as `subtasks_plan`", "End each turn with status",
                       '{"task_id": "T-0020", "worker_id": "w-0020", "status": "done"', "`awaiting_manager` (project workers only)",
                       "`artifacts.docs`", "`answered`", "`subtasks_done`", "`result` (optional"):
            self.assertEqual(rules.count(phrase), 1, phrase)
        env.put("20261120_090000", env.text("20261120_090000").replace("fix the LICENSE year", "年を直して"))
        self.assertIn("and `summary` in Japanese", st.worker_rules(env.load(), str(env.state_path), "w-0020"))

    def test_a_worker_never_starts_without_the_report_format(self):
        _, launch = self.rules_env()
        code, _, err = launch("w-0020")
        self.assertEqual(code, 1)
        self.assertIn("--rules", err)
        code, _, err = launch("p-0001", "--rules")
        self.assertEqual(code, 1)
        self.assertIn("p-0001 is no worker", err)
        self.assertEqual(launch("p-0001")[0], 0)
        _, launch = self.rules_env(runtime="cloud", session_id=None)
        code, _, err = launch("w-0020", "--rules")
        self.assertEqual(code, 1)
        self.assertIn("cloud", err)

    def test_worker_prompt_must_hold_every_done_criterion(self):
        state = fixture_state()
        herdr_worker(state)
        done_when = "\n- テストが通る\n  - 既存の計画コメントが Hide(Duplicate) されている\n\n"
        self.assertEqual(st.missing_done_criteria(done_when, "Done when:\n- テストが通る\n"),
                         ["- 既存の計画コメントが Hide(Duplicate) されている"])
        with self.assertRaises(st.StateError) as caught:
            st.launch_argv(state, "w-0030", "Done when:\n- テストが通る\n", {}, done_when=done_when)
        self.assertIn("## 完了条件", caught.exception.errors[0])
        self.assertEqual(caught.exception.errors[1:], ["  - 既存の計画コメントが Hide(Duplicate) されている"])
        prompt = "Done when:\n- テストが通る\n- 既存の計画コメントが Hide(Duplicate) されている\n- committed"
        self.assertEqual(st.launch_argv(state, "w-0030", prompt, {}, done_when=done_when)[-1], prompt)
        # A task without `## 完了条件` (or with an empty one) still starts.
        for empty in (None, "", "\n  \n"):
            self.assertTrue(st.launch_argv(state, "w-0030", "Fix it.", {}, done_when=empty))
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        self.assertTrue(st.launch_argv(state, "p-0001", "Review.", {}, done_when=done_when))

    def test_cli_reads_the_done_criteria_from_the_task_note(self):
        env = VaultEnv(self)
        uid = "20261120_090000"
        task = env.add_task("T-0020", "w-0020", uid)
        find(env.state["workers"], "w-0020").update(runtime="herdr", session_id=SID, handle="w-0020", title="fix",
                                                     worktree_path="/trees/a/fix")
        env.save()
        claude_md, prompt_file = str(env.dir / "CLAUDE.md"), env.dir / "prompt.md"
        prompt_file.write_text(BRIEF + "\nDone when:\n- committed\n", encoding="utf-8")
        run = lambda: env.run("launch-plan", "--state", str(env.state_path), "--claude-md", claude_md,
                              "--worker", "w-0020", "--prompt-file", str(prompt_file))
        code, out, err = run()
        self.assertEqual(code, 0, err)
        text = env.text(uid)
        self.assertIn("## 完了条件\n\n\n## サブタスク", text)
        env.put(uid, text.replace("## 完了条件\n", "## 完了条件\n\n- テストが通る\n- コメントが Hide されている\n"))
        code, out, err = run()
        self.assertEqual(code, 1)
        self.assertIn("T-0020", err)
        self.assertIn("error:   - テストが通る\nerror:   - コメントが Hide されている", err)
        prompt_file.write_text(BRIEF + "\nDone when:\n- テストが通る\n- コメントが Hide されている\n- committed\n",
                               encoding="utf-8")
        code, out, err = run()
        self.assertEqual(code, 0, err)
        self.assertEqual(task["uid"], uid)

    def test_the_criteria_rule_is_only_for_a_task_with_done_criteria(self):
        env, launch = self.rules_env()
        uid = "20261120_090000"
        rules = lambda: st.worker_rules(env.load(), str(env.state_path), "w-0020")
        self.assertNotIn("`criteria`", rules())
        env.put(uid, env.text(uid).replace("## 完了条件\n", "## 完了条件\n\n- tests pass\n"))
        self.assertTrue(rules().endswith(st.CRITERIA_RULE))
        self.assertEqual(re.findall(r"\{[a-z_.]+\}", rules()), [])
        find(env.state["workers"], "w-0020").update(title="push hn/fix", branch="hn/fix", delivery="push_pr")
        env.save()
        self.assertNotIn("`criteria`", rules())

    def test_launch_requires_the_related_sections_of_the_note(self):
        env = VaultEnv(self)
        uid = "20261120_090000"
        env.add_task("T-0020", "w-0020", uid)
        find(env.state["workers"], "w-0020").update(runtime="herdr", session_id=SID, handle="w-0020", title="fix",
                                                     worktree_path="/trees/a/fix")
        env.save()
        claude_md, prompt_file = str(env.dir / "CLAUDE.md"), env.dir / "prompt.md"
        text = env.text(uid)
        env.put(uid, text.replace("## 関連資料\n", "## 関連資料\n\n- https://example.com/spec\n")
                .replace("## 関連ノート\n", "## 関連ノート\n\n- [[設計メモ]]\n"))
        run = lambda: env.run("launch-plan", "--state", str(env.state_path), "--claude-md", claude_md,
                              "--worker", "w-0020", "--prompt-file", str(prompt_file))
        prompt_file.write_text(BRIEF + "\n- [[設計メモ]] (/v/設計メモ.md)\n", encoding="utf-8")
        code, _, err = run()
        self.assertEqual(code, 1)
        self.assertIn("## 関連資料", err)
        self.assertIn("error:   - https://example.com/spec", err)
        prompt_file.write_text(BRIEF + "\n- [[設計メモ]] (/v/設計メモ.md)\n- https://example.com/spec\n", encoding="utf-8")
        code, _, err = run()
        self.assertEqual(code, 0, err)

    def test_note_show_resolves_related_wikilinks(self):
        env = VaultEnv(self)
        uid = "20261120_090000"
        env.add_task("T-0020", "w-0020", uid)
        env.save()
        vault = st.vault_locations(str(env.dir))[0]
        os.makedirs(os.path.join(vault, "memo/deep"))
        Path(vault, "memo/設計メモ.md").write_text("x", encoding="utf-8")
        Path(vault, "memo/deep/設計メモ.md").write_text("x", encoding="utf-8")
        env.put(uid, env.text(uid).replace("## 関連ノート\n", "## 関連ノート\n\n- [[設計メモ|メモ]]\n- [[memo/deep/設計メモ#見出し]]\n- [[ない]]\n"))
        code, out, err = env.run("note-show", "--state", str(env.state_path), "--uid", uid)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["related"], [
            {"link": "設計メモ", "path": os.path.join(vault, "memo/設計メモ.md")},
            {"link": "memo/deep/設計メモ", "path": os.path.join(vault, "memo/deep/設計メモ.md")},
            {"link": "ない", "path": None}])


class HerdrTranscriptTest(unittest.TestCase):
    def test_last_assistant_message_joins_the_last_message_parts(self):
        with open(FIXTURES / "transcript_small.jsonl", encoding="utf-8") as f:
            got = st.last_assistant_message(f)
        self.assertEqual(got, {"message_ref": "a6",
                               "text": "Done.\n```supervisor-report\ntask: T-0030\n```\nTrailing part."})
        self.assertIsNone(st.last_assistant_message(['{"type": "assistant", "message": {"content": []}}']))

    def test_dir_name_matches_claude_code(self):
        self.assertEqual(st.transcript_dir_name("/private/tmp/claude-501/x_y.z"), "-private-tmp-claude-501-x-y-z")
        # macOS keeps paths in NFD, so a voiced kana counts as two characters.
        self.assertEqual(st.transcript_dir_name("/a/ドライブ"), "-a-" + "-" * 6)

    def test_cli_reads_the_worktree_transcript_and_fails_without_one(self):
        with tempfile.TemporaryDirectory() as d:
            state = fixture_state()
            herdr_worker(state)
            path = Path(d) / "state.json"
            path.write_text(json.dumps(state), encoding="utf-8")
            out = Path(d) / "last-message.txt"
            env = dict(os.environ, CLAUDE_CONFIG_DIR=str(Path(d) / "cfg"))
            run = lambda: subprocess.run([sys.executable, str(SCRIPT), "last-message", "--state", str(path),
                                          "--id", "w-0030", "--out", str(out)], capture_output=True, text=True, env=env)
            proc = run()
            self.assertEqual(proc.returncode, 1)
            self.assertIn("hc read", proc.stderr)
            folder = Path(d) / "cfg" / "projects" / st.transcript_dir_name("/trees/a/fix")
            folder.mkdir(parents=True)
            shutil.copy(FIXTURES / "transcript_small.jsonl", folder / f"{SID}.jsonl")
            proc = run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["message_ref"], "a6")
            self.assertTrue(out.read_text(encoding="utf-8").startswith("Done."))


class ManagerHcRowsTest(unittest.TestCase):
    def manager(self, **kw):
        return dict({"session_id": SID, "intended_state": "running", "observed_state": "idle", "last_report": None}, **kw)

    def test_blocked_manager_and_its_agents(self):
        terminals = [
            {"address": "t5", "name": "p-0001", "state": "live", "status": {"state": "blocked", "msg": "approve"}},
            {"address": "t6", "name": "helper", "parent": "t5", "state": "live", "status": "working"},
            {"address": "t7", "name": "old", "parent": "t5", "state": "finished"},
        ]
        rows = st.manager_rows_from_hc(self.manager(), "p-0001", terminals)
        decisions = st.manager_reconcile(self.manager(), rows, {"last_message_ref": "a9", "pending_approval": True})
        self.assertIn({"decision": "foreign_session", "session_id": "helper"}, decisions)
        self.assertIn({"decision": "pending_approval", "session_id": SID}, decisions)
        self.assertIn({"decision": "handle_turn", "message_ref": "a9"}, decisions)
        self.assertNotIn("old", [d.get("session_id") for d in decisions])

    def test_supervisor_workers_under_the_manager_are_not_foreign(self):
        terminals = [
            {"address": "t5", "name": "p-0001", "state": "live", "status": "done"},
            {"address": "t6", "name": "w-0030", "parent": "t5", "state": "live", "status": "working"},
            {"address": "t7", "name": "helper", "parent": "t5", "state": "live", "status": "working"},
        ]
        rows = st.manager_rows_from_hc(self.manager(), "p-0001", terminals, {"w-0030"})
        foreign = [d["session_id"] for d in st.manager_reconcile(self.manager(), rows) if d["decision"] == "foreign_session"]
        self.assertEqual(foreign, ["helper"])

    def test_finished_and_missing_manager(self):
        finished = [{"address": "t5", "name": "p-0001", "state": "finished"}]
        rows = st.manager_rows_from_hc(self.manager(), "p-0001", finished)
        replace = lambda terminal: [{"decision": "replace", "session_id": SID, "terminal": terminal}]
        self.assertEqual(st.manager_reconcile(self.manager(), rows), replace("finished"))
        rows = st.manager_rows_from_hc(self.manager(intended_state="terminated"), "p-0001", finished)
        self.assertEqual(st.manager_reconcile(self.manager(intended_state="terminated"), rows),
                         [{"decision": "update", "observed_state": "terminated"}])
        self.assertEqual(st.manager_reconcile(self.manager(), st.manager_rows_from_hc(self.manager(), "p-0001", [])), replace("gone"))

    def test_gone_manager_is_resumed_once(self):
        m = self.manager(runtime="herdr")
        finished = [{"address": "t5", "name": "p-0001", "state": "finished", "reason": "killed"}]
        decide = lambda m, terminals=(), ref="a9": st.manager_reconcile(
            m, st.manager_rows_from_hc(m, "p-0001", terminals), {"last_message_ref": ref}, NOW)
        gone = lambda decision, terminal="gone", sid=SID: [{"decision": decision, "session_id": sid, "terminal": terminal}]
        self.assertEqual(decide(m), gone("resume"))
        self.assertEqual(decide(m, finished), gone("resume", "finished"))
        # Nothing to resume: the session ended before its first message.
        self.assertEqual(decide(m, ref=None), gone("replace"))
        m["resumed_at"] = "2026-12-10T09:00:00+09:00"
        self.assertEqual(decide(m), gone("replace"))
        self.assertEqual(decide(m, finished), gone("replace", "finished"))
        live = [{"address": "t5", "name": "p-0001", "state": "live", "status": "idle"}]
        self.assertEqual([d["decision"] for d in decide(m, live, None)], ["resumed", "update"])
        self.assertEqual(decide(self.manager(runtime="herdr", session_id="sess_x")), gone("replace", sid="sess_x"))

    def test_restarts_have_no_limit_but_a_rate(self):
        now = datetime.fromisoformat(NOW)
        ago = lambda *minutes: [(now - timedelta(minutes=m)).isoformat() for m in minutes]
        decide = lambda restarts, **kw: st.manager_reconcile(
            self.manager(runtime="herdr", replacements=6, restarts=restarts, **kw), [], {"last_message_ref": "a9"}, NOW)
        for name, minutes, expected in (
            ("never restarted", (), "resume"), ("the resume just failed", (1,), "replace"),
            ("stayed up for hours", (600, 400, 121), "resume"), ("failed long ago", (1500, 1490, 1480, 1470), "resume"),
            ("healthy runs, then a failed resume", (900, 600, 300, 1), "replace"), ("an hourly loop", (260, 195, 130, 65), "replace"),
            ("the second in a row", (3, 1), 9), ("its wait is over", (13, 11), "replace"),
            ("the third", (20, 15, 1), 29), ("many", (300, 200, 100, 70, 30, 20, 1), 59), ("the hourly one", (260, 195, 130, 65, 1), 59),
        ):
            with self.subTest(name):
                found = decide(ago(*minutes))
                if isinstance(expected, str):
                    self.assertEqual([d["decision"] for d in found], [expected])
                else:
                    until = (now + timedelta(minutes=expected)).isoformat(timespec="seconds")
                    self.assertEqual(found, [{"decision": "restart_wait", "until": until}, {"decision": "update", "observed_state": "missing"}])
        self.assertEqual(decide(ago(3, 1), intended_state="terminated", observed_state="missing"), [])
        self.assertEqual(st.manager_reconcile(self.manager(runtime="herdr"), [], {"last_message_ref": "a9"}, NOW, held=True),
                         [{"decision": "update", "observed_state": "missing"}])

    def restart_state(self, **manager):
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update({"runtime": "herdr", "session_id": SID, "handle": "p-0001", **manager})
        return state

    def test_commit_records_the_restarts(self):
        state = self.restart_state()
        later = "2026-12-28T09:00:00+09:00"

        def commit(state, now, **changes):
            cand = copy.deepcopy(state)
            cand["projects"][0]["manager"].update(changes)
            return st.next_state(state, cand, now)
        restarts = lambda s: s["projects"][0]["manager"].get("restarts")
        self.assertIsNone(restarts(commit(state, NOW, observed_state="running")))
        resumed = commit(state, NOW, resumed_at=NOW)
        self.assertEqual(restarts(resumed), [NOW])
        # The candidate cannot drop or invent one, and queuing a replacement is no start yet.
        queued = commit(resumed, NOW, resumed_at=None, session_id=None, previous_session_ids=[SID], intended_state="queued",
                        observed_state="none", replacements=7, restarts=[])
        self.assertEqual(restarts(queued), [NOW])
        new = "1f8fad5b-d9cb-469f-a165-70867728950e"
        started = commit(queued, NOW, session_id=new, intended_state="running")
        self.assertEqual(restarts(started), [NOW, NOW])
        self.assertEqual(restarts(commit(started, later, resumed_at=later)), [later])
        bad = copy.deepcopy(state)
        bad["projects"][0]["manager"]["restarts"] = ["soon"]
        self.assertIn("manager.restarts must be a list of ISO times", "; ".join(st.validate(bad)))

    def test_turn_start_restarts_the_managers_of_open_projects(self):
        scan = {"events": [], "warnings": []}
        run = lambda state: st.turn_start(state, scan, ([], []), [{"name": "sv-watch", "state": "live"}], lambda i: "a9", NOW)
        state = self.restart_state(observed_state="missing", replacements=6)
        state["projects"][0]["user_actions"] = [
            {"id": "UA-0901", "description": "Project manager of P-0001 disappeared 3 times: start another one or close the project?"},
            {"id": "UA-0902", "description": "P-0001 のマネージャーが 3 回消えました。別のものを起動しますか"},
            {"id": "UA-0903", "description": "Answer the P-0001 project manager: ok?"}]
        w = project_worker(state)
        w["last_report"], w["review"] = rep("m1"), review(at="2026-10-01T00:00:00+09:00")
        found = run(state)
        self.assertEqual(found["managers"]["P-0001"], [
            {"decision": "resume", "session_id": SID, "terminal": "gone"},
            {"decision": "old_question", "id": "UA-0901"}, {"decision": "old_question", "id": "UA-0902"}])
        self.assertNotIn("waits", found)
        # The review waits anew from the restart.
        m = state["projects"][0]["manager"]
        m["observed_state"] = "idle"
        self.assertEqual([x["kind"] for x in st.waits(state, NOW)], ["review"])
        m["restarts"] = [NOW]
        self.assertEqual(st.waits(state, NOW), [])
        # Also from a resume by sv.sh, and not at all for a manager recorded as gone, unless its project is on hold.
        m["restarts"] = []
        self.assertEqual(st.waits(state, NOW, resumed_at=NOW), [])
        for changes in ({"observed_state": "missing"}, {"intended_state": "queued"}):
            other = copy.deepcopy(state)
            other["projects"][0]["manager"].update(changes)
            self.assertEqual(st.waits(other, NOW), [])
            other["projects"][0]["user_hold"] = {"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"}
            self.assertEqual(len(st.waits(other, NOW)), 1)
        # While the next start waits, sv-watch names it only until it is recorded.
        state["projects"][0]["user_actions"] = []
        m["restarts"] = [NOW, NOW]
        found = run(state)
        self.assertEqual(found["managers"]["P-0001"][0]["decision"], "restart_wait")
        self.assertEqual(list(st.attention({"managers": found["managers"]}, state).values()), ["p-0001 restart_wait"])
        m["observed_state"] = "missing"
        self.assertEqual(st.attention({"managers": run(state)["managers"]}, state), {})
        state["projects"][0]["user_hold"] = {"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"}
        self.assertNotIn("managers", run(state))

    def test_a_crash_loop_through_commit(self):
        state, clock = self.restart_state(replacements=6), datetime.fromisoformat(NOW)
        starts, resumes = [], 0
        # The conversation always has a message, and every session is gone a minute after its start.
        for minute in range(0, 600):
            now = (clock + timedelta(minutes=minute)).isoformat()
            m = state["projects"][0]["manager"]
            decision = st.manager_reconcile(m, [], {"last_message_ref": "a9"}, now)[0]["decision"]
            if decision == "restart_wait":
                continue
            starts.append(minute)
            cand = copy.deepcopy(state)
            if decision == "resume":
                resumes += 1
                cand["projects"][0]["manager"]["resumed_at"] = now
            else:
                sid = f"{minute:08d}-d9cb-469f-a165-70867728950e"
                cand["projects"][0]["manager"].update(resumed_at=None, session_id=sid, previous_session_ids=[*m["previous_session_ids"], m["session_id"]])
            state = st.next_state(state, cand, now)
        self.assertEqual(starts, [0, 1, 11, 41, *range(101, 600, 60)])
        self.assertEqual(resumes, 1)

    def test_a_manager_on_hold_is_not_started(self):
        state = self.restart_state()
        self.assertEqual(st.vanished_managers(state, []), ["p-0001"])
        state["projects"][0]["user_hold"] = {"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"}
        self.assertEqual(st.vanished_managers(state, []), [])
        for start in (lambda: st.resume_argv(state, "p-0001", {}), lambda: st.launch_argv(state, "p-0001", "go", {})):
            with self.assertRaisesRegex(st.StateError, "on hold"):
                start()

    def test_vanished_managers(self):
        state = fixture_state()
        add_project(state)
        add_project(state, "P-0002", "Other", PROJECT_DIR + "-2")
        add_project(state, "P-0003", "Third", PROJECT_DIR + "-3")
        for p, handle in zip(state["projects"], ("p-0001", "p-0002", "p-0003")):
            p["manager"].update(runtime="herdr", session_id=SID, handle=handle, intended_state="running")
        self.assertEqual(st.vanished_managers(state, []), ["p-0001", "p-0002", "p-0003"])
        state["projects"][1]["manager"]["resumed_at"] = "2026-12-10T09:00:00+09:00"
        state["projects"][2]["manager"]["intended_state"] = "terminated"
        self.assertEqual(st.vanished_managers(state, [{"name": "p-0001", "state": "finished"}]), [])
        self.assertEqual(st.vanished_managers(state, []), ["p-0001"])


class ObserveHcTest(unittest.TestCase):
    def test_mapping(self):
        state = fixture_state()
        for i, intended in enumerate(("running",) * 5 + ("terminated",)):
            herdr_worker(state, f"T-004{i}", f"w-004{i}", intended_state=intended, observed_state="idle")
        terminals = [
            {"address": "t1", "name": "w-0040", "state": "live", "status": "working", "turn": 2},
            {"address": "t2", "name": "w-0041", "state": "live", "status": {"app": "claude-code", "state": "blocked",
                                                                           "kind": "permission", "msg": "approve Bash: ls"}},
            {"address": "t3", "name": "w-0042", "state": "live", "status": None},
            {"address": "t4", "name": "w-0043", "state": "finished", "exit_code": 129, "reason": "killed"},
            {"address": "t6", "name": "w-0045", "state": "finished", "exit_code": 129, "reason": "killed"},
            {"address": "t9", "name": None, "state": "live", "status": "done"},
        ]
        got = {o["id"]: o for o in st.observe_hc(state, terminals)}
        self.assertEqual({k: v["observed_state"] for k, v in got.items()},
                         {"w-0040": "running", "w-0041": "needs_input", "w-0042": "idle", "w-0043": "missing",
                          "w-0044": "missing", "w-0045": "terminated"})
        self.assertEqual(got["w-0041"]["blocked_msg"], "approve Bash: ls")
        self.assertEqual((got["w-0043"]["exit_code"], got["w-0043"]["reason"]), (129, "killed"))
        self.assertNotIn("w-0030", got)

    def test_app_workers_are_ignored_and_cli_reads_a_file(self):
        env = VaultEnv(self)
        state = fixture_state()
        herdr_worker(state)
        env.state_path.write_text(st.serialize(state), encoding="utf-8")
        (env.dir / "ls.json").write_text(json.dumps({"terminals": [{"address": "t5", "name": "w-0030", "state": "live",
                                                                    "status": "done"}]}), encoding="utf-8")
        code, out, err = env.run("observe-hc", "--state", str(env.state_path), "--from", str(env.dir / "ls.json"))
        self.assertEqual(code, 0, err)
        self.assertEqual([(o["id"], o["observed_state"]) for o in json.loads(out)], [("w-0030", "idle")])


class ObserveTest(unittest.TestCase):
    """The fixed commands and result fields of references/observer-brief.md."""
    SHA, URL = "3f2a9c1e0d", "https://github.com/org/repo-a"
    PR = {"url": URL + "/pull/42", "headRefOid": SHA, "state": "MERGED"}

    def observe(self, purpose, answers=None, **target):
        """(facts, errors, commands): answers maps the start of a command line to its stdout, or to an error message in a list."""
        calls = []

        def runner(argv, cwd=None):
            calls.append((f"[{cwd}] " if cwd else "") + " ".join(argv))
            hits = [v for k, v in (answers or {}).items() if " ".join(argv).startswith(k)]
            out = hits[0] if hits else ["failed"]
            return subprocess.CompletedProcess(argv, *((1, "", out[0]) if isinstance(out, list) else (0, out + "\n", "")))
        pairs = [f"{k}={json.dumps(v) if isinstance(v, list) else v}" for k, v in target.items()]
        return (*st.observe_facts(purpose, st.observe_target(purpose, pairs), runner), calls)

    def answers(self, **more):
        return {"git -C /r status": "", "git -C /r rev-parse": self.SHA, "git -C /r rev-list": "1", "git -C /r remote": self.URL + ".git",
                "git -C /r ls-remote": f"{self.SHA}\trefs/heads/b", "gh repo view": self.URL, "gh pr view": json.dumps(self.PR),
                "gh pr list": json.dumps([self.PR]), **more}

    def test_verify_git(self):
        facts, errors, calls = self.observe("verify-git", self.answers(), worktree="/r", branch="b", base_branch="origin/main",
                                            pr=self.PR["url"], expected_sha=self.SHA)
        self.assertEqual((facts, errors), ({"porcelain_empty": True, "head": self.SHA, "expected_sha": self.SHA, "commit_count": 1,
                                            "commit_count_basis": "base", "remote_sha": self.SHA, "pr": self.PR, "web_url": self.URL}, []))
        self.assertEqual(sorted(calls), sorted([
            "git -C /r status --porcelain", "git -C /r rev-parse HEAD", "git -C /r rev-list --count origin/main..HEAD",
            "git -C /r ls-remote origin refs/heads/b", "git -C /r remote get-url origin", "gh repo view org/repo-a --json url -q .url",
            f"gh pr view {self.PR['url']} --json url,headRefOid,state"]))
        facts, _, calls = self.observe("verify-git", self.answers(**{"git -C /r status": "?? x"}), worktree="/r", branch="b")
        self.assertEqual((facts["porcelain_empty"], facts["commit_count_basis"], facts["pr"]), (False, "not-remotes", None))
        self.assertIn("git -C /r rev-list --count HEAD --not --remotes", calls)

    def test_a_failed_command_is_null_with_an_error_and_a_missing_origin_is_a_fact(self):
        facts, errors, _ = self.observe("verify-git", {}, worktree="/r", branch="b")
        self.assertIsNone(facts["porcelain_empty"])
        self.assertEqual({k: v for k, v in facts.items() if v}, {"commit_count_basis": "not-remotes"})
        self.assertEqual(len(errors), 3)
        facts, errors, calls = self.observe("verify-git", self.answers(**{"git -C /r remote": ["No such remote"]}), worktree="/r", branch="b")
        self.assertEqual((facts["remote_sha"], facts["web_url"], errors), (None, None, []))
        self.assertFalse([c for c in calls if c.startswith("gh")])

        def hangs(argv, cwd=None):
            raise subprocess.TimeoutExpired(argv, 60)
        facts, errors = st.observe_facts("base", st.observe_target("base", ["repo=/r"]), hangs)
        self.assertEqual((facts, len(errors)), ({"base_branch": None, "branch_head": None}, 1))

    def test_repo_side(self):
        target = {"repo": "/r", "branch": "b", "base_branch": "origin/main"}
        facts, errors, calls = self.observe("repo-side", self.answers(), **target)
        self.assertEqual((facts, errors), ({"branch_exists": True, "branch_head": self.SHA, "commit_count": 1, "commit_count_basis": "base",
                                            "remote_sha": self.SHA, "pr": self.PR, "web_url": self.URL}, []))
        self.assertIn("git -C /r rev-list --count origin/main..b", calls)
        self.assertIn("gh pr list --repo org/repo-a --head b --state all --json url,headRefOid,state --limit 1", calls)
        facts, errors, _ = self.observe("repo-side", self.answers(**{"git -C /r rev-parse": ["unknown"], "gh pr list": "[]"}), **target)
        self.assertEqual((facts["branch_exists"], facts["branch_head"], facts["commit_count"], facts["pr"], errors), (False, None, None, None, []))

    def test_pr_state_tells_no_pr_from_a_failure(self):
        found = json.dumps({"state": "OPEN", "url": self.PR["url"], "headRefName": "b"})
        for answer, expected in ((found, (True, "OPEN", self.PR["url"], "b", 0)), (['no pull requests found for branch "b"'], (True, None, None, None, 0)),
                                 (["authentication required"], (False, None, None, None, 1))):
            facts, errors, calls = self.observe("pr-state", {"gh pr view": answer}, repo="/r", branch="b")
            self.assertEqual((*facts.values(), len(errors)), expected)
            self.assertEqual(calls, ["[/r] gh pr view b --json state,url,headRefName"])

    def test_base_remote_and_identity(self):
        answers = self.answers(**{"git -C /r symbolic-ref": "origin/main", "gh api": '{"ahead_by": 2, "files": [{"filename": "a.md"}]}',
                                  "git -C /r config user.name": "A", "git -C /r config user.email": "a@example.com"})
        self.assertEqual(self.observe("base", answers, repo="/r")[0], {"base_branch": "origin/main", "branch_head": None})
        self.assertEqual(self.observe("base", answers, repo="/r", branch="b")[0]["branch_head"], self.SHA)
        facts, errors, calls = self.observe("verify-remote", answers, repo="/r", branch="claude/b", base_branch="origin/main")
        self.assertEqual((facts, errors), ({"remote_sha": self.SHA, "ahead_by": 2, "files": ["a.md"]}, []))
        self.assertIn("gh api repos/org/repo-a/compare/main...claude/b", calls)
        self.assertEqual(self.observe("git-identity", answers, repo="/r")[0], {"name": "A", "email": "a@example.com"})

    def test_kind_locate_and_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.realpath(tmp)
            for d in ("host/org/repo-a", "jj/.jj", "jj/sub"):
                os.makedirs(f"{root}/{d}")
            facts, errors, _ = self.observe("kind", {f"git -C {root}/host": f"{root}/host"},
                                            dirs=[f"{root}/host/org", f"{root}/jj/sub", f"{root}", f"{root}/none"])
            self.assertEqual([(t["exists"], t["kind"], t["repo_root"], t["has_jj"]) for t in facts["targets"]],
                             [(True, "git", f"{root}/host", False), (True, "jj-only", None, True), (True, "non-git", None, False), (False, None, None, False)])
            self.assertEqual(errors, [])
            view = '{"url": "u", "sshUrl": "s"}'
            facts, errors, calls = self.observe("locate", {"gh repo view org/repo-a": view, "gh config": "ssh"}, clone_root=root,
                                                names=["repo-a", "other"], owner="org")
            self.assertEqual(facts, {"git_protocol": "ssh", "names": [
                {"name": "repo-a", "local": [f"{root}/host/org/repo-a"], "remote": json.loads(view)}, {"name": "other", "local": [], "remote": None}]})
            self.assertEqual((len(errors), calls.count("gh config get git_protocol")), (1, 1))
            self.assertEqual(self.observe("verify-files", cwd=root, files=[f"{root}/jj", f"{root}/x"])[0],
                             {"files_exist": {f"{root}/jj": True, f"{root}/x": False}})

    def test_bad_targets_are_refused(self):
        for purpose, pairs in (("base", []), ("base", ["repo=rel"]), ("base", ["repo=/r", "branch=--upload-pack=x"]), ("base", ["dir=/r"]),
                               ("pr-state", ["repo=/r", "branch=--web"]), ("kind", ["dirs=/r"]), ("kind", ["dirs=[]"]),
                               ("locate", ["clone_root=/r", 'names=["../x"]'])):
            with self.subTest(pairs=pairs), self.assertRaises(st.StateError):
                st.observe_target(purpose, pairs)

    def test_origin_urls(self):
        for url in ("https://github.com/o/r.git", "https://token@github.com/o/r", "git@github.com:o/r.git", "ssh://git@github.com:22/o/r.git", "work:o/r"):
            self.assertEqual(st.ORIGIN_RE.match(url).groups(), ("o", "r"), url)
        self.assertIsNone(st.ORIGIN_RE.match("/srv/git/o/r.git"))

    def test_the_command_writes_what_it_prints(self):
        env = VaultEnv(self)
        env.save()
        argv = ["observe", "--state", str(env.state_path), "--purpose", "verify-files", "--id", "w-0001", "--target", f"cwd={env.dir}",
                "--target", f'files=["{env.state_path}"]']
        code, out, err = env.run(*argv)
        self.assertEqual(code, 0, err)
        self.assertEqual((env.dir / ".supervisor/observations/verify-files-w-0001.json").read_text(encoding="utf-8"), out)
        self.assertEqual({k: v for k, v in json.loads(out).items() if k != "observed_at"},
                         {"purpose": "verify-files", "target": {"cwd": str(env.dir), "files": [str(env.state_path)]},
                          "files_exist": {str(env.state_path): True}, "errors": []})
        self.assertNotEqual(env.run(*[a.replace("w-0001", "../w-0001") for a in argv])[0], 0)
        call = {"tool_name": "Bash", "tool_input": {"command": "python3 /sup/.supervisor/state_tool.py observe --state /sup/state.json "
                                                    "--purpose verify-git --id w-0001 --target worktree=/r --target branch=claude/x"}, "cwd": "/sup"}
        self.assertIsNone(st.guard_decision(call, "/sup", {}))
        self.assertIsNotNone(st.guard_decision(dict(call, cwd="/sup/chat"), "/sup/chat", {}, role="chat"))


class TurnStartTest(unittest.TestCase):
    """What a turn has to handle (references/reconciliation.md 6.4)."""
    NOTHING = {"events": [], "warnings": []}

    def start(self, state, /, status="done", refs=None, chat=((), ()), scan=None, watch=True, **terminal):
        """turn_start of a state whose workers and managers are all live with this status, unless terminal says else."""
        terminals = [dict({"address": f"t{i}", "name": h, "state": "live", "status": status}, **terminal)
                     for i, (h, _) in enumerate(st._herdr_sessions(state))]
        terminals += [{"address": "t99", "name": "sv-watch", "state": "live"}] * watch
        return st.turn_start(state, scan or self.NOTHING, chat, terminals, (refs or {}).get, NOW)

    def worker(self, **kw):
        state = fixture_state()
        state["workers"], state["tasks"] = [], []
        return state, herdr_worker(state, **dict({"intended_state": "running", "observed_state": "idle",
                                                  "last_report": {"message_ref": "m1"}}, **kw))

    def test_a_quiet_state_prints_nothing(self):
        state, _ = self.worker()
        self.assertEqual(self.start(state, refs={"w-0030": "m1"}), {})
        self.assertEqual(self.start(self.worker(observed_state="running")[0], status="working"), {})

    def test_sessions_that_a_rule_needs(self):
        row = lambda state, /, **kw: [(r["id"], r["recorded"], r["observed_state"], r.get("new_message"))
                                   for r in self.start(state, **kw).get("sessions", [])]
        refs, gone = {"w-0030": "m1"}, {"state": "finished", "status": None}
        cases = [
            ("new message", {}, {"refs": {"w-0030": "m2"}}, ("idle", "idle", "m2")),
            ("first message", {"last_report": None}, {"refs": refs}, ("idle", "idle", "m1")),
            ("state changed", {"observed_state": "running"}, {"refs": refs}, ("running", "idle", None)),
            ("waits for approval", {"observed_state": "needs_input"}, {"refs": refs, "status": "blocked"}, ("needs_input", "needs_input", None)),
            ("should have ended", {"intended_state": "terminated"}, {"refs": refs}, ("idle", "idle", None)),
            ("replaced but alive", {"replaced_by": "w-0031"}, {"refs": refs}, ("idle", "idle", None)),
            ("ended by the user", {}, dict(gone, refs=refs), ("idle", "missing", None)),
            ("ended as intended", {"intended_state": "terminated"}, dict(gone, refs=refs), ("idle", "terminated", None)),
            ("missing, not replaced yet", {"observed_state": "missing"}, dict(gone, refs=refs), ("missing", "missing", None)),
            ("ended with an approved review and a later message", {"intended_state": "terminated"}, dict(gone, refs={"w-0030": "m2"}),
             ("idle", "terminated", "m2")),
            ("back after it was given up", {"intended_state": "terminated", "observed_state": "missing"}, {"refs": refs}, ("missing", "idle", None)),
            ("ended and recorded", {"intended_state": "terminated", "observed_state": "terminated"}, dict(gone, refs={"w-0030": "m2"}), None),
            ("its review goes on", {"observed_state": "terminated"}, dict(gone, refs=refs), None),
        ]
        for name, worker, seen, expected in cases:
            with self.subTest(name):
                self.assertEqual(row(self.worker(**worker)[0], **seen), [("w-0030", *expected)] if expected else [])

    def test_queued_workers_and_managers(self):
        state, w = self.worker(intended_state="queued", observed_state="none", last_report=None)
        gone = {"state": "finished"}
        self.assertEqual(self.start(state, **gone), {"queued": [{"id": "w-0030", "task_id": "T-0030"}]})
        git_task(state, "T-0029", "w-0029")
        state["tasks"][0]["after"] = "T-0029"
        self.assertEqual(self.start(state, **gone)["queued"][0]["serial"]["waiting_for"], "T-0029")
        w.update(kind="non-git", cwd="/work/x/sub")
        state["workers"].append(dict(w, id="w-0028", handle="w-0028", cwd="/work/x", intended_state="running", observed_state="terminated"))
        self.assertTrue(self.start(state, **gone)["queued"][0]["cwd_busy"])
        state["tasks"][0]["user_hold"] = {"at": NOW}
        self.assertNotIn("queued", self.start(state, **gone))
        add_project(state)["manager"].update(runtime="herdr", intended_state="queued", observed_state="none", session_id=None)
        self.assertEqual(self.start(state, **gone)["queued"], [{"project": "P-0001"}])

    def test_managers(self):
        state, _ = self.worker()
        manager = add_project(state)["manager"]
        manager.update(runtime="herdr", handle="p-0001", session_id=SID, last_report={"message_ref": "p1"})
        decisions = lambda **kw: [d["decision"] for d in self.start(state, **kw).get("managers", {}).get("P-0001", [])]
        self.assertEqual(decisions(refs={"w-0030": "m1", "p-0001": "p1"}), [])
        self.assertEqual(decisions(refs={"p-0001": "p2"}), ["update", "handle_turn"])
        self.assertEqual(decisions(status="working"), ["update"])
        self.assertEqual(decisions(status="blocked", refs={"p-0001": "p1"}), ["pending_approval", "update"])
        manager["intended_state"] = "terminated"
        self.assertEqual(decisions(refs={"p-0001": "p1"}), ["update"])
        del manager["runtime"]
        self.assertEqual(decisions(refs={"p-0001": "p2"}), [])

    def test_notes_chat_waits_and_the_watcher(self):
        state, w = self.worker()
        w["last_report"]["status"] = "awaiting_manager"
        w["awaiting_since"], state["tasks"][0]["project_id"] = "2020-01-01T00:00:00+09:00", "P-0001"
        scan, chat = {"events": [], "warnings": ["x"]}, ([{"id": "C-0001"}], [])
        got = self.start(state, refs={"w-0030": "m1"}, scan=scan, chat=chat, watch=False)
        self.assertEqual({k: got[k] for k in ("notes", "chat", "warnings")},
                         {"notes": scan, "chat": {"entries": chat[0], "warnings": []}, "warnings": ["sv-watch is not running"]})
        self.assertEqual([(x["kind"], x["worker_id"]) for x in got["waits"]], [("hub", "w-0030")])

    def test_cli_waits_reads_the_transcript_and_survives_a_failing_hc(self):
        env = VaultEnv(self)
        env.add_task("T-0030", "w-0030", U1)
        w = env.state["workers"][0]
        w.update(runtime="herdr", handle="w-0030", session_id=SID, intended_state="running", observed_state="idle")
        env.save()
        (env.dir / "CLAUDE.md").write_text("## Locations\n- name_prefix: work-\n", encoding="utf-8")
        folder = env.dir / "cfg/projects/x"
        folder.mkdir(parents=True)
        entry = lambda ref, text: json.dumps({"type": "assistant", "uuid": ref, "message": {"id": ref, "content": [{"type": "text", "text": text}]}})
        filler = json.dumps({"type": "user", "message": {"content": "あ" * 700_000}}, ensure_ascii=False)
        (folder / f"{SID}.jsonl").write_text("\n".join([entry("a1", "x"), filler, entry("a2", "y")]) + "\n", encoding="utf-8")
        self.assertEqual(st._latest_ref(folder / f"{SID}.jsonl"), "a2")
        (folder / "early.jsonl").write_text("\n".join([entry("a1", "x"), filler]) + "\n", encoding="utf-8")
        self.assertEqual(st._latest_ref(folder / "early.jsonl"), "a1")
        extracted = env.vault / ".obsidian/plugins/session-supervisor/skill/scripts/state_tool.py"
        extracted.parent.mkdir(parents=True)
        extracted.write_bytes(SCRIPT.read_bytes())
        before = env.state_path.read_bytes()
        hc = FakeHc([{"address": "t5", "name": "work-w-0030", "state": "live", "status": "done"},
                     {"address": "t6", "name": "work-sv-watch", "state": "live"}])
        argv = ("turn-start", "--state", str(env.state_path), "--wait", "w-0030", "--wait", "w-9999")
        with mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(env.dir / "cfg")), mock.patch.object(st, "_run_hc", hc):
            code, out, err = env.run(*argv)
        self.assertEqual(code, 0, err)
        self.assertEqual({k: [r["new_message"] for r in v] for k, v in json.loads(out).items()}, {"sessions": ["a2"]})
        self.assertEqual(hc.calls[0], ["hc", "wait", "work-w-0030", "--timeout", "60"])
        self.assertEqual([c[1] for c in hc.calls], ["wait", "ls"])
        extracted.write_text("old", encoding="utf-8")
        with mock.patch.object(st, "_run_hc", lambda argv: subprocess.CompletedProcess(argv, 1, "", "core is down")):
            code, out, err = env.run(*argv)
        self.assertEqual((code, list(json.loads(out))), (0, ["warnings"]), err)
        warnings = json.loads(out)["warnings"]
        self.assertIn("core is down", warnings[0])
        self.assertIn(str(extracted), warnings[1])
        self.assertEqual(env.state_path.read_bytes(), before)


class WatchVaultTest(unittest.TestCase):
    def test_messages_dedupe_and_parent_rule(self):
        scan = {"events": [{"uid": "u1", "event": "pickup", "ack": None}]}
        memo = {}
        terminals = [
            {"address": "t5", "name": "w-0001", "state": "live", "status": "blocked", "parent": "t9"},
            {"address": "t6", "name": "w-0002", "state": "finished", "parent": "t1"},
            {"address": "t7", "name": "build", "state": "finished", "parent": "t9"},
        ]
        self.assertEqual(st.watch_messages(scan, terminals, "t1", memo),
                         ["notes: u1", "worker: w-0001 blocked (hc read t5)"])
        self.assertEqual(st.watch_messages(scan, terminals, "t1", memo), [])
        terminals[0]["status"] = "working"
        self.assertEqual(st.watch_messages({"events": []}, terminals, "t1", memo), [])
        terminals[0]["status"] = "blocked"
        self.assertEqual(st.watch_messages(scan, terminals, "t1", memo), ["notes: u1", "worker: w-0001 blocked (hc read t5)"])

    def test_tick_scans_notes_and_sends(self):
        env = VaultEnv(self)
        env.save()
        env.put("20261111_090000", st.new_note_text("20261111_090000", "Fix README", "task", "backlog", "agent", NOTE_NOW,
                                                    request="Fix the README typo."))
        hc = FakeHc([{"address": "t4", "name": "w-0009", "state": "finished", "parent": "t2"}])
        memo = {}
        sent = st.watch_tick(str(env.state_path), "sv", hc, memo)
        self.assertEqual(sent, ["notes: 20261111_090000", "worker: w-0009 finished (hc read t4)"])
        self.assertEqual(hc.sent(), sent)
        self.assertEqual([c[:3] for c in hc.calls if c[1] == "send"], [["hc", "send", "sv"]] * 2)
        self.assertEqual(st.watch_tick(str(env.state_path), "sv", hc, memo), [])

    def test_a_note_event_that_only_remains_is_not_sent_again(self):
        event, memo = lambda uid: {"uid": uid, "event": "pickup", "ack": None}, {}
        notes = lambda *uids: st.watch_messages({"events": [event(u) for u in uids]}, [], "t1", memo)
        self.assertEqual(notes("A", "B"), ["notes: A B"])
        self.assertEqual(notes("B"), [])
        self.assertEqual(notes("B", "C"), ["notes: C"])
        self.assertEqual(notes("A", "B", "C"), ["notes: A"])

    def test_a_message_that_cannot_be_sent_is_kept_for_the_next_tick(self):
        env = VaultEnv(self)
        herdr_worker(env.state)
        env.save()
        env.put("20261111_090000", st.new_note_text("20261111_090000", "Fix README", "task", "backlog", "agent", NOTE_NOW,
                                                    request="Fix the README typo."))
        tab = {"id": "tb1", "name": "w-0030", "terminals": [{"terminal": "t5", "name": "w-0030"}]}
        hc = FakeHc([{"address": "t4", "name": "w-0009", "state": "finished", "parent": "t2"}], spaces=[{"tabs": [tab]}])
        blocked = lambda argv: subprocess.CompletedProcess(argv, 1, "", "blocked") if argv[:2] == ["hc", "send"] else hc(argv)
        memo = {}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(st.watch_tick(str(env.state_path), "sv", blocked, memo), [])
            self.assertEqual(st.watch_tick(str(env.state_path), "sv", blocked, memo), [])
        self.assertIn("2 message(s) kept: blocked", err.getvalue())
        self.assertTrue([c for c in hc.calls if c[:3] == ["herdr-app", "do", "tab.rename"]])
        sent = ["notes: 20261111_090000", "worker: w-0009 finished (hc read t4)"]
        self.assertEqual(st.watch_tick(str(env.state_path), "sv", hc, memo), sent)
        self.assertEqual(hc.sent(), sent)
        self.assertEqual(st.watch_tick(str(env.state_path), "sv", hc, memo), [])

    def test_attention_names_what_a_lost_signal_leaves_unhandled(self):
        env = VaultEnv(self)
        env.add_task("T-0030", "w-0030", U1)
        w = env.state["workers"][0]
        w.update(runtime="herdr", handle="w-0030", session_id=SID, intended_state="running", observed_state="running", last_report=None)
        env.save()
        log = env.dir / "cfg/projects/x" / f"{SID}.jsonl"
        log.parent.mkdir(parents=True)
        entry = lambda ref: json.dumps({"type": "assistant", "uuid": ref, "message": {"id": ref, "content": [{"type": "text", "text": "x"}]}}) + "\n"
        log.write_text(entry("a1"), encoding="utf-8")
        row = {"address": "t5", "name": "w-0030", "state": "live", "status": "working", "parent": "t1"}
        hc, memo, now = FakeHc([row]), {}, [0]
        run, read = lambda at: (now.__setitem__(0, at), st.watch_tick(str(env.state_path), "sv", hc, memo, clock=lambda: now[0]))[1], st._latest_ref
        with mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(env.dir / "cfg")), mock.patch.object(st, "_latest_ref", side_effect=read) as reads:
            self.assertEqual(run(0) + run(1000), [])
            row["status"] = "done"
            unread = ["attention: w-0030 has an unread message"]
            self.assertEqual([run(t) for t in (1010, 1300, 1310, 1320, 4900, 4910, 12000, 12110)],
                             [[], [], unread, [], [], unread, [], unread])
            self.assertEqual(reads.call_count, 1)
            with log.open("a", encoding="utf-8") as f:
                f.write(entry("a2"))
            self.assertEqual([run(12120), run(12420)], [[], unread])
            state = env.load()
            state["workers"][0].update(last_report={"message_ref": "a2"}, observed_state="idle")
            env.state_path.write_text(st.serialize(state), encoding="utf-8")
            self.assertEqual([run(12430), run(99999)], [[], []])
            self.assertEqual(memo["attention"], {})
        with contextlib.redirect_stderr(io.StringIO()) as err, mock.patch.object(st, "turn_start", side_effect=KeyError("x")):
            row.update(status="blocked", parent="t9")
            self.assertEqual(run(100000), ["worker: w-0030 blocked (hc read t5)"])
        self.assertIn("attention: KeyError", err.getvalue())

    def test_attention_conditions(self):
        state = fixture_state()
        state["workers"], state["tasks"] = [], []
        w = herdr_worker(state, intended_state="running", observed_state="idle")
        add_project(state)
        labels = lambda **found: list(st.attention(found, state).values())
        row = lambda observed, recorded, **kw: dict({"id": "w-0030", "observed_state": observed, "recorded": recorded}, **kw)
        for name, r, expected in (
            ("blocked", row("needs_input", "running"), ["w-0030 needs_input"]),
            ("approval already recorded", row("needs_input", "needs_input"), []),
            ("a report before the approval", row("needs_input", "needs_input", new_message="m2"), ["w-0030 has an unread message"]),
            ("ended", row("missing", "running"), ["w-0030 missing"]),
            ("works", row("running", "idle"), []),
        ):
            with self.subTest(name):
                self.assertEqual(labels(sessions=[r]), expected)
        update = lambda observed: {"decision": "update", "observed_state": observed}
        approval = [{"decision": "pending_approval", "session_id": SID}, update("needs_input")]
        self.assertEqual(labels(managers={"P-0001": [update("running")]}), [])
        self.assertEqual(labels(managers={"P-0001": [update("idle"), {"decision": "handle_turn", "message_ref": "p2"}]}), ["p-0001 handle_turn"])
        self.assertEqual(labels(managers={"P-0001": approval}), ["p-0001 pending_approval"])
        state["projects"][0]["manager"]["observed_state"] = "needs_input"
        self.assertEqual(labels(managers={"P-0001": approval}), [])
        self.assertEqual(labels(chat={"entries": [{"id": "C-0007"}]}, waits=[{"worker_id": "w-0030", "kind": "hub", "since": NOW}]),
                         ["chat C-0007", "w-0030 waits for its manager"])
        queued = [{"id": "w-0031"}, {"id": "w-0032", "cwd_busy": True}, {"id": "w-0033", "serial": {"ready": False}}, {"project": "P-0002"}]
        self.assertEqual(labels(queued=queued), ["w-0031 can start", "P-0002 can start"])
        self.assertEqual(list(st.attention({"queued": queued}, state, max_workers=1).values()), ["P-0002 can start"])

    def test_an_unexpected_answer_does_not_end_sv_watch(self):
        env = VaultEnv(self)
        env.save()
        args = st.build_parser().parse_args(["watch-vault", "--state", str(env.state_path), "--once"])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(st.cmd_watch_vault(args, runner=lambda argv: subprocess.CompletedProcess(argv, 0, '{"terminals": null}', "")), 0)
        self.assertIn("warning: TypeError", err.getvalue())

    def test_tab_renames_only_tabs_named_after_their_session(self):
        state = fixture_state()
        herdr_worker(state)
        add_project(state)
        project = state["projects"][0]
        project["manager"].update(runtime="herdr", session_id=SID, handle="p-0001", title="P-0001 Uploader reliability")
        # The stored (v2) state has no project name; the manager's title carries it.
        project.pop("name", None)
        tabs = [{"id": "tb1", "name": "w-0030", "terminals": [{"terminal": "t5", "name": "w-0030"}]},
                {"id": "tb2", "name": "p-0001", "terminals": [{"terminal": "t6", "name": "p-0001"}]},
                {"id": "tb3", "name": "mine", "terminals": [{"terminal": "t7", "name": "w-0030"}]},
                {"id": "tb4", "name": "w-0030", "terminals": [{"terminal": "t8", "name": None}]},
                {"id": "tb5", "name": "w-0099", "terminals": [{"terminal": "t9", "name": "w-0099"}]}]
        self.assertEqual(st.tab_renames(state, [{"tabs": tabs}]),
                         [("tb1", "w-0030 T-0030|w-0030 fix it"), ("tb2", "p-0001 Uploader reliability")])

    def test_tick_renames_tabs_and_tolerates_no_window(self):
        env = VaultEnv(self)
        state = env.state
        herdr_worker(state)
        env.save()
        tab = {"id": "tb1", "name": "w-0030", "terminals": [{"terminal": "t5", "name": "w-0030"}]}
        hc = FakeHc(spaces=[{"tabs": [tab]}])
        st.watch_tick(str(env.state_path), "sv", hc, {})
        self.assertEqual([c for c in hc.calls if c[:2] == ["herdr-app", "do"]],
                         [["herdr-app", "do", "tab.rename", json.dumps({"id": "tb1", "name": "w-0030 T-0030|w-0030 fix it"})]])
        failing = lambda argv: subprocess.CompletedProcess(argv, 1, "", "no window")
        self.assertEqual(st.rename_tabs(state, failing), [])

    def test_cli_once_writes_nothing(self):
        env = VaultEnv(self)
        env.save()
        before = env.state_path.read_bytes()
        hc = FakeHc()
        args = st.build_parser().parse_args(["watch-vault", "--state", str(env.state_path), "--once"])
        self.assertEqual(st.cmd_watch_vault(args, runner=hc), 0)
        self.assertEqual(env.state_path.read_bytes(), before)
        self.assertEqual(hc.sent(), [])


PRW = "https://github.com/org/repo-a/pull/42"


def at(minute):
    return f"2026-12-01T00:{minute:02}:00Z"


def gh_comment(cid, login, body, kind="User", minute=None):
    """A comment published at `minute` (its id by default)."""
    return {"id": cid, "user": {"login": login, "type": kind}, "body": body, "at": at(cid if minute is None else minute)}


class FakeGh(FakeHc):
    """FakeHc that also answers the GraphQL read of the PRs (all of them with the same content) and `gh api` permissions."""

    def __init__(self, comments=None, state="OPEN", writers=("rev",), pr=None, missing=(), more_checks=None, **kw):
        super().__init__(**kw)
        self.comments, self.writers, self.missing, self.more_checks = comments or {}, set(writers), missing, more_checks
        self.pr = pr or {"state": state, "isDraft": False, "reviewDecision": None, "mergeable": "MERGEABLE",
                         "author": {"__typename": "User", "login": "me"}, "statusCheckRollup": []}
        self.permission_error = None

    def node(self):
        author = lambda c: {"__typename": c["user"]["type"], "login": c["user"]["login"]}
        plain = lambda c, when: {"fullDatabaseId": str(c["id"]), when: c["at"], "body": c["body"], "author": author(c)}
        reviews = [dict(plain(c, "submittedAt"), comments={"nodes": []}) for c in self.comments.get("review", [])]
        reviews += [{"fullDatabaseId": str(9000 + c["id"]), "submittedAt": c["at"], "body": "", "author": author(c),
                     "comments": {"nodes": [{"fullDatabaseId": str(c["id"]), "body": c["body"]}]}}
                    for c in self.comments.get("inline", [])]
        contexts = {"pageInfo": {"hasNextPage": self.more_checks is not None}, "nodes": self.pr.get("statusCheckRollup", [])}
        return dict({k: v for k, v in self.pr.items() if k != "statusCheckRollup"},
                    commits={"nodes": [{"commit": {"statusCheckRollup": {"contexts": contexts}}}]}, reviews={"nodes": reviews},
                    comments={"nodes": [plain(c, "publishedAt") for c in self.comments.get("issue", [])]})

    def __call__(self, argv):
        if argv[0] != "gh":
            return super().__call__(argv)
        self.calls.append(argv)
        if argv[1:3] == ["pr", "view"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"statusCheckRollup": self.more_checks}), "")
        if argv[2] == "graphql":
            urls = re.findall(r'(p\d+): resource\(url: "([^"]+)"\)', argv[-1])
            data = {alias: None if url in self.missing else self.node() for alias, url in urls}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"data": dict(data, viewer={"login": "me"})}), "")
        if self.permission_error:
            return subprocess.CompletedProcess(argv, 1, "", self.permission_error)
        path = next(a for a in argv if a.endswith("/permission"))
        return subprocess.CompletedProcess(argv, 0, ("write" if path.split("/")[-2] in self.writers else "read") + "\n", "")


PR_NOTE = {"20261111_090000": f'---\nid: T-0030\n---\n\n## 成果物\n\n- [pr org/repo-a#42]({PRW}) '
                              + '<!-- sv-art {"n":1,"g":1,"kind":"pr","url":"' + PRW + '","r":1} --> ^sv-art-1\n'}


def poll_comments(state, gh, memo):
    prs = st.fetch_prs(gh, [row["url"] for _, row in st.pr_status_rows(state, PR_NOTE)])
    return st.pr_comment_poll(state, PR_NOTE, prs, gh, memo)


def poll_status(state, notes, gh, memo):
    prs = st.fetch_prs(gh, [row["url"] for _, row in st.pr_status_rows(state, notes)])
    return st.pr_status_poll(state, notes, prs, memo, {})


class FetchPrsTest(unittest.TestCase):
    """The one read of every tracked PR (references/queues-batches-prs.md 6.18 step 1)."""

    def urls(self, n, host="github.com"):
        return [f"https://{host}/org/repo-a/pull/{i}" for i in range(1, n + 1)]

    def test_many_prs_take_one_request_per_batch_and_host(self):
        gh = FakeGh()
        urls = self.urls(st.PR_BATCH + 1) + self.urls(1, "ghe.example.com")
        self.assertEqual(set(st.fetch_prs(gh, urls + urls)), set(urls))
        self.assertEqual([c[c.index("--hostname") + 1] for c in gh.calls], ["github.com", "github.com", "ghe.example.com"])
        gh.calls.clear()
        self.assertEqual(st.fetch_prs(gh, []), {})
        self.assertEqual(gh.calls, [])

    def test_an_unreadable_pr_leaves_the_others(self):
        urls = self.urls(3)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(list(st.fetch_prs(FakeGh(missing={urls[1]}), urls)), [urls[0], urls[2]])
            self.assertIn(urls[1], err.getvalue())
            fail = lambda argv: subprocess.CompletedProcess(argv, 1, "", "API rate limit exceeded")
            self.assertEqual(st.fetch_prs(fail, urls), {})
            self.assertIn("rate limit", err.getvalue())

    def test_a_pr_with_more_checks_than_one_page_reads_them_all(self):
        gh = FakeGh(pr={"state": "OPEN", "statusCheckRollup": [check("SUCCESS")]}, more_checks=[check("SUCCESS"), check("FAILURE")])
        self.assertEqual(st.pr_status(st.fetch_prs(gh, [PRW])[PRW], st.MERGE_READY_DEFAULT)["ci"], "failure")

    def test_a_null_field_or_a_bad_check_answer_skips_only_that_pr(self):
        urls = self.urls(2)
        for field in ("reviews", "comments", "commits"):
            gh = FakeGh()
            good, nodes = gh.node(), []
            gh.node = lambda: nodes.append(1) or (dict(good, **{field: None}) if len(nodes) == 1 else good)
            with self.subTest(field), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(list(st.fetch_prs(gh, urls)), [urls[1]])
                self.assertIn(urls[0], err.getvalue())
        gh = FakeGh(more_checks=[])
        run = lambda argv: subprocess.CompletedProcess(argv, 0, "", "") if argv[1:3] == ["pr", "view"] else gh(argv)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(st.fetch_prs(run, urls), {})

    def test_an_unsubmitted_review_and_a_deleted_author(self):
        node = FakeGh({"review": [gh_comment(1, "me", "draft")], "issue": [gh_comment(2, "rev", "x")]}).node()
        node["reviews"]["nodes"][0]["submittedAt"] = None
        node["comments"]["nodes"][0]["author"] = None
        comments = st._pr_from_graphql(node)["comments"]
        self.assertEqual([c["id"] for c in comments], [2])
        self.assertIsNone(st.classify_pr_comment(comments[0], "me", lambda n: True))


class PrCommentWatchTest(unittest.TestCase):
    """PR comment watch (references/queues-batches-prs.md 6.17)."""

    def view(self, seen=None, **fields):
        task = dict({"id": "T-0030", "uid": "20261111_090000"}, **fields)
        if seen is not None:
            task["pr_comments_seen"] = {PRW: seen}
        return {"tasks": [task]}

    def test_own_comments_are_told_apart_from_marked_worker_replies(self):
        can_write = lambda name: name == "rev"
        cases = [
            (gh_comment(1, "me", "rename this"), "own"),
            (gh_comment(2, "me", st.WORKER_MARK + "\n\nRenamed in abc123."), None),
            (gh_comment(3, "me", "  " + st.WORKER_MARK + " fixed"), None),
            (gh_comment(4, "me", "> " + st.WORKER_MARK + "\n> done\n\nnot quite, also X"), "own"),
            (gh_comment(5, "me", ""), None),
            (gh_comment(6, "rev", "typo here"), "others"),
            (gh_comment(6, "rev", st.WORKER_MARK + " my worker answers yours"), None),
            (gh_comment(7, "visitor", "please add Y"), None),
            (gh_comment(8, "copilot[bot]", "nit"), None),
            (gh_comment(9, "ci", "lint failed", kind="Bot"), None),
        ]
        for comment, expected in cases:
            with self.subTest(body=comment["body"], login=comment["user"]["login"]):
                self.assertEqual(st.classify_pr_comment(comment, "me", can_write), expected)

    def test_message_groups_new_comments_and_raises_seen(self):
        comments = [dict(c, kind=kind) for kind, c in (
            ("inline", gh_comment(11, "me", "x")), ("inline", gh_comment(10, "rev", "y")),
            ("issue", gh_comment(3, "me", st.WORKER_MARK + " ok", minute=12)), ("review", gh_comment(7, "rev", "")))]
        message = lambda seen: st.pr_comment_message("T-0030", PRW, comments, seen, "me", lambda n: n == "rev")
        expected = (f"pr-comments: T-0030 {PRW} own=inline:11 others=- seen={at(12)}", at(12))
        self.assertEqual(message(at(10)), expected)
        self.assertEqual(message(at(12)), (None, at(12)))
        with self.assertRaisesRegex(st.StateError, "removed after version 0.3.0"):
            message({"inline": 10, "review": 7})

    def test_a_review_drafted_before_and_submitted_after_a_reply_is_not_lost(self):
        gh = FakeGh({"issue": [gh_comment(20, "me", st.WORKER_MARK + " done", minute=20)],
                     "inline": [gh_comment(5, "me", "drafted early", minute=30)]})
        self.assertEqual(poll_comments(self.view(seen=at(20)), gh, {}),
                         [f"pr-comments: T-0030 {PRW} own=inline:5 others=- seen={at(30)}"])

    def test_every_pr_of_the_user_is_watched_until_the_user_stops_it(self):
        gh = FakeGh({"inline": [gh_comment(1, "me", "x")]})
        told = [f"pr-comments: T-0030 {PRW} own=inline:1 others=- seen={at(1)}"]
        hold = {"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"}
        cases = [({}, told), ({"pr_comment_watch": False}, []),
                 ({"user_hold": hold}, []), ({"cancel": {"at": NOW, "reason": "x"}}, [])]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                self.assertEqual(poll_comments(self.view(**fields), gh, {}), expected)
        for author, expected in (({"__typename": "User", "login": "rev"}, []), (None, []), ({"__typename": "Bot", "login": "claude"}, told)):
            with self.subTest(author=author):
                gh.pr["author"] = author
                self.assertEqual(poll_comments(self.view(), gh, {}), expected)

    def test_a_pr_of_two_tasks_is_told_to_the_first_one_not_on_hold(self):
        gh = FakeGh({"inline": [gh_comment(1, "me", "x")]})
        first, second = self.view()["tasks"][0], dict(self.view()["tasks"][0], id="T-0031")
        tasks = lambda: [m.split()[1] for m in poll_comments({"tasks": [first, second]}, gh, {})]
        self.assertEqual(tasks(), ["T-0030"])
        first["artifacts_quarantine"] = {"at": NOW}
        self.assertEqual(tasks(), ["T-0031"])

    def test_seen_in_state_prevents_sending_the_same_comment_twice(self):
        gh = FakeGh({"inline": [gh_comment(1, "me", "x")], "review": [gh_comment(5, "rev", "why?")]})
        memo = {}
        self.assertEqual(poll_comments(self.view(), gh, memo),
                         [f"pr-comments: T-0030 {PRW} own=inline:1 others=review:5 seen={at(5)}"])
        # Until sv records it, the memo keeps sv-watch from sending it again.
        self.assertEqual(poll_comments(self.view(), gh, memo), [])
        # After sv recorded pr_comments_seen, a restarted sv-watch (empty memo) does not send it again either.
        self.assertEqual(poll_comments(self.view(seen=at(5)), gh, {}), [])
        # Only a newer comment is sent.
        gh.comments["inline"].append(gh_comment(6, "rev", "and this"))
        self.assertEqual(poll_comments(self.view(seen=at(5)), gh, {}),
                         [f"pr-comments: T-0030 {PRW} own=- others=inline:6 seen={at(6)}"])

    def test_a_failed_permission_read_is_tried_again(self):
        gh, memo = FakeGh({"issue": [gh_comment(1, "rev", "x")]}), {}
        gh.permission_error = "gh: API rate limit exceeded (HTTP 403)"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(poll_comments(self.view(), gh, memo), [])
        gh.permission_error = None
        self.assertEqual(poll_comments(self.view(), gh, memo), [f"pr-comments: T-0030 {PRW} own=- others=issue:1 seen={at(1)}"])
        gh.comments["issue"].append(gh_comment(2, "me", "y"))
        for refused in ("gh: Not Found (HTTP 404)", "gh: Resource not accessible by personal access token (HTTP 403)"):
            gh.permission_error = refused
            self.assertEqual(poll_comments(self.view(), gh, {}), [f"pr-comments: T-0030 {PRW} own=issue:2 others=- seen={at(2)}"])

    def test_the_ids_of_an_earlier_version_are_reported_and_nothing_is_sent(self):
        gh, memo, err = FakeGh({"issue": [gh_comment(1, "me", "x")]}), {"pr_seen": {PRW: at(1)}}, io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(poll_comments(self.view(seen={"issue": 1}), gh, memo), [])
        self.assertIn("pr_comments_seen holds comment ids", err.getvalue())

    def test_a_closed_pr_is_not_answered(self):
        gh = FakeGh({"inline": [gh_comment(1, "me", "x")]}, state="MERGED")
        self.assertEqual(poll_comments(self.view(), gh, {}), [])

    def test_validate_watch_and_seen(self):
        for watch in (None, False):
            self.assertEqual(st._pr_comment_watch_errors({"id": "T-0030", "pr_comment_watch": watch, "pr_comments_seen": {PRW: at(3)}}), [])
        for bad in ({"pr_comment_watch": True}, {"pr_comments_seen": {PRW: {"push": 1}}},
                    {"pr_comments_seen": {"https://x/y": {"inline": 1}}}, {"pr_comments_seen": {PRW: {"inline": 1}}}, {"pr_comment_watch": {"action": "AA-0005", "at": NOW}}, {"pr_comments_seen": {PRW: "yesterday"}}):
            with self.subTest(bad=bad):
                self.assertTrue(st._pr_comment_watch_errors(dict({"id": "T-0030"}, **bad)))

    def test_tick_polls_at_most_every_interval(self):
        env = VaultEnv(self)
        env.add_task("T-0030", "w-0030", "20261111_090000",
                     groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2), {"n": 3, "kind": "pr", "url": PRW}]])
        env.save()
        self.assertEqual(st.validate(st._load_view(str(env.state_path))), [])
        gh = FakeGh({"issue": [gh_comment(4, "me", "please rename")]})
        memo, now = {}, [1000.0]
        clock = lambda: now[0]
        sent = st.watch_tick(str(env.state_path), "sv", gh, memo, 180, clock)
        self.assertIn(f"pr-comments: T-0030 {PRW} own=issue:4 others=- seen={at(4)}", sent)
        gh.comments["issue"].append(gh_comment(6, "me", "and this"))
        now[0] += 60
        self.assertEqual([m for m in st.watch_tick(str(env.state_path), "sv", gh, memo, 180, clock) if m.startswith("pr-c")], [])
        now[0] += 120
        self.assertEqual([m for m in st.watch_tick(str(env.state_path), "sv", gh, memo, 180, clock) if m.startswith("pr-c")],
                         [f"pr-comments: T-0030 {PRW} own=issue:6 others=- seen={at(6)}"])


def check(conclusion=None, status="COMPLETED"):
    return {"__typename": "CheckRun", "status": status, "conclusion": conclusion}


class PrStatusTest(unittest.TestCase):
    """PR status tracking (references/queues-batches-prs.md 6.18)."""

    def test_status_and_merge_ready_rules(self):
        default = st.MERGE_READY_DEFAULT
        pr = {"state": "OPEN", "isDraft": False, "reviewDecision": "", "mergeable": "MERGEABLE",
              "statusCheckRollup": [check("SUCCESS"), {"__typename": "StatusContext", "state": "SUCCESS"}]}
        self.assertEqual(st.pr_status(pr, default), {"state": "open", "review": "none", "ci": "success", "ready": True})
        cases = [
            ({"isDraft": True}, default, {"state": "draft", "ready": False}),
            ({"reviewDecision": "REVIEW_REQUIRED"}, default, {"review": "review_required", "ready": False}),
            ({"reviewDecision": "REVIEW_REQUIRED"}, {"review": "any", "ci": "success"}, {"ready": True}),
            ({}, {"review": "approved", "ci": "success"}, {"ready": False}),
            ({"reviewDecision": "APPROVED"}, {"review": "approved", "ci": "success"}, {"review": "approved", "ready": True}),
            ({"statusCheckRollup": [check("SUCCESS"), check(None, "IN_PROGRESS")]}, default, {"ci": "pending", "ready": False}),
            ({"statusCheckRollup": [check("FAILURE")]}, default, {"ci": "failure", "ready": False}),
            ({"statusCheckRollup": [check("FAILURE")]}, {"review": "required", "ci": "any"}, {"ready": True}),
            ({"statusCheckRollup": [{"context": "ci/x", "state": "PENDING"}]}, default, {"ci": "pending"}),
            ({"statusCheckRollup": []}, default, {"ci": "none", "ready": True}),
            ({"mergeable": "CONFLICTING"}, default, {"ready": False}),
            ({"state": "MERGED"}, default, {"state": "merged", "ready": False}),
        ]
        for change, rule, expected in cases:
            with self.subTest(change=change, rule=rule):
                got = st.pr_status(dict(pr, **change), rule)
                self.assertEqual({k: got[k] for k in expected}, expected)

    def test_parse_merge_ready(self):
        text = "# X\n\n## Merge-ready\n\n### *\n- review: any\n\n### Org/Repo-A\n- ci: any\n\n## Other\n- x: y\n"
        rules, errors = st.parse_merge_ready(text)
        self.assertEqual(errors, [])
        self.assertEqual(rules, {"*": {"review": "any", "ci": "success"}, "org/repo-a": {"review": "required", "ci": "any"}})
        self.assertEqual(st.merge_ready_rule(rules, PRW), rules["org/repo-a"])
        self.assertEqual(st.merge_ready_rule(rules, "https://github.com/org/b/pull/1"), rules["*"])
        self.assertEqual(st.merge_ready_rule({}, PRW), st.MERGE_READY_DEFAULT)
        self.assertEqual(st.parse_merge_ready(st.CLAUDE_MD), ({}, []))
        for bad in ("## Merge-ready\n- ci: any\n", "## Merge-ready\n### org\n", "## Merge-ready\n### a/b\n- ci: maybe\n",
                    "## Merge-ready\n### a/b\n- size: s\n", "## Merge-ready\n### a/b\n### a/b\n"):
            with self.subTest(bad=bad):
                rules, errors = st.parse_merge_ready(bad)
                self.assertEqual(rules, {})
                self.assertTrue(errors[0].startswith("CLAUDE.md:"), errors)

    def env(self):
        env = VaultEnv(self)
        (env.dir / ".supervisor").mkdir()
        env.add_task("T-0030", "w-0030", "20261111_090000",
                     groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2), {"n": 3, "kind": "pr", "url": PRW}]])
        env.state["rev"] = 5
        env.save()
        return env

    def test_two_tasks_with_the_same_pr_both_get_its_status(self):
        note = PR_NOTE["20261111_090000"]
        state, memo = {"tasks": [{"id": "T-0001", "uid": "a"}, {"id": "T-0002", "uid": "b"}]}, {}
        sent = poll_status(state, {"a": note, "b": note}, FakeGh(), memo)
        self.assertEqual([m.split()[1] for m in sent], ["T-0001", "T-0002"])
        self.assertEqual(poll_status(state, {"a": note, "b": note}, FakeGh(), memo), [])

    def test_poll_sends_a_changed_status_once_and_skips_merged_rows(self):
        env = self.env()
        state, notes = env.load(), {"20261111_090000": env.text("20261111_090000")}
        gh, memo = FakeGh(), {}
        ready = f"pr-status: T-0030 {PRW} state=open review=none ci=none ready=yes"
        self.assertEqual(poll_status(state, notes, gh, memo), [ready])
        self.assertEqual(poll_status(state, notes, gh, memo), [])
        # A row that already shows the status is not sent again, even by a restarted sv-watch.
        text = notes["20261111_090000"].replace('"kind":"pr",', '"kind":"pr","status":{"state":"open","review":"none","ci":"none","ready":true},')
        self.assertEqual(poll_status(state, {"20261111_090000": text}, gh, {}), [])
        merged = text.replace('"state":"open"', '"state":"merged"')
        gh.calls.clear()
        self.assertEqual(poll_status(state, {"20261111_090000": merged.replace('"kind":"pr",', '"kind":"pr","title":"Fix x",')},
                                           gh, {}), [])
        self.assertEqual(gh.calls, [])
        # A merged row without its title is read once more, for the title.
        gh.pr = dict(gh.pr, state="MERGED", title="Fix  x\n")
        self.assertEqual(poll_status(state, {"20261111_090000": merged}, gh, {}),
                         [f"pr-status: T-0030 {PRW} state=merged review=none ci=none ready=no title=Fix x"])

    def test_a_ci_start_is_sent_only_when_it_changes_ready(self):
        state = self.env().load()

        def sent(row, title="A", **now):
            fields = {"n": 1, "g": 1, "kind": "pr", "url": PRW, "r": 1, "title": "A", "status": row}
            notes = {uid: re.sub(r"sv-art .* -->", lambda _: f"sv-art {json.dumps(fields)} -->", text) for uid, text in PR_NOTE.items()}
            pr = dict({"state": "OPEN", "isDraft": False, "reviewDecision": "REVIEW_REQUIRED", "mergeable": "MERGEABLE", "title": title}, **now)
            return [m for m in st.pr_status_poll(state, notes, {PRW: pr}, {}, {}) if m.startswith("pr-status:")]
        running, passed, failed = [check(None, "IN_PROGRESS")], [check("SUCCESS")], [check("FAILURE")]
        waits = {"state": "open", "review": "review_required", "ci": "success", "ready": False}
        self.assertEqual(sent(waits, statusCheckRollup=running), [])
        self.assertEqual(sent(dict(waits, ci="failure"), statusCheckRollup=running), [])
        self.assertEqual(len(sent(waits, statusCheckRollup=failed)), 1)
        self.assertEqual(len(sent(dict(waits, ci="failure"), statusCheckRollup=passed)), 1)
        self.assertEqual(len(sent(waits, title="B", statusCheckRollup=running)), 1)
        self.assertEqual(len(sent(waits, reviewDecision="CHANGES_REQUESTED", statusCheckRollup=running)), 1)
        self.assertEqual(len(sent(None, statusCheckRollup=running)), 1)
        ready = dict(waits, review="approved", ready=True)
        self.assertEqual(len(sent(ready, reviewDecision="APPROVED", statusCheckRollup=running)), 1)

    def test_the_end_of_a_pr_completes_its_follow_ups(self):
        env, uid, other = VaultEnv(self), "20261111_090000", PRW.replace("/42", "/43")
        env.add_task("T-0030", "w-0030", uid, groups=[[dict(BRANCH_A, n=1), dict(COMMIT_A, n=2), {"n": 3, "kind": "pr", "url": PRW},
                                                       {"n": 4, "kind": "pr", "url": other}]])
        env.save()
        poll = lambda text, memo: [m for m in poll_status(env.load(), {uid: text}, gh, memo) if f" {PRW} " in m]
        ua = lambda rule, url, detector="pr_closed": {"op": "ua_add", "ua": {"kind": "auto" if detector else "ask", "detector": detector,
                                                      "description": f"Review {rule}", "rule": rule, "url": url}}
        code, _, err = env.commit(ops={uid: [ua("mine", PRW), ua("other", other), ua("manual", PRW, None)]})
        self.assertEqual(code, 0, err)
        actions = lambda: {u["rule"]: u for u in st.parse_user_actions(note_section(env.text(uid), "アクション")) if u["rule"]}
        merged = f"pr-status: T-0030 {PRW} state=merged review=none ci=none ready=no title=Fix x"
        gh = FakeGh(pr=dict(FakeGh().pr, state="MERGED", title="Fix x"))
        # The row already shows the merge, as after a pr-status of an earlier version, but the follow-up is still open.
        shown = env.text(uid).replace('"kind":"pr",', '"kind":"pr","title":"Fix x","status":{"state":"merged","review":"none","ci":"none","ready":false},')
        env.put(uid, shown)
        memo = {}
        self.assertEqual(poll(shown, memo), [merged])
        self.assertEqual(poll(shown, memo), [])
        ops = st.pr_status_ops("T-0030", shown, PRW, st.parse_pr_status_message(merged)[2], NOW, "Fix x")
        self.assertEqual([op["id"] for op in ops if op["op"] == "ua_ack"], [actions()["mine"]["id"]])
        still_open = st.parse_pr_status_message(merged.replace("merged", "open"))[2]
        self.assertNotIn("ua_ack", [op["op"] for op in st.pr_status_ops("T-0030", shown, PRW, still_open, NOW)])
        state = env.load()
        state["tasks"][0]["note_seen"] = st.note_values(shown)
        code, _, err = env.commit(state, {uid: ops})
        self.assertEqual(code, 0, err)
        self.assertEqual({rule: st.ua_open(u) for rule, u in actions().items()}, {"mine": False, "other": True, "manual": True})
        self.assertEqual([row["url"] for _, row in st.pr_status_rows(env.load(), {uid: env.text(uid)})], [other])

    def test_ci_failure_message(self):
        failure = lambda at, **kw: dict(check("FAILURE"), completedAt=at, **kw)
        t1, t2 = "2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z"
        rec = lambda head, at, tries: {PRW: {"head": head, "at": at, "tries": tries}}
        msg = lambda head, at, tries, rerun: f"pr-ci: T-0030 {PRW} failed head={head} at={at} tries={tries} rerun={rerun}"
        cases = [
            ("first failure", None, "a", [failure(t1), check("SUCCESS")], msg("a", t1, 0, "no")),
            ("other job still running", None, "a", [failure(t1), check(None, "IN_PROGRESS")], None),
            ("commit status fails", None, "a", [{"context": "x", "state": "ERROR", "startedAt": t1}], msg("a", t1, 0, "no")),
            ("already recorded", rec("a", t1, 0), "a", [failure(t1)], None),
            ("re-run failed", rec("a", t1, 1), "a", [failure(t2)], msg("a", t2, 1, "yes")),
            ("new head failed", rec("a", t1, 1), "b", [failure(t2)], msg("b", t2, 2, "no")),
            ("passed after a failure", rec("a", t1, 1), "b", [check("SUCCESS")], f"pr-ci: T-0030 {PRW} passed"),
            ("not passed yet", rec("a", t1, 1), "b", [{"context": "x", "state": "PENDING"}], None),
            ("no checks yet", rec("a", t1, 1), "b", [], None),
            ("passed without a failure", None, "a", [check("SUCCESS")], None),
        ]
        for name, pr_ci, head, checks, expected in cases:
            with self.subTest(name):
                pr = {"state": "OPEN", "headRefOid": head, "statusCheckRollup": checks}
                self.assertEqual(st.pr_ci_message({"id": "T-0030", "pr_ci": pr_ci}, PRW, pr), expected)
        self.assertIsNone(st.pr_ci_message({"id": "T-0030"}, PRW, {"state": "MERGED", "headRefOid": "a",
                                                                   "statusCheckRollup": [failure(t1)]}))

    def test_poll_sends_a_ci_failure_once_and_not_for_a_task_on_hold(self):
        env = self.env()
        notes, memo = {"20261111_090000": env.text("20261111_090000")}, {}
        at = "2026-12-01T00:00:00Z"
        gh = FakeGh(pr={"state": "OPEN", "headRefOid": "a", "statusCheckRollup": [dict(check("FAILURE"), completedAt=at)]})
        poll = lambda memo: [m for m in poll_status(env.state, notes, gh, memo) if m.startswith("pr-ci:")]
        task = env.state["tasks"][0]
        task["user_hold"] = {"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"}
        self.assertEqual(poll(memo), [])
        del task["user_hold"]
        self.assertEqual(poll(memo), [f"pr-ci: T-0030 {PRW} failed head=a at={at} tries=0 rerun=no"])
        self.assertEqual(poll(memo), [])
        # Recorded by sv: a restarted sv-watch (empty memo) does not send it again either.
        task["pr_ci"] = {PRW: {"head": "a", "at": at, "tries": 0}}
        env.save()
        self.assertEqual(st.validate(st._load_view(str(env.state_path))), [])
        self.assertEqual(poll({}), [])
        for bad in ({PRW: {"head": "a", "at": at}}, {"https://x/y": {"head": "a", "at": at, "tries": 0}}, []):
            with self.subTest(bad=bad):
                self.assertTrue(st._pr_ci_errors({"id": "T-0030", "pr_ci": bad}))

    def test_poll_sends_a_conflict_once_per_head_and_base_and_before_ci(self):
        env = self.env()
        notes, memo = {"20261111_090000": env.text("20261111_090000")}, {}
        gh = FakeGh(pr={"state": "OPEN", "headRefOid": "a", "baseRefName": "main", "mergeable": "CONFLICTING",
                        "statusCheckRollup": [dict(check("FAILURE"), completedAt="2026-12-01T00:00:00Z")]})
        poll = lambda memo: [m for m in poll_status(env.state, notes, gh, memo) if not m.startswith("pr-status:")]
        msg = lambda head, base: f"pr-conflict: T-0030 {PRW} head={head} base={base}"
        task = env.state["tasks"][0]
        task["user_hold"] = {"at": NOW, "status": "pending", "assignee": "user", "reason": "pause"}
        self.assertEqual(poll(memo), [])
        del task["user_hold"]
        self.assertEqual(poll(memo), [msg("a", "main")])
        self.assertEqual(poll(memo), [])
        # Recorded by sv: neither the conflict nor the CI failure behind it is sent by a restarted sv-watch.
        task["pr_conflict"] = {PRW: {"head": "a", "base": "main"}}
        env.save()
        self.assertEqual(st.validate(st._load_view(str(env.state_path))), [])
        self.assertEqual(poll({}), [])
        for change, expected in (({"headRefOid": "b"}, [msg("b", "main")]), ({"baseRefName": "dev"}, [msg("a", "dev")]),
                                 ({"isDraft": True, "headRefOid": "b"}, [msg("b", "main")]),
                                 ({"state": "MERGED", "headRefOid": "b"}, [])):
            with self.subTest(change=change):
                gh.pr, before = dict(gh.pr, **change), gh.pr
                self.assertEqual(poll({}), expected)
                gh.pr = before
        gh.pr = dict(gh.pr, mergeable="MERGEABLE")
        self.assertEqual([m.split()[0] for m in poll(memo)], ["pr-ci:"])
        for bad in ({PRW: {"head": "a"}}, {"https://x/y": {"head": "a", "base": "main"}}, []):
            with self.subTest(bad=bad):
                self.assertTrue(st._pr_conflict_errors({"id": "T-0030", "pr_conflict": bad}))

    def test_message_becomes_row_status_summary_and_merge_ready_action(self):
        env = self.env()
        uid, notes = "20261111_090000", env.dir / "state.next.notes.json"
        ready = f"pr-status: T-0030 {PRW} state=open review=approved ci=success ready=yes"
        code, out, err = env.run("pr-status", "--state", str(env.state_path), "--notes", str(notes), ready)
        self.assertEqual(code, 0, err)
        self.assertEqual([op["op"] for op in json.loads(out)], ["art_set", "summary", "ua_add"])
        code, _, err = env.commit(ops=json.loads(notes.read_text(encoding="utf-8")))
        self.assertEqual(code, 0, err)
        text = env.text(uid)
        self.assertIn(f"[pr org/repo-a#42]({PRW}) Open · 承認済み · CI 成功 · マージ可能 <!-- sv-art", text)
        self.assertEqual(st.parse_frontmatter(text)[0]["summary"], "PR: org/repo-a#42 Open · 承認済み · CI 成功 · マージ可能")
        self.assertIn("### [UA-0001] @user PRs are ready to merge: org/repo-a#42\n\n<!-- sv auto=pr_ready", text)
        self.assertEqual((env.values(uid)["status"], env.values(uid)["assignee"]), ("in progress", "user"))
        self.assertEqual(st.art_sha(st._note_view(text)[2]), env.load()["tasks"][0]["note_seen"]["art_sha"])
        # The same status again adds no second action; a status that is no longer ready acks it.
        notes.unlink()
        self.assertEqual([op["op"] for op in st.pr_status_ops("T-0030", text, PRW, st.parse_pr_status_message(ready)[2], NOW)],
                         ["art_set", "summary"])
        pending = f"pr-status: T-0030 {PRW} state=open review=approved ci=pending ready=no"
        code, out, err = env.run("pr-status", "--state", str(env.state_path), "--notes", str(notes), pending)
        self.assertEqual(code, 0, err)
        self.assertEqual([op["op"] for op in json.loads(out)], ["art_set", "summary", "ua_ack"])
        code, _, err = env.commit(ops=json.loads(notes.read_text(encoding="utf-8")))
        self.assertEqual(code, 0, err)
        self.assertIn("Open · 承認済み · CI 実行中 <!-- sv-art", env.text(uid))

    def status(self, env, line):
        notes = env.dir / "state.next.notes.json"
        notes.unlink(missing_ok=True)
        code, _, err = env.run("pr-status", "--state", str(env.state_path), "--notes", str(notes), f"pr-status: T-0030 {PRW} {line}")
        self.assertEqual(code, 0, err)
        ops = json.loads(notes.read_text(encoding="utf-8"))
        ops["20261111_090000"].append({"op": "report_set", "text": "done"})
        code, _, err = env.commit(ops=ops)
        self.assertEqual(code, 0, err)
        props = st.parse_frontmatter(env.text("20261111_090000"))[0]
        return props["status"], props["assignee"], props.get("waiting_for")

    def test_finished_task_waits_for_the_review_of_its_pr(self):
        env = self.env()
        env.state["tasks"][0]["kept"] = ["w-0030"]
        env.state["workers"][0]["last_report"] = {"message_ref": "m1", "status": "done", "summary": "s", "next_action": "", "at": NOW}
        env.save()
        for line, expected in (
            ("state=open review=review_required ci=success ready=no", ("waiting", "external", "Review of org/repo-a#42")),
            ("state=open review=changes_requested ci=success ready=no", ("in progress", "user", None)),
            ("state=open review=review_required ci=pending ready=no", ("waiting", "external", "Review of org/repo-a#42")),
            ("state=open review=approved ci=success ready=yes", ("in progress", "user", None)),
            ("state=open review=none ci=success ready=no", ("waiting", "external", "Review of org/repo-a#42")),
            ("state=draft review=review_required ci=success ready=no", ("in progress", "user", None)),
            ("state=merged review=approved ci=success ready=no", ("in progress", "user", None)),
        ):
            with self.subTest(line=line):
                self.assertEqual(self.status(env, line), expected)

    def test_title_is_shown_in_the_row_link(self):
        env = self.env()
        uid, notes = "20261111_090000", env.dir / "state.next.notes.json"
        msg = f"pr-status: T-0030 {PRW} state=open review=none ci=none ready=no title=Fix [x] in y"
        self.assertEqual(st.parse_pr_status_message(msg)[3], "Fix [x] in y")
        code, _, err = env.run("pr-status", "--state", str(env.state_path), "--notes", str(notes), msg)
        self.assertEqual(code, 0, err)
        code, _, err = env.commit(ops=json.loads(notes.read_text(encoding="utf-8")))
        self.assertEqual(code, 0, err)
        text = env.text(uid)
        self.assertIn(f"[pr org/repo-a#42 Fix \\[x\\] in y]({PRW}) Open · レビューなし · CI なし <!-- sv-art", text)
        self.assertIn('"title":"Fix [x] in y"', text)
        self.assertEqual(st.parse_frontmatter(text)[0]["summary"], "PR: org/repo-a#42 Open · レビューなし · CI なし")
        self.assertEqual(st._art_errors({"n": 1, "g": 1, "kind": "branch", "ref": "/r#b", "title": "t"}),
                         ["title must be one non-empty line of a pr row"])

    def test_bad_messages_are_rejected(self):
        env = self.env()
        notes = str(env.dir / "state.next.notes.json")
        for msg in ("pr-status: T-0030 x state=open", f"pr-status: T-0030 {PRW} state=gone review=none ci=none ready=no",
                    f"pr-status: T-0099 {PRW} state=open review=none ci=none ready=no",
                    "pr-status: T-0030 https://github.com/org/repo-a/pull/7 state=open review=none ci=none ready=no"):
            with self.subTest(msg=msg):
                code, _, err = env.run("pr-status", "--state", str(env.state_path), "--notes", notes, msg)
                self.assertEqual(code, 1, err)


class ChatSessionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sup = Path(tmp.name).resolve() / "sup"
        (self.sup / "chat").mkdir(parents=True)
        self.state = self.sup / "state.json"
        self.state.write_text("{}", encoding="utf-8")

    def cli(self, *argv, runner=None):
        out = io.StringIO()
        args = st.build_parser().parse_args([*argv, "--state", str(self.state)])
        with contextlib.redirect_stdout(out):
            code = args.func(args, runner=runner) if runner else args.func(args)
        return code, json.loads(out.getvalue())

    def send(self, text, hc=None):
        req = self.sup / "chat" / "request.txt"
        req.write_text(text, encoding="utf-8")
        return self.cli("chat-send", "--text-file", str(req), runner=hc or FakeHc())

    def test_send_inbox_reply_wait(self):
        hc = FakeHc()
        self.assertEqual(self.send("README の typo を直して。PR まで作ってよい", hc), (0, {"id": "C-0001", "notified": True}))
        self.assertEqual(self.send("T-0003 は止めて")[1]["id"], "C-0002")
        self.assertEqual([c for c in hc.calls if c[1] == "send"], [["hc", "send", "sv", "chat: C-0001"]])
        _, inbox = self.cli("chat-inbox")
        self.assertEqual([(e["id"], e["text"], e["context"]) for e in inbox["entries"]],
                         [("C-0001", "README の typo を直して。PR まで作ってよい", None), ("C-0002", "T-0003 は止めて", None)])
        self.assertEqual(self.cli("chat-wait", "--id", "C-0001", "--timeout", "0")[1]["reply"], None)
        self.assertEqual(self.cli("chat-reply", "--id", "C-0001", "--text", "T-0004 を作りました")[0], 0)
        self.assertEqual([e["id"] for e in self.cli("chat-inbox")[1]["entries"]], ["C-0002"])
        self.assertEqual(self.cli("chat-wait", "--id", "C-0001", "--timeout", "0")[1]["reply"], "T-0004 を作りました")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(st.main(["chat-reply", "--state", str(self.state), "--id", "C-0001", "--text", "again"]), 1)
            self.assertEqual(st.main(["chat-wait", "--state", str(self.state), "--id", "../state"]), 1)

    def test_send_without_sv_keeps_the_request(self):
        failing = lambda argv: subprocess.CompletedProcess(argv, 1, "", "no terminal sv")
        self.assertEqual(self.send("hello", failing)[1], {"id": "C-0001", "notified": False})
        self.assertEqual([e["id"] for e in self.cli("chat-inbox")[1]["entries"]], ["C-0001"])

    def test_empty_text_and_malformed_entries(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(st.main(["chat-send", "--state", str(self.state), "--text", "  "]), 1)
        (self.sup / ".supervisor" / "chat").mkdir(parents=True)
        (self.sup / ".supervisor" / "chat" / "C-0007.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.send("next")[1]["id"], "C-0008")
        _, inbox = self.cli("chat-inbox")
        self.assertEqual([e["id"] for e in inbox["entries"]], ["C-0008"])
        self.assertEqual(len(inbox["warnings"]), 1)

    def guard(self, payload):
        return st.guard_decision(dict(payload, cwd=str(self.sup / "chat")), str(self.sup / "chat"), {}, "chat")

    def test_guard_blocks_writes_outside_chat_and_every_change_command(self):
        for path in (self.state, self.sup / "vault" / "2026" / "11" / "x.md", self.sup / ".supervisor" / "chat" / "C-0001.json",
                     self.sup / "chat" / ".claude" / "settings.json"):
            with self.subTest(path=path):
                self.assertIn("chat-send", self.guard({"tool_name": "Write", "tool_input": {"file_path": str(path)}}))
        self.assertIsNone(self.guard({"tool_name": "Write", "tool_input": {"file_path": "request.txt"}}))
        for command in ("hc send w-0001 'push して'", "hc run --bg --label sv=worker claude x", "hc kill w-0001",
                        "hc interrupt w-0001", "python3 ../.supervisor/state_tool.py commit --state ../state.json --candidate c",
                        "python3 ../.supervisor/state_tool.py chat-reply --state ../state.json --id C-0001 --text x",
                        "sh -c 'python3 ../.supervisor/state_tool.py setup --dir ..'", "bash /s/skill/scripts/setup.sh --dir ..",
                        "/s/skill/scripts/setup.sh", "git -C /repo push",
                        "../.supervisor/svctl commit --state ../state.json --candidate c", "/plugin/build/svctl setup --dir ..",
                        "sh -c '../.supervisor/svctl setup --dir ..'", "env X=1 svctl chat-reply --id C-0001 --text x", "svctl session restart"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.guard({"tool_name": "Bash", "tool_input": {"command": command}}))
        for command in ("hc ls --all --json", "hc get sv --json", "hc read --lines 50 w-0001",
                        "python3 ../.supervisor/state_tool.py chat-send --state ../state.json --text-file request.txt",
                        "python3 ../.supervisor/state_tool.py chat-wait --state ../state.json --id C-0001",
                        "python3 ../.supervisor/state_tool.py digest --state ../state.json",
                        "../.supervisor/svctl digest --state ../state.json"):
            with self.subTest(command=command):
                self.assertIsNone(self.guard({"tool_name": "Bash", "tool_input": {"command": command}}))
        self.assertEqual(st.bash_violations("hc send w-0001 'continue'"), [])

    def test_setup_installs_the_chat_guard_and_brief(self):
        target = self.sup.parent / "fresh"
        env = dict(os.environ, HOME=str(self.sup.parent / "home"))
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        settings = json.loads((target / "chat" / ".claude" / "settings.json").read_text(encoding="utf-8"))
        command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn(f"guard --dir {target / 'chat'} --role chat", command)
        self.assertEqual(settings["model"], "opus")
        self.assertFalse({"disableClaudeAiConnectors", "autoCompactWindow"} & set(settings))
        brief = target / "chat" / "CLAUDE.md"
        self.assertEqual(brief.read_bytes(), (SKILL / "assets" / "chat-CLAUDE.md").read_bytes())
        brief.write_text("old", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True, env=env)
        self.assertIn(f"updated: {brief}", proc.stdout)
        self.assertIn(f"exists: {target / 'chat' / '.claude' / 'settings.json'}", proc.stdout)

    def test_setup_installs_the_launcher_and_restart_keeps_sv_and_managers(self):
        target = self.sup.parent / "fresh"
        env = dict(os.environ, HOME=str(self.sup.parent / "home"))
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True, env=env)
        launcher = target / "sv.sh"
        self.assertIn(f"created: {launcher}", proc.stdout)
        self.assertEqual(launcher.read_bytes(), (TESTS / "python" / "assets" / "sv.sh").read_bytes())
        self.assertTrue(os.access(launcher, os.X_OK))
        write = {"tool_name": "Write", "tool_input": {"file_path": str(target / "sv.sh")}, "cwd": str(target)}
        self.assertIsNotNone(st.guard_decision(write, str(target), {}))
        launcher.write_text("old", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True, env=env)
        self.assertIn(f"updated: {launcher}", proc.stdout)
        self.assertTrue(os.access(launcher, os.X_OK))

        rules = target / ".supervisor" / "core-rules.md"
        self.assertIn(f"exists: {rules}", proc.stdout)
        self.assertEqual(rules.read_bytes(), (SKILL / "references" / "core-rules.md").read_bytes())
        write["tool_input"]["file_path"] = str(rules)
        self.assertIsNotNone(st.guard_decision(write, str(target), {}))
        self.assertIn(f"core rules: {rules} ", st.digest(fixture_state(), str(target / "state.json")))
        self.assertNotIn("core rules:", st.digest(fixture_state(), str(self.sup / "state.json")))
        rules.write_text("RULES", encoding="utf-8")  # one line, so that the fakes log each call on one line

        # Fake hc and herdr-app record their argv; every terminal exists, at address t9, and `hc ls --json` lists one
        # manager (p-NNNN), an ignored legacy name (m-p-NNNN), and a worker. herdr-app fails on its first call, as when
        # the window does not know a terminal started a moment ago.
        bin_dir, log = self.sup.parent / "bin", self.sup.parent / "calls.log"
        bin_dir.mkdir()
        flag = self.sup.parent / "herdr-app-called"
        terminals = '{"terminals": [{"address": "t1", "name": "p-0001"}, {"address": "t2", "name": "m-p-0002"}, ' \
                    '{"address": "t3", "name": "w-0003"}, {"address": "t4"}]}'
        for name, out in (("hc", f'[ "$1" = get ] && echo \'{{"address": "t9"}}\'\n[ "$*" = "ls --json" ] && echo \'{terminals}\''),
                          ("herdr-app", f'[ -e "{flag}" ] || {{ touch "{flag}"; echo \'{{"error": "not yet"}}\'; exit 1; }}')):
            (bin_dir / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{out}\nexit 0\n', encoding="utf-8")
            (bin_dir / name).chmod(0o755)
        env["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        proc = subprocess.run([str(launcher), "restart"], capture_output=True, text=True, env=env, cwd=target)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(calls[:4], ["hc kill sv-watch", "hc rm sv-watch", "hc kill sv", "hc rm sv"])
        self.assertTrue(calls[4].startswith(f"hc run --bg --no-parent --name sv --cwd {target} env PATH="))
        self.assertTrue(calls[5].startswith("hc run --bg --name sv-watch --parent sv"))
        keep = "herdr-app do terminal.keep --terminal t9"
        self.assertEqual(calls[6:], ["hc get sv --json", keep, keep, "hc ls --all --json", "hc ls --json", "hc get p-0001 --json", keep,
                                     "hc ls"])
        self.assertNotIn("warning", proc.stderr)
        self.assertFalse(any("sv-chat" in c for c in calls))
        log.unlink()
        proc = subprocess.run([str(launcher), "start"], capture_output=True, text=True, env=env, cwd=target)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("use restart", proc.stderr)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["hc get sv"])


class HcGuardTest(unittest.TestCase):
    BLOCK = [
        "hc keys w-0001 enter",
        "hc exec 'ls'",
        "hc attach sv",
        "hc server stop",
        "hc update",
        "hc machine add vps",
        "hc file read /etc/hosts",
        "hc put w-0001 x.txt",
        "hc connect",
        "sh -c 'hc keys w-0001 down enter'",
        "python3 -c \"import subprocess; subprocess.run(['hc', 'keys', 'w-0001', 'enter'])\"",
        "hc run --bg --name w-0001 claude 'x'",
        "hc kill t1",
        "hc rm build",
        "hc rm m-p-0006",
        "hc send --force w-0001 yes",
    ]
    ALLOW = [
        "hc run --bg --json --name w-0001 --cwd /t --label sv=worker --label task=T-0001 --outlive-parent claude 'x'",
        "hc run --bg --name sv-watch --label=sv=watch python3 state_tool.py watch-vault --state s.json",
        "hc kill w-0001",
        "hc rm p-0006",
        "hc kill sv-watch",
        "hc send w-0001 'continue'",
        "hc ls --all --json",
        "hc get w-0001 --json",
        "hc read --lines 50 w-0001",
        "hc events --label sv=worker",
    ]

    def test_block(self):
        for command in self.BLOCK:
            with self.subTest(command=command):
                self.assertTrue(st.bash_violations(command))

    def test_allow(self):
        for command in self.ALLOW:
            with self.subTest(command=command):
                self.assertEqual(st.bash_violations(command), [])

    def test_single_quoted_send_text_is_data(self):
        for command in ("hc send w-0001 'Ask the user to run hc server start'",
                        "hc send w-0001 'Run `git push` when ready'",
                        "hc send w-0001 'a $(git push) b' && hc get w-0001 --json"):
            with self.subTest(command=command):
                self.assertEqual(st.bash_violations(command), [])
        for command in ('hc send w-0001 "hc server start"',
                        'hc send w-0001 "$(git push)"',
                        "hc send w-0001 'continue'; hc server start",
                        "hc send w-0001 'x' && python3 -c \"import subprocess; subprocess.run(['hc', 'keys', 'w-1'])\"",
                        "cat <<'EOF' > notes.json\n{\"log\": \"run hc server start\"}\nEOF"):
            with self.subTest(command=command):
                self.assertTrue(st.bash_violations(command))


def git(*argv, cwd):
    subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))


class WorktreeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.sup = self.root / "sup"
        self.sup.mkdir()
        self.trees = self.root / "trees"
        self.md = self.sup / "CLAUDE.md"
        self.md.write_text(f"## Locations\n- clone_root: {self.root / 'src'}\n- work_root: {self.root / 'work'}\n"
                           f"- worktree_root: {self.trees}\n", encoding="utf-8")
        self.repo = self.root / "src" / "repo-a"
        self.repo.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "a.txt").write_text("hello\n", encoding="utf-8")
        git("add", "a.txt", cwd=self.repo)
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init",
            cwd=self.repo)
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def prepare(self, branch="claude/t0001-fix", *extra):
        return self.run_cli("prepare-worktree", "--claude-md", str(self.md), "--repo", str(self.repo), "--branch", branch,
                            "--base", "main", *extra)

    def test_prepare_then_exists_then_remove(self):
        code, out, err = self.prepare()
        self.assertEqual(code, 0, err)
        got = json.loads(out)
        dest = self.trees / "repo-a" / "t0001-fix"
        self.assertEqual((got["status"], got["path"], got["branch"]), ("created", str(dest), "claude/t0001-fix"))
        self.assertTrue((dest / "a.txt").exists())
        self.assertEqual(json.loads(self.prepare()[1])["status"], "exists")
        (dest / "b.txt").write_text("x", encoding="utf-8")
        code, _, err = self.run_cli("remove-worktree", "--claude-md", str(self.md), "--path", str(dest))
        self.assertEqual(code, 1)
        self.assertIn("uncommitted", err)
        (dest / "b.txt").unlink()
        code, out, err = self.run_cli("remove-worktree", "--claude-md", str(self.md), "--path", str(dest))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["branch"], "claude/t0001-fix")
        self.assertFalse(dest.exists())
        branches = subprocess.run(["git", "-C", str(self.repo), "branch", "--list", "claude/t0001-fix"],
                                  capture_output=True, text=True).stdout
        self.assertIn("claude/t0001-fix", branches)

    def test_prepare_trusts_mise_configs_at_the_worktree_root(self):
        self.assertEqual(json.loads(self.prepare("claude/t0001-none")[1])["mise_trusted"], [])
        (self.repo / ".git" / "info" / "exclude").write_text(".mise.local.toml\n", encoding="utf-8")
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "post-checkout").write_text("#!/bin/sh\necho '[env]' > .mise.local.toml\n", encoding="utf-8")
        (hooks / "post-checkout").chmod(0o755)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        log = self.root / "mise.log"
        (bin_dir / "mise").write_text(f'#!/bin/sh\necho "$@" >> {log}\n', encoding="utf-8")
        (bin_dir / "mise").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}):
            code, out, err = self.prepare()
        self.assertEqual(code, 0, err)
        config = str(self.trees / "repo-a" / "t0001-fix" / ".mise.local.toml")
        self.assertEqual((json.loads(out)["mise_trusted"], json.loads(out)["mise_untrusted"]), ([config], []))
        self.assertEqual(log.read_text(encoding="utf-8"), f"trust --quiet {config}\n")
        with mock.patch.object(st.shutil, "which", return_value=None):
            code, out, err = self.prepare()
        self.assertEqual((code, json.loads(out)["mise_untrusted"]), (0, [config]))
        self.assertIn("mise is not on PATH", err)

    def test_prepare_refusals(self):
        self.assertEqual(self.prepare("bad..branch")[0], 1)
        self.assertEqual(self.prepare("claude/x", "--slug", "../escape")[0], 1)
        (self.trees / "repo-a" / "taken").mkdir(parents=True)
        code, _, err = self.prepare("claude/taken")
        self.assertEqual(code, 1)
        self.assertIn("is not a worktree", err)
        code, _, err = self.run_cli("prepare-worktree", "--claude-md", str(self.md), "--repo", str(self.root),
                                    "--branch", "claude/y", "--base", "main")
        self.assertEqual(code, 1)
        self.assertIn("not a git repository", err)

    def push_only(self, spoil=lambda origin, cloud: None):
        """Run the order of worker-prompt.md for a commit only on origin, after a cloud worker's push and `spoil`."""
        text = (SKILL / "references" / "worker-prompt.md").read_text(encoding="utf-8")
        order = text.split("\n## Push-only worker\n")[1].split("\n## Push follow-up\n")[0]
        normal, fetched = order.split("\n### Branch only on origin\n")
        blocks = [re.findall(r"```bash\n(.*?)```", part, re.S) for part in (normal, fetched)]
        (check, push), (take,) = blocks
        self.assertNotIn("force", push + take)
        out = lambda *argv, cwd: subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
        ident = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        origin, cloud, branch = self.root / "origin.git", self.root / "cloud", "claude/t0001-cloud"
        git("clone", "-q", "--bare", str(self.repo), str(origin), cwd=self.root)
        git("remote", "add", "origin", str(origin), cwd=self.repo)
        self.assertEqual(self.prepare(branch)[0], 0)
        git("clone", "-q", str(origin), str(cloud), cwd=self.root)
        git(*ident, "commit", "-q", "--allow-empty", "-m", "work", cwd=cloud)
        git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=cloud)
        commit = out("rev-parse", "HEAD", cwd=cloud)
        spoil(origin, cloud)
        before = out("for-each-ref", cwd=origin)
        code, printed, err = self.prepare("claude/push-1")
        self.assertEqual(code, 0, err)
        tree = json.loads(printed)["path"]
        start = out("rev-parse", "HEAD", cwd=tree)

        def run(block):
            block = textwrap.dedent(block).replace("{branch}", branch).replace("{commit}", commit)
            return subprocess.run(["bash", "-c", block], cwd=tree, capture_output=True, text=True)
        self.assertNotIn(commit, run(check).stdout, "the local branch never gets the commits of a cloud worker")
        took = run(take)
        self.assertEqual(out("status", "--porcelain", cwd=tree), "")
        head = out("rev-parse", "HEAD", cwd=tree)
        if took.returncode == 0:
            self.assertEqual((head, took.stdout.split()[-1]), (commit, commit))
            pushed = run(push)
            self.assertEqual(pushed.returncode, 0, pushed.stderr)
        else:
            self.assertEqual(head, start)
        self.assertEqual(out("for-each-ref", cwd=origin), before)
        return took

    def test_push_only_worker_takes_over_a_branch_only_on_origin(self):
        self.assertEqual(self.push_only().returncode, 0)

    def test_push_only_worker_takes_over_without_a_local_branch(self):
        def spoil(origin, cloud):
            git("worktree", "remove", str(self.trees / "repo-a" / "t0001-cloud"), cwd=self.repo)
            git("branch", "-D", "claude/t0001-cloud", cwd=self.repo)
        self.assertEqual(self.push_only(spoil).returncode, 0)

    def test_push_only_worker_stops_when_the_fetched_head_differs(self):
        def spoil(origin, cloud):
            git("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "commit", "-q",
                "--allow-empty", "-m", "later", cwd=cloud)
            git("push", "-q", "origin", "HEAD:refs/heads/claude/t0001-cloud", cwd=cloud)
        took = self.push_only(spoil)
        self.assertNotEqual(took.returncode, 0)
        self.assertEqual(len(took.stdout.split()), 1, "the fetched commit is printed for the blocker")

    def test_push_only_worker_stops_when_the_branch_is_not_on_origin(self):
        took = self.push_only(lambda origin, cloud: git("branch", "-D", "claude/t0001-cloud", cwd=origin))
        self.assertNotEqual(took.returncode, 0)
        self.assertIn("claude/t0001-cloud", took.stderr)

    def test_push_only_worker_stops_when_the_local_branch_has_other_commits(self):
        took = self.push_only(lambda origin, cloud: git(
            "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "commit", "-q",
            "--allow-empty", "-m", "local", cwd=self.trees / "repo-a" / "t0001-cloud"))
        self.assertNotEqual(took.returncode, 0)

    def test_remove_only_under_worktree_root(self):
        code, _, err = self.run_cli("remove-worktree", "--claude-md", str(self.md), "--path", str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("not under worktree_root", err)

    def test_worktree_root_must_not_nest(self):
        self.md.write_text(f"## Locations\n- clone_root: {self.root / 'src'}\n- worktree_root: {self.root / 'src' / 't'}\n",
                           encoding="utf-8")
        code, _, err = self.prepare()
        self.assertEqual(code, 1)
        self.assertIn("nested", err)


class ObsidianVaultTest(unittest.TestCase):
    """The vault, dashboard and template folder from ## Locations, note props from ## Note props, supervised tags."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.sup = self.root / "sup"
        self.sup.mkdir()

    def claude_md(self, text):
        (self.sup / "CLAUDE.md").write_text(text, encoding="utf-8")

    def test_vault_keys_are_optional_and_checked(self):
        self.assertEqual(st.vault_locations(str(self.sup)), (str(self.sup / "vault"), "Supervisor.md", "_templates"))
        self.claude_md(f"## Locations\n- vault: {self.root}/memo\n- dashboard: _sv/Board.md\n- templates: _plugin/type\n")
        self.assertEqual(st.vault_locations(str(self.sup)), (str(self.root / "memo"), "_sv/Board.md", "_plugin/type"))
        for bad in ("- dashboard: /abs.md", "- dashboard: board", "- templates: ../x", "- vault: memo"):
            self.assertTrue(st.parse_locations(f"## Locations\n{bad}\n")[1], bad)
        self.claude_md(f"## Locations\n- vault: {self.root}/src/memo\n- clone_root: {self.root}/src\n")
        with self.assertRaisesRegex(st.StateError, "nested"):
            st.vault_locations(str(self.sup))

    def test_setup_creates_only_the_dashboard_in_the_configured_vault(self):
        memo = self.root / "memo"
        self.claude_md(f"## Locations\n- vault: {memo}\n- dashboard: _sv/Board.md\n- templates: _plugin/type\n")
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(self.sup)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        board = (memo / "_sv" / "Board.md").read_text(encoding="utf-8")
        self.assertIn('file.hasTag("supervised")', board)
        self.assertIn("""'!file.inFolder("_plugin/type")'""", board)
        self.assertEqual(sorted(p.relative_to(memo).as_posix() for p in memo.rglob("*")),
                         ["_sv", "_sv/Board.md"])
        self.assertFalse((self.sup / "vault").exists())

    def test_setup_vault_option_writes_a_missing_vault_and_keeps_an_existing_one(self):
        memo, other = self.root / "memo", self.root / "other"
        (self.sup / "CLAUDE.md").unlink(missing_ok=True)
        setup = [sys.executable, str(SCRIPT), "setup", "--dir", str(self.sup), "--vault"]
        proc = subprocess.run(setup + [str(memo)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(st.vault_locations(str(self.sup))[0], str(memo))
        self.assertTrue((memo / "Supervisor.md").exists())
        self.assertFalse((self.sup / "vault").exists())
        proc = subprocess.run(setup + [str(other)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"kept: vault {memo} (not {other}", proc.stdout)
        self.assertEqual(st.vault_locations(str(self.sup))[0], str(memo))
        self.assertFalse(other.exists())
        proc = subprocess.run(setup + ["memo"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--vault must be an absolute path", proc.stderr)

    def test_index_skips_the_dashboard_and_the_template_folder(self):
        vault = self.root / "memo"
        for rel in ("_sv/Board.md", "_plugin/type/supervised-task.md", "2026/11/20261111_090000.md"):
            (vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (vault / rel).write_text('---\nuid: "20261111_090000"\n---\n', encoding="utf-8")
        texts, _ = st._index_vault(str(vault), "_sv/Board.md", "_plugin/type")
        self.assertEqual(list(texts), ["2026/11/20261111_090000.md"])

    def test_guard_protects_the_configured_vault(self):
        memo = self.root / "memo"
        memo.mkdir()
        self.claude_md(f"## Locations\n- vault: {memo}\n")
        found = st.path_violation(str(memo / "a.md"), str(self.sup), str(self.sup), str(self.root / "config"), [str(self.root)])
        self.assertIn("vault notes are written only by svctl commit", found)

    def test_note_props(self):
        props, errors = st.parse_note_props("## Note props\n- done: para=Archive, completed_at={now}, archived_at={now}\n"
                                            "- archived: para=Archive, archived_at={now}\n- now_format: YYYY-MM-DDTHH:mm:ss\n")
        self.assertEqual(errors, [])
        now = "2026-11-11T10:20:30+09:00"
        self.assertEqual(st._date_props("done", now, props),
                         {"para": "Archive", "completed_at": "2026-11-11T10:20:30", "archived_at": "2026-11-11T10:20:30"})
        self.assertEqual(st._date_props("in progress", now, props), {})
        self.assertEqual(st._reset_props({"para": "Archive", "completed_at": "x", "archived_at": None}, props),
                         {"para": "Project", "completed_at": None})
        self.assertEqual(st._date_props("done", now), {"completed_at": "2026-11-11 10:20:30"})
        for bad in ("- done: status=done", "- done: para", "- now_format: %Y", "- when: x"):
            self.assertTrue(st.parse_note_props(f"## Note props\n{bad}\n")[1], bad)

    def test_commit_writes_the_configured_props_and_resets_them(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1)
        env.save()
        (env.dir / "CLAUDE.md").write_text("## Note props\n- archived: para=Archive, archived_at={now}\n"
                                           "- now_format: YYYY-MM-DDTHH:mm:ss\n", encoding="utf-8")
        cand = env.load()
        find(cand["tasks"], "T-0020")["cancel"] = {"at": NOW, "reason": "不要"}
        find(cand["workers"], "w-0020").update(intended_state="terminated", observed_state="terminated")
        code, out, err = env.commit(cand)
        self.assertEqual(code, 0, err)
        props = st.parse_frontmatter(env.text(U1))[0]
        self.assertEqual((props["status"], props["para"]), ("archived", "Archive"))
        self.assertRegex(props["archived_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def start_env(self, claude_md=""):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1)
        find(env.state["workers"], "w-0020").update(intended_state="queued", observed_state="none", session_id=None)
        env.save()
        if claude_md:
            (env.dir / "CLAUDE.md").write_text(claude_md, encoding="utf-8")
        return env

    def observe(self, env, observed, edit=lambda cand: None):
        cand = env.load()
        find(cand["workers"], "w-0020").update(intended_state="running", observed_state=observed, session_id=SID)
        edit(cand)
        code, _, err = env.commit(cand)
        self.assertEqual(code, 0, err)
        return st.parse_frontmatter(env.text(U1))[0]

    def test_started_at_is_the_first_start_of_a_worker(self):
        env = self.start_env("## Note props\n- now_format: YYYY-MM-DDTHH:mm:ss\n")
        self.assertEqual(env.commit()[0], 0)
        self.assertFalse(st.parse_frontmatter(env.text(U1))[0].get("started_at"))
        props = self.observe(env, "running")
        self.assertRegex(props["started_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
        self.assertIsNone(props["start_date"])
        first = "2026-01-02 03:04:05"
        env.put(U1, st.set_props(env.text(U1), {"started_at": first}))
        self.assertEqual(self.observe(env, "idle")["started_at"], first)
        # A value the user emptied after the start is not written again.
        env.put(U1, st.set_props(env.text(U1), {"started_at": None}))
        self.assertIsNone(self.observe(env, "running")["started_at"])

    def test_started_at_keeps_a_value_written_by_hand(self):
        env = self.start_env()
        env.put(U1, st.set_props(env.text(U1), {"started_at": "2026-01-02"}))
        self.assertEqual(self.observe(env, "running")["started_at"], "2026-01-02")

    def test_started_at_is_written_on_a_held_note(self):
        env = self.start_env()
        hold = {"at": NOW, "status": "in progress", "assignee": "user", "reason": "pause"}
        props = self.observe(env, "running", lambda cand: find(cand["tasks"], "T-0020").update(user_hold=hold))
        self.assertTrue(props["started_at"])

    def test_just_started(self):
        def task(*observed, **kw):
            workers = [{"id": f"w-{i}", "observed_state": o} for i, o in enumerate(observed)]
            return {"tasks": [dict(id="T-1", worker_ids=[w["id"] for w in workers], **kw)], "workers": workers}

        def started(before, after):
            return st._just_started("task", after["tasks"][0], {w["id"]: w for w in after["workers"]}, before)

        empty = {"tasks": [], "workers": []}
        self.assertTrue(started(empty, task("running")))
        self.assertTrue(started(task("none"), task("terminated")))
        self.assertFalse(started(task("none"), task("missing")))
        self.assertFalse(started(empty, task()))
        self.assertFalse(started(task("terminated", "none"), task("terminated", "running")))
        self.assertFalse(started(task("missing", "none"), task("missing", "running")))
        self.assertFalse(started(task("none", art_from=2), task("running", art_from=2)))

        def project(observed, **kw):
            return {"id": "P-1", "manager": dict(observed_state=observed, **kw)}

        self.assertTrue(st._just_started("project", project("running"), {}, {"projects": [project("none")]}))
        self.assertFalse(st._just_started("project", project("idle"), {}, {"projects": [project("running")]}))
        replaced = {"previous_session_ids": ["s-0"]}
        self.assertFalse(st._just_started("project", project("running", **replaced), {}, {"projects": [project("none", **replaced)]}))

    # agent_cost

    def transcript(self, env, sid, *entries, sub=None):
        path = env.dir / "cfg" / "projects" / "-repo-a" / (f"{sid}/subagents/{sub}.jsonl" if sub else f"{sid}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in entries), encoding="utf-8")
        return path

    @staticmethod
    def response(mid, model="claude-opus-5-6", **usage):
        return {"type": "assistant", "message": {"id": mid, "model": model, "usage": usage}}

    @staticmethod
    def total(usd, sid=SID, **kw):
        return {"type": "cost-state", "sessionId": sid, "totalCostUSD": usd, **kw}

    def finish(self, env, *workers, task_id="T-0020", ops=None, **task):
        """Archive the task (cancelled, so that no delivery is needed) with these worker records."""
        cand = env.load()
        item = find(cand["tasks"], task_id)
        base = find(cand["workers"], item["worker_ids"][0])
        for i, kw in enumerate(workers):
            worker = base if i == 0 else copy.deepcopy(base)
            worker.update(intended_state="terminated", observed_state="terminated", runtime="herdr", session_id=SID)
            worker.update(kw)
            if i:
                worker.update(id=f"w-9{i:03}", handle=f"w-9{i:03}")
                item["worker_ids"].append(worker["id"])
                cand["workers"].append(worker)
        item.update(cancel={"at": NOW, "reason": "不要"}, **task)
        with mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(env.dir / "cfg")):
            code, _, err = env.commit(cand, ops)
        self.assertEqual(code, 0, err)
        self.assertEqual(env.load()["tasks"], [])
        return st.parse_frontmatter(env.text(U1))[0]

    def cost_env(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1)
        env.save()
        return env

    def test_agent_cost_is_the_recorded_total_of_all_sessions(self):
        env, other = self.cost_env(), str(uuid.uuid4())
        self.transcript(env, SID, self.response("m1", output_tokens=1), self.total(1.0), self.response("m2", output_tokens=1), self.total(1.931))
        self.transcript(env, other, self.total(2.5, other))
        props = self.finish(env, {}, {"session_id": other}, {"session_id": other})
        self.assertEqual(props["agent_cost"], "4.43")
        self.assertNotIn("agent_cost_estimated", props)
        self.assertIn("\nagent_cost: 4.43\n", env.text(U1))
        self.assertNotIn("agent_cost was not recorded", env.text(U1))

    def test_agent_cost_is_estimated_without_a_total(self):
        env = self.cost_env()
        self.transcript(env, SID, self.response("m1", output_tokens=5), self.response("m1", output_tokens=100_000),
                        {"type": "assistant", "message": {"id": "s", "model": "<synthetic>", "usage": {}}})
        self.transcript(env, SID, self.response("m2", "claude-haiku-4-5-20251001", input_tokens=1_000_000), sub="agent-1")
        props = self.finish(env, {})
        self.assertEqual((props["agent_cost"], props["agent_cost_estimated"]), ("3.0", True))

    def test_session_cost_uses_a_total_only_when_it_covers_the_session(self):
        env = self.cost_env()
        late = self.response("m2", output_tokens=100_000)
        path = self.transcript(env, SID, self.total(5.0), late)
        self.assertEqual(st.session_cost(path), (5.0, True))
        self.transcript(env, SID, self.total(0.5), late)
        self.assertEqual(st.session_cost(path), (2.0, True))
        self.transcript(env, SID, late, self.total(5.0, hasUnknownModelCost=True))
        self.assertEqual(st.session_cost(path), (2.0, True))
        self.transcript(env, SID, late, self.total(5.0, "another-session"))
        self.assertEqual(st.session_cost(path), (2.0, True))
        self.transcript(env, SID, self.response("m1", "claude-new-9", output_tokens=1))
        self.assertEqual(st.session_cost(path), (None, ("price", "claude-new-9")))
        self.transcript(env, SID, {"type": "user"})
        self.assertEqual(st.session_cost(path), (None, ("usage", None)))

    def test_request_cost(self):
        def cost(model="claude-opus-5-6", **usage):
            value = st.request_cost(self.response("m", model, **usage)["message"])
            return value if value is None else round(value, 6)

        self.assertEqual(cost(input_tokens=1_000_000, cache_read_input_tokens=1_000_000, output_tokens=1_000_000), 24.2)
        self.assertEqual(cost(cache_creation_input_tokens=3_000_000, cache_creation={"ephemeral_1h_input_tokens": 1_000_000}), 18.0)
        self.assertEqual(cost(output_tokens=1_000_000, speed="fast"), 40.0)
        self.assertEqual(cost(output_tokens=1_000_000, inference_geo="us"), 22.0)
        self.assertEqual(cost(server_tool_use={"web_search_requests": 3}), 0.03)
        self.assertEqual(cost("claude-haiku-5-5", input_tokens=100_000), 0.01)
        self.assertEqual(cost("claude-haiku-5-5", input_tokens=100_000, cache_read_input_tokens=100_000), 0.055)
        self.assertIsNone(cost("claude-sonnet-5-6", output_tokens=1, speed="fast"))
        self.assertIsNone(cost(output_tokens=1, speed="turbo"))
        self.assertIsNone(cost(None))

    def test_agent_cost_stays_empty_with_the_reason_when_a_session_is_unknown(self):
        cloud = {"runtime": "cloud", "session_id": "session_01"}
        for worker, reason in ((cloud, "w-9001 (the transcript of a cloud session is not on this machine)"),
                               ({"session_id": str(uuid.uuid4())}, "w-9001 (its transcript is missing or cannot be read)")):
            env = self.cost_env()
            self.transcript(env, SID, self.total(1.0))
            props = self.finish(env, {}, worker, ops={U1: [{"op": "log", "text": "取り消しました"}]})
            self.assertIsNone(props.get("agent_cost"))
            log = note_section(env.text(U1), "ログ")
            self.assertIn(f"agent_cost was not recorded: {reason}", log)
            self.assertIn("取り消しました", log)
        env = self.cost_env()
        self.transcript(env, SID, {"type": "assistant", "message": {"id": "m", "model": "claude-opus-5-6", "usage": {"input_tokens": "x"}}})
        self.assertIsNone(self.finish(env, {}).get("agent_cost"))
        self.assertIn("cannot be read", env.text(U1))

    def test_agent_cost_texts_have_the_same_keys_in_both_languages(self):
        self.assertEqual(set(st.AGENT_COST_TEXT["ja"]), set(st.AGENT_COST_TEXT["en"]))

    def test_agent_cost_ignores_sessions_that_never_started(self):
        env = self.cost_env()
        self.transcript(env, SID, self.total(1.0))
        props = self.finish(env, {}, {"session_id": str(uuid.uuid4()), "observed_state": "missing", "last_report": None},
                            {"session_id": None, "observed_state": "missing", "last_report": None})
        self.assertEqual(props["agent_cost"], "1.0")

    def test_agent_cost_stays_empty_when_no_session_ran(self):
        env = self.cost_env()
        self.assertIsNone(self.finish(env, {"observed_state": "missing", "last_report": None}).get("agent_cost"))
        self.assertNotIn("agent_cost was not recorded", env.text(U1))

    def test_agent_cost_of_a_reopened_task_adds_the_new_workers(self):
        def reopened(props, *entries, **worker):
            env = self.cost_env()
            env.put(U1, st.set_props(env.text(U1), props))
            self.transcript(env, SID, *entries)
            return self.finish(env, worker, art_from=2), env.text(U1)

        props, _ = reopened({"agent_cost": 1.5, "agent_cost_estimated": True}, self.total(2.0))
        self.assertEqual((props["agent_cost"], props["agent_cost_estimated"]), ("3.5", True))
        self.assertEqual(reopened({"agent_cost": 2}, self.total(2.0))[0]["agent_cost"], "4.0")
        props, text = reopened({}, self.total(2.0))
        self.assertIsNone(props.get("agent_cost"))
        self.assertIn("the cost of the work before the reopening is not recorded", text)
        props, _ = reopened({"agent_cost": 1.5, "agent_cost_estimated": True}, {"type": "user"})
        self.assertEqual((props["agent_cost"], props["agent_cost_estimated"]), (None, None))
        unstarted = {"w-1": {"session_id": SID, "observed_state": "none"}}
        self.assertEqual(st.agent_cost_changes({"worker_ids": ["w-1"], "art_from": 2}, unstarted, {"agent_cost": "1.5"}, "en"), ({}, None))

    def test_agent_cost_keeps_a_value_written_by_hand(self):
        env = self.cost_env()
        env.put(U1, st.set_props(env.text(U1), {"agent_cost": 9}))
        self.transcript(env, SID, self.total(2.0))
        self.assertEqual(self.finish(env, {})["agent_cost"], "9")

    def test_agent_cost_is_written_once_when_the_note_write_is_replayed(self):
        env = self.cost_env()
        self.transcript(env, SID, self.total(2.0))
        patch, _ = failing_writes({1}, OSError)
        with patch:
            self.assertIsNone(self.finish(env, {}).get("agent_cost"))
        self.assertEqual(env.commit()[0], 0)
        self.assertEqual(st.parse_frontmatter(env.text(U1))[0]["agent_cost"], "2.0")
        self.assertEqual(env.commit()[0], 0)
        self.assertEqual(st.parse_frontmatter(env.text(U1))[0]["agent_cost"], "2.0")

    def test_supervised_tags(self):
        self.assertEqual(st.note_kind({"tags": ["task"]}), None)
        self.assertEqual(st.note_kind({"tags": ["supervised"]}), "task")
        self.assertEqual(st.note_kind({"tags": ["supervised", "project", "task"]}), "project")

    def test_check_template(self):
        good = '---\ntitle: ""\ntags: ["supervised", "work/sre"]\nstatus: backlog\nassignee: user\nsummary: null\n---\n## 概要\n\n## ログ\n'
        self.assertEqual(st.template_errors(good, "task"), [])
        self.assertEqual(len(st.template_errors(good, "project")), 2)
        project = good.replace('"supervised"', '"supervised", "project", "task"').replace("## ログ", st.PROJECT_TASKS_SECTION + "\n## ログ")
        self.assertEqual(st.template_errors(project, "project"), [])
        unsorted = project.replace(st.PROJECT_TASKS_SECTION, "")
        self.assertEqual(len(st.template_errors(unsorted, "project")), 1)
        self.assertEqual(len(st.template_errors(project.replace("direction: DESC", "direction: ASC"), "project")), 1)
        self.assertIn("order", st.template_errors(good.replace("## ログ", "## アクション\n\n## サブタスク"), "task")[0])
        bad = '---\ntags: ["task"]\nstatus: backlog\nassignee: agent\n---\n## メモ\n'
        self.assertEqual(len(st.template_errors(bad, "task")), 5)
        for kind, uid in (("task", "U"), ("project", "U")):
            self.assertEqual(st.template_errors(st.new_note_text(uid, "t", kind, "backlog", "user", "2026-11-17T00:00:00"), kind), [])

    def test_setup_reports_outdated_note_templates(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sup"
            templates = target / "vault" / "_templates"
            templates.mkdir(parents=True)
            (templates / "task.md").write_text(st.new_note_text("U", "t", "task", "backlog", "user", "2026-11-17T00:00:00"), encoding="utf-8")
            (templates / "project.md").write_text('---\ntags: ["supervised", "project", "task"]\nstatus: backlog\nassignee: user\n---\n## 概要\n', encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(target)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            outdated = [l for l in proc.stdout.splitlines() if l.startswith("outdated:")]
            self.assertEqual(len(outdated), 1, proc.stdout)
            self.assertIn("project.md (", outdated[0])


class SharedVaultRootTest(unittest.TestCase):
    """`root` and `reference` in ## Locations. The guard runs with an empty TMPDIR, so the system temp folder these
    paths sit in is not allowed as a temp dir."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.sup = self.base / "sup"
        self.sup.mkdir()
        self.v = self.base / "v"
        self.config = self.base / "config"
        self.ref = self.base / "ref" / "work.md"
        self.ref.parent.mkdir()
        self.ref.write_text("ref\n", encoding="utf-8")

    def claude_md(self, *lines):
        (self.sup / "CLAUDE.md").write_text("## Locations\n" + "".join(f"- {l}\n" for l in lines), encoding="utf-8")

    def env(self):
        env = VaultEnv(self, self.sup)
        env.vault = self.v / "sv1"
        env.vault.mkdir(parents=True, exist_ok=True)
        self.claude_md(f"vault: {self.v}", "root: sv1")
        return env

    def guard(self, path, role=None, tool="Edit"):
        payload = {"tool_name": tool, "tool_input": {"file_path": str(path)}, "cwd": str(self.sup)}
        return st.guard_decision(payload, str(self.sup), {"CLAUDE_CONFIG_DIR": str(self.config), "TMPDIR": ""}, role)

    def test_parse_root_and_reference(self):
        self.assertEqual(st.parse_locations("## Locations\n- root: sv1\n- reference: ~/r.md\n- templates: _t/sv\n")[0],
                         {"root": "sv1", "reference": "~/r.md", "templates": "_t/sv"})
        for bad in ("- root: /sv1", "- root: ../sv1", "- root: ~/sv1", "- root: sv1.md", "- reference: ref/work.md",
                    "- root: _templates", "- root: _templates/sv", "- templates: sv1\n- root: sv1"):
            self.assertTrue(st.parse_locations(f"## Locations\n{bad}\n")[1], bad)
        self.assertFalse(st.parse_locations("## Locations\n- templates: sv1/_t\n- root: sv1\n")[1])
        self.assertNotIn("root", st.LOCATION_KEYS)
        self.assertNotIn("reference", st.LOCATION_KEYS)

    def test_guard_keeps_the_configured_vault_blocked_when_reference_is_invalid(self):
        self.claude_md("vault: " + str(self.sup / "myvault"), "root: sv1", f"reference: {self.sup / 'bad.md'}")
        self.assertIsNotNone(self.guard(self.sup / "myvault" / "sv1" / "2026" / "11" / "x.md"))
        self.assertIsNotNone(self.guard(self.sup / "myvault" / "y.md"))

    def test_notes_root(self):
        self.assertEqual(st.notes_root(str(self.sup)), (str(self.sup / "vault"), "", None))
        self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {self.ref}")
        self.assertEqual(st.notes_root(str(self.sup)), (str(self.v / "sv1"), "sv1", str(self.ref)))
        self.assertEqual(st.vault_locations(str(self.sup)), (str(self.v), "sv1/Supervisor.md", "_templates"))
        for inside in (self.sup / "state.json", self.sup / ".claude/settings.json", self.sup / ".supervisor/state_tool.py",
                       self.sup / "sv.sh", self.v / "sv1/2026/11/x.md"):
            self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {inside}")
            with self.subTest(inside=inside), self.assertRaisesRegex(st.StateError, "must be outside"):
                st.notes_root(str(self.sup))

    def test_notes_are_created_and_scanned_only_under_the_root(self):
        env = self.env()
        env.add_task("T-0020", "w-0020", U1)
        env.save()
        self.assertTrue((self.v / "sv1" / st._new_note_path(U1)).exists())
        (self.v / "other").mkdir()
        (self.v / "other/x.md").write_text(st.new_note_text("20261110_080000", "外", "task", "backlog", "agent", NOW), encoding="utf-8")
        self.assertEqual(env.scan(), {"events": [], "warnings": []})
        code, out, err = env.run("new-note", "--state", str(env.state_path), "--kind", "project", "--count", "2")
        project_note, task_note = json.loads(out)
        self.assertEqual(project_note["path"], st._new_note_path(project_note["uid"]))
        cand = env.load()
        to_v2(add_project(cand), "projects", project_note["uid"])["manager"].update(intended_state="queued", observed_state="none")
        git_task(cand, "T-0022", "w-0022")
        find(cand["workers"], "w-0022").update(cwd="/repo/c", intended_state="queued", observed_state="none", session_id=None)
        to_v2(find(cand["tasks"], "T-0022"), "tasks", task_note["uid"])["project_id"] = "P-0001"
        code, out, err = env.commit(cand, {
            project_note["uid"]: [{"op": "create", "uid": project_note["uid"], "title": "P", "kind": "project",
                                   "status": "in progress", "assignee": "agent", "request": "p https://github.com/org/repo/issues/1"}],
            task_note["uid"]: [{"op": "create", "uid": task_note["uid"], "title": "T", "kind": "task", "status": "in progress",
                                "assignee": "agent", "request": "t", "parent": project_note["uid"]}]})
        self.assertEqual(code, 0, err)
        project_text = (self.v / "sv1" / project_note["path"]).read_text(encoding="utf-8")
        self.assertEqual(project_text.count(st.PROJECT_TASKS_FILTER), 2)
        props = st.parse_frontmatter((self.v / "sv1" / task_note["path"]).read_text(encoding="utf-8"))[0]
        self.assertTrue(props["parent"].startswith(f"[[{project_note['uid']}"), props["parent"])
        self.assertFalse((self.v / project_note["path"]).exists())
        code, out, err = env.run("note-show", "--state", str(env.state_path), "--uid", task_note["uid"])
        self.assertEqual(json.loads(out)["abs_path"], str(self.v / "sv1" / task_note["path"]), err)
        proc = subprocess.run([sys.executable, str(SCRIPT), "digest", "--state", str(env.state_path)], capture_output=True, text=True)
        self.assertNotIn("外", proc.stdout)
        self.assertNotIn("reference:", proc.stdout)

    def test_uids_are_taken_only_in_the_root(self):
        env = self.env()
        env.save()
        (self.v / "2026/11").mkdir(parents=True)
        (self.v / "2026/11/20261110_090000.md").write_text('---\nuid: "20261110_090000"\n---\n', encoding="utf-8")

        class Fixed(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 10, 9, 0, 0)
        with mock.patch.object(st, "datetime", Fixed):
            code, out, err = env.run("new-note", "--state", str(env.state_path), "--kind", "task")
        self.assertEqual(json.loads(out)["uid"], "20261110_090000", err)

    def test_missing_root_folder(self):
        env = self.env()
        env.add_task("T-0020", "w-0020", U1)
        env.save()
        shutil.rmtree(self.v / "sv1")
        code, _, err = env.run("notes-scan", "--state", str(env.state_path))
        self.assertEqual(code, 1)
        self.assertIn("does not exist", err)
        code, _, err = env.commit()
        self.assertEqual(code, 1)
        self.assertIn("does not exist", err)
        proc = subprocess.run([sys.executable, str(SCRIPT), "digest", "--state", str(env.state_path)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn(f"{U1} ({st._new_note_path(U1)})", proc.stdout)

    def test_setup_places_the_dashboard_in_the_root(self):
        self.claude_md(f"vault: {self.v}", "root: sv1")
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(self.sup)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        board = (self.v / "sv1/Supervisor.md").read_text(encoding="utf-8")
        self.assertEqual(board, st.dashboard_note("_templates", root="sv1"))
        self.assertEqual(board.count("type: kanban"), 3)
        self.assertEqual(board.count('    - file.inFolder("sv1")\n'), 3)
        self.assertFalse((self.v / "Supervisor.md").exists())
        self.assertNotIn("inFolder(\"sv1\")", st.dashboard_note("_templates"))

    def test_setup_creates_the_root_when_the_dashboard_is_outside(self):
        env = VaultEnv(self, self.sup)
        env.vault = self.v / "sv1"
        env.save()
        self.claude_md(f"vault: {self.v}", "root: sv1", "dashboard: Board.md")
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(self.sup)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.v / "Board.md").exists())
        self.assertTrue((self.v / "sv1").is_dir())
        self.assertEqual(env.run("notes-scan", "--state", str(env.state_path))[0], 0)

    def test_index_skips_the_dashboard_and_templates_inside_the_root(self):
        env = self.env()
        env.save()
        self.claude_md(f"vault: {self.v}", "root: sv1", "templates: sv1/_t")
        for rel in ("sv1/Supervisor.md", "sv1/_t/task.md", "sv1/2026/11/20261111_090000.md", "x.md"):
            (self.v / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.v / rel).write_text('---\nuid: "20261111_090000"\n---\n', encoding="utf-8")
        notes_dir, texts, _ = st._vault_index(str(env.state_path))
        self.assertEqual((notes_dir, list(texts)), (str(self.v / "sv1"), ["2026/11/20261111_090000.md"]))

    def test_attach_copies_into_the_vault_attachments(self):
        env = self.env()
        env.add_task("T-0020", "w-0020", U1)
        env.save()
        src = self.sup / ".supervisor/figures/w-0020"
        src.mkdir(parents=True)
        (src / "a.png").write_bytes(b"png")
        code, out, err = env.run("attach", "--state", str(env.state_path), "--uid", U1, "--worker", "w-0020", "--file", str(src / "a.png"))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)[0]["path"], f"{st.ATTACHMENTS_DIR}/{U1}/a.png")
        self.assertTrue((self.v / st.ATTACHMENTS_DIR / U1 / "a.png").exists())

    def test_guard_covers_the_root(self):
        self.claude_md(f"vault: {self.v}", "root: sv1")
        self.assertIn("vault notes are written only by svctl commit", self.guard(self.v / "sv1/2026/11/x.md"))
        self.assertIn("outside the supervisor directory", self.guard(self.v / "CLAUDE.md"))
        self.claude_md("root: sv1")
        self.assertIsNone(self.guard(self.sup / "vault/other.md"))
        self.assertIn("vault notes are written only by svctl commit", self.guard(self.sup / "vault/sv1/x.md"))

    def test_guard_allows_only_the_reference_file(self):
        self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {self.ref}")
        for tool in ("Edit", "Write"):
            self.assertIsNone(self.guard(self.ref, tool=tool))
        for path in (self.ref.parent / "other.md", self.ref.parent / "sub/work.md", self.ref.parent, self.base / "work.md",
                     self.v / "other.md"):
            self.assertIn("outside the supervisor directory", self.guard(path), path)
        self.assertIn("vault notes are written only by svctl commit", self.guard(self.v / "sv1/x.md"))
        link = self.base / "link.md"
        link.symlink_to(self.ref)
        self.assertIsNone(self.guard(link))
        for role in ("manager", "chat"):
            self.assertIn("outside the supervisor directory", self.guard(self.ref, role=role))
        self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {self.ref}", "cache: /x")
        self.assertIn("outside the supervisor directory", self.guard(self.ref))

    def test_guard_compares_the_resolved_reference(self):
        target = self.base / "real.md"
        target.write_text("r\n", encoding="utf-8")
        self.ref.unlink()
        self.ref.symlink_to(target)
        self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {self.ref}")
        self.assertIsNone(self.guard(self.ref))
        self.assertIsNone(self.guard(target))

    def test_reference_never_opens_protected_files(self):
        settings = self.config / "settings.json"
        self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {settings}")
        self.assertIn("inside Claude's configuration directory", self.guard(settings))
        for protected in (self.sup / "state.json", self.sup / ".claude/settings.json"):
            self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {protected}")
            self.assertIn("written only by setup or commit", self.guard(protected))
            # Even a reference that slipped past the Locations check is denied before the final branch.
            with mock.patch.object(st, "notes_root", return_value=(str(self.v / "sv1"), "sv1", str(protected))):
                self.assertIn("written only by setup or commit", self.guard(protected))
        note = self.v / "sv1/x.md"
        with mock.patch.object(st, "notes_root", return_value=(str(self.v / "sv1"), "sv1", str(note))):
            self.assertIn("vault notes are written only by svctl commit", self.guard(note))

    def test_digest_shows_the_reference(self):
        env = self.env()
        env.save()

        def digest():
            proc = subprocess.run([sys.executable, str(SCRIPT), "digest", "--state", str(env.state_path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0)
            return [l for l in proc.stdout.splitlines() if l.startswith("reference:")]
        self.assertEqual(digest(), [])
        self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {self.ref}")
        self.assertEqual(digest(), [f"reference: {self.ref} (read it at session start; you may append what you learn)"])
        self.ref.unlink()
        self.assertEqual(digest(), [f"reference: {self.ref} (missing: create it when there is something to record)"])
        self.claude_md(f"vault: {self.v}", "root: sv1", f"reference: {self.ref}", "cache: /x")
        self.assertEqual(digest(), [])


class CancelWithoutWorkersTest(unittest.TestCase):
    def test_cancel_of_a_task_waiting_for_where_to_work(self):
        cur = json.loads((FIXTURES / "state_valid.json").read_text(encoding="utf-8"))
        cur["tasks"].append({"id": "T-0099", "title": "x", "request": "r", "push_consent": None, "status": "needs_user",
                             "next_action": "", "user_actions": [{"id": "UA-0099", "description": "where?", "since": NOW,
                                                                  "needs_answer": True}],
                             "artifacts": [], "worker_ids": [], "created_at": NOW})
        cand = copy.deepcopy(cur)
        find(cand["tasks"], "T-0099").update(cancel={"at": NOW, "reason": "不要"}, user_actions=[])
        new = st.next_state(cur, cand, NOW)
        self.assertNotIn("T-0099", [t["id"] for t in new["tasks"]])
        self.assertTrue(new["history"][0]["cancelled"])


def subtask_note(lines, uid="u5"):
    text = st.new_note_text(uid, "task", "task", "in progress", "agent", NOTE_NOW, "メモを整理して")
    return text.replace("## サブタスク\n\n", "## サブタスク\n\n" + "".join(f"{line}\n" for line in lines) + "\n", 1)


def finished_task(lines):
    state, notes = v2_state()
    nongit_task(state, "T-0005", "w-0006", "/Users/example/notes", "terminated", "terminated")
    notes["u5"] = st.apply_note_ops(subtask_note(lines), [{"op": "art_add", "g": 1, "items": [
        {"n": 1, "kind": "file", "path": "/Users/example/notes/a.txt"}]}], NOTE_NOW, 1)[0]
    to_v2(find(state["tasks"], "T-0005"), "tasks", "u5")
    return state, notes


class SubtaskTest(unittest.TestCase):
    def test_parse_subtasks(self):
        section = "\n".join([
            "- [ ] 未番号の行", "- [x] [ST-0003] @user 確認する (w-0005 abc1234)", "  - [ ] 子の行はメモ",
            "- [ ] [ST-0004] @agent 直す (w-0006)", "```", "- [ ] フェンスの中", "```", "- [ ] [ST-0007] 部材 (4pcs)",
            "- 箇条書き", "- [ ] ",
        ])
        self.assertEqual([(s["id"], s["done"], s["assignee"], s["text"], s["worker"], s["commit"]) for s in st.parse_subtasks(section)], [
            (None, False, "agent", "未番号の行", None, None), ("ST-0003", True, "user", "確認する", "w-0005", "abc1234"),
            ("ST-0004", False, "agent", "直す", "w-0006", None), ("ST-0007", False, "agent", "部材 (4pcs)", None, None)])
        self.assertEqual(st.subtask_progress(subtask_note(["- [x] [ST-0001] a", "- [ ] b"])), "1/2")
        self.assertIsNone(st.subtask_progress(subtask_note([])))

    def test_ops(self):
        text = subtask_note(["- [ ] 調べる", "- [ ] @user 確認する"])
        out, ids, problems = apply_twice(self, text, [
            {"op": "st_adopt", "st": {"id": "ST-0010", "text": "調べる"}},
            {"op": "st_adopt", "st": {"id": "ST-0011", "text": "確認する"}},
            {"op": "st_add", "st": {"id": "ST-0012", "text": "考慮漏れを直す", "assignee": "agent"}},
            {"op": "st_set", "id": "ST-0010", "worker": "w-0001"},
        ])
        self.assertEqual((ids, problems), (["st-0010", "st-0011", "st-0012"], []))
        self.assertEqual(note_section(out, "サブタスク").strip("\n").split("\n"), [
            "- [ ] [ST-0010] 調べる (w-0001)", "- [ ] [ST-0011] @user 確認する", "- [ ] [ST-0012] @agent 考慮漏れを直す"])
        self.assertTrue(st.journal_reflected(out, {"new_ids": ["st-0012"]}, 99))
        out, _, _ = apply_twice(self, out, [{"op": "st_set", "id": "ST-0010", "done": True, "commit": "e1513f0"},
                                            {"op": "st_set", "id": "ST-0012", "assignee": "user"}])
        self.assertIn("- [x] [ST-0010] 調べる (w-0001 e1513f0)\n", out)
        self.assertIn("- [ ] [ST-0012] @user 考慮漏れを直す\n", out)
        # A reopened subtask sent to another worker loses the old commit.
        out, _, _ = apply_twice(self, out, [{"op": "st_set", "id": "ST-0010", "done": False, "worker": "w-0002"}])
        self.assertIn("- [ ] [ST-0010] 調べる (w-0002)\n", out)
        self.assertIn("- [ ] [ST-0010] 調べる\n", st.apply_note_ops(out, [{"op": "st_set", "id": "ST-0010", "worker": None}], NOTE_NOW, 14)[0])
        _, _, problems = st.apply_note_ops(out, [{"op": "st_set", "id": "ST-0099", "done": True},
                                                 {"op": "st_adopt", "st": {"id": "ST-0020", "text": "ない行"}}], NOTE_NOW, 14)
        self.assertEqual(len(problems), 2)
        # A worker's plan step is added already sent to it, and checked with the verified commit when reported done.
        out, ids, _ = apply_twice(self, out, [
            {"op": "st_add", "st": {"id": "ST-0013", "text": "計画の手順", "assignee": "agent", "worker": "w-0002"}},
            {"op": "st_add", "st": {"id": "ST-0014", "text": "済んだ手順", "assignee": "agent", "done": True, "worker": "w-0002",
                                    "commit": "e1513f0"}}])
        self.assertIn("- [ ] [ST-0013] @agent 計画の手順 (w-0002)\n- [x] [ST-0014] @agent 済んだ手順 (w-0002 e1513f0)\n", out)
        for bad in ({"op": "st_add", "st": {"id": "AA-0001", "text": "x"}}, {"op": "st_add", "st": {"id": "ST-0001", "text": "a\nb"}},
                    {"op": "st_add", "st": {"id": "ST-0030", "text": "x", "commit": "e1513f0"}},
                    {"op": "st_set", "id": "ST-0010", "commit": "zz"}, {"op": "st_set", "id": "ST-0010", "assignee": "bot"}):
            with self.subTest(bad=bad), self.assertRaises(st.StateError):
                st.apply_note_ops(out, [bad], NOTE_NOW, 14)
        # An artifact row carries its description as a child line and links itself under its subtask.
        pr = "https://github.com/org/repo-a/pull/7"
        out, _, problems = apply_twice(self, out, [{"op": "art_add", "items": [
            {"n": 1, "kind": "pr", "url": pr, "desc": "ST-0010 の Pull Request", "st": "ST-0010"}]}])
        self.assertEqual(problems, [])
        self.assertIn(f"^sv-art-1\n  - ST-0010 の Pull Request\n", out)
        self.assertIn(f"- [ ] [ST-0010] 調べる (w-0002)\n  - [pr org/repo-a#7]({pr})\n", out)
        self.assertNotIn("desc", note_section(out, "成果物").split("<!--", 1)[1])
        moved = pr + "?v=2"
        out, _, _ = apply_twice(self, out, [{"op": "art_set", "n": 1, "fields": {"url": moved, "desc": "直した説明"}}], rev=14)
        self.assertIn(f"- [ ] [ST-0010] 調べる (w-0002)\n  - [pr org/repo-a#7]({moved})\n", out)
        self.assertIn("^sv-art-1\n  - 直した説明\n", out)
        out, _, _ = apply_twice(self, out, [{"op": "art_replace_group", "g": 1, "items": [
            {"n": 2, "kind": "ci", "url": "https://ci/2", "desc": "CI", "st": "ST-0011"}]}], rev=15)
        self.assertNotIn("直した説明", out)
        self.assertNotIn(moved, out)
        self.assertIn("- [ ] [ST-0011] @user 確認する\n  - [ci https://ci/2](https://ci/2)\n", out)
        _, _, problems = st.apply_note_ops(out, [{"op": "art_add", "items": [{"n": 3, "kind": "ci", "url": "https://ci/3", "st": "ST-0099"}]}], NOTE_NOW, 16)
        self.assertEqual(problems, ["artifact 3: subtask ST-0099 not found"])
        for bad in ({"desc": "a\nb"}, {"st": "AA-0001"}):
            with self.subTest(bad=bad), self.assertRaises(st.StateError):
                st.apply_note_ops(out, [{"op": "art_add", "items": [{"n": 4, "kind": "ci", "url": "https://ci/4", **bad}]}], NOTE_NOW, 14)
        # A note without the section gets it in the template order.
        bare = st.new_note_text("u6", "t", "task", "in progress", "agent", NOTE_NOW, "x").replace("## サブタスク\n\n", "")
        added = st.apply_note_ops(bare, [{"op": "st_add", "st": {"id": "ST-0001", "text": "足す"}}], NOTE_NOW, 2)[0]
        self.assertEqual(list(st.parse_sections(st.parse_frontmatter(added)[1]))[:4], ["概要", "完了条件", "サブタスク", "アクション"])

    def test_numbers_share_the_action_counter(self):
        ops = st.number_note_ops({"u": [{"op": "st_adopt", "st": {"text": "x"}}, {"op": "ua_add", "ua": {"kind": "ask", "description": "q"}},
                                        {"op": "st_add", "st": {"text": "y"}}]}, 5, {})
        self.assertEqual([o.get("st", o.get("ua"))["id"] for o in ops["u"]], ["ST-0005", "UA-0006", "ST-0007"])
        state, notes = finished_task(["- [x] [ST-0030] a"])
        self.assertEqual(st.join_view(state, notes)["supervisor"]["last_action_number"], 30)

    def test_open_subtasks_hold_the_completion_ask(self):
        for lines, status, asked in ((["- [ ] [ST-0001] @user 確認する"], "needs_user", False),
                                     (["- [ ] [ST-0001] 直す (w-0006 abc1234)"], "needs_user", False),
                                     (["- [x] [ST-0001] @user 確認する", "- [ ] 番号のない行"], "needs_user", True)):
            with self.subTest(lines=lines):
                state, notes = finished_task(lines)
                view = st.join_view(state, notes)
                new = st.next_state(view, copy.deepcopy(view), NOW)
                task = find(new["tasks"], "T-0005")
                self.assertEqual((task["status"], any(u.get("detector") == "task_done" for u in task["user_actions"])), (status, asked))
                self.assertEqual(st.note_props("task", task, {w["id"]: w for w in new["workers"]}), ("in progress", "user"))
                self.assertNotIn("subtasks", st.split_view(view, new)[0]["tasks"][0])
        # A running worker keeps the task running whatever its subtasks show.
        state, notes = finished_task(["- [ ] [ST-0001] @user 確認する"])
        find(state["workers"], "w-0006").update(intended_state="running", observed_state="running")
        self.assertEqual(find(st.join_view(state, notes)["tasks"], "T-0005")["status"], "running")

    def test_done_user_confirms_once_the_subtasks_are_checked(self):
        for lines, held_only in ((["- [x] [ST-0001] @user 確認する"], True), (["- [ ] [ST-0001] @user 確認する"], False)):
            with self.subTest(lines=lines):
                state, notes = finished_task(lines)
                view = st.join_view(state, notes)
                ctx, _ = st._scan_ctx("task", state["tasks"][0], find(view["tasks"], "T-0005"), view["workers"], True, False, [])
                self.assertEqual(ctx["confirmable"], held_only)
                seen = {"status": "in progress", "assignee": "user"}
                self.assertEqual(st.user_transition(seen, {"status": "done", "assignee": "user"}, ctx)["event"],
                                 "confirm" if held_only else "cancel")
        # A task whose workers are still running is not confirmed by checking its subtasks.
        state, notes = finished_task(["- [x] [ST-0001] @user 確認する"])
        find(state["workers"], "w-0006").update(intended_state="running", observed_state="running")
        view = st.join_view(state, notes)
        self.assertFalse(st._scan_ctx("task", state["tasks"][0], find(view["tasks"], "T-0005"), view["workers"], True, False, [])[0]["confirmable"])

    def test_commit_writes_the_progress_prop(self):
        env = VaultEnv(self)
        env.add_task("T-0020", "w-0020", U1)
        env.put(U1, env.text(U1).replace("## サブタスク\n\n", "## サブタスク\n\n- [ ] 調べる\n\n", 1))
        env.state["tasks"][0]["note_seen"] = st.note_values(env.text(U1))
        env.save()
        code, out, err = env.commit(ops={U1: [{"op": "st_adopt", "st": {"text": "調べる"}},
                                              {"op": "st_add", "st": {"text": "足す", "assignee": "user"}}]})
        self.assertEqual(code, 0, err)
        props = st.parse_frontmatter(env.text(U1))[0]
        self.assertEqual(props["subtasks"], "0/2")
        self.assertIn("- [ ] [ST-0001] 調べる\n- [ ] [ST-0002] @user 足す\n", env.text(U1))
        self.assertEqual(env.load()["supervisor"]["last_action_number"], 2)
        code, out, _ = env.run("note-show", "--state", str(env.state_path), "--uid", U1)
        self.assertEqual([s["id"] for s in json.loads(out)["subtasks"]], ["ST-0001", "ST-0002"])

    def test_report_subtasks_done(self):
        block = '```supervisor-report\n{"task_id": "T-1", "worker_id": "w-1", "status": "done", "summary": "", "artifacts": {}, "blockers": [], "next_action": "", "subtasks_done": %s}\n```'
        self.assertTrue(st.parse_report(block % '["ST-0012"]')["ok"])
        self.assertFalse(st.parse_report(block % '["12"]')["ok"])

    def test_report_subtasks_plan(self):
        block = '```supervisor-report\n{"task_id": "T-1", "worker_id": "w-1", "status": "in_progress", "summary": "", "artifacts": {}, "blockers": [], "next_action": "", "subtasks_plan": %s}\n```'
        self.assertTrue(st.parse_report(block % '[{"text": "調べる", "done": true}, {"text": "直す"}]')["ok"])
        for bad in ('["調べる"]', '[{"text": ""}]', '[{"text": "a\\nb"}]', '[{"text": "a", "done": "yes"}]', '{}'):
            with self.subTest(bad=bad):
                self.assertFalse(st.parse_report(block % bad)["ok"])


PREFIX_MD = "## Locations\n- name_prefix: work-\n"


class NamePrefixTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def write_md(self, text=PREFIX_MD):
        (self.dir / "CLAUDE.md").write_text(text, encoding="utf-8")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_parse_name_prefix_and_herdr_space(self):
        for value in ("work-", "a_", "a-", "m-", "a-m-", "x" * 23 + "-", "sv2-", "a-b_"):
            with self.subTest(value=value):
                self.assertEqual(st.parse_locations(f"## Locations\n- name_prefix: {value}\n"), ({"name_prefix": value}, []))
        for value in ("-", "", "x" * 24 + "-", "Work-", "work", "-work-", "wo rk-", "é-"):
            with self.subTest(value=value):
                values, errors = st.parse_locations(f"## Locations\n- name_prefix: {value}\n")
                self.assertEqual(values, {})
                self.assertTrue(errors[0].startswith("CLAUDE.md:2: name_prefix must be"), errors)
        self.assertEqual(st.parse_locations("## Locations\n- herdr_space: Work space\n"), ({"herdr_space": "Work space"}, []))
        self.assertTrue(st.parse_locations("## Locations\n- herdr_space:\n")[1][0].startswith("CLAUDE.md:2: herdr_space must not be empty"))
        self.assertEqual(st.name_prefix("# T\n"), "")
        self.assertEqual(st.name_prefix(PREFIX_MD), "work-")
        with self.assertRaises(st.StateError):
            st.name_prefix("## Locations\n- name_prefix: Bad\n")

    def test_own_terminals(self):
        terminals = [{"address": "t1", "name": "w-0001"}, {"address": "t2", "name": "work-w-0001"},
                     {"address": "t3", "name": "sv"}, {"address": "t4", "name": "work-sv"},
                     {"address": "t5", "name": "p-0002"}, {"address": "t6", "name": "helper"}, {"address": "t7"}]
        self.assertIs(st.own_terminals(terminals, ""), terminals)
        self.assertEqual([t.get("name") for t in st.own_terminals(terminals, "work-")],
                         [None, "w-0001", None, "sv", None, "helper", None])
        self.assertEqual(terminals[1]["name"], "work-w-0001")

    def test_launch_argv_and_manager_parent(self):
        state = fixture_state()
        herdr_worker(state)
        argv = st.launch_argv(state, "w-0030", "Fix it.", {}, prefix="work-")
        self.assertEqual(argv[argv.index("--name") + 1], "work-w-0030")
        self.assertEqual(argv[-2:], ["--allowedTools=Bash(hc send work-sv:*)", "Fix it."])
        self.assertEqual(argv[argv.index("-n") + 1], "T-0030|w-0030 fix it")
        self.assertEqual(st.launch_argv(state, "w-0030", "Fix it.", {}), st.launch_argv(state, "w-0030", "Fix it.", {}, prefix=""))
        add_project(state)
        find(state["tasks"], "T-0030")["project_id"] = "P-0001"
        hc = FakeHc()
        st.project_worker_parent(state, "w-0030", hc, "work-")
        self.assertEqual(hc.calls, [["hc", "get", "work-p-0001", "--json"]])

    def test_launch_plan_cli_reads_the_prefix(self):
        state = fixture_state()
        herdr_worker(state)
        (self.dir / "state.json").write_text(st.serialize(state), encoding="utf-8")
        self.write_md()
        (self.dir / "prompt.md").write_text("Fix it.", encoding="utf-8")
        code, out, err = self.run_cli("launch-plan", "--state", str(self.dir / "state.json"), "--claude-md", str(self.dir / "CLAUDE.md"),
                                      "--worker", "w-0030", "--prompt-file", str(self.dir / "prompt.md"), "--rules")
        self.assertEqual(code, 0, err)
        argv = json.loads(out)["argv"]
        self.assertIn("work-w-0030", argv)
        self.assertIn("--allowedTools=Bash(hc send work-sv:*)", argv)
        self.assertIn('`hc send work-sv "report: w-0030"`', argv[-1])

    def project_state(self):
        state = fixture_state()
        project = add_project(state)
        project["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        w = project_worker(state)
        w.update(runtime="herdr", handle="w-0020")
        return state

    def test_observe_hc_digest_and_roster_show_the_terminal(self):
        state = self.project_state()
        (self.dir / "state.json").write_text(st.serialize(state), encoding="utf-8")
        mixed = {"terminals": [{"address": "t1", "name": "w-0020", "state": "live", "status": "blocked"},
                               {"address": "t2", "name": "work-w-0020", "state": "live", "status": "working"},
                               {"address": "t3", "name": "p-0001", "state": "finished"},
                               {"address": "t4", "name": "work-p-0001", "state": "live", "status": "done"}]}
        (self.dir / "ls.json").write_text(json.dumps(mixed), encoding="utf-8")
        observe = lambda: {o["id"]: o for o in json.loads(self.run_cli("observe-hc", "--state", str(self.dir / "state.json"),
                                                                       "--from", str(self.dir / "ls.json"))[1])}
        got = observe()
        self.assertEqual({k: v["terminal"] for k, v in got.items()}, {"w-0020": "w-0020", "p-0001": "p-0001"})
        self.write_md()
        got = observe()
        self.assertEqual({k: (v["terminal"], v["address"], v["observed_state"]) for k, v in got.items()},
                         {"w-0020": ("work-w-0020", "t2", "running"), "p-0001": ("work-p-0001", "t4", "idle")})
        code, out, err = self.run_cli("roster", "--state", str(self.dir / "state.json"), "--project", "P-0001")
        self.assertEqual(code, 0, err)
        self.assertIn("| terminal |", out)
        self.assertIn("| work-w-0020 |", out)
        text = st.digest(state, "/s/state.json", prefix="work-")
        self.assertIn("idle terminal work-w-0020", text)
        self.assertIn("| terminal work-p-0001", text)
        self.assertIn("idle terminal w-0020", st.digest(state, "/s/state.json"))

    def test_digest_leaves_out_terminals_when_locations_is_invalid(self):
        (self.dir / "state.json").write_text(st.serialize(self.project_state()), encoding="utf-8")
        self.write_md("## Locations\n- name_prefix: Bad\n")
        code, out, _ = self.run_cli("digest", "--state", str(self.dir / "state.json"))
        self.assertEqual(code, 0)
        self.assertIn("warning: the ## Locations of CLAUDE.md is unreadable; hc terminal names are left out", out)
        self.assertNotIn("terminal w-0020", out)
        self.assertIn("tasks:", out)

    def test_manager_reconcile_matches_only_its_own_terminals(self):
        state = self.project_state()
        (self.dir / "state.json").write_text(st.serialize(state), encoding="utf-8")
        self.write_md()
        mixed = {"terminals": [{"address": "t3", "name": "p-0001", "state": "finished"},
                               {"address": "t5", "name": "work-p-0001", "state": "live", "status": {"state": "blocked", "msg": "ok?"}},
                               {"address": "t6", "name": "helper", "parent": "t5", "state": "live", "status": "working"},
                               {"address": "t7", "name": "work-w-0020", "parent": "t5", "state": "live", "status": "working"}]}
        (self.dir / "ls.json").write_text(json.dumps(mixed), encoding="utf-8")
        code, out, err = self.run_cli("manager-reconcile", "--state", str(self.dir / "state.json"), "--project", "P-0001",
                                      "--from", str(self.dir / "ls.json"))
        self.assertEqual(code, 0, err)
        decisions = json.loads(out)
        self.assertIn({"decision": "foreign_session", "session_id": "helper"}, decisions)
        self.assertIn({"decision": "pending_approval", "session_id": SID}, decisions)
        self.assertNotIn("external_archive", [d["decision"] for d in decisions])
        self.assertEqual([d for d in decisions if d["decision"] == "foreign_session"], [{"decision": "foreign_session", "session_id": "helper"}])

    def test_watch_vault_defaults_to_the_prefixed_sv_and_forwards_only_its_own(self):
        env = VaultEnv(self, self.dir)
        env.save()
        self.write_md()
        hc = FakeHc([{"address": "t4", "name": "w-0009", "state": "finished", "parent": "t8"},
                     {"address": "t5", "name": "work-w-0009", "state": "finished", "parent": "t8"}])
        args = st.build_parser().parse_args(["watch-vault", "--state", str(env.state_path), "--once"])
        self.assertEqual(st.cmd_watch_vault(args, runner=hc), 0)
        self.assertEqual(hc.sent(), ["worker: w-0009 finished (hc read t5)"])
        self.assertIn(["hc", "get", "work-sv", "--json"], hc.calls)
        self.assertEqual([c[:3] for c in hc.calls if c[1] == "send"], [["hc", "send", "work-sv"]])

    def test_tab_renames_use_the_prefixed_names(self):
        state = fixture_state()
        herdr_worker(state)
        tabs = [{"id": "tb1", "name": "work-w-0030", "terminals": [{"terminal": "t5", "name": "work-w-0030"}]},
                {"id": "tb2", "name": "w-0030", "terminals": [{"terminal": "t6", "name": "w-0030"}]}]
        self.assertEqual(st.tab_renames(state, [{"tabs": tabs}], "work-"), [("tb1", "work-w-0030 T-0030|w-0030 fix it")])

    def test_chat_send_defaults_to_the_prefixed_sv(self):
        (self.dir / "state.json").write_text("{}", encoding="utf-8")
        self.write_md()
        hc = FakeHc()
        args = st.build_parser().parse_args(["chat-send", "--state", str(self.dir / "state.json"), "--text", "hello"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(args.func(args, runner=hc), 0)
        self.assertEqual(hc.calls, [["hc", "send", "work-sv", "chat: C-0001"]])
        self.write_md("## Locations\n- name_prefix: Bad\n")
        self.assertEqual(self.run_cli("chat-send", "--state", str(self.dir / "state.json"), "--text", "again")[0], 1)
        self.assertEqual(sorted(p.name for p in (self.dir / ".supervisor" / "chat").iterdir()), ["C-0001.json"])

    def test_locations_cli(self):
        self.assertEqual(self.run_cli("locations", "--dir", str(self.dir), "--key", "name_prefix")[:2], (0, "\n"))
        self.write_md(PREFIX_MD + "- herdr_space: work\n")
        self.assertEqual(self.run_cli("locations", "--dir", str(self.dir), "--key", "name_prefix")[:2], (0, "work-\n"))
        self.assertEqual(self.run_cli("locations", "--dir", str(self.dir), "--key", "herdr_space")[:2], (0, "work\n"))
        self.write_md("## Locations\n- name_prefix: Bad-\n")
        code, out, err = self.run_cli("locations", "--dir", str(self.dir), "--key", "herdr_space")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("name_prefix must be", err)

    def guard(self, command, role=None, directory=None):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(directory or self.dir)}
        return st.guard_decision(payload, str(directory or self.dir), {"TMPDIR": ""}, role)

    def test_sv_guard_limits_hc_targets_to_its_own_terminals(self):
        self.write_md()
        for command in ("hc send work-w-0001 'continue'", "hc kill work-w-0001", "hc rm work-p-0002",
                        "hc kill work-sv-watch", "hc send t12 'x'", "hc send work-sv 'x'", "hc send work-sv-chat 'x'",
                        "bash -c 'hc send work-p-0001 x'", "hc get w-0001 --json", "hc read --lines 5 sv"):
            with self.subTest(command=command):
                self.assertIsNone(self.guard(command))
        for command in ("hc send w-0001 'x'", "hc kill w-0001", "hc send other-sv 'x'", "hc send sv 'x'", "hc rm p-0002",
                        "hc rm work-m-p-0002", "hc kill t12", "hc kill work-sv", "hc send work-w-0001x 'x'", "sh -c 'hc send w-0001 x'"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.guard(command))
        self.assertIn("only this supervisor's terminals work-sv,", self.guard("hc send w-0001 'x'"))
        self.assertIn("only terminals named work-w-NNNN", self.guard("hc kill w-0001"))

    def test_sv_guard_without_prefix(self):
        for command in ("hc send w-0001 'x'", "hc send sv 'x'", "hc send t3 'x'", "hc kill w-0001", "hc kill sv-watch"):
            with self.subTest(command=command):
                self.assertIsNone(self.guard(command))
        for command in ("hc send work-w-0001 'x'", "hc send other-sv 'x'", "hc kill work-w-0001", "hc kill t1"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.guard(command))

    def test_sv_guard_denies_hc_targets_when_locations_is_unreadable(self):
        self.write_md("## Locations\n- name_prefix: Bad\n")
        for command in ("hc send work-sv 'x'", "hc send t3 'x'", "hc kill work-w-0001", "hc rm w-0001"):
            with self.subTest(command=command):
                self.assertIn("unreadable", self.guard(command))
        self.assertIsNone(self.guard("hc ls --all --json"))
        (self.dir / "CLAUDE.md").unlink()
        (self.dir / "CLAUDE.md").mkdir()
        self.assertIn("unreadable", self.guard("hc send sv 'x'"))

    def test_manager_and_chat_guards_do_not_check_send_targets(self):
        sup = self.dir / "sup"
        (sup / ".supervisor").mkdir(parents=True)
        shutil.copyfile(SCRIPT, sup / ".supervisor" / "state_tool.py")
        (sup / "CLAUDE.md").write_text(PREFIX_MD + f"- work_root: {self.dir / 'work'}\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(st.main(["prepare-dir", "--claude-md", str(sup / "CLAUDE.md"), "--project", "P-0001-x"]), 0)
        dest = self.dir / "work" / "P-0001-x"
        command = json.loads((dest / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        for text in ('hc send work-sv "report: p-0001"', 'hc send work-w-0001 "the API is ready"'):
            with self.subTest(command=text):
                self.assertIsNone(self.guard(text, "manager", dest))
                payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": text}, "cwd": str(dest)})
                self.assertEqual(subprocess.run(["sh", "-c", command], input=payload, capture_output=True, text=True).returncode, 0)
        self.assertIsNotNone(self.guard("hc kill work-w-0001", "manager", dest))
        self.assertIsNone(self.guard("hc read --lines 5 work-w-0001", "chat", sup))

    def test_prompts_name_terminals_only_through_placeholders(self):
        pattern = re.compile(r"hc send (sv|w-|p-|\{manager\.handle\}|\{worker\.id\})"
                             r"|terminal `(sv|w-NNNN|p-NNNN|\{manager\.handle\}|\{worker\.id\})`|from `sv`|tN sv\b")
        for name in ("worker-prompt.md", "manager-prompt.md"):
            text = (SKILL / "references" / name).read_text(encoding="utf-8")
            with self.subTest(name=name):
                self.assertEqual([m.group(0) for m in pattern.finditer(text)], [])
                self.assertIn("{supervisor_terminal}", text)
                self.assertIn("{manager.terminal}", text)
        self.assertIn("{worker.terminal}", (SKILL / "references" / "worker-prompt.md").read_text(encoding="utf-8"))
        text = (SKILL / "references" / "state-schema.md").read_text(encoding="utf-8")
        self.assertEqual([m.group(0) for m in pattern.finditer(text)], [])


class LauncherPrefixTest(unittest.TestCase):
    """sv.sh with name_prefix / herdr_space, against fake hc and herdr-app that record their argv."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.target, self.bin, self.log, self.flag = root / "sup", root / "bin", root / "calls.log", root / "space-made"
        self.env = dict(os.environ, HOME=str(root / "home"), PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        proc = subprocess.run([sys.executable, str(SCRIPT), "setup", "--dir", str(self.target)], capture_output=True,
                              text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.bin.mkdir()
        self.md = self.target / "CLAUDE.md"
        self.base_md = self.md.read_text(encoding="utf-8")
        # One line, so that the fakes log each call on one line.
        self.rules = self.target / ".supervisor" / "core-rules.md"
        self.rules.write_text("RULES", encoding="utf-8")

    def fakes(self, before="", after="", select_exit=0, terminals=None, send_exit=0, program="claude"):
        terminals = terminals or '{"terminals": [{"address": "t1", "name": "p-0001"}, {"address": "t2", "name": "work-p-0002"}, ' \
                    '{"address": "t3", "name": "work-w-0003"}]}'
        hc = (f'case "$1" in\n  get) [ "$3" = --json ] && {{ echo \'{{"address": "t9", "state": "live", "foreground": {{"argv": ["{program}"]}}, "labels": {{"herdr.tab": "tb9"}}}}\'; exit 0; }}; exit 1 ;;\n'
              f'  ls) {{ [ "$2" = --json ] || [ "$2 $3" = "--all --json" ]; }} && echo \'{terminals}\' ;;\n  send) exit {send_exit} ;;\nesac')
        herdr = (f'case "$1 $2" in\n'
                 f'  "ls ") if [ -e "{self.flag}" ]; then echo \'{{"spaces": [{after}]}}\'; else echo \'{{"spaces": [{before}]}}\'; fi ;;\n'
                 f'  "do space.new") touch "{self.flag}"; echo \'{{"space": "s9", "tab": "tb1", "terminal": "t5"}}\' ;;\n  "do space.select") exit {select_exit} ;;\nesac')
        for name, body in (("hc", hc), ("herdr-app", herdr)):
            (self.bin / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{body}\nexit 0\n', encoding="utf-8")
            (self.bin / name).chmod(0o755)
        # sv.sh waits 0.5 s between its tries; the fakes answer the same however long it waits.
        (self.bin / "sleep").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.bin / "sleep").chmod(0o755)

    def run_sh(self, *argv, locations=""):
        self.md.write_text(self.base_md.replace("## Locations\n", "## Locations\n" + locations, 1), encoding="utf-8")
        if self.log.exists():
            self.log.unlink()
        proc = subprocess.run([str(self.target / "sv.sh"), *argv], capture_output=True, text=True, env=self.env,
                              cwd=self.target)
        return proc, self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def test_start_with_prefix_creates_and_selects_the_space(self):
        self.fakes(before='{"id": "s0", "name": "main", "active": true}',
                   after='{"id": "s0", "name": "main", "active": true}, {"id": "s9", "name": "work"}')
        proc, calls = self.run_sh("start", locations="- name_prefix: work-\n- herdr_space: work\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        keep = "herdr-app do terminal.keep --terminal t9"
        self.assertEqual(calls[:8], ["hc get work-sv", "hc kill work-sv-watch", "hc rm work-sv-watch", "herdr-app ls",
                                     "herdr-app ls", 'herdr-app do space.new {"name": "work", "focus": false}',
                                     "herdr-app ls", 'herdr-app do space.select {"id": "s9"}'])
        calls = calls[1:]
        self.assertTrue(calls[7].startswith(f"hc run --bg --no-parent --name work-sv --cwd {self.target} env PATH="))
        self.assertEqual(calls[8], f"hc run --bg --name work-sv-watch --parent work-sv --label sv=watch --outlive-parent "
                                   f"--cwd {self.target} python3 .supervisor/state_tool.py watch-vault --state state.json "
                                   f"--notify work-sv --interval 10")
        # With herdr_space each keep waits for the pane (hc get --json) before leave_space closes or selects anything.
        self.assertEqual(calls[9:13], ["hc get work-sv --json", keep, "hc get work-sv --json", "hc get work-sv-chat"])
        self.assertTrue(calls[13].startswith(f"hc run --bg --no-parent --name work-sv-chat --cwd {self.target / 'chat'} "))
        self.assertEqual(calls[14:], ["hc get work-sv-chat --json", keep, "hc get work-sv-chat --json", "hc ls --all --json",
                                      "hc ls --json",
                                      "hc get work-p-0002 --json", keep, "hc get work-p-0002 --json",
                                      'herdr-app do tab.close {"id": "tb1", "confirmed": true}',
                                      'herdr-app do space.select {"id": "s0"}', "hc ls"])
        self.assertNotIn("warning", proc.stderr)
        self.assertFalse(any("space.close" in c for c in calls))

    def test_sv_gets_the_core_rules_as_one_system_prompt_argument(self):
        self.fakes()
        rules = self.rules
        shutil.copyfile(SKILL / "references" / "core-rules.md", rules)
        (self.bin / "hc").write_text(f'#!/bin/sh\n[ "$1 $5" = "run sv" ] && printf "%s\\036" "$@" > "{self.log}"\n[ "$1" != get ]\n', encoding="utf-8")
        proc, _ = self.run_sh("start")
        argv = self.log.read_text(encoding="utf-8").split("\036")[:-1]
        self.assertEqual(argv[argv.index("claude"):], ["claude", "--append-system-prompt", rules.read_text(encoding="utf-8").rstrip("\n"),
                                                       "--model", "opus", "--permission-mode", "auto",
                                                       "session-supervisor skill で監督を再開してください"])
        rules.unlink()
        proc, _ = self.run_sh("start")
        argv = self.log.read_text(encoding="utf-8").split("\036")[:-1]
        self.assertEqual(argv[argv.index("claude"):][:3], ["claude", "--model", "opus"])
        self.assertIn(f"warning: {rules} is missing", proc.stderr)

    def test_existing_space_is_selected_and_duplicates_warn(self):
        self.fakes(before='{"id": 3, "name": "work", "active": true}, {"id": "s1", "name": "other"}')
        proc, calls = self.run_sh("chat", locations="- herdr_space: work\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls[:5], ["hc kill sv-chat", "hc rm sv-chat", "herdr-app ls", "herdr-app ls",
                                     'herdr-app do space.select {"id": 3}'])
        self.assertTrue(calls[5].startswith("hc run --bg --no-parent --name sv-chat "))
        # The space was already shown and existed: nothing to show again or close.
        self.assertEqual([c for c in calls if "space.select" in c or "tab.close" in c], ['herdr-app do space.select {"id": 3}'])
        self.fakes(before='{"id": "a", "name": "work"}, {"id": "b", "name": "work"}')
        proc, calls = self.run_sh("chat", locations="- herdr_space: work\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('herdr-app do space.select {"id": "a"}', calls)
        self.assertIn('warning: 2 Herdr spaces are named work; using the first ("a")', proc.stderr)

    def test_a_space_it_created_is_closed_when_select_fails(self):
        self.fakes(before='{"id": "s1", "name": "work"}', select_exit=1)
        proc, calls = self.run_sh("chat", locations="- herdr_space: work\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(any("space.close" in c for c in calls))
        self.assertIn("warning: herdr-app do space.select failed", proc.stderr)
        self.fakes(after='{"id": "s9", "name": "work"}', select_exit=1)
        proc, calls = self.run_sh("chat", locations="- herdr_space: work\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('herdr-app do space.close {"id": "s9", "confirmed": true}', calls)
        self.assertTrue(any(c.startswith("hc run --bg --no-parent --name sv-chat ") for c in calls))
        self.assertFalse(any("tab.close" in c for c in calls))

    def test_advisor_starts_with_its_brief(self):
        self.fakes()
        adv = self.target.parent / "adv"
        adv.mkdir()
        proc, calls = self.run_sh("start", locations=f"- name_prefix: work-\n- advisor: {adv}\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        i = calls.index("hc get work-sv-advisor")
        self.assertTrue(calls[i + 1].startswith(f"hc run --bg --no-parent --name work-sv-advisor --cwd {adv} env PATH="))
        self.assertIn("claude --model opus --permission-mode auto --append-system-prompt You are the advisor", calls[i + 1])
        self.assertIn("terminal `work-sv-advisor`", calls[i + 1])
        proc, calls = self.run_sh("stop", locations=f"- advisor: {adv}\n")
        self.assertEqual(calls[:8], ["hc kill sv-watch", "hc rm sv-watch", "hc kill sv", "hc rm sv", "hc kill sv-chat",
                                     "hc rm sv-chat", "hc kill sv-advisor", "hc rm sv-advisor"])
        proc, calls = self.run_sh("advisor", locations=f"- advisor: {adv}\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls[:2], ["hc kill sv-advisor", "hc rm sv-advisor"])
        self.assertTrue(calls[2].startswith(f"hc run --bg --no-parent --name sv-advisor --cwd {adv} "))

    def test_advisor_unset_or_invalid(self):
        self.fakes()
        proc, calls = self.run_sh("start")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(any("sv-advisor" in c for c in calls))
        proc, calls = self.run_sh("advisor")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error: no advisor", proc.stderr)
        self.assertEqual(calls, [])
        proc, calls = self.run_sh("start", locations=f"- advisor: {self.target / 'chat'}\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("must lie outside the supervisor directory", proc.stderr)
        self.assertIn("warning: sv-advisor not started", proc.stderr)
        self.assertFalse(any(c.startswith("hc run") and "sv-advisor" in c for c in calls))

    def test_invalid_locations_starts_nothing(self):
        self.fakes()
        proc, calls = self.run_sh("restart", locations="- name_prefix: Work-\n")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("name_prefix must be", proc.stderr)
        self.assertEqual(calls, [])

    def test_a_manager_left_as_a_shell_is_resumed_before_its_pane(self):
        # From a real `hc ls --json`: a recovered shell is the login shell; a running claude shows claude-code or env.
        self.fakes(terminals='{"terminals": [{"address": "t1", "name": "p-0001", "agent": "fish"}, '
                             '{"address": "t2", "name": "p-0002", "agent": "claude-code"}, '
                             '{"address": "t4", "name": "p-0003", "agent": "env"}]}')
        # launch-plan --resume reads state.json; with no project p-0001 it fails, so the shell is ended with a warning.
        proc, calls = self.run_sh("restart")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("warning: could not resume the project manager p-0001", proc.stderr)
        after_ls = calls[calls.index("hc ls --json") + 1:]
        self.assertEqual(after_ls[:3], ["hc kill p-0001", "hc rm p-0001", "hc get p-0002 --json"])
        self.assertNotIn("hc kill p-0002", calls)
        self.assertNotIn("hc kill p-0003", calls)
        self.assertIn("hc get p-0003 --json", calls)
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        (self.target / "state.json").write_text(st.serialize(state), encoding="utf-8")
        # Resumed in its own shell, so the terminal keeps its address and its workers stay under it.
        proc, calls = self.run_sh("restart")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        after_ls = calls[calls.index("hc ls --json") + 1:]
        self.assertTrue(after_ls[0].startswith("hc send p-0001 exec "), after_ls[0])
        self.assertNotIn("hc kill p-0001", calls)
        # It waits until the terminal runs the manager (hc get), then gives it a pane.
        self.assertEqual(after_ls[1:4], ["hc get p-0001 --json", "hc get p-0001 --json",
                                         "herdr-app do terminal.keep --terminal t9"])
        line = after_ls[0][len("hc send p-0001 "):]
        words = shlex.split(line)
        self.assertEqual(words[0], "exec")
        self.assertEqual(Path(words[2]), self.target / ".supervisor" / "state_tool.py")
        self.assertEqual(words[3:], ["launch-plan", "--state", str(self.target / "state.json"), "--claude-md",
                                                 str(self.md), "--worker", "p-0001", "--resume", "--exec"])
        # When the line cannot be typed, or the terminal stays a shell, it falls back to a new terminal under sv.
        shell = '{"terminals": [{"address": "t1", "name": "p-0001", "agent": "fish"}]}'
        for fakes, kill_at in ((dict(send_exit=1), 1), (dict(program="/bin/fish"), 21)):
            self.fakes(terminals=shell, **fakes)
            proc, calls = self.run_sh("restart")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("warning: could not resume p-0001 in its terminal", proc.stderr)
            after_ls = calls[calls.index("hc ls --json") + 1:]
            self.assertEqual(after_ls[kill_at:kill_at + 2], ["hc kill p-0001", "hc rm p-0001"])
            run = after_ls[kill_at + 2]
            self.assertTrue(run.startswith(f"hc run --bg --json --name p-0001 --cwd {PROJECT_DIR} "), run)
            self.assertIn(f"--parent sv claude --resume {SID} ", run)

    def test_a_manager_whose_terminal_is_gone_is_resumed_under_sv(self):
        # A machine restart removes the terminal altogether: the manager is resumed in a new one, before the panes.
        self.fakes(terminals='{"terminals": [{"address": "t2", "name": "p-0002", "agent": "claude-code"}]}')
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        (self.target / "state.json").write_text(st.serialize(state), encoding="utf-8")
        proc, calls = self.run_sh("restart")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        runs = [c for c in calls if c.startswith("hc run --bg --json --name p-0001 ")]
        self.assertEqual(len(runs), 1, calls)
        self.assertIn(f"--parent sv claude --resume {SID} ", runs[0])
        self.assertTrue((self.target / ".supervisor" / "managers-resumed").is_file())
        self.assertLess(calls.index(runs[0]), calls.index("hc ls --json"))
        # One already resumed by the supervisor (resumed_at) is left to it.
        state["projects"][0]["manager"]["resumed_at"] = NOW
        (self.target / "state.json").write_text(st.serialize(state), encoding="utf-8")
        proc, calls = self.run_sh("restart")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(any(c.startswith("hc run --bg --json") for c in calls), calls)

    def test_the_resume_line_is_sent_without_the_terminal_identity(self):
        # hc tags a message from a terminal with <hc from="...">, which a shell cannot run.
        self.fakes(terminals='{"terminals": [{"address": "t1", "name": "p-0001", "agent": "fish"}]}')
        hc = self.bin / "hc"
        hc.write_text(hc.read_text(encoding="utf-8").replace(
            '#!/bin/sh\n', f'#!/bin/sh\n[ "$1" = send ] && echo "id=${{HC_TERMINAL_ID-}} scope=${{HC_SCOPE-}}" >> "{self.log}"\n', 1),
            encoding="utf-8")
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        (self.target / "state.json").write_text(st.serialize(state), encoding="utf-8")
        self.env.update(HC_TERMINAL_ID="t5", HC_SCOPE="x")
        proc, calls = self.run_sh("restart")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("id= scope=", calls)
        self.assertNotIn("id=t5 scope=x", calls)

    def test_stop_with_prefix(self):
        self.fakes()
        proc, calls = self.run_sh("stop", locations="- name_prefix: work-\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls, ["hc kill work-sv-watch", "hc rm work-sv-watch", "hc kill work-sv", "hc rm work-sv",
                                 "hc kill work-sv-chat", "hc rm work-sv-chat", "hc kill work-sv-advisor",
                                 "hc rm work-sv-advisor", "hc ls"])

REGEN = os.environ.get("SV_REGEN_FIXTURES") == "1"


def check_fixture(case, path, text):
    """Write the fixture with SV_REGEN_FIXTURES=1; otherwise compare against the committed one (shared with vitest)."""
    if REGEN:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    case.assertEqual(path.read_text(encoding="utf-8"), text, path.name)


class DashboardFixtureTest(unittest.TestCase):
    """The dashboard notes setup writes."""
    CASES = {"default": {"templates": st.TEMPLATES_DIR}, "root": {"templates": st.TEMPLATES_DIR, "root": "supervisor/work"},
             "notemplates": {"templates": None}}

    def test_matches_fixtures(self):
        for name, kwargs in self.CASES.items():
            with self.subTest(name=name):
                check_fixture(self, FIXTURES / f"dashboard-{name}.md", st.dashboard_note(**kwargs))


class GuardFixtureTest(unittest.TestCase):
    """Notes written by state_tool for the `when` guards of src/moves.ts (tests/moves.test.ts). The note bodies are
    generated; the expected flags are written here by hand, since deriving them would reimplement the guards."""
    UID = "20261110_090000"
    ASK = {"id": "UA-0001", "kind": "ask", "description": "どちらにしますか"}
    DONE = {"id": "UA-0002", "kind": "auto", "detector": "task_done", "description": "完了を確認してください"}
    ST = {"id": "ST-0003", "assignee": "agent", "text": "テストを書く"}

    @staticmethod
    def project_done(text):
        return {"id": "UA-0004", "kind": "ask", "description": f"{text}: 終わりました"}

    # name: (kind, ops, expected flags)
    SCENARIOS = {
        "task-ua-open": ("task", [("ua_add", ASK)], {"confirmable": False, "not_confirmable": True}),
        "task-nothing-open": ("task", [], {"confirmable": False, "not_confirmable": True}),
        "task-done-only": ("task", [("ua_add", DONE)], {"confirmable": True, "not_confirmable": False}),
        "task-done-st-unchecked": ("task", [("ua_add", DONE), ("st_add", ST)], {"confirmable": False, "not_confirmable": True}),
        "project-done-proposed-ja": ("project", [("ua_add", "プロジェクトの完了を確認してください")],
                                     {"done_proposed": True, "not_proposed": False}),
        "project-done-proposed-en": ("project", [("ua_add", "Confirm that the project is done")],
                                     {"done_proposed": True, "not_proposed": False}),
        "project-open": ("project", [("ua_add", ASK)], {"done_proposed": False, "not_proposed": True}),
    }

    def note(self, kind, ops):
        text = st.new_note_text(self.UID, "t", kind, "in progress", "user", NOTE_NOW)
        text = st.set_props(text, {"task_id" if kind == "task" else "project_id": "T-1" if kind == "task" else "P-1"})
        built = []
        for name, arg in ops:
            if name == "ua_add":
                built.append({"op": "ua_add", "ua": self.project_done(arg) if isinstance(arg, str) else arg})
            else:
                built.append({"op": name, "st": arg})
        text, _, problems = st.apply_note_ops(text, built, NOTE_NOW, 1)
        self.assertEqual(problems, [])
        return text

    def test_matches_fixtures(self):
        out = FIXTURES / "notes-gen"
        expected = {}
        notes = {}
        for name, (kind, ops, flags) in self.SCENARIOS.items():
            notes[name] = self.note(kind, ops)
            expected[name] = {"kind": kind, "tracked": True, "flags": flags}
        for name, text in notes.items():
            with self.subTest(name=name):
                check_fixture(self, out / f"{name}.md", text)
        check_fixture(self, out / "expected.json", json.dumps(expected, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


class WorkBranchTest(unittest.TestCase):
    """Work branches and their verified heads live in task.branches, not in ## 成果物 (rows of older notes still read)."""

    def setUp(self):
        self.current = fixture_state()
        git_task(self.current, "T-0020", "w-0020")

    def finished(self, delivery="commit", **entry):
        cand = copy.deepcopy(self.current)
        find(cand["workers"], "w-0020").update(intended_state="terminated", delivery=delivery)
        if delivery == "push_pr":
            find(cand["tasks"], "T-0020")["push_consent"] = {"text": "push", "at": NOW, "message": "push して"}
        commit_artifacts(cand, "T-0020")
        find(cand["tasks"], "T-0020")["branches"][0].update(entry)
        return cand

    def test_branches_shape_is_checked(self):
        for bad in ([{"ref": "repo#b", "head": "abc1234"}], [{"ref": "/repo/a#b", "head": ""}],
                    [{"ref": "/repo/a", "head": "abc1234"}], [{"ref": "/repo/a#b", "head": "abc1234", "pushed": "yes"}],
                    [{"ref": "/repo/a#b", "head": "abc1234", "url": "https://x"}], {"ref": "/repo/a#b"}):
            with self.subTest(bad=bad):
                cand = copy.deepcopy(self.current)
                find(cand["tasks"], "T-0020")["branches"] = bad
                self.assertRegex("; ".join(st.validate(cand)), "T-0020: branches")

    def test_commit_delivery_needs_a_branch_and_a_push_decision_unless_pushed(self):
        cand = self.finished()
        find(cand["tasks"], "T-0020")["branches"] = []
        self.assertIn("lacks commit artifacts", "; ".join(st.validate(cand)))
        with self.assertRaisesRegex(st.StateError, "push-decision"):
            st.next_state(self.current, self.finished(), NOW)
        new = st.next_state(self.current, self.finished(pushed=True), NOW)
        self.assertEqual(find(new["tasks"], "T-0020")["artifacts"], [])

    def test_push_pr_delivery_is_a_pushed_branch_or_a_pr(self):
        self.assertIn("lacks push_pr artifacts", "; ".join(st.validate(self.finished("push_pr"))))
        self.assertNotIn("lacks", "; ".join(st.validate(self.finished("push_pr", pushed=True))))
        cand = self.finished("push_pr")
        find(cand["tasks"], "T-0020")["artifacts"] = [{"kind": "pr", "url": PR43}]
        self.assertNotIn("lacks", "; ".join(st.validate(cand)))

    def test_legacy_rows_come_before_branches_and_the_newest_entry_wins(self):
        task = {"artifacts": [{"kind": "branch", "ref": "/repo/a#claude/license-x1"},
                              {"kind": "commit", "ref": "abc123", "url": "https://github.com/o/r/commit/abc123"},
                              {"kind": "pr", "url": PR43}],
                "branches": [{"ref": "/repo/a#claude/license-x1", "head": "def4567"}]}
        self.assertEqual(st.task_branches(task), [{"ref": "/repo/a#claude/license-x1", "head": "abc123", "pushed": True},
                                                  {"ref": "/repo/a#claude/license-x1", "head": "def4567"}])
        worker = {"cwd": "/repo/a", "branch": "claude/license-x1"}
        self.assertFalse(st._pushed_at_head(task, worker))
        self.assertTrue(st._pushed_at_head({"artifacts": task["artifacts"]}, worker))

    def test_stub_carries_branches_across_a_revival(self):
        cand = self.finished(pushed=True)
        find(cand["tasks"], "T-0020")["confirmed"] = {"at": NOW}
        find(cand["workers"], "w-0020")["observed_state"] = "terminated"
        new = st.next_state(self.current, cand, NOW)
        stub = find(new["history"], "T-0020")
        self.assertEqual(stub["branches"], [{"ref": "/repo/a#claude/license-x1", "head": "abc1234", "pushed": True}])
        git_task(new, "T-0020", "w-0021")
        revived = copy.deepcopy(new)
        find(revived["workers"], "w-0021").update(intended_state="terminated", branch="claude/license-x2")
        find(revived["tasks"], "T-0020").update(branches=[{"ref": "/repo/a#claude/license-x2", "head": "def4567", "pushed": True}],
                                                confirmed={"at": NOW})
        find(revived["workers"], "w-0021")["observed_state"] = "terminated"
        newer = st.next_state(new, revived, NOW)
        self.assertEqual([b["head"] for b in find(newer["history"], "T-0020")["branches"]], ["abc1234", "def4567"])
        git_task(newer, "T-0031", "w-0031", intended="queued", observed="none")
        find(newer["tasks"], "T-0031")["after"] = "T-0020"
        self.assertEqual(st.serial_status(newer, "T-0031", "/repo/a")["base"], "claude/license-x2")

    def test_artifact_needs_read_branches_not_rows(self):
        cand = self.finished()
        push_decision(cand, "T-0020")
        task = find(cand["tasks"], "T-0020")
        self.assertEqual(st.artifact_needs(task, cand["workers"], []), [])
        task["branches"] = []
        self.assertEqual(st.artifact_needs(task, cand["workers"], []),
                         ["w-0020 の完了の記録(commit の成果物)", "UA-0100 の対象 w-0020 の branch claude/license-x1 の記録"])


MAILBOX = "https://claude.ai/artifact/DVYjKi7G6EXYPpCm4aFPiu"


def cloud_worker(state, task_id="T-0030", worker_id="w-0030", **kw):
    w = herdr_worker(state, task_id, worker_id, **kw)
    w.update(runtime="cloud", session_id=None)
    return w


class CloudWorkerTest(unittest.TestCase):
    """Workers that run as Claude Code cloud sessions (references/cloud-workers.md)."""

    def test_validate_cloud_worker(self):
        state = fixture_state()
        w = cloud_worker(state)
        self.assertEqual(st.validate(state), [])
        w["session_id"] = "session_01FMiSgURUpp5pYaFFJQJR8w"
        self.assertEqual(st.validate(state), [])
        w["session_id"] = SID
        self.assertTrue(any("cloud session_id" in e for e in st.validate(state)))
        w.update(session_id=None, interactive=True)
        self.assertTrue(any("cloud worker" in e for e in st.validate(state)))

    def test_manager_cannot_be_cloud(self):
        state = fixture_state()
        add_project(state)
        state["projects"][0]["manager"].update(runtime="cloud", session_id=None, handle="p-0001")
        self.assertTrue(any("only in Herdr" in e for e in st.validate(state)))

    def test_parse_cloud(self):
        text = f"# x\n\n## Cloud\n\n- default_runtime: cloud\n- mailbox: {MAILBOX}\n"
        self.assertEqual(st.parse_cloud(text), ({"default_runtime": "cloud", "mailbox": MAILBOX}, []))
        self.assertEqual(st.parse_cloud("# x\n"), ({}, []))
        for bad in ("- default_runtime: herdr", "- mailbox: https://example.com/a", "- other: 1"):
            self.assertTrue(st.parse_cloud(f"## Cloud\n{bad}\n")[1], bad)

    def runtime(self, task_prop=None, project_prop=None, cloud=None, **kw):
        state = fixture_state()
        git_task(state, "T-0030", "w-0030")
        task = find(state["tasks"], "T-0030")
        add_project(state)
        task.update(uid="202612180001", project_id="P-0001")
        state["projects"][0]["uid"] = "202612180002"
        fm = lambda v: f"---\nworker_runtime: {v}\n---\n" if v else "---\ntitle: x\n---\n"
        notes = {"202612180001": fm(task_prop), "202612180002": fm(project_prop)}
        return st.worker_runtime(state, notes, "T-0030", cloud or {}, **kw)

    def test_runtime_precedence_task_project_supervisor(self):
        self.assertEqual(self.runtime(), {"runtime": "local", "source": "default"})
        self.assertEqual(self.runtime(cloud={"default_runtime": "cloud"}), {"runtime": "cloud", "source": "supervisor"})
        self.assertEqual(self.runtime(project_prop="local", cloud={"default_runtime": "cloud"}),
                         {"runtime": "local", "source": "project"})
        self.assertEqual(self.runtime("cloud", "local"), {"runtime": "cloud", "source": "task"})
        with self.assertRaisesRegex(st.StateError, "worker_runtime"):
            self.runtime("remote")

    def test_runtime_falls_back_to_local_off_github(self):
        got = self.runtime("cloud", cwd="/repo", github=lambda cwd: False)
        self.assertEqual((got["runtime"], got["source"]), ("local", "task"))
        self.assertIn("github.com", got["reason"])
        self.assertEqual(self.runtime("cloud", cwd="/repo", github=lambda cwd: True)["runtime"], "cloud")

    def test_launch_argv(self):
        state = fixture_state()
        cloud_worker(state)
        prompt = f"Fix it. Report to {MAILBOX}."
        argv = st.cloud_launch_argv(state, "w-0030", prompt, {"mailbox": MAILBOX})
        self.assertEqual(argv, ["claude", "--cloud", prompt, "-n", "T-0030|w-0030 fix it", "--permission-mode", "auto",
                                "--model", "sonnet"])
        with self.assertRaisesRegex(st.StateError, "mailbox"):
            st.cloud_launch_argv(state, "w-0030", "Fix it.", {"mailbox": MAILBOX})
        with self.assertRaisesRegex(st.StateError, "no mailbox"):
            st.cloud_launch_argv(state, "w-0030", prompt, {})
        with self.assertRaisesRegex(st.StateError, "完了条件"):
            st.cloud_launch_argv(state, "w-0030", prompt, {"mailbox": MAILBOX}, done_when="- tests pass")
        find(state["workers"], "w-0030")["session_id"] = "session_01abc"
        with self.assertRaisesRegex(st.StateError, "already has"):
            st.cloud_launch_argv(state, "w-0030", prompt, {"mailbox": MAILBOX})
        herdr_worker(state, "T-0031", "w-0031")
        with self.assertRaisesRegex(st.StateError, "runtime 'cloud'"):
            st.cloud_launch_argv(state, "w-0031", prompt, {"mailbox": MAILBOX})

    def test_parse_created_output(self):
        out = ("\x1b[?25lCreated cloud session: T-0030 fix\r\n"
               "View: https://claude.ai/code/session_01FMiSgURUpp5pYaFFJQJR8w?from=cli&m=0\r\n"
               "Resume with: claude --teleport session_01FMiSgURUpp5pYaFFJQJR8w\r\n")
        self.assertEqual(st.parse_cloud_created(out), {
            "session_id": "session_01FMiSgURUpp5pYaFFJQJR8w",
            "url": "https://claude.ai/code/session_01FMiSgURUpp5pYaFFJQJR8w"})
        self.assertIsNone(st.parse_cloud_created("Error: --cloud requires an interactive terminal."))
        linked = ("View: \x1b]8;;https://claude.ai/code/session_01abc\x1b\\https://claude.ai/code/session_01abc"
                  "\x1b]8;;\x1b\\\r\n")
        self.assertEqual(st.parse_cloud_created(linked)["session_id"], "session_01abc")

    def test_run_in_pty_gives_a_terminal(self):
        code, out = st.run_in_pty([sys.executable, "-c", "import sys; print('tty' if sys.stdout.isatty() else 'pipe')"],
                                  tempfile.gettempdir(), timeout=30)
        self.assertEqual((code, out.strip()), (0, "tty"))

    def test_send_argv(self):
        state = fixture_state()
        w = cloud_worker(state)
        with self.assertRaisesRegex(st.StateError, "session_id"):
            st.cloud_send_argv(state, "w-0030", "hi")
        w["session_id"] = "session_01abc"
        self.assertEqual(st.cloud_send_argv(state, "w-0030", "hi"),
                         ["claude", "-p", "--cloud", "session_01abc", "--output-format", "json"])
        self.assertEqual(st.send_argv(state, "w-0030", "hi"), st.cloud_send_argv(state, "w-0030", "hi"))


class SendTest(unittest.TestCase):
    TEXT = "--force\n`x` $(y) 'z'\n"

    def test_argv_of_a_worker_and_a_manager(self):
        state = fixture_state()
        herdr_worker(state)
        self.assertEqual(st.send_argv(state, "w-0030", self.TEXT, "work-"),
                         ["hc", "send", "work-w-0030", "--", "--force\n`x` $(y) 'z'"])
        manager = {"runtime": "herdr", "handle": "p-0001"}
        state["projects"] = [{"id": "P-0001", "manager": manager}]
        self.assertEqual(st.send_argv(state, "p-0001", "hi")[2], "p-0001")
        for ident, text, runtime in (("w-9999", "hi", "herdr"), ("p-0001", " \n", "herdr"), ("p-0001", "hi", None)):
            with self.subTest(ident=ident, text=text, runtime=runtime):
                manager["runtime"] = runtime
                with self.assertRaises(st.StateError):
                    st.send_argv(state, ident, text)

    def test_cli_sends_the_file_and_passes_the_exit_code_on(self):
        with tempfile.TemporaryDirectory() as d:
            state = fixture_state()
            herdr_worker(state)
            Path(d, "state.json").write_text(json.dumps(state), encoding="utf-8")
            Path(d, "CLAUDE.md").write_text("## Locations\n- name_prefix: work-\n", encoding="utf-8")
            Path(d, "m.md").write_text(self.TEXT, encoding="utf-8")
            Path(d, "hc").write_text('#!/bin/sh\nprintf "%s|" "$@"\nexit 3\n', encoding="utf-8")
            Path(d, "hc").chmod(0o755)
            proc = subprocess.run([sys.executable, str(SCRIPT), "send", "--state", f"{d}/state.json", "--id", "w-0030",
                                   "--message-file", f"{d}/m.md"], capture_output=True, text=True, cwd=d,
                                  env=dict(os.environ, PATH=f"{d}{os.pathsep}{os.environ['PATH']}"))
            self.assertEqual((proc.returncode, proc.stdout), (3, "send|work-w-0030|--|--force\n`x` $(y) 'z'|\n"), proc.stderr)

    def review_env(self, done_when):
        env = VaultEnv(self)
        uid = "20261120_090000"
        env.add_task("T-0020", "w-0020", uid)
        add_project(env.state)
        env.state["projects"][0]["manager"].update(runtime="herdr", session_id=SID, handle="p-0001")
        env.save()
        env.put(uid, env.text(uid).replace("## 完了条件\n", f"## 完了条件\n\n{done_when}\n"))

        def send(text, ident="p-0001"):
            (env.dir / "m.md").write_text(text, encoding="utf-8")
            with mock.patch.object(st.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "sent", "")) as run:
                code, _, err = env.run("send", "--state", str(env.state_path), "--id", ident, "--message-file", str(env.dir / "m.md"))
            return code, err, run.called
        return send

    def review_request(self):
        """The first line of the template of references/manager-prompt.md, filled in."""
        text = (SKILL / "references" / "manager-prompt.md").read_text(encoding="utf-8")
        line = next(x for x in text.splitlines() if x.startswith("From the supervisor: Review request "))
        return line.replace("{review.id}", "R-0001").replace("{worker.id}", "w-0020") + "\n"

    def test_a_review_request_must_hold_every_done_criterion(self):
        send = self.review_env("- テストが通る\n  - PR がマージされている")
        code, err, sent = send(self.review_request() + "- テストが通る\n")
        self.assertEqual((code, sent), (1, False))
        self.assertIn("R-0001", err)
        self.assertIn("  - PR がマージされている", err)
        self.assertNotIn("  - テストが通る", err)
        code, err, sent = send(self.review_request() + "- テストが通る\n  - PR がマージされている\n")
        self.assertEqual((code, sent), (0, True), err)
        # Any other message to the manager is sent as it is.
        self.assertEqual(send("From the supervisor: Roster update for P-0001.\n")[::2], (0, True))

    def test_a_review_request_of_a_task_without_done_criteria_is_sent(self):
        self.assertEqual(self.review_env("")(self.review_request())[::2], (0, True))

    def test_the_brief_and_the_review_request_name_the_three_aspects(self):
        text = (SKILL / "references" / "manager-prompt.md").read_text(encoding="utf-8")
        brief = text.split("## background")[1].split("## Messages from the supervisor to the manager")[0]
        request = text.split("### Review request")[1].split("### Roster update")[0]
        self.assertIn("{task.done_when}", request)
        self.assertIn("{worker with `last_report.criteria` only:", request)
        for name, part in (("brief", brief), ("request", request)):
            for phrase in ("1. Done criteria:", "2. Purpose:", "3. Leftovers:", "takes no proposals of new tasks"):
                with self.subTest(part=name, phrase=phrase):
                    self.assertIn(phrase, part)

    def test_the_chat_session_may_not_send(self):
        command = "python3 ../.supervisor/state_tool.py send --state ../state.json --id w-0001 --message-file m.md"
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/sup/chat"}
        self.assertIsNotNone(st.guard_decision(data, "/sup/chat", {}, role="chat"))
        self.assertIsNone(st.guard_decision(dict(data, cwd="/sup"), "/sup", {}))
