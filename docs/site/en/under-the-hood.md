---
title: "How Skye works"
description: "The moving parts behind a calm chat."
---

# How Skye works

This page is for the curious and for operators. Everything here is optional reading.

## One turn

When you send a message, Skye:

1. records the update so nothing is processed twice;
2. assembles the context: her instructions, the active agent, relevant memories, your message, and any attachments;
3. sends it to the model, which may call tools;
4. delivers what the tools produce, then the reply.

Only one request can run in a thread at a time. Canonical turns also serialize admission and settlement per payer. Independent threads can run concurrently within the instance's limits.

## Tools, not plugins

Skye is built from function tools over a plain chat-completions API:

- `send_message` and `send_voice` — text and voice replies;
- `generate_image` and `edit_image` — pictures;
- `web_search` and `web_fetch` — the web;
- `shell_exec`, `python`, `read_file`, `write_file` — the code workspace;
- `read_skill` — skill bundles;
- `list_files` — saved attachments that later turns can reuse;
- `remember`, `recall`, `forget` — memory;
- automation tools, and the apps you connect.

Tools run locally or through explicit external services, not as provider-hosted tools. The model transport uses Chat Completions; application startup requires OpenRouter for text, images, audio, and moderation.

## Two kinds of memory

- **The working conversation** is the running thread, replayed each turn from a local store. `/reset` starts a new one.
- **Durable memory** is small facts saved on purpose. Private facts are per person; group facts are per group. A group never sees a participant's private facts.

## The code workspace

When enabled, each person and group gets a workspace on a shared volume. Every command runs in a fresh container with a non-root user, a read-only root filesystem, and dropped capabilities. Files persist between commands; the container does not. A janitor removes idle workspaces and enforces size caps.

The media library is separate from the sandbox. Attachments and generated files are kept per person or group and can be reused by name. Defaults retain the newest 50 private files or 20 group files, subject to byte limits and 30 idle days. Resetting a conversation does not clear this library.

The bot process controls Docker through its socket in the supplied Compose deployment. This is root-equivalent host access; command-container isolation does not remove that operator risk.

## Groups

Only messages after Skye's last turn in a topic are attached, as untrusted user content. The bot stays quiet unless it is mentioned, replied to, invoked by command, or named. Each forum topic has its own conversation but shares the group's settings and memory.

## Automations and connectors

- Scheduled automations run in the bot process. Private tasks are pinned to a canonical thread. Webhook records and secret headers exist, but the application exposes no HTTP webhook receiver.
- Connectors attach through a local MCP bridge. The bot never hands a provider a hosted tool, and a connector is shared with a group only when its owner says so.

## Privacy by design

- Operational JSON logs contain metadata, not message text. Conversation history is stored separately in SQLite.
- Provider requests carry a privacy-preserving `safety_identifier` derived from your user id, never the raw id.
- Tracing is off by default.
- Relevant messages and attachments leave the host for model and moderation requests; search and connectors use their own services.
- `/reset` clears the selected thread, not durable memory, shared files, or wallet accounting. Deleting a project in canonical mode keeps its threads.

**[Run it yourself](self-host.md)**

Full setup and configuration.
