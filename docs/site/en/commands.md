---
title: "Commands"
description: "The short list of slash commands."
---

# Commands

Most of the time you just write to Skye. These commands are shortcuts.

| Command | What it does |
| --- | --- |
| `/start` | Begin, or open the main menu. Also installs a shared agent when opened from a share link. |
| `/help` | What she can do, and useful links. |
| `/account` | Balance, free allowance, and Stars top-ups in private; sponsorship and spending display in groups. |
| `/models` | Choose your text and image models. Your selection is personal, including in groups. |
| `/settings` | Models, reasoning, agent, connectors, skills, memory, automations, and projects. |
| `/projects` | Switch and manage project chats (private chat). |
| `/threads` | Choose a thread in the current project when canonical threads are enabled. `/threads new <title>` creates one. Private chat only; not in the command menu. |
| `/agents` | Create, install, select, and share agents. |
| `/catchup` | Summarise this conversation. |
| `/reset` | Start a new conversation. Memory is kept. |
| `/stop` | Cancel the active task. |
| `/retry` | Retry the last failed request. The retry is a new request; it is not kept across restarts. |
| `/admin` | Manage access, wallets, and instance configuration (owner only). |
| `/paysupport` | Help with a Stars purchase. Not in the command menu. |
| `/terms` | The Skye terms. Not in the command menu. |

## Settings, by section

**Settings** gathers the controls a chat can change:

- **Your models** — choose text and image models from the instance's catalog.
- **Reasoning** — requested thinking effort. Availability and behavior depend on the selected model.
- **Agent** — pick the active agent or add one.
- **Connectors** — apps and custom MCP servers.
- **Skills** — uploaded skill bundles.
- **Memory** — turn memory on or off, and delete everything saved here.
- **Automations** — manage scheduled tasks and webhook configurations. HTTP webhook delivery is not exposed by the current application.
- **Projects** — project chats (private only).

{% note info %}

In a group, only administrators can change shared settings. Everyone with access can talk to Skye and choose their own models.

{% endnote %}
