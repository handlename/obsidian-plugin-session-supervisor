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
EVERYWHERE = ("", "chat", "manager")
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

    def folder(self, role):
        return next((self.dir.parent / f"{self.dir.name}-work").iterdir()) if role == "manager" else self.dir / role

    def guard(self, role, call=LOG, **env):
        """Runs the guard hook of role as Claude Code does, on a call or on raw input."""
        hooks = self.hooks(self.folder(role))["PreToolUse"]
        assert len(hooks) == 1
        self.env.update(env)
        return self.run("/bin/sh", "-c", hooks[0], input=call if isinstance(call, str) else json.dumps(call))

    def restore_hooks(self):
        return self.run(self.dir / ".supervisor/svctl", "restore-hooks", "--dir", self.dir)

    def files(self):
        return {str(p.relative_to(self.dir)): p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}


@pytest.fixture
def old(tmp_path):
    """A directory of the Python version, with a project directory."""
    d = Directory(tmp_path)
    d.setup_old()
    d.ok(sys.executable, d.dir / ".supervisor/state_tool.py", "prepare-dir", "--claude-md", d.dir / "CLAUDE.md", "--project", "P-0001-a")
    # A project as setup reads it.
    path = d.dir / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["projects"] = [{"id": "P-0001", "dir": str(d.folder("manager"))}]
    path.write_text(json.dumps(state), encoding="utf-8")
    return d


@pytest.fixture
def switched(old, skill):
    # As an earlier version of the instructions says.
    old.report = old.ok(sys.executable, skill / "scripts/state_tool.py", "setup", "--dir", old.dir)
    return old


def test_setup_switches_an_existing_directory(old, skill):
    before = old.files()
    digest = old.tool("digest", "--state", old.dir / "state.json").stdout
    report = old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    for line in (f"created: {old.dir}/.supervisor/svctl", f"updated: {old.dir}/.supervisor/state_tool.py", f"updated: {old.dir}/sv.sh",
                 f"exists: {old.dir}/state.json", f"exists: {old.dir}/CLAUDE.md"):
        assert line in report.splitlines()
    after = old.files()
    assert {p for p in after if after[p] != before.get(p)} == {".supervisor/svctl", ".supervisor/state_tool.py", "sv.sh", ".claude/settings.json", "chat/.claude/settings.json"}
    assert before.keys() <= after.keys()
    svctl = f"'{old.dir}/.supervisor/svctl'"
    assert old.hooks()["SessionStart"] == [f"{svctl} digest --state '{old.dir}/state.json'"]
    assert old.ok("/bin/sh", "-c", old.hooks()["SessionStart"][0]) == digest
    for role in EVERYWHERE:
        hook, = old.hooks(old.folder(role))["PreToolUse"]
        assert hook.startswith(f"{svctl} guard --dir '{old.folder(role)}'{role and ' --role ' + role} --hook; ")
    assert old.tool("digest", "--state", old.dir / "state.json").stdout == digest
    versions = {old.tool("version").stdout, old.ok(sys.executable, skill / "scripts/state_tool.py", "version"),
                old.ok(old.dir / ".supervisor/svctl", "version")}
    assert versions == {json.loads((skill / "svctl.json").read_text())["hash"] + "\n"}
    assert "updated: " not in (again := old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)) and "created: " not in again


def harm(d, how, crashing=None):
    """Breaks the installed svctl."""
    svctl = d.dir / ".supervisor/svctl"
    svctl.unlink(missing_ok=True)
    if how == "missing":
        return
    texts = {"empty": b"", "not executable": b"x", "other platform": b"\x7fELF\x02\x01\x01" + bytes(64), "killed": b"#!/bin/sh\nkill -9 $$\n",
             "usage error": b"#!/bin/sh\nexit 2\n", "ends with 0": b"#!/bin/sh\nexit 0\n"}
    if how == "panic":
        shutil.copy(crashing, svctl)
        d.env["SVCTL_CRASH"] = "fatal"
    else:
        svctl.write_bytes(texts[how])
    svctl.chmod(0o644 if how == "not executable" else 0o755)


HARMS = ("missing", "empty", "not executable", "other platform", "killed", "usage error", "ends with 0", "panic")


@pytest.fixture(scope="module")
def crashing(tmp_path_factory):
    path = tmp_path_factory.mktemp("crashing") / "svctl"
    done = real_run(["go", "build", "-tags", "guardcrash", "-o", str(path), "."], cwd=REPO / "skill/svctl", capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return path


def calls_and_verdicts(d):
    protected = {"tool_name": "Write", "tool_input": {"file_path": str(d.dir / "state.json")}, "cwd": str(d.dir)}
    own = {"tool_name": "Write", "tool_input": {"file_path": "x.txt"}}
    return [(PUSH, 2), (LOG, 0), (protected, 2), (own, 0), ({"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}}, 0)]


def test_a_working_guard_judges_as_before(old, skill):
    """The new hooks, and the ones that running sessions still have, block and pass the same calls with the same text."""
    before = {role: old.hooks(old.folder(role))["PreToolUse"][0] for role in EVERYWHERE}
    run = lambda hook, call: (lambda done: (done.returncode, done.stderr))(old.run("/bin/sh", "-c", hook, input=json.dumps(call)))
    want = {role: [run(before[role], call) for call, _ in calls_and_verdicts(old)] for role in EVERYWHERE}
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    for role in EVERYWHERE:
        now = old.hooks(old.folder(role))["PreToolUse"][0]
        assert now != before[role]
        assert [code for code, _ in want[role]] == [code for _, code in calls_and_verdicts(old)]
        for hook in now, before[role]:
            assert [run(hook, call) for call, _ in calls_and_verdicts(old)] == want[role]


@pytest.mark.parametrize("how", HARMS)
def test_a_guard_that_does_not_work_stops_everything_until_run_setup(old, skill, crashing, how):
    before = {role: old.hooks(old.folder(role))["PreToolUse"][0] for role in EVERYWHERE}
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    harm(old, how, crashing)
    for role in EVERYWHERE:
        for call in LOG, PUSH, {"tool_name": "Write", "tool_input": {"file_path": "x.txt"}}:
            done = old.guard(role, call)
            assert done.returncode == 2, (role, call)
            assert "[session-supervisor guard] blocked: svctl, which checks" in done.stderr and "Run setup" in done.stderr
            # The cause, in the words of the shell or of Go.
            cause = {"missing": "exit code 127", "not executable": "ermission denied", "panic": "panic: crash", "killed": "exit code 137"}.get(how, "exit code")
            assert cause in done.stderr
            # Sessions that started before the switch.
            done = old.run("/bin/sh", "-c", before[role], input=json.dumps(call))
            assert done.returncode == 2 and "svctl" in done.stderr
    # What the plugin runs, outside any session.
    old.env.pop("SVCTL_CRASH", None)
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    for role in EVERYWHERE:
        assert [old.guard(role, call).returncode for call in (LOG, PUSH)] == [0, 2]


@pytest.mark.parametrize("payload", ["{not json", "[]", ""])
def test_a_call_that_cannot_be_read_is_blocked_without_the_advice_to_run_setup(switched, payload):
    for role in EVERYWHERE:
        done = switched.guard(role, payload)
        assert done.returncode == 2 and "blocked: this call could not be checked" in done.stderr and "Run setup" not in done.stderr


def test_a_recovered_panic_is_blocked(switched, crashing):
    shutil.copy(crashing, switched.dir / ".supervisor/svctl")
    done = switched.guard("")
    assert done.returncode == 2 and "could not be checked: crash in the guard" in done.stderr and "Run setup" not in done.stderr


def test_every_moment_of_the_switch_is_guarded(old, skill):
    """A running session keeps its old hook. Before setup it runs the old script; svctl is there before the relay."""
    hook = old.hooks()["PreToolUse"][0]
    push = lambda: old.run("/bin/sh", "-c", hook, input=json.dumps(PUSH)).returncode
    log = lambda: old.run("/bin/sh", "-c", hook, input=json.dumps(LOG)).returncode
    assert (push(), log()) == (2, 0)
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    relay = old.dir / ".supervisor/state_tool.py"
    new = relay.read_bytes()
    relay.write_bytes((OLD / "scripts/state_tool.py").read_bytes())  # svctl installed, the script not yet replaced
    assert (push(), log()) == (2, 0)
    relay.write_bytes(new)
    assert (push(), log()) == (2, 0)


def test_what_setup_cannot_update_is_reported(old, skill):
    state = json.loads((old.dir / "state.json").read_text(encoding="utf-8"))
    broken = old.dir.parent / "broken"
    (broken / ".claude").mkdir(parents=True)
    (broken / ".claude/settings.json").write_text("{", encoding="utf-8")
    closed = old.dir.parent / "closed"
    closed.mkdir()
    state["projects"] = [{"id": "P-0002", "dir": str(broken)}, {"id": "P-0003", "dir": str(old.dir.parent / "gone")},
                         {"id": "P-0004", "dir": str(closed), "close": {"at": "x", "reason": "x"}}, *state["projects"]]
    (old.dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    report = old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    assert f"NOT UPDATED: {broken}/.claude/settings.json (" in report and "is not valid JSON" in report
    assert f"{old.dir.parent}/gone/.claude/settings.json (the directory of P-0003 is missing)" in report
    assert f"updated: {old.folder('manager')}/.claude/settings.json" in report
    assert not list(closed.iterdir()) and not (old.dir.parent / "gone").exists()
    assert [old.guard(role, PUSH).returncode for role in EVERYWHERE] == [2, 2, 2]


def test_a_broken_state_does_not_keep_the_guards_from_the_new_form(old, skill):
    (old.dir / "state.json").write_text("{", encoding="utf-8")
    done = old.run("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    assert "NOT UPDATED: the guards of the projects (cannot read" in done.stdout, done.stderr
    for role in "", "chat":
        assert "--hook" in old.hooks(old.folder(role))["PreToolUse"][0]


def test_prepare_dir_updates_the_hook_of_a_project(old, skill):
    state = json.loads((old.dir / "state.json").read_text(encoding="utf-8"))
    state["projects"][0]["close"] = {"at": "x", "reason": "x"}
    (old.dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    prepare = [old.dir / ".supervisor/svctl", "prepare-dir", "--claude-md", old.dir / "CLAUDE.md", "--project", "P-0001-a"]
    assert "--hook" not in old.hooks(old.folder("manager"))["PreToolUse"][0]
    assert "updated: " in old.ok(*prepare)
    assert "--hook" in old.hooks(old.folder("manager"))["PreToolUse"][0] and old.guard("manager", PUSH).returncode == 2
    assert "updated: " not in old.ok(*prepare)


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
    """What an earlier plugin and a running session call."""
    sv = switched.dir / "sv.sh"
    assert os.access(sv, os.X_OK)
    for argv in ((), ("nonesuch",), ("--help",), ("stop", "x")):
        done = switched.run(sv, *argv)
        assert done.returncode == 2 and done.stderr.startswith("usage: svctl session start|restart|stop|chat|advisor ")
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
    (switched.dir / ".supervisor/svctl").chmod(0o644)
    done = switched.run("/bin/bash", sv, "stop")
    assert done.returncode == 126 and "ermission denied" in done.stderr and "Run setup" in done.stderr


def test_svctl_session(switched, skill):
    """The command does what sv.sh does, in a directory without that file too, and setup does not bring it back."""
    svctl, results = switched.dir / ".supervisor/svctl", []
    for argv in ((switched.dir / "sv.sh", "stop"), (svctl, "session", "stop")):
        switched.calls.unlink(missing_ok=True)
        results.append((switched.ok(*argv), switched.calls.read_text()))
    assert results[0] == results[1] and "hc kill sv\n" in results[0][1]
    (switched.dir / "sv.sh").unlink()
    assert "sv.sh" not in switched.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", switched.dir)
    assert not (switched.dir / "sv.sh").exists()
    # The guard lets sv and a manager run what it let them run as sv.sh, and stops sv-chat, which has no use for it.
    for role, blocked in (("", False), ("manager", False), ("chat", True)):
        for command in (f"'{svctl}' session restart", f"sh -c \"'{svctl}' session stop\"", "env A=1 .supervisor/svctl session chat"):
            done = switched.guard(role, {"tool_name": "Bash", "tool_input": {"command": command}})
            assert done.returncode == (2 if blocked else 0), (role, command, done.stderr)


def test_way_back_without_sv_sh(old, skill):
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    (old.dir / "sv.sh").unlink()
    assert f"created: {old.dir}/sv.sh" in old.setup_old()
    assert (old.dir / "sv.sh").read_bytes() == (OLD / "assets/sv.sh").read_bytes()
    assert old.restore_hooks().returncode == 0
    (old.dir / ".supervisor/svctl").unlink()
    old.ok(old.dir / "sv.sh", "stop")
    assert "hc kill sv\n" in old.calls.read_text()


def test_the_way_back(old, skill):
    """The setup of the earlier plugin version and restore-hooks make the directory a Python one again."""
    before = {role: (old.folder(role) / ".claude/settings.json").read_text(encoding="utf-8") for role in EVERYWHERE}
    state = (old.dir / "state.json").read_bytes()
    old.ok("/bin/bash", skill / "scripts/setup.sh", "--dir", old.dir)
    early = old.restore_hooks()
    assert early.returncode == 1 and "run the setup of the earlier plugin version first" in early.stderr
    report = old.setup_old()
    assert f"updated: {old.dir}/.supervisor/state_tool.py" in report and f"updated: {old.dir}/sv.sh" in report
    assert (old.dir / ".supervisor/state_tool.py").read_bytes() == (OLD / "scripts/state_tool.py").read_bytes()
    assert len(old.hooks()["PreToolUse"]) == 2  # that setup leaves the new hook
    done = old.restore_hooks()
    assert done.returncode == 0 and done.stdout.count("updated: ") == 3, done.stdout + done.stderr
    assert old.restore_hooks().stdout.count("exists: ") == 3
    (old.dir / ".supervisor/svctl").unlink()
    for role in EVERYWHERE:
        text = (old.folder(role) / ".claude/settings.json").read_text(encoding="utf-8")
        assert "svctl" not in text and json.loads(text) == json.loads(before[role])
        assert [old.guard(role, call).returncode for call, _ in calls_and_verdicts(old)] == [code for _, code in calls_and_verdicts(old)]
    assert (old.dir / "state.json").read_bytes() == state
    assert old.tool("digest", "--state", old.dir / "state.json").returncode == 0


def test_restore_hooks_names_a_project_it_cannot_change(switched):
    switched.setup_old()
    (switched.folder("manager") / ".claude/settings.json").write_text("{", encoding="utf-8")
    done = switched.restore_hooks()
    assert done.returncode == 1 and "NOT UPDATED: " in done.stdout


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
