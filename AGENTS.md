# Session Supervisor

An Obsidian plugin (`src/`, TypeScript, bundled to `main.js` by esbuild) that embeds the session-supervisor skill (`skill/`, Python and Markdown) and extracts it on the desktop. `skills/session-supervisor/SKILL.md` is a thin skill that points to the extracted one.

## Commands

- `npm ci`, `npm run lint` (biome), `npm test` (vitest), `npm run build` (tsc and esbuild)
- `python3 -m pytest skill/tests -q`
- In `skill/svctl`: `gofmt -l .`, `go vet ./...`, `go test ./...`. `npm run build` also builds `svctl` for this machine into `build/`; `npm run build:svctl` does only that.

## Rules

- Never commit `main.js`, `src/skill-files.gen.json`, `build/`, or `skill/svctl.json`; `scripts/embed-skill.mjs` and `scripts/build-svctl.mjs`, which the npm scripts run, generate the last three.
- `src/moves.json` and `src/moves.ts` must agree with `skill/scripts/state_tool.py`. Both sides are tested against `skill/tests/fixtures`; regenerate the fixtures with `SV_REGEN_FIXTURES=1 python3 -m pytest skill/tests -q -k Fixture`.
- `state_tool.py` uses only the Python standard library.
- `skill/svctl` is the Go version of the skill's scripts (ADR 44); the Python version still runs. Make every change of `state_tool.py`, `sv.sh`, or `acp_in_dir.py` in both, with a test on each side, and compare them: `go build -tags compare -o <file> ./cmd/compare` in `skill/svctl`, then `python3 -m pytest skill/tests -q --svctl-compare <file>`.
- Keep `skill/SKILL.md` within 60,000 characters (a test checks it). Put details in `skill/references/`.
- Do not change the plugin `id` or a command ID.
- The plugin also loads on mobile: load Node and Electron modules only on code paths of the desktop app.
- The plugin makes no network requests. Register its listeners with the `register*` helpers, so that it unloads cleanly.
- tagpr makes versions, `CHANGELOG.md`, and releases; do not edit them by hand. When `minAppVersion` in `manifest.json` changes, add the version to `versions.json`.

## Decisions

- Architectural decisions are recorded as ADRs under `doc/adr` with [`adrs`](https://github.com/joshrotenberg/adrs). Record a new decision with `adrs new "<title>"`.
- Do not edit an accepted ADR. Replace a decision with `adrs new --supersedes <N> "<title>"`.

## Terminology

- Domain terminology is defined in [doc/GLOSSARY.md](doc/GLOSSARY.md). Use its canonical English terms in code, documentation, and new ADRs, and its documented Japanese labels where UI/note copy is in Japanese.
