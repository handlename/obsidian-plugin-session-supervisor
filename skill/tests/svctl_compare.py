"""Compares the Python version with its Go port, while both exist (ADR 44).

`python3 -m pytest skill/tests --svctl-compare <binary>` repeats in Go what the tests do in Python, and fails a test on a
different result. The binary is built with `go build -tags compare -o <binary> ./cmd/compare` in skill/svctl. Repeated are:

- the calls of the ported functions (the names come from the binary), with the same arguments;
- the command lines, run through `st.main` or as a process: with the same files (the temporary directories of the test as
  they were before the call), the same time, and the same answers of the programs they start. Compared are the exit code,
  the output, the programs started, and the files afterwards.
"""

import contextlib
import copy
import functools
import inspect
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "python" / "scripts" / "state_tool.py"
FAILED = ["error"]
# What differs on purpose: `version` prints a hash of the source, and the guard is compared in test_svctl_compare.py.
SKIPPED_COMMANDS = ("version", "guard")
# svctl compares its own version with the one of the extracted skill (test_switch.py), the script its text.
OUTDATED_TOOL = re.compile(r', "the installed state_tool\.py differs from the extracted skill \([^"]*"')
# The hooks that setup writes call svctl itself, and block when it does not work (ADR 45). Tested in test_switch.py.
HOOKS = [(re.compile(r"""(?<="command": ")python3 ('?)(/[^'"\n]*)/state_tool\.py\1 (guard|digest) ([^;"\n]*)(?:; \[ \$\? -eq 3 \] && exit 2; exit 0)?(?="\n)"""), r"HOOK \2 \3 \4"),
         # Go changes the hook that Python wrote.
         (re.compile(r"(?m)^(?:exists|updated)(: .*/\.claude/settings\.json)$"), r"there\1"),
         (re.compile(r"""(?<="command": ")('?)(/[^'"\n]*)/svctl\1 (guard|digest) ([^;"\n]*?)(?: --hook; code=[^\n]*; exit 2)?(?="\n)"""), r"HOOK \2 \3 \4")]
# setup of svctl creates no sv.sh (ADR 46). Tested in test_switch.py.
LAUNCHER = [(re.compile(r"(?m)^created: .*/sv\.sh\n"), "")]
real_run = subprocess.run
real_mkdtemp = tempfile.mkdtemp


class Go:
    """The compare binary, one process per home, configuration, and working directory, which the functions read."""

    def __init__(self, binary):
        self.binary, self.processes, self.calls = os.path.abspath(binary), {}, Counter()
        self.not_compared = Counter()
        self.nested, self.differences = False, []
        self.temp_dirs = []

    def __call__(self, name, *args):
        key = (os.environ.get("HOME"), os.environ.get("CLAUDE_CONFIG_DIR"), os.getcwd())
        if key not in self.processes:
            self.processes[key] = subprocess.Popen([self.binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        process = self.processes[key]
        process.stdin.write(json.dumps([name, *args]).encode() + b"\n")
        process.stdin.flush()
        line = process.stdout.readline()
        if not line:
            raise AssertionError(f"the Go port ended while it ran {name}")
        self.calls[name] += 1
        return json.loads(line)

    def many(self, calls):
        """The answers to a list of [function, argument...], computed in one process."""
        lines = "".join(json.dumps(call) + "\n" for call in calls)
        done = real_run([self.binary], input=lines, capture_output=True, text=True, check=True)
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        assert len(answers) == len(calls)
        self.calls.update(call[0] for call in calls)
        return answers

    def main(self, request, env, cwd):
        """One command line in a process of its own, because it reads the environment."""
        done = real_run([self.binary], input=json.dumps(["main", request]) + "\n", capture_output=True, text=True, env=env, cwd=cwd)
        if done.returncode or not done.stdout:
            raise AssertionError(f"the Go port ended with {done.returncode} while it ran {request['argv']}: {done.stderr[-2000:]}")
        return json.loads(done.stdout)

    def differ(self, what, want, got):
        self.differences.append(f"{what}\n    Python {shown(want, got)}\n    Go     {shown(got, want)}")

    def close(self):
        for process in self.processes.values():
            process.stdin.close()
            process.wait()


def shown(value, other):
    """The text of value around the first place where it differs from other."""
    a, b = (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in (value, other))
    at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    start = max(0, at - 160)
    return ("..." if start else "") + repr(a[start:at + 240])


def normal(value):
    """value as what cmd/compare reads and answers."""
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise TypeError("keys that are no strings")
        return {k: normal(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normal(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(normal(v) for v in value)
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, subprocess.CompletedProcess):
        return {"code": value.returncode, "stdout": value.stdout, "stderr": value.stderr}
    if value is None or isinstance(value, (str, int, float)):
        return value
    raise TypeError(f"{type(value).__name__} cannot be sent")


def recorder(function, calls):
    """function, noting each call as [arguments, result]."""
    def recorded(*args, **kwargs):
        try:
            result = function(*args, **kwargs)
        except subprocess.TimeoutExpired:
            calls.append([normal(args), {"error": "timeout"}])
            raise
        except FileNotFoundError:
            calls.append([normal(args), {"error": "missing"}])
            raise
        calls.append([normal(args), normal(result)])
        return result
    return recorded


def snapshot(roots):
    """{path: (mode, content)} of everything in the directories, without what git and Python keep for themselves."""
    out = {}
    for root in roots:
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
            for name in dirs + files:
                path = os.path.join(base, name)
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    content = os.readlink(path)
                elif stat.S_ISREG(info.st_mode) and os.access(path, os.R_OK):
                    content = Path(path).read_bytes().decode("utf-8", "backslashreplace")
                else:
                    content = None
                out[path] = (stat.S_IMODE(info.st_mode), content)
    return out


def copy_tree(source, target):
    shutil.copytree(source, target, symlinks=True, copy_function=shutil.copy2)


@contextlib.contextmanager
def same_files(go):
    """Yields run(f), which calls f with the temporary directories as they are now and returns their files afterwards.
    What the block does to them itself stays."""
    roots = [d for d in go.temp_dirs if os.path.isdir(d)]
    go.temp_dirs[:] = roots
    store = real_mkdtemp(prefix="svctl-compare-")
    try:
        for i, root in enumerate(roots):
            copy_tree(root, f"{store}/before{i}")

        def run(f):
            for i, root in enumerate(roots):
                os.rename(root, f"{store}/after{i}")
                os.rename(f"{store}/before{i}", root)
            try:
                result = f()
                return result, snapshot(roots)
            finally:
                for i, root in enumerate(roots):
                    shutil.rmtree(root)
                    os.rename(f"{store}/after{i}", root)
        yield run, roots
    finally:
        shutil.rmtree(store, ignore_errors=True)


def without_intended(value):
    """value without what differs on purpose."""
    if isinstance(value, str):
        value = OUTDATED_TOOL.sub("", value)
        for pattern, name in HOOKS + LAUNCHER:
            value = pattern.sub(name, value)
    return value


def compare_run(go, argv, want, run, request, env, cwd, roots, same=without_intended):
    got, files = run(lambda: go.main(request, env, cwd))
    go.calls[f"command {argv[0] if argv else ''}"] += 1
    name = f"command {argv}"
    if want["code"] == 2 and got["code"] == 2 and "usage:" in want["stderr"]:
        want, got = {**want, "stderr": ""}, {**got, "stderr": ""}  # the text of a usage error is not kept
    if len(want.get("calls", ())) == len(got["calls"]):
        # A test's replacement of _run_hc is not told how the program is run.
        got["calls"] = [g if w.pop("complete") else {k: g[k] for k in w} for w, g in zip(want.get("calls", ()), got["calls"])]
    for key in ("code", "stdout", "stderr", "calls"):
        if key in want and same(want[key]) != same(got[key]):
            go.differ(f"{name}: {key}", want[key], got[key])
    after = snapshot(roots)
    for path in sorted(after.keys() | files.keys()):
        if argv[:1] == ["setup"] and path.endswith("/sv.sh") and path not in files:
            continue
        if tuple(map(same, after.get(path, ()))) != tuple(map(same, files.get(path, ()))):
            go.differ(f"{name}: file {path}", after.get(path), files.get(path))


def launcher(go, command, kwargs):
    """Runs sv.sh and repeats it as `session`: the same calls, in which each names its own version of the tool."""
    directory = os.path.dirname(command[0])
    python, tool = shutil.which("python3", path=kwargs["env"]["PATH"]), f"{directory}/.supervisor/state_tool.py"

    def same(value):
        if isinstance(value, str):
            for own in (f"'{python}' '{tool}'", "python3 .supervisor/state_tool.py", f"'{go.binary}'", go.binary):
                value = value.replace(own, "TOOL")
            # Without an answer of `hc get` sv.sh ends with a traceback of python3.
            value = re.sub(r"Traceback \(most recent call last\):\n(?: .*\n)*\S.*\n|error: hc get .*\n", "NO ANSWER", value)
        return value

    argv = ["session", *command[1:], "--dir", directory]
    request = {"argv": argv, "now": time.time(), "tape": None, "skill": str(SCRIPT.parent.parent), "stdin": ""}
    with same_files(go) as (again, roots):
        done = real_run(command, **kwargs)
        want = {"code": done.returncode, "stdout": done.stdout, "stderr": done.stderr}
        compare_run(go, argv, want, again, request, kwargs["env"], kwargs["cwd"], roots, same)
    return done


def changed_env(env):
    """What env changes in the environment of this process; a removed variable is None."""
    return {k: env.get(k) for k in env.keys() | os.environ.keys() if env.get(k) != os.environ.get(k)}


def install_main(st, go):
    original, originals = st.main, dict(vars(st))
    replaceable = ("datetime", "_run_hc", "main")

    def run(command, *args, **kwargs):
        """subprocess.run that repeats a command line of state_tool.py in Go."""
        if isinstance(command, list) and command[0].endswith("/sv.sh"):
            return launcher(go, command, kwargs)
        is_tool = isinstance(command, (list, tuple)) and list(map(str, command[:2])) == [sys.executable, str(SCRIPT)] and command[2] not in SKIPPED_COMMANDS
        if go.nested or args or not is_tool or not kwargs.get("text"):
            return real_run(command, *args, **kwargs)
        argv = [str(a) for a in command[2:]]
        env, cwd = kwargs.get("env") or dict(os.environ), kwargs.get("cwd") or os.getcwd()
        request = {"argv": argv, "now": time.time(), "tape": None, "skill": str(SCRIPT.parent.parent), "stdin": kwargs.get("input") or ""}
        with same_files(go) as (again, roots):
            done = real_run(command, **kwargs)
            want = {"code": done.returncode, "stdout": done.stdout, "stderr": done.stderr}
            if done.stderr is not None:
                compare_run(go, argv, want, again, request, env, cwd, roots)
        return done

    def main(argv=None):
        argv = sys.argv[1:] if argv is None else [str(a) for a in argv]
        patched = [k for k, v in originals.items() if k not in replaceable and getattr(st, k, None) is not go.wrapped.get(k, v)]
        if go.nested or not argv or argv[0] in SKIPPED_COMMANDS or patched or shutil.which is not real_which:
            if patched:
                go.not_compared[f"command {argv[0]} with {', '.join(patched)} replaced"] += 1
            return original(argv)
        tape, calls = [], []

        def recorded(run, complete):
            def call(command, *args, **kwargs):
                entry = {"complete": complete, "argv": [str(a) for a in command], "input": kwargs.get("input"), "cwd": kwargs.get("cwd") and str(kwargs["cwd"])}
                if complete:
                    how = {"timeout": kwargs.get("timeout"), "stdin": kwargs.get("stdin") == subprocess.DEVNULL and "none",
                           "env": "env" in kwargs and changed_env(kwargs["env"])}
                    entry.update({k: v for k, v in how.items() if v not in (None, False)})
                calls.append(entry)
                answer = {"error": "other"}
                tape.append(answer)
                try:
                    done = run(command, *args, **kwargs)
                    answer.update(error=None, code=done.returncode, stdout=done.stdout or "", stderr=done.stderr or "")
                    return done
                except subprocess.TimeoutExpired:
                    answer["error"] = "timeout"
                    raise
                except FileNotFoundError:
                    answer["error"] = "missing"
                    raise
                finally:
                    if entry["argv"][:2] == ["git", "clone"] and os.path.isdir(entry["argv"][-1]):
                        answer["made"] = entry["argv"][-1]
            return call

        moment = datetime.now()
        saved = subprocess.run, st._run_hc, st.datetime
        if st.datetime is datetime:
            class Frozen(datetime):
                @classmethod
                def now(cls, tz=None):
                    return moment.astimezone(tz) if tz else moment
            st.datetime = Frozen
        request = {"argv": argv, "now": st.datetime.now().timestamp(), "tape": tape, "skill": str(SCRIPT.parent.parent),
                   "stdin": sys.stdin.getvalue() if isinstance(sys.stdin, io.StringIO) else ""}
        out, err, raised = io.StringIO(), io.StringIO(), None
        with same_files(go) as (again, roots):
            subprocess.run = recorded(saved[0], True)
            if saved[1] is not originals["_run_hc"]:
                st._run_hc = recorded(saved[1], False)
            go.nested = True
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = original(argv)
            except SystemExit as e:
                code, raised = e.code, e
            finally:
                subprocess.run, st._run_hc, st.datetime = saved
                go.nested = False
            want = {"code": code, "stdout": out.getvalue(), "stderr": err.getvalue(), "calls": calls}
            # Commands that changed a real repository are run again, since an answer from the record changes nothing. Beside
            # git, that is only a program that the test itself put into its directory.
            if saved[0] is run and calls and all(c["argv"][0] == "git" or os.path.realpath(c["argv"][0]).startswith(
                    tuple(os.path.realpath(d) + "/" for d in roots)) for c in calls):
                request["tape"] = None
            compare_run(go, argv, want, again, request, dict(os.environ), os.getcwd(), roots)
        sys.stdout.write(out.getvalue())
        sys.stderr.write(err.getvalue())
        if raised:
            raise raised
        return code

    st.main = main

    subprocess.run = run


real_which = shutil.which


def install(st, go):
    """Wraps the ported functions of the module st, st.main, and subprocess.run, so that every call is compared."""
    go.wrapped = {}
    names = [n for n in go("names") if inspect.isfunction(getattr(st, n, None)) and n != "main"]
    originals = {name: getattr(st, name) for name in names}
    go.functions = names

    def wrap(name, original):
        signature = inspect.signature(original)

        @functools.wraps(original)
        def compared(*args, **kwargs):
            # Only the outermost call is compared; a test that replaces a part of the module judges the Python function alone.
            if go.nested:
                return original(*args, **kwargs)
            for part in "notes_root", "turn_start":
                if getattr(st, part) is not go.wrapped[part]:
                    go.not_compared[f"{name} with {part} replaced"] += 1
                    return original(*args, **kwargs)
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            sent, records = [], []
            try:
                for key, value in bound.arguments.items():
                    if callable(value):
                        calls = []
                        bound.arguments[key] = recorder(value, calls)
                        records.append(calls)
                        sent.append({"calls": calls})
                    else:
                        sent.append(copy.deepcopy(normal(value)))
            except TypeError as e:
                go.not_compared[f"{name}: {e}"] += 1
                return original(*args, **kwargs)
            go.nested = True
            try:
                result, error = original(*bound.args, **bound.kwargs), None
                want = normal(result)
            except st.StateError as e:
                error, want = e, ["StateError", normal(e.errors)]
            except TypeError as e:
                if "cannot be sent" in str(e) or "no strings" in str(e):
                    go.not_compared[f"{name}: result: {e}"] += 1
                    return result
                error, want = e, FAILED
            except Exception as e:
                error, want = e, FAILED
            finally:
                go.nested = False
            if isinstance(memo := bound.arguments.get("memo"), dict):
                left = {k: v for k, v in memo.items() if k not in ("perms", "refs") and (v or k == "pr_at")}
                want = [want, normal(left)]
            got = go(name, *sent)
            if got != want:
                # Without the environment, which holds secrets.
                go.differ(f"{name}{shown([a for i, a in enumerate(sent) if (name, i) != ('guard_decision', 2)], '')}", want, got)
            if error:
                raise error
            return result
        return compared

    for name, original in originals.items():
        go.wrapped[name] = wrap(name, original)
        setattr(st, name, go.wrapped[name])

    def mkdtemp(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        go.temp_dirs.append(path)
        return path

    tempfile.mkdtemp = mkdtemp
    install_main(st, go)
