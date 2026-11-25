---
title: "Privacy"
description: "What Skye collects, and what we do with it."
---

# Privacy

Skye is a personal assistant in Telegram. This page explains what she handles, and why.

## What we receive

- Messages, photos, voice notes, video notes, and files you send, and the captions that come with them.
- Your Telegram user id and display name, so she can tell people apart.
- In a group, the recent messages needed to understand the thread, and the group's title.
- If you connect an app, that service receives the data needed for the calls you authorize. Composio manages hosted app authorization. Custom MCP authorization headers are stored by Skye.
- If you use the web chat, a login session from Telegram.

## What we do with it

We process it to reply, run the tasks you ask for, and use the tools you connect. Relevant conversation content, attachments, and tool results are sent to OpenRouter and the selected model providers. Safety checks also send relevant content to moderation models. Web search and connectors send the data needed for their requests to their respective services.

We do not sell your data or train our own models on it. External providers handle requests under their own privacy and retention policies.

## Where it lives

- If you run Skye yourself, the database and local files are stored on your machine. Model requests and enabled external tools still leave that machine.
- On a hosted instance, the database and local files are stored on the instance's server.

Conversation history, memories, skills, agents, automations, projects, login sessions, and wallet records are stored in SQLite. Shared media and optional code workspaces are stored on disk. Operational logs contain metadata such as identifiers, lengths, timing, tokens, and cost, not message bodies. Conversation storage is separate from logs.

Custom MCP headers are encrypted in the database only when `SKYE_CONNECTOR_ENCRYPTION_KEY` is configured. Protect the database, backups, and encryption key.

## Keeping and deleting

- `/reset` clears the selected conversation's runtime and visible messages. It does not delete durable memories, wallet records, shared files, or copies held by Telegram and external providers.
- Turn memory off, or delete everything saved, in Settings.
- With canonical threads enabled, deleting a project keeps its chats as unassigned threads. Delete a thread separately to remove it.
- In a group, group memory and shared skills are visible to the group.
- Shared files are limited by count, size, and idle retention. Defaults are 50 files in private chats, 20 in groups, and 30 days of inactivity. Code workspaces default to 7 idle days; operators can change these limits.

## Telegram

The chat also passes through Telegram, under [Telegram's privacy policy](https://telegram.org/privacy).

## Questions

Write to [serg@skye-bot.com](mailto:serg@skye-bot.com).
