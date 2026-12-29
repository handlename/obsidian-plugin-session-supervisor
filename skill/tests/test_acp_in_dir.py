import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "python" / "scripts" / "acp_in_dir.py"
# An agent that prints its own directory and then every line it receives.
ECHO = "import os, sys; print(os.getcwd(), flush=True); [print(l, end='', flush=True) for l in sys.stdin]"


def run(*args, stdin=""):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True, timeout=30
    )


class AcpInDirTest(unittest.TestCase):
    def test_requests_get_the_directory_and_other_lines_stay_unchanged(self):
        new = {"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": "/vault", "mcpServers": []}}
        prompt = '{"method":"session/prompt","params":{"prompt":[{"type":"text","text":"\\"cwd\\": あ"}]}}'
        response = '{"id":2,"result":{"cwd":"/vault"}}'
        with tempfile.TemporaryDirectory() as tmp:
            chat = str(Path(tmp).resolve())
            r = run(chat, sys.executable, "-c", ECHO, stdin="\n".join([json.dumps(new), prompt, response, "x\n"]))
        cwd, got, *rest = r.stdout.splitlines()
        self.assertEqual(cwd, chat)
        self.assertEqual(json.loads(got), {**new, "params": {"cwd": chat, "mcpServers": []}})
        self.assertEqual(rest, [prompt, response, "x"])
        self.assertEqual(r.returncode, 0)

    def test_ends_with_the_agent_while_stdin_is_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = subprocess.Popen(
                [sys.executable, str(SCRIPT), tmp, sys.executable, "-c", "raise SystemExit(3)"], stdin=subprocess.PIPE
            )
            self.assertEqual(p.wait(timeout=30), 3)
            p.stdin.close()

    def test_reports_a_missing_command_or_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run(tmp, "no-such-agent-command").returncode, 127)
            r = run(f"{tmp}/missing", sys.executable)
        self.assertEqual(r.returncode, 2)
        self.assertIn("no such directory", r.stderr)


if __name__ == "__main__":
    unittest.main()
