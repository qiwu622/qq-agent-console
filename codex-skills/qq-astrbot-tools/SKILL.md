---
name: qq-astrbot-tools
description: Use AstrBot's scoped QQ tools from a QQ-connected Codex turn for reminders, scheduled wakeups, message lookup, avatars, member information, and enabled QQ actions.
---

# AstrBot QQ tools

Use QQ tools only when the user's task needs QQ context or an action. Answer simple questions directly when the available information is sufficient; do not discover tools, inspect history, or read files merely because this skill is loaded.

Prefer the `qq_context` MCP request tool already exposed by the current executor. Use its actual displayed name and schema; names may be namespaced, so do not invent a fixed alias. When that MCP tool is available, use it instead of running `qq-context` through the shell. The MCP adapter can access the scoped service outside the shell's network sandbox.

Pass the current turn's token and the action needed:

- `recent`: read recent messages, with `limit` when useful.
- `message`: read one message by `message_id`.
- `attachment`: load an attachment by `attachment_id`, including native image input.
- `tools`: discover enabled QQ actions and their schemas only when those details are needed and not already known.
- `call`: invoke the selected action with `tool_name` and its `arguments` object.

MCP resources and MCP tools are separate interfaces. Empty resource or resource-template lists do not mean the request tool is unavailable. Do not use those lists as a prerequisite for a tool call.

The endpoint and token belong to the current turn. Never repeat the token in a reply, save it to files, or reuse a token from another task. Choose the narrowest matching action and report success only when the tool result confirms success; tool invocation alone is not completion. If an operation's outcome is uncertain, check its state or receipt before repeating a side effect.

Only when the MCP tool is actually unavailable and the CLI is already accessible within the existing authorization may you use the scoped `qq-context` command and endpoint provided in the current turn. Do not switch to the CLI, another identity, direct OneBot calls, or broader permissions to bypass a denied operation or sandbox restriction. Report the specific blocker instead.

Use schedule for future reminders and manage_wake to list, delete, or clear them. These tasks are persisted by AstrBot and survive Codex session archival. Never edit wake_tasks.json directly.

Tools are restricted to the current QQ group or private chat and retain AstrBot's own permission checks. For destructive group actions, require a clear user request even when a tool is enabled.

If a result includes image_urls, download the relevant image into the current workspace and inspect it visually before describing it.
