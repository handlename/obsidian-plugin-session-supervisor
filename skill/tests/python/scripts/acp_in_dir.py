#!/usr/bin/env python3
"""Runs an ACP agent (such as claude-agent-acp) whose sessions always work in one directory.

Usage: acp_in_dir.py <directory> <agent command> [<argument>...]

An ACP client sends the working directory of a session as `cwd`, and Agent Client always sends the vault for a new
chat. Registered as a custom agent there, this script replaces `cwd` with <directory> in every request, so that a new
chat starts in <dir>/chat without choosing the directory each time.
"""

import json
import os
import subprocess
import sys
import threading


def with_cwd(line: bytes, cwd: str) -> bytes:
    """The JSON-RPC line with params.cwd replaced by cwd; any other line unchanged."""
    if b'"cwd"' not in line:
        return line
    try:
        message = json.loads(line)
    except ValueError:
        return line
    params = message.get("params") if isinstance(message, dict) and "method" in message else None
    if not isinstance(params, dict) or "cwd" not in params:
        return line
    params["cwd"] = cwd
    return json.dumps(message).encode() + b"\n"


def main(argv: list) -> int:
    if len(argv) < 2:
        print("usage: acp_in_dir.py <directory> <agent command> [<argument>...]", file=sys.stderr)
        return 2
    cwd = os.path.abspath(os.path.expanduser(argv[0]))
    if not os.path.isdir(cwd):
        print(f"acp_in_dir.py: no such directory: {cwd}", file=sys.stderr)
        return 2
    try:
        agent = subprocess.Popen([os.path.expanduser(argv[1]), *argv[2:]], cwd=cwd, stdin=subprocess.PIPE)
    except FileNotFoundError:
        print(f"acp_in_dir.py: command not found: {argv[1]}", file=sys.stderr)
        return 127

    def forward():
        try:
            for line in sys.stdin.buffer:
                agent.stdin.write(with_cwd(line, cwd))
                agent.stdin.flush()
            agent.stdin.close()
        except BrokenPipeError:
            pass  # The agent ended; main returns its exit code.

    threading.Thread(target=forward, daemon=True).start()
    code = agent.wait()
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    exit_code = main(sys.argv[1:])
    sys.stdout.flush()
    # The forwarding thread may still block on stdin, which a normal interpreter exit would wait for or crash on.
    os._exit(exit_code)
