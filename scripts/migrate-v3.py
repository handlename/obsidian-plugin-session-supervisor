#!/usr/bin/env python3
"""Standalone v2 -> v3 migration script for session-supervisor.

Migrates one or more supervisor directories (including multi-supervisor setups
sharing a single Obsidian vault) from schema_version 2 to schema_version 3:
  - Phase A: Pre-flight checks and full in-memory dry-run + v3 validation across
    all --dir arguments before writing any file.
  - Phase B: Timestamped backups under <dir>/.supervisor/backups/v2-to-v3-<ts>/
    and atomic writes via state_tool._write_atomic.

Usage:
  python3 scripts/migrate-v3.py --dir ~/supervisor [--dir ~/supervisor-work ...] [--dry-run] [--force-offline]
"""

import argparse
import copy
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "skill" / "scripts"))
import state_tool as st  # noqa: E402

LEGACY_CANCEL_HEADING = "## アーカイブ理由"
NEW_CANCEL_HEADING = "## 取り消し理由"
LEGACY_ANSWER_RE = re.compile(r"^#### (?:やりとり|回答)[ \t]*$")
LEGACY_ANSWER_ONLY_RE = re.compile(r"^#### 回答[ \t]*$")
UA_INPUT_RE = re.compile(r"^> \[!sv-input\]")
LEGACY_MANAGER_HANDLE_RE = re.compile(r"^m-(p-\d+)$")
SV_CONTROL_NAMES = ("sv", "sv-watch", "sv-chat")
MANAGED_SESSION_RE = re.compile(r"^(?:w-\d+|p-\d+)$")


class MigrationError(Exception):
    """Raised when pre-flight validation fails before any disk write."""


def _default_runner(argv):
    return subprocess.run(argv, capture_output=True, text=True)


def _collapse_blanks(lines, keep_trailing_blank=False):
    out = []
    for line in lines:
        if line.strip() or (out and out[-1].strip()):
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    if keep_trailing_blank and out:
        out.append("")
    return out


def _transform_ua_content(content, is_req):
    """Transform a single UA/AA item's content lines (unindented)."""
    stripped = st._strip_ignored(content)
    k = next((i for i, line in enumerate(stripped) if LEGACY_ANSWER_RE.match(line)), None)
    if k is None:
        return list(content)

    head_part = list(content[:k])
    heading = st.UA_THREAD_HEAD if LEGACY_ANSWER_ONLY_RE.match(content[k]) else content[k]
    tail = list(content[k + 1:])
    keep_trailing = bool(tail and not tail[-1].strip())

    # 1. Remove > [!sv-input] callout blocks (skipping fenced code blocks).
    tail_stripped = st._strip_ignored(tail)
    cleaned = []
    removed_input = False
    j = 0
    while j < len(tail):
        if UA_INPUT_RE.match(tail_stripped[j]):
            j = st._mark_end(tail, j)
            removed_input = True
            continue
        cleaned.append(tail[j])
        j += 1

    # 2. Convert pre-0.65.0 plain-text agent reply before first > [!sv-agent] under AA-NNNN.
    wrapped_agent = False
    if is_req:
        c_stripped = st._strip_ignored(cleaned)
        first_agent = next(
            (i for i, line in enumerate(c_stripped) if st.UA_AGENT_RE.match(line)),
            len(cleaned),
        )
        before = cleaned[:first_agent]
        after = cleaned[first_agent:]
        options = [line for line in before if st.UA_OPTION_OPEN_RE.match(line)]
        non_options = [line for line in before if not st.UA_OPTION_OPEN_RE.match(line)]
        reply_text = st._text_of(non_options)
        if reply_text:
            wrapped_agent = True
            new_before = ["", "> [!sv-agent]"] + st._quote(reply_text)
            if options:
                new_before += [""] + options
            if after:
                new_before.append("")
            cleaned = new_before + after

    if removed_input or wrapped_agent:
        body = _collapse_blanks(cleaned, keep_trailing_blank=keep_trailing)
        cleaned = ([""] + body) if body else ([""] if keep_trailing else [])

    return head_part + [heading] + cleaned


def transform_note_text(text):
    """Structurally transform a vault note from v2 to v3 format.

    Skips fenced code blocks, HTML comments, and `> [!quote]- 依頼の原文`.
    """
    _, body, _ = st.parse_frontmatter(text)
    fm_prefix = text[: len(text) - len(body)]
    lines = body.split("\n")
    stripped = st._strip_ignored(lines)

    # 1. Top-level `## アーカイブ理由` -> `## 取り消し理由`
    for i, sline in enumerate(stripped):
        if sline.rstrip() == LEGACY_CANCEL_HEADING:
            lines[i] = NEW_CANCEL_HEADING

    # 2. Inside `## アクション` section
    ua_heads = [i for i, sline in enumerate(stripped) if sline.rstrip() == f"## {st.UA_SECTION}"]
    if ua_heads:
        ua_head = ua_heads[0]
        ua_end = st._section_end(stripped, ua_head)
        sec = lines[ua_head + 1 : ua_end]

        # 2a. Pre-0.65.3 layout: insert blank line between `### [UA|AA-NNNN]` and `<!-- sv ... -->`
        sec_stripped = st._strip_ignored(sec)
        spaced = []
        for k, line in enumerate(sec):
            spaced.append(line)
            if st.UA_HEAD_RE.match(sec_stripped[k]) and k + 1 < len(sec) and st.UA_META_RE.match(sec[k + 1]):
                spaced.append("")
        sec = spaced

        # 2b. Transform each open and done-callout item in reverse index order
        entries, _ = st._ua_layout(sec, 0, len(sec))
        for entry in sorted(entries, key=lambda e: e["first"], reverse=True):
            is_req = entry["ua"]["kind"] == "req"
            if entry["done"]:
                orig_content = [st._callout_plain(line) for line in sec[entry["first"] : entry["stop"]]]
                new_content = _transform_ua_content(orig_content, is_req=is_req)
                if new_content != orig_content:
                    sec[entry["first"] : entry["stop"]] = st._callout_lines(new_content)
            else:
                orig_content = sec[entry["first"] : entry["stop"]]
                new_content = _transform_ua_content(orig_content, is_req=is_req)
                if new_content != orig_content:
                    sec[entry["first"] : entry["stop"]] = new_content

        lines[ua_head + 1 : ua_end] = sec

    return fm_prefix + "\n".join(lines)


def transform_template_text(text):
    """Rewrite top-level `## アーカイブ理由` -> `## 取り消し理由` in a supervised template."""
    _, body, _ = st.parse_frontmatter(text)
    fm_prefix = text[: len(text) - len(body)]
    lines = body.split("\n")
    stripped = st._strip_ignored(lines)
    for i, sline in enumerate(stripped):
        if sline.rstrip() == LEGACY_CANCEL_HEADING:
            lines[i] = NEW_CANCEL_HEADING
    return fm_prefix + "\n".join(lines)


def _rewrite_followup_comment(match):
    block = match.group(0)
    if not re.search(r"(?m)^## Follow-ups[ \t]*$", block):
        return block
    lines = block.split("\n")
    in_section = False
    for i, line in enumerate(lines):
        if line.rstrip() == st.FOLLOW_UP_HEADING:
            in_section = True
            continue
        if in_section and re.match(r"^#{1,2} ", line.rstrip()):
            in_section = False
            continue
        if in_section and re.match(r"^- done:", line):
            lines[i] = re.sub(r"^- done:", "- close_on:", line, count=1)
    return "\n".join(lines)


def transform_claude_md(text):
    """Rewrite `- done:` -> `- close_on:` in active and commented-out `## Follow-ups`."""
    trailing_nl = text.endswith("\n")
    lines = text.splitlines()
    stripped = st._strip_ignored(lines)
    heads = st._section_heads(stripped, st.FOLLOW_UP_HEADING)
    if len(heads) == 1:
        for i in range(heads[0] + 1, st._section_end(stripped, heads[0])):
            if re.match(r"^- done:", stripped[i].rstrip()):
                lines[i] = re.sub(r"^- done:", "- close_on:", lines[i], count=1)
    result = "\n".join(lines) + ("\n" if trailing_nl else "")
    result = re.sub(r"<!--.*?-->", _rewrite_followup_comment, result, flags=re.S)
    return result


def _rename_key(d, old_key, new_key):
    if old_key not in d:
        return d
    out = {}
    for k, v in d.items():
        out[new_key if k == old_key else k] = v
    return out


def _migrate_session_states(session, rewrite_manager_handle=False):
    if not isinstance(session, dict):
        return session
    out = dict(session)
    if out.get("intended_state") == "pending":
        out["intended_state"] = "queued"
    elif out.get("intended_state") == "archived":
        out["intended_state"] = "terminated"
    if out.get("observed_state") == "archived":
        out["observed_state"] = "terminated"
    if rewrite_manager_handle and isinstance(out.get("handle"), str):
        m = LEGACY_MANAGER_HANDLE_RE.match(out["handle"])
        if m:
            out["handle"] = m.group(1)
    return out


def _check_v2_state_preflight(state, state_path):
    if not isinstance(state, dict):
        raise MigrationError(f"{state_path}: state.json must be a JSON object")
    ver = state.get("schema_version")
    if ver == 3:
        return
    if ver != 2:
        raise MigrationError(f"{state_path}: unsupported schema_version {ver!r} (expected 2 or 3)")

    sup = state.get("supervisor")
    if not isinstance(sup, dict):
        raise MigrationError(f"{state_path}: supervisor must be an object")
    journal = sup.get("note_journal")
    if journal is not None:
        if not isinstance(journal, dict) or journal.get("entries"):
            raise MigrationError(f"{state_path}: non-empty supervisor.note_journal; replay/commit before migrating")

    for key in ("tasks", "projects", "archived"):
        items = state.get(key)
        if items is None:
            continue
        if not isinstance(items, list):
            raise MigrationError(f"{state_path}: {key} must be a list")
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            if "user_actions" in item:
                raise MigrationError(f"{state_path}: {key} {item_id} has unexpected 'user_actions' in storage state")
            if "followups" in item:
                fu = item["followups"]
                if not isinstance(fu, list) or len(fu) > 0:
                    raise MigrationError(
                        f"{state_path}: {key} {item_id} has non-empty 'followups'; drain followups before migrating"
                    )


def transform_state_v2_to_v3(state):
    """Pure transform of a pre-flight-checked v2 state dict into v3 (idempotent for v3)."""
    if state.get("schema_version") == 3:
        return copy.deepcopy(state)

    out = copy.deepcopy(state)
    out["schema_version"] = st.SCHEMA_VERSION

    sup = out.get("supervisor") or {}
    sup = _rename_key(sup, "archive_consent", "termination_consent")
    sup = _rename_key(sup, "last_ua_number", "last_action_number")
    out["supervisor"] = sup

    out = _rename_key(out, "archived", "history")
    for stub in out.get("history", []):
        stub.pop("followups", None)

    new_tasks = []
    for task in out.get("tasks", []):
        t = _rename_key(task, "held", "awaiting_read")
        t = _rename_key(t, "reviews", "confirms")
        t.pop("followups", None)
        new_tasks.append(t)
    out["tasks"] = new_tasks

    out["workers"] = [_migrate_session_states(w, rewrite_manager_handle=False) for w in out.get("workers", [])]

    if "projects" in out:
        new_projects = []
        for proj in out["projects"]:
            p = dict(proj)
            p.pop("followups", None)
            if isinstance(p.get("manager"), dict):
                p["manager"] = _migrate_session_states(p["manager"], rewrite_manager_handle=True)
            new_projects.append(p)
        out["projects"] = new_projects

    return out


def _update_note_seen_for_migration(state, old_texts, new_texts, uids):
    """Targeted note_seen update preserving pending user Kanban and project-section edits."""
    old_by_uid = st._notes_by_uid(old_texts, uids)
    new_by_uid = st._notes_by_uid(new_texts, uids)

    for key in ("tasks", "projects", "history"):
        for item in state.get(key, []):
            uid = item.get("uid")
            if not uid or uid not in old_by_uid or uid not in new_by_uid:
                continue
            if old_by_uid[uid] == new_by_uid[uid]:
                continue
            cur_seen = item.get("note_seen")
            if not isinstance(cur_seen, dict):
                continue
            old_vals = st.note_values(old_by_uid[uid])
            new_vals = st.note_values(new_by_uid[uid])
            if old_vals is None or new_vals is None:
                continue

            if cur_seen.get("ua_sha") == old_vals.get("ua_sha"):
                cur_seen["ua_sha"] = new_vals.get("ua_sha")

            if key == "projects":
                if cur_seen.get("doc_shas") == old_vals.get("doc_shas"):
                    cur_seen["doc_shas"] = new_vals.get("doc_shas")
                elif isinstance(cur_seen.get("doc_shas"), str):
                    try:
                        seen_doc = json.loads(cur_seen["doc_shas"])
                    except ValueError:
                        seen_doc = None
                    if isinstance(seen_doc, dict) and "アーカイブ理由" in seen_doc and "取り消し理由" not in seen_doc:
                        seen_doc["取り消し理由"] = seen_doc.pop("アーカイブ理由")
                        cur_seen["doc_shas"] = json.dumps(seen_doc, ensure_ascii=False, sort_keys=True)


def _check_hc_terminals(sup_dir, prefix, terminals):
    """Validate hc terminals for one supervisor dir. Returns list of warning strings."""
    warnings = []
    own = st.own_terminals(terminals, prefix)
    for raw_t, t in zip(terminals, own):
        raw_name = raw_t.get("name") or ""
        if prefix and not raw_name.startswith(prefix):
            continue
        name = t.get("name") or ""
        if not name:
            continue
        is_live = t.get("state") != "finished"
        status = t.get("status")
        state_word = status.get("state") if isinstance(status, dict) else status
        full_name = prefix + name

        if name in SV_CONTROL_NAMES and is_live:
            raise MigrationError(f"{sup_dir}: terminal {full_name!r} is live; stop supervisor before migrating")
        if LEGACY_MANAGER_HANDLE_RE.match(name):
            if is_live:
                raise MigrationError(
                    f"{sup_dir}: legacy manager terminal {full_name!r} is live; "
                    f"hc terminals cannot be renamed — run `hc kill {full_name} && hc rm {full_name}` first"
                )
            warnings.append(f"{sup_dir}: finished legacy terminal {full_name!r} exists (safe to run `hc rm {full_name}`)")
            continue
        if MANAGED_SESSION_RE.match(name) and is_live and state_word == "working":
            raise MigrationError(
                f"{sup_dir}: terminal {full_name!r} is currently working; wait until idle or stopped before migrating"
            )
    return warnings


def _query_hc(runner, force_offline):
    try:
        proc = runner(["hc", "ls", "--all", "--json"])
    except OSError as e:
        if force_offline:
            return None, [f"hc unavailable ({e}); continuing due to --force-offline"]
        raise MigrationError(f"hc unavailable ({e}); ensure hc is stopped or pass --force-offline") from e
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        if force_offline:
            return None, [f"hc ls failed (rc={proc.returncode}: {detail}); continuing due to --force-offline"]
        raise MigrationError(
            f"hc ls --all --json failed (rc={proc.returncode}: {detail}); pass --force-offline if hc is offline"
        )
    try:
        data = json.loads(proc.stdout)
    except ValueError as e:
        raise MigrationError(f"hc ls --all --json returned invalid JSON: {e}") from e
    terminals = data.get("terminals")
    if not isinstance(terminals, list):
        raise MigrationError("hc ls --all --json output missing 'terminals' list")
    return terminals, []


def _paths_overlap(path_a, path_b):
    a = os.path.realpath(path_a)
    b = os.path.realpath(path_b)
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)


def _plan_migration(dirs, force_offline=False, runner=None):
    """Phase A: full pre-flight checks, in-memory transforms, and v3 validation across all dirs."""
    runner = runner or _default_runner
    if not dirs:
        raise MigrationError("at least one --dir is required")

    resolved_dirs = []
    seen_dirs = set()
    for d in dirs:
        r = os.path.realpath(os.path.expanduser(d))
        if r in seen_dirs:
            raise MigrationError(f"duplicate --dir argument: {d} ({r})")
        if not os.path.isdir(r):
            raise MigrationError(f"supervisor directory does not exist: {r}")
        seen_dirs.add(r)
        resolved_dirs.append(r)

    terminals, warnings = _query_hc(runner, force_offline)

    # First pass: validate all dirs, configs, overlapping roots, states, and hc terminals before transforms
    loaded = []
    notes_dirs = []
    for sup in resolved_dirs:
        claude_path = os.path.join(sup, "CLAUDE.md")
        state_path = os.path.join(sup, "state.json")
        if not os.path.isfile(state_path):
            raise MigrationError(f"{sup}: state.json not found")

        old_claude = Path(claude_path).read_text(encoding="utf-8") if os.path.isfile(claude_path) else None
        if old_claude is not None:
            for label, fn in (
                ("Locations", st.parse_locations),
                ("Herdr", st.parse_herdr),
                ("Note props", st.parse_note_props),
            ):
                _, errs = fn(old_claude)
                if errs:
                    raise MigrationError(f"{claude_path} ({label}): " + "; ".join(errs))

        try:
            vault, dashboard, templates_rel = st.vault_locations(sup)
            notes_dir, root, _ = st.notes_root(sup)
            prefix = st.dir_name_prefix(sup)
        except st.StateError as e:
            raise MigrationError(f"{sup}: {e}") from e

        for prev_sup, prev_notes_dir in notes_dirs:
            if _paths_overlap(notes_dir, prev_notes_dir):
                raise MigrationError(
                    f"overlapping vault notes roots: {sup} ({notes_dir}) overlaps {prev_sup} ({prev_notes_dir})"
                )
        notes_dirs.append((sup, notes_dir))

        if root and not os.path.isdir(notes_dir):
            raise MigrationError(f"{sup}: notes folder {notes_dir} (root {root!r}) does not exist")

        try:
            old_state_text = Path(state_path).read_text(encoding="utf-8")
            old_state = json.loads(old_state_text)
        except (OSError, ValueError) as e:
            raise MigrationError(f"{state_path}: unreadable JSON ({e})") from e

        _check_v2_state_preflight(old_state, state_path)

        if terminals is not None:
            warnings.extend(_check_hc_terminals(sup, prefix, terminals))

        loaded.append(
            (sup, claude_path, old_claude, state_path, old_state_text, old_state, vault, dashboard, templates_rel, notes_dir, root)
        )

    dir_plans = []
    template_folders = {}  # real_folder -> {owner_dir, changes, outdated}

    for sup, claude_path, old_claude, state_path, old_state_text, old_state, vault, dashboard, templates_rel, notes_dir, root in loaded:

        # Transform CLAUDE.md in memory & validate follow-ups
        new_claude = transform_claude_md(old_claude) if old_claude is not None else None
        if new_claude is not None:
            _, fu_errs = st.parse_follow_ups(new_claude)
            if fu_errs:
                raise MigrationError(f"{claude_path} (Follow-ups after migration): " + "; ".join(fu_errs))

        # Index vault notes for this supervisor's <vault>/<root>
        rel_dash = dashboard[len(root) + 1 :] if root and dashboard.startswith(root + "/") else (None if root else dashboard)
        rel_tmpl = templates_rel[len(root) + 1 :] if root and templates_rel.startswith(root + "/") else (None if root else templates_rel)
        old_texts, uids = st._index_vault(notes_dir, rel_dash, rel_tmpl)

        tracked_uids = {
            item.get("uid")
            for key in ("tasks", "projects", "archived", "history")
            for item in (old_state.get(key) or [])
            if isinstance(item, dict) and item.get("uid")
        }

        new_texts = {}
        note_changes = {}  # rel -> (old_text, new_text)
        for rel, text in old_texts.items():
            props = st.parse_frontmatter(text)[0]
            uid = props.get("uid") if isinstance(props.get("uid"), str) and props.get("uid") else None
            in_scope = (st.note_kind(props) is not None) or (uid in tracked_uids)
            transformed = transform_note_text(text) if in_scope else text
            new_texts[rel] = transformed
            if transformed != text:
                note_changes[rel] = (text, transformed)

        # Transform state.json in memory + targeted note_seen updates
        new_state = transform_state_v2_to_v3(old_state)
        _update_note_seen_for_migration(new_state, old_texts, new_texts, uids)

        # Validate migrated state + notes with state_tool v3 validators
        new_notes_by_uid = st._notes_by_uid(new_texts, uids)
        storage_errs = st._storage_errors(new_state, new_notes_by_uid)
        if storage_errs:
            raise MigrationError(f"{state_path} (v3 storage validation): " + "; ".join(storage_errs))
        domain_errs = st.validate(st.join_view(new_state, new_notes_by_uid))
        if domain_errs:
            raise MigrationError(f"{state_path} (v3 domain validation): " + "; ".join(domain_errs))

        # Verify notes_scan runs cleanly and introduces no spurious cancel-heading project_edit diffs
        old_notes_by_uid = st._notes_by_uid(old_texts, uids)
        for old_p, new_p in zip(old_state.get("projects") or [], new_state.get("projects") or []):
            uid = new_p.get("uid")
            if uid not in old_notes_by_uid or uid not in new_notes_by_uid:
                continue
            old_diff = set(st.doc_changes(old_p.get("note_seen"), st.note_values(old_notes_by_uid[uid])))
            new_diff = set(st.doc_changes(new_p.get("note_seen"), st.note_values(new_notes_by_uid[uid])))
            spurious = (new_diff - old_diff) & {"アーカイブ理由", "取り消し理由"}
            if spurious:
                raise MigrationError(
                    f"{sup}: spurious project_edit diff after migration on {new_p.get('id')}: {sorted(spurious)}"
                )
        st.notes_scan(new_state, new_texts, uids)

        new_state_text = json.dumps(new_state, ensure_ascii=False, indent=2) + "\n"
        state_changed = new_state != old_state
        claude_changed = old_claude is not None and new_claude != old_claude

        dir_plans.append(
            {
                "dir": sup,
                "notes_dir": notes_dir,
                "state_path": state_path,
                "old_state_text": old_state_text,
                "new_state_text": new_state_text,
                "state_changed": state_changed,
                "claude_path": claude_path,
                "old_claude": old_claude,
                "new_claude": new_claude,
                "claude_changed": claude_changed,
                "note_changes": note_changes,
            }
        )

        # Deduplicate shared templates folder per vault
        tmpl_folder = os.path.realpath(os.path.join(vault, templates_rel))
        if tmpl_folder not in template_folders:
            tmpl_changes = {}
            outdated_after = []
            if os.path.isdir(tmpl_folder):
                for path in sorted(Path(tmpl_folder).glob("*.md")):
                    t_old = path.read_text(encoding="utf-8")
                    kind = st.note_kind(st.parse_frontmatter(t_old)[0])
                    if kind is None:
                        continue
                    t_new = transform_template_text(t_old)
                    if t_new != t_old:
                        tmpl_changes[str(path)] = (t_old, t_new)
                    errs = st.template_errors(t_new, kind)
                    if errs:
                        outdated_after.append((str(path), errs))
            template_folders[tmpl_folder] = {
                "owner_dir": sup,
                "changes": tmpl_changes,
                "outdated": outdated_after,
            }

    return {"dirs": dir_plans, "templates": template_folders, "warnings": warnings}


def _apply_plan(plan):
    """Phase B: create timestamped backups and atomically write all changed files."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backups = {}  # sup_dir -> backup_dir

    def ensure_backup_dir(sup_dir):
        if sup_dir not in backups:
            bdir = os.path.join(sup_dir, ".supervisor", "backups", f"v2-to-v3-{ts}")
            os.makedirs(bdir, exist_ok=True)
            backups[sup_dir] = bdir
        return backups[sup_dir]

    def backup_file(sup_dir, rel_backup_path, content):
        dest = os.path.join(ensure_backup_dir(sup_dir), rel_backup_path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        st._write_atomic(dest, content)

    for dp in plan["dirs"]:
        sup = dp["dir"]
        if dp["state_changed"]:
            backup_file(sup, "state.json", dp["old_state_text"])
            st._write_atomic(dp["state_path"], dp["new_state_text"])
        if dp["claude_changed"]:
            backup_file(sup, "CLAUDE.md", dp["old_claude"])
            st._write_atomic(dp["claude_path"], dp["new_claude"])
        for rel, (old_text, new_text) in dp["note_changes"].items():
            backup_file(sup, os.path.join("vault", rel), old_text)
            st._write_atomic(os.path.join(dp["notes_dir"], rel), new_text)

    outdated_report = {}
    for folder, info in plan["templates"].items():
        for path, (old_text, new_text) in info["changes"].items():
            backup_file(info["owner_dir"], os.path.join("templates", os.path.basename(path)), old_text)
            st._write_atomic(path, new_text)
        outdated_report[folder] = [(str(p), errs) for p, errs in st.outdated_templates(folder)]

    return backups, outdated_report


def main(argv=None, runner=None):
    parser = argparse.ArgumentParser(
        description="Migrate session-supervisor directories and Obsidian vault notes from schema v2 to v3."
    )
    parser.add_argument("--dir", dest="dirs", action="append", required=True, help="Supervisor directory (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="Run all checks and print planned changes without writing")
    parser.add_argument(
        "--force-offline",
        action="store_true",
        help="Allow migration when hc is unavailable (use only when supervisor/workers are confirmed stopped)",
    )
    args = parser.parse_args(argv)

    try:
        plan = _plan_migration(args.dirs, force_offline=args.force_offline, runner=runner)
    except MigrationError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    for w in plan["warnings"]:
        print(f"warning: {w}", file=sys.stderr)

    mode = "DRY-RUN" if args.dry_run else "APPLIED"
    if args.dry_run:
        backups = {}
        outdated_report = {folder: info["outdated"] for folder, info in plan["templates"].items()}
    else:
        backups, outdated_report = _apply_plan(plan)

    print(f"=== Migration v2 -> v3 ({mode}) ===")
    for dp in plan["dirs"]:
        changes = (
            int(dp["state_changed"])
            + int(dp["claude_changed"])
            + len(dp["note_changes"])
        )
        print(
            f"- {dp['dir']}: state={'updated' if dp['state_changed'] else 'unchanged'}, "
            f"CLAUDE.md={'updated' if dp['claude_changed'] else 'unchanged'}, "
            f"notes={len(dp['note_changes'])} updated (total={changes})"
        )
        if dp["dir"] in backups:
            print(f"  backup: {backups[dp['dir']]}")

    for folder, info in plan["templates"].items():
        outdated = outdated_report.get(folder, [])
        print(f"- templates {folder}: {len(info['changes'])} updated, {len(outdated)} outdated")
        for path, errs in outdated:
            print(f"  outdated template: {path}: {'; '.join(errs)}")

    if not args.dry_run:
        print("\nNext manual steps:")
        for dp in plan["dirs"]:
            print(f"  1. python3 skill/scripts/state_tool.py setup --dir {dp['dir']}")
        print("  2. Rebuild/reload the Obsidian plugin")
        print("  3. Start supervisor with sv.sh start")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
