# Session Supervisor

An Obsidian plugin (`src/`, TypeScript, bundled to `main.js` by esbuild) that embeds the session-supervisor skill (`skill/`, Go and Markdown) and extracts it on the desktop. `skills/session-supervisor/SKILL.md` is a thin skill that points to the extracted one.

## Commands

- `npm ci`, `npm run lint` (biome), `npm test` (vitest), `npm run build` (tsc and esbuild)
- `python3 -m pytest skill/tests -q`
- In `skill/svctl`: `gofmt -l .`, `go vet ./...`, `go test ./...`. `npm run build` also builds `svctl` for this machine into `build/`; `npm run build:svctl` does only that.

## Rules

- Never commit `main.js`, `src/skill-files.gen.json`, `build/`, or `skill/svctl.json`; `scripts/embed-skill.mjs` and `scripts/build-svctl.mjs`, which the npm scripts run, generate the last three.
- `src/moves.json` and `src/moves.ts` must agree with `skill/svctl`. Both sides are tested against `skill/tests/fixtures`; regenerate the fixtures with `SV_REGEN_FIXTURES=1 python3 -m pytest skill/tests -q -k Fixture`.
- `skill/svctl` is the tool of the skill (ADR 44). It uses only the Go standard library and what is vendored, so that `setup.sh` can build it without a network. Test a change in Go.
- `skill/tests/python` is the former Python version. Nothing ships it; it stays for a comparison until it is removed (ADR 44). A difference that a change of `svctl` makes on purpose needs no change there. To compare: `go build -tags compare -o <file> ./cmd/compare` in `skill/svctl`, then `python3 -m pytest skill/tests -q --svctl-compare <file>`.
- `skill/scripts/state_tool.py`, `skill/scripts/acp_in_dir.py`, and `skill/assets/sv.sh` only call `svctl`, for the hooks, sessions, agents, and earlier plugins that name these paths. Remove only `sv.sh` together with the Python version (ADR 46) and keep the other two (ADR 44): hooks of an earlier version, for example in closed projects, let every call through when `state_tool.py` is missing, and Agent Client may have `acp_in_dir.py` registered. Name `svctl` in anything new.
- `skill/scripts/setup.sh` and `scripts/svctl-source.mjs` must leave out the same files of `skill/svctl` (a test compares their hashes).
- Keep `skill/SKILL.md` within 60,000 characters (a test checks it). Put details in `skill/references/`.
- Do not change the plugin `id` or a command ID.
- The plugin also loads on mobile: load Node and Electron modules only on code paths of the desktop app.
- The plugin makes no network requests. Only `setup.sh` makes one, when the user or the supervisor runs it: it downloads `svctl` from the release of the plugin's own version and checks its SHA-256. Add no other request. Register its listeners with the `register*` helpers, so that it unloads cleanly.
- tagpr makes versions, `CHANGELOG.md`, and releases; do not edit them by hand. When `minAppVersion` in `manifest.json` changes, add the version to `versions.json`.

## Decisions

- Architectural decisions are recorded as ADRs under `doc/adr` with [`adrs`](https://github.com/joshrotenberg/adrs). Record a new decision with `adrs new "<title>"`.
- Do not edit an accepted ADR. Replace a decision with `adrs new --supersedes <N> "<title>"`.

## Terminology

- Domain terminology is defined in [doc/GLOSSARY.md](doc/GLOSSARY.md). Use its canonical English terms in code, documentation, and new ADRs, and its documented Japanese labels where UI/note copy is in Japanese.
