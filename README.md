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

## Open sv-chat in Obsidian

`sv-chat` can also run inside Obsidian with the [Agent Client](https://rait-09.github.io/obsidian-agent-client/) plugin, without changes to this plugin. Agent Client starts Claude Code through the `claude-agent-acp` adapter, which loads `CLAUDE.md` and `.claude/settings.json` of the session's working directory like the CLI does. So the chat directory's brief, its guard hook, and its model apply as they do in Herdr.

Prerequisites: Agent Client with its **Claude Code** agent set up (the `claude-agent-acp` command, installed with `npm install -g @agentclientprotocol/claude-agent-acp`), and a supervisor directory `<dir>` set up by the skill.

1. Open the Agent Client chat view, open its menu, and select **New chat in directory...**.
2. Enter `<dir>/chat` (for example `~/supervisor/personal/chat`) and select **Start**. The chat shows the directory in a banner while it differs from the vault.
3. Talk to it as to `sv-chat` in Herdr: it reads `digest` and hands requests to `sv` with `chat-send`.

To resume an earlier `sv-chat` conversation, including one that `sv.sh` started in Herdr, open **Session history** in a chat view whose directory is `<dir>/chat` (step 2) and restore the session. The history lists the Claude Code sessions of that directory.

Caveats:

1. **`hc` must be on the agent's `PATH`.** Agent Client starts the agent through a login shell (`$SHELL -l -c`), and an Obsidian started from the Dock has a minimal `PATH`, so a directory such as `~/.local/bin` that only your interactive shell adds is missing. Without `hc`, `hc ls` / `get` / `read` fail, and `chat-send` ends with an error (`[Errno 2] No such file or directory: 'hc'`, a `FileNotFoundError`) instead of printing `"notified": false`. The request is already stored as `<dir>/.supervisor/chat/C-NNNN.json` by then, and `sv` picks it up from `chat-inbox` at its next reconciliation, so do not send the request again. Add the directory to `PATH` in `~/.zprofile` (or your login shell's profile), or set `PATH` in the environment variables of the Claude Code agent in Agent Client's settings.
2. **Do not run one session in two places.** While `sv-chat` runs in Herdr, do not restore the same session in Agent Client: both processes would write to one transcript. Restore only a session that no longer runs (for example after `sv.sh stop`), or start a new chat; `sv-chat` needs no history, because the state and the notes hold the context.
3. **The signal to `sv` has no sender tag.** `hc send` from outside Herdr sends a bare `chat: C-NNNN` instead of `<hc from="... sv-chat">chat: C-NNNN</hc>`. The request itself is the file under `<dir>/.supervisor/chat/`, and `sv` reads every unanswered one with `chat-inbox`, so it is still handled.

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
