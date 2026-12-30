#!/usr/bin/env python3
"""Passes the call on to `svctl acp`, which took the place of this script (ADR 44).

Usage: acp_in_dir.py <dir>/chat <agent command> [<argument>...]

It stays because Agent Client may have this path registered.
"""

import os
import sys

if len(sys.argv) < 3:
    print("usage: acp_in_dir.py <directory> <agent command> [<argument>...]", file=sys.stderr)
    sys.exit(2)
chat = os.path.abspath(os.path.expanduser(sys.argv[1]))
svctl = os.path.join(os.path.dirname(chat), ".supervisor", "svctl")
try:
    os.execv(svctl, [svctl, "acp", *sys.argv[1:]])
except OSError as e:
    sys.exit(f"error: svctl cannot run: {e}; run setup of the supervisor directory (Run setup in the plugin's settings)")
