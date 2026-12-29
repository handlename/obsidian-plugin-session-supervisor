"""Compares the Python version and its Go port on a copy of a real supervisor directory (ADR 44).

    go build -tags compare -o <binary> ./cmd/compare     (in skill/svctl)
    python3 skill/tests/compare_state_copy.py --dir <supervisor directory> --svctl-compare <binary>

It reads the directory and the notes folder once, to copy state.json, CLAUDE.md, the chat requests, the plugin's folder
settings, and the notes into a temporary directory that only this user can read and that is deleted at the end. It then
runs the subcommands that write nothing, on the copy alone. hc, gh, git, herdr-app, and claude are fakes that fail, no
other program is on PATH, and HOME is an empty directory: nothing is sent or started, and no transcript is read. It
prints only counts and the names of the subcommands that differ. The exit code is 1 when one differs.
"""

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import signal
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent / "python" / "scripts")]

import state_tool as st  # noqa: E402
import svctl_compare  # noqa: E402

FAKES = ("hc", "gh", "git", "herdr-app", "claude")
# One of these on the command line would write or send something; no command below has them.
FORBIDDEN = {"commit", "setup", "attach", "send", "cloud-send", "chat-send", "chat-reply", "observe", "prepare-worktree",
             "remove-worktree", "watch-vault", "follow-ups", "pr-status", "last-message", "--run", "--exec"}


def copy_of(source, home):
    """A supervisor directory in home with its vault, copied from source."""
    sup, vault = home / "sup", home / "vault"
    (sup / ".supervisor").mkdir(parents=True)
    notes, root, _ = st.notes_root(str(source))
    real_vault = Path(st.vault_locations(str(source))[0])
    shutil.copyfile(source / "state.json", sup / "state.json")
    for base, dirs, files in os.walk(notes):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            path = Path(base, name)
            if name.endswith(".md") and path.is_file() and not path.is_symlink():
                target = vault / root / path.relative_to(notes)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
    for path, target in ((real_vault / st.PLUGIN_DATA, vault / st.PLUGIN_DATA), (source / ".supervisor/chat", sup / ".supervisor/chat")):
        if path.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        elif path.is_dir():
            shutil.copytree(path, target)
    text = re.sub(r"(?m)^(\s*- (?:vault|reference):).*\n?", "", (source / "CLAUDE.md").read_text(encoding="utf-8"))
    text = re.sub(r"(?m)^(## Locations[ \t]*\n)", lambda m: f"{m.group(1)}- vault: {vault}\n", text, count=1)
    (sup / "CLAUDE.md").write_text(text, encoding="utf-8")
    if Path(st.vault_locations(str(sup))[0]) != vault or len(st._vault_index(str(sup / "state.json"))[1]) != len(st._vault_index(str(source / "state.json"))[1]):
        raise SystemExit("the settings in CLAUDE.md do not lead to the copied notes; nothing was compared")
    return sup


def commands(sup):
    """The command lines to compare, as (argv, stdin)."""
    state_path, claude_md = str(sup / "state.json"), str(sup / "CLAUDE.md")
    state = json.loads((sup / "state.json").read_text(encoding="utf-8"))
    on_state = lambda name, *more: [name, "--state", state_path, *more]
    out = [on_state(name) for name in ("digest", "notes-scan", "turn-start", "stale-waits", "observe-hc", "vanished-managers", "chat-inbox")]
    out += [["locations", "--dir", str(sup), "--key", key] for key in ("name_prefix", "herdr_space", "advisor")]
    out += [["advisor-brief", "--dir", str(sup)], ["validate-follow-ups", "--claude-md", claude_md],
            ["validate-merge-ready", "--claude-md", claude_md], ["prepare-dir", "--claude-md", claude_md, "--show"]]
    for project in state.get("projects", []):
        out += [on_state("roster", "--project", project["id"]), on_state("manager-reconcile", "--project", project["id"]),
                on_state("launch-plan", "--claude-md", claude_md, "--worker", st.manager_handle(project), "--resume")]
    for task in state.get("tasks", []):
        out += [on_state("serial-check", "--task", task["id"], "--cwd", "/"), on_state("worker-runtime", "--claude-md", claude_md, "--task", task["id"])]
    for worker in state.get("workers", []):
        out.append(on_state("worker-rules", "--worker", worker["id"]))
        if worker.get("cwd"):
            out.append(on_state("check-cwd", "--cwd", worker["cwd"]))
    uids = [item["uid"] for key in ("projects", "tasks", "history") for item in state.get(key, []) if item.get("uid")]
    out += [on_state("note-show", "--uid", uid, *full) for uid in uids for full in ((), ("--full",))]
    for argv in out:
        if FORBIDDEN & set(argv) or argv[0] == "prepare-dir" and argv[-1] != "--show":
            raise SystemExit("a command that is not read-only")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dir", required=True, type=Path)
    parser.add_argument("--svctl-compare", required=True)
    args = parser.parse_args()
    source, binary = args.dir.resolve(), os.path.abspath(args.svctl_compare)
    for number in signal.SIGTERM, signal.SIGHUP:
        signal.signal(number, lambda n, _: sys.exit(128 + n))  # so that the copy is deleted
    with tempfile.TemporaryDirectory(prefix="svctl-compare-") as tmp:  # mode 0700
        home = Path(tmp).resolve()
        (home / "bin").mkdir()
        for name in FAKES:
            (home / "bin" / name).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            (home / "bin" / name).chmod(0o700)
        sup = copy_of(source, home)
        (home / "home").mkdir()
        os.environ.clear()
        os.environ.update(PATH=str(home / "bin"), HOME=str(home / "home"), LC_ALL="C.UTF-8")
        os.chdir(home)
        go = svctl_compare.Go(binary)
        svctl_compare.install(st, go)
        go.temp_dirs.clear()  # the commands write nothing, which is checked once at the end
        before = svctl_compare.snapshot([home])
        compared, different, codes = Counter(), Counter(), Counter()
        for argv in commands(sup):
            seen = len(go.differences)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = st.main(argv)
            compared[argv[0]] += 1
            codes["succeeded" if code == 0 else "refused"] += 1
            different[argv[0]] += len(go.differences) > seen
        go.close()
        changed = svctl_compare.snapshot([home]) != before
    print(f"compared: {sum(compared.values())} command lines ({', '.join(f'{k} {n}' for k, n in sorted(compared.items()))})")
    print(f"exit codes of the Python version: {', '.join(f'{k} {n}' for k, n in sorted(codes.items()))}")
    print(f"different: {sum(different.values())}" + "".join(f"\n  {name}: {n}" for name, n in sorted(different.items()) if n))
    if changed:
        print("the copy was changed by a command that should write nothing")
    return 1 if changed or sum(different.values()) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # the message could hold private text
        sys.exit(f"stopped by {type(e).__name__}")
