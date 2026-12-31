# 44. Rewrite the scripts of the skill in Go as one command

Date: 2026-12-29

## Status

Accepted

Amends [3. Embed the skill in main.js and extract it on desktop](0003-embed-the-skill-in-main-js-and-extract-it-on-desktop.md)

Amended by [45. Stop the calls the guard covers when it cannot judge them](0045-stop-the-calls-the-guard-covers-when-it-cannot-judge-them.md)

Amended by [46. Run the operations of the supervisor's sessions from svctl alone](0046-run-the-operations-of-the-supervisor-s-sessions-from-svctl-alone.md)

## Context

Three scripts carry out the fixed procedures of the skill: `state_tool.py` (Python, about 8,600 lines), `sv.sh`, and `acp_in_dir.py`. The user asked whether a stricter language and one command would serve them better, judged by maintainability, security, and performance, without counting the work of the rewrite.

- Performance: the guard hook runs before every Bash, Edit, and Write call of a guarded session and takes about 110 ms, of which about 95 ms compile `state_tool.py`. A Go binary takes about 5 ms.
- Maintainability: a compiler finds wrong names and types before a run. In the history of the scripts this would have prevented one of 13 defects and part of another, so the gain lies ahead more than behind.
- Security: the guard reads its rules from the same table either way. A binary cannot be read on the machine it runs on, so it has to be tied to its source.

A compiled command needs a build per platform, and BRAT delivers only main.js, manifest.json, and styles.css (ADR 3).

Alternatives considered:

- Keeping Python. The delivery stays simple. The user decided for the rewrite, knowing this.
- Rust. Rejected: the commands wait for files and processes, so it would not be noticeably faster, and building for another platform needs more tools than Go's.
- Embedding the binaries in main.js. Rejected: about 7 MB more in a file that Obsidian Sync copies to every device, mobile included.
- A command the user installs on their own (Homebrew, `go install`). Rejected: a second thing to install and update, and its version drifts from the skill's.
- Only a download, or only a local build. Rejected: the first leaves out other platforms and working offline, the second needs Go on every machine.

## Decision

- One Go command, `svctl` (`skill/svctl`), replaces the three scripts. Subcommands, options, output, exit codes, `state.json`, and the notes stay the same, except for help and warning texts and the value that `version` prints. `svctl session` takes the place of `sv.sh`, and `svctl acp` that of `acp_in_dir.py`. Files at the old paths stay and call `svctl`, so that running sessions, hooks, and registered agents keep working.
- The version of `svctl` is a hash of its Go source. `skill/svctl.json` names the version that belongs to the skill, the release, and the SHA-256 of each file attached to it. It is embedded in main.js together with the source.
- `setup` gets the binary: it takes the one that a development machine built from the same source, else downloads the file for this platform from the release with the same tag and checks its hash, else builds the embedded source with an installed Go. A wrong hash is an error and leads to no other way. It tries the new binary, guard included, before it replaces the installed one by a rename; on a failure nothing changes.
- This amends ADR 3 for this one binary: skill files are still embedded, and a download no longer lets version and content drift, because the hash comes from main.js. The plugin itself still makes no network request. `setup` makes one, when the user or the supervisor runs it.
- `npm run build` and `npm run dev` also build `svctl` for the machine and write `skill/svctl.json`, so that a change can be tried without a release. A local build names no release, so nothing is ever downloaded for it. `npm run build:svctl` does only this.
- Only the exit code 3 of `svctl guard` blocks a call. A guard that is missing, cannot run, or crashes lets the call through, as before. Whether it should block instead is a separate decision.
- The Go code uses the standard library, and beyond it only what is vendored.
- The rewrite comes in four pull requests, each of which works on its own: the base with `guard`, `acp`, `version`, and the development build; the other subcommands; the switch, with `setup` and the release; and the removal of the Python version, about two weeks after the release with the switch.

While both versions exist, the Python one decides what is correct. `pytest --svctl-compare` repeats in Go the calls that the tests make of the main ported functions, adds generated inputs and whole runs of the guard, and fails on any difference, in either direction. Where Python lets a call through because it cannot read the payload (bytes that are not UTF-8, a `cwd` that is no string), Go may judge it instead. CI requires this until the switch. From then on the Go tests decide, and the comparison is run by hand.

## Consequences

- Building the plugin needs Go. Using it does not on macOS and Linux (arm64, amd64), as long as `setup` can reach GitHub.
- Until the switch the binary is not installed anywhere, and a change of a ported part has to be made twice.
- The chat guard treats `svctl`, at any path, like `state_tool.py`, and `<dir>/.supervisor/svctl` is protected like it, before anything installs it.
- A binary that is replaced by one for another platform, or that loses its executable bit, lets calls through. This way did not exist with Python.
- Going back to the Python version needs an older version of the plugin and `setup`; `state.json` and the notes need no change.
