"""Compares functions of the Python version with their Go port, while both exist (ADR 44).

`python3 -m pytest skill/tests --svctl-compare <binary>` runs each ported function that the tests call also in Go, on
the same input and the same files, and fails the test on a different result. The binary is built with
`go build -o <binary> ./cmd/compare` in skill/svctl.
"""

import functools
import json
import os
import subprocess
from collections import Counter

FAILED = ["error"]
# The functions of state_tool that are ported, with what turns their result into the JSON of cmd/compare.
PORTED = {
    "guard_decision": lambda r: r,
    "path_violation": lambda r: r,
    "parse_locations": lambda r: [r[0], r[1]],
    "_strip_ignored": lambda r: r,
    "_shell_tokens": lambda r: r,
    "_real": lambda r: r,
    "_under": lambda r: r,
}


class Go:
    """The compare binary, one process per home and working directory, which the functions read."""

    def __init__(self, binary):
        self.binary, self.processes, self.calls = os.path.abspath(binary), {}, Counter()
        self.nested, self.differences = False, []

    def __call__(self, name, *args):
        key = (os.environ.get("HOME"), os.getcwd())
        if key not in self.processes:
            self.processes[key] = subprocess.Popen([self.binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        process = self.processes[key]
        process.stdin.write(json.dumps([name, *args]).encode() + b"\n")
        process.stdin.flush()
        line = process.stdout.readline()
        if not line:
            raise AssertionError(f"the Go port ended while it ran {name}{args}")
        self.calls[name] += 1
        return json.loads(line)

    def many(self, calls):
        """The answers to a list of [function, argument...], computed in one process."""
        lines = "".join(json.dumps(call) + "\n" for call in calls)
        done = subprocess.run([self.binary], input=lines, capture_output=True, text=True, check=True)
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        assert len(answers) == len(calls)
        self.calls.update(call[0] for call in calls)
        return answers

    def close(self):
        for process in self.processes.values():
            process.stdin.close()
            process.wait()


def normal(value):
    return json.loads(json.dumps(value))


def python_result(name, function, args):
    """What cmd/compare answers for the result: an unexpected exception is an error there."""
    try:
        return normal(PORTED[name](function(*args)))
    except (ValueError, TypeError, AttributeError):
        return FAILED


def install(st, go):
    """Wraps the ported functions of the module st, so that every call is compared."""
    notes_root = st.notes_root
    for name in PORTED:
        original = getattr(st, name)

        @functools.wraps(original)
        def compared(*args, _name=name, _original=original, **kwargs):
            # Only the outermost call is compared; a test that replaces notes_root judges the Python function alone.
            if go.nested or st.notes_root is not notes_root:
                return _original(*args, **kwargs)
            go.nested = True
            try:
                sent = [os.fspath(a) if isinstance(a, os.PathLike) else a for a in [*args, *kwargs.values()]]
                want, got = python_result(_name, _original, sent), go(_name, *sent)
                if got != want:
                    # Without the environment, which holds secrets. Kept as well, because the code under test may catch the error.
                    shown = tuple(a for i, a in enumerate(sent) if (_name, i) != ("guard_decision", 2))
                    go.differences.append(f"{_name}{shown}: Python {want!r}, Go {got!r}")
                    raise AssertionError(go.differences[-1])
                return _original(*args, **kwargs)
            finally:
                go.nested = False

        setattr(st, name, compared)
