# 22. Start sv-chat in Agent Client through a custom agent

Date: 2026-12-22

## Status

Accepted

## Context

`sv-chat` can run in the chat view of the Agent Client plugin, but only in a session whose working directory is `<dir>/chat`. Agent Client starts every new chat in the vault. The only way to another directory is its menu item **New chat in directory...**, which asks for the path each time; no command, URI, view state, or setting takes one (checked in 0.13.3).

Alternatives considered:

- A command of this plugin that opens that menu and fills in its dialog, or calls the internals of the view. Rejected: it depends on the labels and structure of another plugin and breaks silently when they change.
- A change to Agent Client (a working directory in the view state or per agent). Not needed for this, and it would depend on the release of a third party.

## Decision

- The skill ships `scripts/acp_in_dir.py <directory> <agent command>...`. It runs an ACP agent in the directory, passes the messages between client and agent through, and replaces `cwd` in every request with the directory.
- The user registers it once as a custom agent of Agent Client, with `<dir>/chat` as the directory. Choosing that agent starts `sv-chat`.
- The replacement is unconditional: such an agent works in one directory only.

## Consequences

- It relies only on the custom agents of Agent Client and on the `cwd` parameter of the Agent Client Protocol, so it also works with other ACP clients and agents.
- Each supervisor directory needs its own custom agent, and the environment variables of the Claude Code agent are copied to it.
- Agent Client believes that the chat works in the vault: it shows no directory banner, and a session of another directory cannot be restored with this agent.
