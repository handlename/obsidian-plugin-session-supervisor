#!/usr/bin/env bash
# Only calls `svctl session`, for those who still name this file (ADR 46). `setup` keeps it in a directory that has it.
"$(dirname "$0")/.supervisor/svctl" session "$@"
code=$?
[ $code -lt 126 ] || echo "svctl did not work (exit code $code; the cause is above). Repair it with Run setup in the settings of the Obsidian plugin Session Supervisor." >&2
exit $code
