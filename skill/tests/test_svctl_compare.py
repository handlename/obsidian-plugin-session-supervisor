"""Generated inputs for the Go port, compared with the Python version (svctl_compare.py)."""

import json
import os
import posixpath
import random
import shlex
import subprocess
import sys
import unittest

import pytest

import acp_in_dir
import state_tool as st
from svctl_compare import PORTED
from test_state_tool import BASH_ALLOW, BASH_BLOCK, FIXTURES, check_fixture

SVCTL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "svctl")
COMMANDS = 20000
PATHS = 750  # for each of the tested `## Locations`
# The parts of a generated command: tools, everything the guard's tables name, shell syntax, and what tends to break a tokenizer.
WORDS = sorted(
    {"git", "jj", "gh", "hc", "sh", "bash", "zsh", "env", "/usr/bin/git", "python3", "../.supervisor/state_tool.py",
     ".supervisor/svctl", "build/svctl", "/p/skill/svctl", "svctl", "commit", "FOO=1", "echo", "xgit", "git-x", "api", "send",
     "run", "kill", "rm", "GET", "POST", "sv", "sv-watch", "sv-chat", "sv-advisor", "w-0001", "work-w-0001", "work-sv", "p-0002",
     "t3", "t１", "w-１２", "tx", "sv=worker", "--label", "--label=sv=x", "--force", "--output", "--output=x", "-", "--", "", "2", "²",
     "tag", "branch", "config", "symbolic-ref", "get", "list", "x", "é", "日本", "-XPOST", "-X", "-X=GET", "-XGET", "-iXPUT", "-iifa=b",
     "--method", "--method=GET", "--method=PUT", "-fx=1", "-F", "-c", "-lc", "-C", "--repo", "-R", "--repo=o/r", "keys", "exec"}
    | st.GIT_DENY | st.JJ_DENY | st.HC_DENY | st.CHAT_HC_ALLOW | st.CHAT_TOOL_ALLOW
    | {w for t in (st.GIT_DENY_ACTIONS, st.GIT_ALLOW_ACTIONS, st.JJ_DENY_ACTIONS, st.JJ_ALLOW_ACTIONS, st.GH_DENY_ACTIONS)
       for k, v in t.items() for w in (k, *v)}
    | set(st.GIT_TAG_FLAGS + st.GIT_TAG_LIST_FLAGS + st.GIT_BRANCH_FLAGS + st.GIT_BRANCH_LIST_FLAGS + st.GIT_BRANCH_VALUE_OPTIONS
          + st.GIT_CONFIG_WRITE_FLAGS + st.GH_API_FIELD_FLAGS)
)
JOINS = [" "] * 12 + ["  ", "\t", "\n", " && ", "; ", " | ", " > ", " 2> ", " 2>&1 ", "&&\n", " \\\n", "\\\n", "\r", "\u3000", "\x1f", ", ", "(", ")", ""]
CHARS = " '\"\\`$();|&<>\n\t,-./=git jj gh hc\u00a0é日`'\"#~*?{}[]"


@pytest.fixture
def go(request):
    """The Go port; the wrappers of svctl_compare are off, because these tests compare by themselves."""
    port = request.config.svctl
    if not port:
        pytest.skip("needs --svctl-compare")
    port.nested = True
    yield port
    port.nested = False


def generated_command(rng):
    if rng.random() < 0.4:  # an ordinary command with small damage
        text = list(rng.choice(BASH_BLOCK + BASH_ALLOW))
        for _ in range(rng.randrange(4)):
            at = rng.randrange(len(text) + 1)
            text[at:at + rng.randrange(2)] = rng.choice(CHARS)
        return "".join(text)
    out = []
    for _ in range(rng.randrange(1, 9)):
        # Mostly start with a tool, so that its rules are reached.
        word = rng.choice(["git", "jj", "gh", "hc", "svctl"]) if not out and rng.random() < 0.7 else rng.choice(WORDS)
        quote = rng.random()
        out += [f"'{word}'" if quote < 0.1 else f'"{word}"' if quote < 0.15 else word, rng.choice(JOINS)]
    text = "".join(out)
    wrap = rng.random()
    if wrap < 0.1:
        return f"{rng.choice(['sh', 'bash', '/bin/zsh', 'env X=1 bash'])} {rng.choice(['-c', '-lc', '-e -c', '--norc'])} {shlex.quote(text)}"
    if wrap < 0.15:
        return f'echo "$({text})"'
    if wrap < 0.2:
        return f"env A=b {text}"
    if wrap < 0.25:
        return f"python3 -c \"subprocess.run(['hc', '{rng.choice(sorted(st.HC_DENY))}', 'x'])\"; {text}"
    if wrap < 0.35:
        target = rng.choice(["t1", "t１", "t²", "tx", "w-１２", "w-0001", "work-w-0001", "work-sv", "sv", "p-0002", "other", "-x"])
        return f"hc {rng.choice(['send', 'get', 'log', 'kill'])} {target} {text}"
    return text


@pytest.fixture
def sup(tmp_path):
    folders = {}
    for name, md in (("plain", None), ("prefixed", "## Locations\n- name_prefix: work-\n"), ("broken", "## Locations\n- name_prefix: Bad\n")):
        folders[name] = tmp_path / name
        folders[name].mkdir()
        if md:
            (folders[name] / "CLAUDE.md").write_text(md, encoding="utf-8")
    return folders


def report(differences, total):
    """Both directions, so that a guard that blocks more than before is explained too."""
    looser = [d for d in differences if d[1] is not None and d[2] is None]
    stricter = [d for d in differences if d[1] is None and d[2] is not None]
    text = [f"{len(differences)} of {total} differ; Go allows what Python blocks: {len(looser)}; Go blocks what Python allows: {len(stricter)}"]
    return "\n".join(text + [f"  {d[0]!r}\n    Python {d[1]!r}\n    Go     {d[2]!r}" for d in (looser + stricter + differences)[:10]])


def test_guard_on_generated_commands(go, sup):
    rng = random.Random(44)
    calls = []
    for _ in range(COMMANDS):
        folder = str(sup[rng.choice(["plain", "prefixed", "broken"])])
        payload = {"tool_name": "Bash", "tool_input": {"command": generated_command(rng)}, "cwd": folder}
        calls.append((payload, folder, {}, rng.choice([None, None, "manager", "chat"])))
    wanted = [st.guard_decision(*args) for args in calls]
    answers = go.many([["guard_decision", *args] for args in calls])
    differences = [(args[0]["tool_input"]["command"], want, got) for args, want, got in zip(calls, wanted, answers) if want != got]
    blocked = sum(want is not None for want in wanted)
    assert not differences, report(differences, COMMANDS)
    assert COMMANDS * 0.2 < blocked < COMMANDS * 0.9  # both verdicts are exercised


def test_guard_on_generated_paths(go, tmp_path):
    rng, differences, blocked = random.Random(45), [], 0
    home = tmp_path / "home"
    for d in ("sup/.supervisor", "sup/.claude", "sup/vault/n", "sup/chat", "v/root/a", "v/other", "home/.claude/projects/x/memory", "out"):
        (tmp_path / d).mkdir(parents=True)
    links = {"sup/link": "../out", "out/back": "../sup", "out/loop": "loop2", "out/loop2": "loop", "v/state": "../sup/state.json", "sup/abs": str(tmp_path / "v")}
    for name, target in links.items():
        (tmp_path / name).symlink_to(target)
    parts = ["sup", "out", "v", "root", "a", "other", "home", ".claude", "projects", "x", "memory", "m.md", "state.json", ".supervisor", "svctl",
             "state_tool.py", "core-rules.md", "sv.sh", "chat", "vault", "n", "link", "back", "loop", "abs", "state", "..", "..", ".", "", "ref.md"]
    settings = ["", "## Locations\n", f"## Locations\n- vault: {tmp_path}/v\n", f"## Locations\n- vault: {tmp_path}/v\n- root: root\n- reference: {tmp_path}/out/ref.md\n",
                f"## Locations\n- vault: {tmp_path}/v\n- root: root\n- reference: {tmp_path}/v/root/x.md\n", "## Locations\n- vault: relative\n",
                f"## Locations\n- vault: {tmp_path}/v\n- clone_root: {tmp_path}/v/src\n", "## Locations\n- root: n\n- cache: /x\n"]
    os.environ["HOME"], before = str(home), os.environ["HOME"]
    try:
        for text in settings:
            (tmp_path / "sup/CLAUDE.md").write_text(text, encoding="utf-8")
            calls = []
            for _ in range(PATHS):
                path = "/".join(rng.choice(parts) for _ in range(rng.randrange(1, 7)))
                path = rng.choice([f"{tmp_path}/{path}", f"{tmp_path}/sup/{path}", path, f"~/{path}", f"//{path}", f"/tmp/{path}", "~"])
                payload = {"tool_name": rng.choice(["Edit", "Write", "MultiEdit"]), "tool_input": {"file_path": path},
                           "cwd": rng.choice([None, "", f"{tmp_path}/sup", f"{tmp_path}/out/back", "."])}
                env = rng.choice([{}, {"TMPDIR": f"{tmp_path}/out"}, {"CLAUDE_CONFIG_DIR": f"{home}/.claude", "TMPDIR": ""}])
                calls.append((payload, f"{tmp_path}/sup", env, rng.choice([None, "manager", "chat"])))
            for args, got in zip(calls, go.many([["guard_decision", *args] for args in calls])):
                want = st.guard_decision(*args)
                blocked += want is not None
                if want != got:
                    differences.append((args[0]["tool_input"]["file_path"], want, got))
    finally:
        os.environ["HOME"] = before
    total = PATHS * len(settings)
    assert not differences, report(differences, total)
    assert total * 0.2 < blocked < total * 0.9, f"{blocked} of {total} blocked: is TMPDIR under /tmp, where every write is allowed?"


def test_locations_on_generated_text(go):
    rng = random.Random(46)
    lines = ["## Locations", "## Locations ", "# x", "### y", "```", "````", "~~~", "  ```sh", "<!--", "-->", "> <!-- q", "`<!--` - root: a", "``a`b`` <!-- c",
             "- root: sv1", "- root: ../x", "- name_prefix: work-", "- name_prefix: Bad", "- herdr_space:", "- herdr_space: my 'space'", "- dashboard: a.md",
             "- dashboard: a", "- vault: ~/v", "- vault: rel", "- templates: sv1", "- cache: /x", "- reference: /r.md", "- advisor: ~", "- work_root:  /w  ",
             "text", "", "- root: a\u2028b", "- root: 日本", "- vault: /a\x0cb", '- herdr_space: "q" \'r\' \\ \x07é\u200b']
    for _ in range(4000):
        text = "".join(rng.choice(lines) + rng.choice(["\n"] * 8 + ["\r\n", "\x85", ""]) for _ in range(rng.randrange(1, 12)))
        text = rng.choice(["## Locations\n", ""]) + text
        values, errors = st.parse_locations(text)
        assert go("parse_locations", text) == [values, errors], text


def test_python_helpers(go):
    rng = random.Random(47)
    alphabet = "ab/.~ \t\n\r\x0b\x1c\x1f\x7f\x85\xa0\u2028\u3000'\"\\é日²１𝟙\U0001f600\u0301\ud800\u200b%+=:,@-_"
    for _ in range(4000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randrange(9)))
        value = {text: [text, rng.choice([1.0, 1e16, 1.5e-5, 0.1, -0.0, 1e22, 123456789.125, 10 ** 30, -3, True, None, {}, []])], "z": 1, "a": {text: 0}}
        assert go("dumps", value) == json.dumps(value)
        assert go("dumps_utf8", value) == json.dumps(value, ensure_ascii=False)
        assert go("dumps_tight", value) == json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        assert go("dumps_state", value) == json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
        if "\ud800" in text:
            continue
        assert go("splitlines", text) == text.splitlines()
        assert go("strip", text) == text.strip()
        assert go("isdigit", text) == text.isdigit()
        assert go("quote", text) == shlex.quote(text)
        assert go("repr", text) == repr(text)
        assert go("normpath", text) == posixpath.normpath(text)
        damaged = json.dumps(value)
        at = rng.randrange(len(damaged))
        damaged = damaged[:at] + rng.choice(["", ",", "}", "0", "\\", '"', "NaN", "\t"]) + damaged[at + 1:]
        try:
            json.loads(damaged)
            fails = False
        except ValueError:
            fails = True
        assert go("loads_is_err", damaged) == fails, damaged


def test_calls_of_the_tests_are_compared(request, tmp_path):
    """The wrappers of svctl_compare are in place for every function they name."""
    port = request.config.svctl
    if not port:
        pytest.skip("needs --svctl-compare")
    calls = {"guard_decision": ({}, str(tmp_path), {}), "path_violation": ("/x", "/", str(tmp_path), "/c", []), "parse_locations": ("",),
             "_strip_ignored": ([],), "_shell_tokens": ("a",), "_real": ("/",), "_under": ("/a", "/")}
    assert set(calls) == set(PORTED)
    for name, args in calls.items():
        before = port.calls[name]
        getattr(st, name)(*args)
        assert port.calls[name] == before + 1, name


def test_guard_as_a_command(go, tmp_path):
    """What the hook runs: raw bytes on stdin and the exit code. How Python reads bytes that are not UTF-8 depends on
    the locale: it replaces them in C and C.UTF-8, and fails in others, such as en_US.UTF-8."""
    svctl = tmp_path / "svctl"
    subprocess.run(["go", "build", "-o", svctl, "."], cwd=SVCTL, check=True)
    push = b'{"tool_name":"Bash","tool_input":{"command":"git push"%s}%s}'
    write = b'{"tool_name":"Write","tool_input":{"file_path":"/nonexistent/x"},"cwd":%s}'
    inputs = [push % (b"", b""), push % (b',"d":"\xff"', b""), push % (b"", b',"x":' + b"[" * 900 + b"]" * 900), b"\xef\xbb\xbf" + push % (b"", b""),
              push % (b',"command":"git status"', b""), push % (b',"command":["git push"]', b""), push % (b',"d":"\\ud800"', b""), push % (b',"d":"\\u0000"', b""),
              push % (b"", b"") + b" x", b"", b"{", b"null", b"[]", b"3", b'"git push"', b'{"tool_name":["Bash"],"tool_input":{"command":"git push"}}',
              b'{"tool_name":"Bash","tool_input":{"command":"git push; echo ' + b"hc " * 2000 + b'"}}',
              *(write % v for v in (b"null", b'""', b"0", b"false", b"[]", b"{}", b"5", b'"/tmp"'))]
    # Python cannot read these payloads and lets the call through; Go judges it.
    stricter = {"surrogateescape": set(), "strict": {inputs[1]}}
    for errors in stricter:
        stricter[errors].add(write % b"5")
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONIOENCODING": f"utf-8:{errors}"}
        for data in inputs:
            codes = [subprocess.run([*command, "guard", "--dir", str(tmp_path)], input=data, capture_output=True, env=env).returncode
                     for command in ([sys.executable, st.__file__], [str(svctl)])]
            assert codes == ([0, 3] if data in stricter[errors] else [codes[0]] * 2), (errors, data[:200])
            go.calls["guard command"] += 1


def test_acp_lines(go):
    for line in ('{"method":"session/new","params":{"cwd":"/v","x":[1,2.50,"あ\\ud83d\\ude00"]}}\n', '{"method":"m","params":{"cwd":"/v"}}', '{"result":{"cwd":1}}\n',
                 '{"method":"m","params":["cwd"]}\n', '"cwd"\n', '{"cwd"', '{"method":null,"params":{"cwd":null}}\n', '{"method":"m","params":{"p":"\\"cwd\\""}}\n'):
        assert go("with_cwd", line, "/日本") == acp_in_dir.with_cwd(line.encode(), "/日本").decode()


# Commands whose verdict depends on the role or on `## Locations`; BASH_BLOCK and BASH_ALLOW cover the supervisor.
CHAT = [f"{prefix} {sub}" for prefix in ("python3 ../.supervisor/state_tool.py", "../.supervisor/svctl", "/p/build/svctl", "svctl", "env X=1 svctl")
        for sub in ("commit --state ../state.json", "chat-reply --id C-0001", "setup --dir ..", "session restart", "acp . sh",
                    "chat-send --text-file request.txt", "chat-wait --id C-0001", "digest --state ../state.json", "")] + [
    "sh -c '../.supervisor/svctl setup --dir ..'", "bash -lc \"env A=1 /p/build/svctl commit\"", "sh -c 'svctl digest'", "cd .. && .supervisor/svctl commit",
    "hc send w-0001 x", "hc run --bg --label sv=worker claude x", "hc kill w-0001", "hc interrupt w-0001", "hc ls --all --json", "hc get sv --json",
    "hc read --lines 50 w-0001", "git -C /repo push", "git status"]
MANAGER = ["hc send work-sv 'report: p-0001'", "hc kill work-w-0001", "git push", "svctl commit", "jj new"]
TARGETS = ["hc send work-w-0001 'continue'", "hc kill work-w-0001", "hc rm work-p-0002", "hc kill work-sv-watch", "hc send t12 'x'", "hc send work-sv 'x'",
           "bash -c 'hc send work-p-0001 x'", "hc get w-0001 --json", "hc send w-0001 'x'", "hc kill w-0001", "hc send other-sv 'x'", "hc send sv 'x'",
           "hc rm p-0002", "hc rm work-m-p-0002", "hc kill t12", "hc kill work-sv", "hc send work-w-0001x 'x'", "sh -c 'hc send w-0001 x'", "hc ls --all"]


def test_guard_verdict_fixture(tmp_path):
    """The verdicts that skill/svctl/internal/guard/guard_test.go expects."""
    cases = [(c, None, "") for c in BASH_BLOCK + BASH_ALLOW] + [(c, "chat", "") for c in CHAT] + [(c, "manager", "work-") for c in MANAGER]
    cases += [(c, None, prefix) for prefix in ("work-", "Bad") for c in TARGETS]
    verdicts = []
    for command, role, prefix in cases:
        (tmp_path / "CLAUDE.md").write_text(f"## Locations\n- name_prefix: {prefix}\n" if prefix else "", encoding="utf-8")
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        verdicts.append({"command": command, "role": role or "", "name_prefix": prefix, "message": st.guard_decision(payload, str(tmp_path), {}, role) or ""})
    check_fixture(unittest.TestCase(), FIXTURES / "guard_bash.json", json.dumps(verdicts, ensure_ascii=False, indent=1) + "\n")
