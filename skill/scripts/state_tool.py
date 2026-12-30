#!/usr/bin/env python3
"""Passes every call on to svctl, which took the place of this script (ADR 44).

It stays at the two paths of the script because hooks, prompts, and running sessions name them: in <dir>/.supervisor/ it
runs the svctl beside it, and in the skill it answers `setup` and `version`, which older instructions call there.
"""

import json
import os
import subprocess
import sys

here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
in_skill = os.path.exists(os.path.join(here, "setup.sh"))
try:
    if not in_skill:
        command = [os.path.join(here, "svctl"), *argv]
    elif argv[:1] == ["setup"]:
        command = ["/bin/bash", os.path.join(here, "setup.sh"), *argv[1:]]
    elif argv[:1] == ["version"]:
        with open(os.path.join(os.path.dirname(here), "svctl.json"), encoding="utf-8") as f:
            print(json.load(f)["hash"])
        sys.exit(0)
    else:
        sys.exit("error: run <dir>/.supervisor/svctl instead")
    if argv[:1] == ["guard"] and not in_skill:
        # The hooks of the sessions that started before the switch block a call only on 3. So 3 is every answer but
        # "allowed", also when svctl crashes.
        code = subprocess.run([*command, "--hook"]).returncode
        if code not in (3, 10):
            print(f"[session-supervisor guard] blocked: svctl did not work (exit code {code})", file=sys.stderr)
        sys.exit(0 if code == 10 else 3)
    os.execv(command[0], command)
except (OSError, ValueError) as e:
    print(f"error: svctl cannot run: {e}; run setup again (Run setup in the plugin's settings)", file=sys.stderr)
    sys.exit(3 if argv[:1] == ["guard"] else 1)
