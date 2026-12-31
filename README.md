# Session Supervisor

> [!WARNING]
> This plugin is an alpha version. handlename builds it personally to meet their own needs, so using it as is is not recommended: its behavior, settings, and note format may change without notice.

An Obsidian plugin for the session-supervisor skill, which runs one Claude Code supervisor session that delegates work to worker sessions and tracks every task as a note in the vault.

The plugin:

- embeds the skill (`skill/`) in `main.js` and extracts it to `<vault>/.obsidian/plugins/session-supervisor/skill/` in the desktop app,
- provides commands to create a task or project note from its Templater template (**タスクノートを作る**, **プロジェクトノートを作る**; they need Templater), to change a note's status, to set its title and project, and to open a project or task note by its ID,
- shows the active project or task note in a side panel view (command **ノートの情報をサイドパネルに表示**): its ID, title, summary, status, and assignee, and for a task what it waits for while it waits for someone else, the artifacts of `## 成果物` (selecting a row opens it: a URL in the browser, a Markdown or HTML file inside Obsidian (a file outside the vault in a read-only view, on desktop only), any other file with the system's default app; the status of a pull request is shown as colored badges; the work branch and commit rows of older notes are not shown) and the actions of `## アクション` (each showing its ID, assignee, and title; selecting one jumps to it in the note; done actions are collapsed under **完了**),
- styles the kanban dashboard (`styles.css`),
- runs `setup` of the skill for a supervisor directory from its settings tab (**Supervisor directory**, desktop only), with the current vault as `vault`, which also creates the root folder and the dashboard when they are missing, and shows the `root` and `name_prefix` of its `CLAUDE.md`,
- runs `svctl session start`, `restart`, `stop`, `chat`, or `advisor` (only with `advisor` in `## Locations`) of that supervisor directory from its settings tab (**Supervisor sessions**, desktop only, with the Herdr app running; `restart` and `stop` ask first), with `worker_path` of its `CLAUDE.md` as PATH when set, else the login shell's,
- sets the vault folder of the figures workers report, per root, in its settings tab (**Roots → Figures**; empty uses `attachments` of the supervisor's `CLAUDE.md`),
- opens the explainer pages (`.html`) workers write inside Obsidian, in a sandboxed view without scripts or external resources (documents you ask a worker for go there too, as `.md` when you ask for Markdown), with their vault folder set per root like the figures (**Roots → Explainers**); each page is also listed in `## 成果物` of its task.

## Install

1. Obsidian plugin: add `handlename/obsidian-plugin-session-supervisor` in [BRAT](https://github.com/TfTHacker/obsidian42-brat) and enable the plugin. On desktop it extracts the skill body to `<vault>/.obsidian/plugins/session-supervisor/skill/`.
2. Claude Code skill: install the thin `session-supervisor` skill (`skills/session-supervisor/SKILL.md`), which points the agent to the extracted body:

   ```text
   /plugin install session-supervisor --marketplace handlename/obsidian-plugin-session-supervisor
   ```

   On Claude Code before 2.1.275, run `/plugin marketplace add handlename/obsidian-plugin-session-supervisor` and then `/plugin install session-supervisor@session-supervisor`.

## Set up a supervisor directory from Obsidian

In **Settings → Session Supervisor → Supervisor directory**, enter the directory (default `~/supervisor`) and select **Run setup**. It runs `bash <skill-dir>/scripts/setup.sh --dir <dir> --vault <this vault>` and shows what `setup` printed (`created:`, `exists:`, `updated:`, `kept:`) or its error below the field.

- The vault is written as `vault` in `## Locations` of `<dir>/CLAUDE.md` only when that key is missing. An existing value is kept and reported as `kept: vault ...`; change it in `CLAUDE.md` by hand.
- When `<dir>/CLAUDE.md` already exists, `setup` adds only what is missing and keeps your edits, so run it again after editing `## Locations`, and after every plugin update.
- `setup` puts `svctl`, the tool of the skill, into `<dir>/.supervisor/`. When the one there is missing or belongs to another plugin version, `setup` downloads it from the [release](https://github.com/handlename/obsidian-plugin-session-supervisor/releases) of the installed plugin version and checks it against the SHA-256 in `main.js`. This download, from GitHub and only when you or the supervisor run `setup`, is the only network request; the plugin itself makes none. There are files for macOS and Linux on arm64 and amd64. Without one, or offline, `setup` builds `svctl` from the source in the plugin when [Go](https://go.dev/dl/) is installed. When neither works, it changes nothing and says so.
- `setup` runs with the `PATH` of your login shell (`$SHELL -l`), because an Obsidian started from the Dock has a minimal `PATH`. The same `PATH` decides `worker_path` (skill/references/setup.md, Herdr).
- After an update, restart the sessions with `<dir>/.supervisor/svctl session restart` and `<dir>/.supervisor/svctl session chat`, or with **Restart** and **Restart chat** in the settings tab.
- When the supervisor says that `svctl` did not work, its guard stops every command and edit until you select **Run setup** again.
- To go back to a version before `svctl`, install it with BRAT, select **Run setup**, run `<dir>/.supervisor/svctl restore-hooks --dir <dir>` in a terminal, restart the sessions, and only then delete `<dir>/.supervisor/svctl`: the hooks of `svctl` stop everything without it. [skill/references/setup.md](skill/references/setup.md), Where svctl comes from, names the rest.

The vault interview of the skill (dashboard, templates, note props) still runs in the first supervisor session.

## Open sv-chat in Obsidian

`sv-chat` can also run inside Obsidian with the [Agent Client](https://rait-09.github.io/obsidian-agent-client/) plugin, without changes to this plugin. Agent Client starts Claude Code through the `claude-agent-acp` adapter, which loads `CLAUDE.md` and `.claude/settings.json` of the session's working directory like the CLI does. So the chat directory's brief, its guard hook, and its model apply as they do in Herdr.

Prerequisites: Agent Client with its **Claude Code** agent set up (the `claude-agent-acp` command, installed with `npm install -g @agentclientprotocol/claude-agent-acp`), and a supervisor directory `<dir>` set up by the skill.

Register `sv-chat` as a custom agent once. Agent Client starts every new chat in the vault; `svctl acp` runs the agent in `<dir>/chat` instead.

1. In **Settings → Agent Client → Custom agents**, select **Add custom agent** and enter the following, with absolute paths (a `~` in **Path** is not expanded):

   | Field | Value |
   | :--- | :--- |
   | **Agent ID** | `sv-chat` (for a second supervisor another one, for example `work-sv-chat`) |
   | **Display name** | `sv-chat` |
   | **Path** | `<dir>/.supervisor/svctl` |
   | **Arguments** (one per line) | `acp`<br>`<dir>/chat`<br>the **Path** of your **Claude Code** agent, for example `claude-agent-acp` |
   | **Environment variables** | the same as those of your **Claude Code** agent, if any |

   An agent registered with `python3` and `acp_in_dir.py`, as earlier versions said, keeps working once `setup` ran.

2. Reload Obsidian, so that Agent Client adds the command of the new agent.

Then one operation starts a new `sv-chat` conversation:

- In an open chat view: run the command **Agent Client: Switch agent to sv-chat** (assign a hotkey to it if you like). The view remembers the agent, so from then on its **New chat** button starts the next conversation, and the view starts one by itself when Obsidian restarts.
- With no chat view open: set **Default agent** of Agent Client to `sv-chat`, and its ribbon icon or **Open chat view** opens one.
- From a note, such as the dashboard, with a button that opens a new view with the prompt filled in (not sent):

  ````markdown
  ```agent-client
  type: button
  text: sv-chat
  agent: sv-chat
  prompt: 今の状況を教えて
  ```
  ````

Talk to it as to `sv-chat` in Herdr: it reads `digest` and hands requests to `sv` with `chat-send`. Agent Client itself still takes the vault as the directory of these chats, so it shows no directory banner.

To resume an earlier `sv-chat` conversation, including one that `svctl session` started in Herdr, open **Session history** in a chat view of this agent and restore the session. The history lists the Claude Code sessions of `<dir>/chat`. Restore sessions of other directories with the **Claude Code** agent, since this one always works in `<dir>/chat`.

Caveats:

1. **`hc` must be on the agent's `PATH`.** Agent Client starts the agent through a login shell (`$SHELL -l -c`), and an Obsidian started from the Dock has a minimal `PATH`, so a directory such as `~/.local/bin` that only your interactive shell adds is missing. Without `hc`, `hc ls` / `get` / `read` fail, and `chat-send` ends with an error (`[Errno 2] No such file or directory: 'hc'`, a `FileNotFoundError`) instead of printing `"notified": false`. The request is already stored as `<dir>/.supervisor/chat/C-NNNN.json` by then, and `sv` picks it up from `chat-inbox` at its next reconciliation, so do not send the request again. Add the directory to `PATH` in `~/.zprofile` (or your login shell's profile), or set `PATH` in the environment variables of the `sv-chat` agent in Agent Client's settings.
2. **Do not run one session in two places.** While `sv-chat` runs in Herdr, do not restore the same session in Agent Client: both processes would write to one transcript. Restore only a session that no longer runs (for example after `svctl session stop`), or start a new chat; `sv-chat` needs no history, because the state and the notes hold the context.
3. **The signal to `sv` has no sender tag.** `hc send` from outside Herdr sends a bare `chat: C-NNNN` instead of `<hc from="... sv-chat">chat: C-NNNN</hc>`. The request itself is the file under `<dir>/.supervisor/chat/`, and `sv` reads every unanswered one with `chat-inbox`, so it is still handled.

## Development

To use a checkout directly, link it as the plugin folder and build it; reload the plugin after each build. Building needs Node.js and [Go](https://go.dev/dl/) (the version in [skill/svctl/go.mod](skill/svctl/go.mod) or later):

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
(cd skill/svctl && go test ./...)
```

`npm run build` also builds `svctl` ([ADR 44](doc/adr/0044-rewrite-the-scripts-of-the-skill-in-go-as-one-command.md)) for your machine into `build/`, and `npm run build:svctl` does only that. **Run setup** then takes this build and downloads nothing, so a change can be tried without a release: build, run setup, and restart the sessions with `<dir>/.supervisor/svctl session restart`.

The skill itself is documented in [skill/README.md](skill/README.md). Domain terminology is defined in [doc/GLOSSARY.md](doc/GLOSSARY.md), and architectural decisions are recorded in [doc/adr](doc/adr).
