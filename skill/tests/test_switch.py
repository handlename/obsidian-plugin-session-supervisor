"""The switch of a supervisor directory from the Python scripts to svctl, and the way back (ADR 44).

The directories are made here. PATH holds fakes of the programs that would act outside them, and the system's own.
"""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from svctl_compare import real_run

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent.parent
OLD = TESTS / "python"
PUSH, LOG = ({"tool_name": "Bash", "tool_input": {"command": c}} for c in ("git push", "git log"))


@pytest.fixture(scope="module")
def skill(tmp_path_factory):
    """The skill of a checkout after a build of svctl."""
    checkout = tmp_path_factory.mktemp("checkout")
    shutil.copytree(REPO / "scripts", checkout / "scripts")
    shutil.copytree(REPO / "skill", checkout / "skill", ignore=shutil.ignore_patterns("tests", "svctl.json", ".compare"))
    done = real_run(["node", "scripts/build-svctl.mjs"], cwd=checkout, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return checkout / "skill"


class Directory:
    def __init__(self, root):
        self.dir, self.bin, self.calls = root / "my sup", root / "bin", root / "calls"
        self.bin.mkdir()
        (root / "tmp").mkdir()
        # `hc ls` answers in both forms; the fakes only note what they are asked.
        for name in ("hc", "herdr-app", "gh", "claude"):
            self.program(name, f'echo "{name} $*" >> "{self.calls}"\n[ "$*" != "ls --json" ] || echo \'{{"terminals": []}}\'')
        self.env = {"PATH": f"{self.bin}:{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(root / "home"),
                    "TMPDIR": str(root / "tmp"), "CLAUDE_CONFIG_DIR": str(root / "claude")}

    def program(self, name, text):
        (self.bin / name).write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
        (self.bin / name).chmod(0o755)

    def run(self, *argv, **kwargs):
        return real_run([str(a) for a in argv], capture_output=True, text=True, env=self.env, cwd=self.dir.parent, **kwargs)

    def ok(self, *argv, **kwargs):
        done = self.run(*argv, **kwargs)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def setup_old(self):
        return self.ok(sys.executable, OLD / "scripts/state_tool.py", "setup", "--dir", self.dir)

    def tool(self, *argv, **kwargs):
        return self.run(sys.executable, self.dir / ".supervisor/state_tool.py", *argv, **kwargs)

    def hooks(self, folder=""):
        settings = json.loads((self.dir / folder / ".claude/settings.json").read_text(encoding="utf-8"))
        return {event: [h["command"] for entry in entries for h in entry["hooks"]] for event, entries in settings["hooks"].items()}

    def files(self):
        return {str(p.relative_to(self.dir)): p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}


@pytest.fixture
def old(tmp_path):
    """A directory of the Python version, with a project directory."""
    d = Directory(tmp_path)
    d.setup_old()
    d.ok(sys.executable, d.dir / ".supervisor/state_tool.py", "prepare-dir", "--claude-md", d.dir / "CLAUDE.md", "--project", "P-0001-a")
    return d


@pytest.fixture
def switched(old, skill):
    # As an earlier version of the instructions says.
    old.report = old.ok(sys.executable, skill / "scripts/state_tool.py", "setup", "--dir", old.dir)
    return old


def test_setup_switches_an_existing_directory(old, skill):
    before, hooks = old.files(), old.hooks()
    digest = old.tool("digest", "--state", old.dir / "state.json").stdout
    report = old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    for line in (f"created: {old.dir}/.supervisor/svctl", f"updated: {old.dir}/.supervisor/state_tool.py", f"updated: {old.dir}/sv.sh",
                 f"exists: {old.dir}/state.json", f"exists: {old.dir}/CLAUDE.md"):
        assert line in report.splitlines()
    after = old.files()
    assert {p for p in after if after[p] != before.get(p)} == {".supervisor/svctl", ".supervisor/state_tool.py", "sv.sh"}
    assert before.keys() <= after.keys() and old.hooks() == hooks
    assert old.tool("digest", "--state", old.dir / "state.json").stdout == digest
    versions = {old.tool("version").stdout, old.ok(sys.executable, skill / "scripts/state_tool.py", "version"),
                old.ok(old.dir / ".supervisor/svctl", "version")}
    assert versions == {json.loads((skill / "svctl.json").read_text())["hash"] + "\n"}
    assert "updated: " not in (again := old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)) and "created: " not in again


def test_running_sessions_keep_their_guard(old, skill):
    """The hooks of running sessions, and the guard behind them, end like before the switch: allowed, blocked, or broken."""
    project = next((old.dir.parent / f"{old.dir.name}-work").iterdir())
    folders = {"": old.dir, "chat": old.dir / "chat", "manager": project}
    calls = [(json.dumps(PUSH), 2), (json.dumps(LOG), 0), ("{not json", 0), ("[]", 0), ("", 0),
             (json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(old.dir / "state.json")}, "cwd": str(old.dir)}), 2)]
    usage = (["guard"], ["guard", "--dir", old.dir, "--role", "worker"], ["guard", "--dir"])

    def verdicts():
        out = []
        for role, folder in folders.items():
            hooks = json.loads((folder / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
            hook = hooks[0]["hooks"][0]["command"]
            for payload, want in calls:
                done = old.run("/bin/sh", "-c", hook, input=payload)
                direct = old.tool("guard", "--dir", folder, *(["--role", role] if role else []), input=payload)
                assert done.returncode == want, (role, payload, done.stderr)
                assert direct.returncode == {2: 3, 0: 0}[want]
                blocked = "] blocked:" in done.stderr
                assert blocked == (want == 2)
                # The text of a warning names what the language calls the error.
                out.append((done.returncode, direct.returncode, done.stderr if blocked else bool(done.stderr)))
        return out + [old.tool(*argv, input=json.dumps(PUSH)).returncode for argv in usage]

    before = verdicts()
    assert before[-3:] == [2, 2, 2]
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    assert verdicts() == before


@pytest.mark.parametrize("harm", ["missing", "not executable", "other platform"])
def test_a_guard_that_cannot_run_lets_the_call_through_as_a_missing_script_did(switched, harm):
    svctl = switched.dir / ".supervisor/svctl"
    if harm == "missing":
        svctl.unlink()
    elif harm == "not executable":
        svctl.chmod(0o644)
    else:
        svctl.write_bytes(b"\x7fELF\x02\x01\x01" + bytes(64))
    direct = switched.tool("guard", "--dir", switched.dir, input=json.dumps(PUSH))
    assert direct.returncode == 1 and "svctl cannot run" in direct.stderr and "run setup again" in direct.stderr
    done = switched.run("/bin/sh", "-c", switched.hooks()["PreToolUse"][0], input=json.dumps(PUSH))
    assert done.returncode == 0


def test_the_agent_that_agent_client_runs(old, skill):
    chat = old.dir / "chat"
    old.program("agent-of-this-test", "pwd; cat; exit 5")
    argv = [sys.executable, skill / "scripts/acp_in_dir.py", chat, old.bin / "agent-of-this-test"]
    line = '{"method": "session/new", "params": {"cwd": "/vault"}}\n'
    early = old.run(*argv, input=line)
    assert early.returncode == 1 and "Run setup" in early.stderr and not early.stdout
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    done = old.run(*argv, input=line)
    assert (done.returncode, done.stdout) == (5, f"{chat}\n" + line.replace("/vault", str(chat)))
    assert old.run(*argv[:3]).returncode == 2


def test_sv_sh(switched):
    sv = switched.dir / "sv.sh"
    assert os.access(sv, os.X_OK)
    for argv in ((), ("nonesuch",), ("--help",), ("stop", "x")):
        done = switched.run(sv, *argv)
        assert done.returncode == 2 and done.stderr.startswith("usage: sv.sh start|restart|stop|chat|advisor\n")
    assert not switched.calls.exists()
    sv.chmod(0o644)
    switched.ok("/bin/bash", sv, "stop")  # as the plugin runs it
    calls = switched.calls.read_text().splitlines()
    assert "hc kill sv" in calls and calls[-1] == "hc ls"
    (switched.bin / "hc").unlink()
    # The plugin looks for this text (svResult in src/run-setup.ts).
    assert "No such file or directory: 'hc'" in switched.run("/bin/bash", sv, "stop").stderr
    done = switched.run("/bin/bash", sv, "advisor")
    assert done.returncode == 1 and "no advisor" in done.stderr


def test_the_way_back(switched):
    """The setup of the earlier plugin version makes the directory a Python one again; nothing has to be converted."""
    state = (switched.dir / "state.json").read_bytes()
    hooks = switched.hooks()
    report = switched.setup_old()
    assert f"updated: {switched.dir}/.supervisor/state_tool.py" in report and f"updated: {switched.dir}/sv.sh" in report
    (switched.dir / ".supervisor/svctl").unlink()
    assert (switched.dir / ".supervisor/state_tool.py").read_bytes() == (OLD / "scripts/state_tool.py").read_bytes()
    assert (switched.dir / "state.json").read_bytes() == state and switched.hooks() == hooks
    assert switched.run("/bin/sh", "-c", hooks["PreToolUse"][0], input=json.dumps(PUSH)).returncode == 2
    assert switched.tool("digest", "--state", switched.dir / "state.json").returncode == 0


@pytest.mark.parametrize("folder", ["", "chat"])
def test_a_failed_setup_changes_nothing(old, skill, folder):
    settings = old.dir / folder / ".claude/settings.json"
    settings.write_text("{", encoding="utf-8")
    before = old.files()
    done = old.run("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    assert done.returncode == 1 and "is not valid JSON" in done.stderr
    assert old.files() == before


def test_turn_start_names_an_outdated_tool(switched, skill):
    extracted = switched.dir / "vault/.obsidian/plugins/session-supervisor/skill"
    extracted.mkdir(parents=True)
    turn_start = lambda: json.loads(switched.ok(switched.dir / ".supervisor/svctl", "turn-start", "--state", switched.dir / "state.json"))
    shutil.copy(skill / "svctl.json", extracted)
    assert not any("extracted skill" in w for w in turn_start().get("warnings", []))
    (extracted / "svctl.json").write_text('{"hash": "000000000000"}', encoding="utf-8")
    assert any("step 5 of the Capability check" in w for w in turn_start()["warnings"])
