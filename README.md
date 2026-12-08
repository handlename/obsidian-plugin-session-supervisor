# Session Supervisor

An Obsidian plugin for the session-supervisor skill, which runs one Claude Code supervisor session that delegates work to worker sessions and tracks every task as a note in the vault.

The plugin:

- embeds the skill (`skill/`) in `main.js` and extracts it to `<vault>/.obsidian/plugins/session-supervisor/skill/` in the desktop app,
- provides commands to change a note's status, to set its title and project, and to open a project or task note by its ID,
- shows the active project or task note in a side panel view (command **ノートの情報をサイドパネルに表示**): its ID, title, summary, status, and assignee, and for a task the artifacts of `## 成果物` (a row with a URL opens in the browser; the work branch and commit rows of older notes are not shown) and the actions of `## アクション` (each showing its ID, assignee, and title; selecting one jumps to it in the note; done actions are collapsed under **完了**),
- styles the kanban dashboard (`styles.css`),
- keeps the properties block of supervised notes at the top and shows only title, status, assignee, parent, and priority until hovered (`styles.css`),
- creates the dashboard from its settings tab (**Setup**),
- sets the vault folder of the figures workers report, per root, in its settings tab (**Roots → Figures**; empty uses `attachments` of the supervisor's `CLAUDE.md`),
- opens the explainer pages (`.html`) workers write inside Obsidian, in a sandboxed view without scripts or external resources, with their vault folder set per root like the figures (**Roots → Explainers**).

## Install

1. Obsidian plugin: add `handlename/obsidian-plugin-session-supervisor` in [BRAT](https://github.com/TfTHacker/obsidian42-brat) and enable the plugin. On desktop it extracts the skill body to `<vault>/.obsidian/plugins/session-supervisor/skill/`.
2. Claude Code skill: install the thin `session-supervisor` skill (`skills/session-supervisor/SKILL.md`), which points the agent to the extracted body:

   ```text
   /plugin install session-supervisor --marketplace handlename/obsidian-plugin-session-supervisor
   ```

   On Claude Code before 2.1.275, run `/plugin marketplace add handlename/obsidian-plugin-session-supervisor` and then `/plugin install session-supervisor@session-supervisor`.

## Development

To use a checkout directly, link it as the plugin folder and build it; reload the plugin after each build:

```bash
ln -s "$PWD" <vault>/.obsidian/plugins/session-supervisor
npm ci && npm run build
```

A linked checkout has `package.json`, so the plugin skips extraction: the checkout's `skill/` is already the body the agent reads at `<vault>/.obsidian/plugins/session-supervisor/skill`.

```bash
npm ci
npm run build
npm test
python3 -m pytest skill/tests -q
```

The skill itself is documented in [skill/README.md](skill/README.md). Domain terminology is defined in [doc/GLOSSARY.md](doc/GLOSSARY.md), and architectural decisions are recorded in [doc/adr](doc/adr).
