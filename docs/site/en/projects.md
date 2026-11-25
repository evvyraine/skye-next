---
title: "Projects"
description: "Separate conversations for separate work."
---

# Projects

A project groups conversations under one name and a set of optional instructions. Each thread has its own history. Use projects for clients, topics, or kinds of work.

## In Telegram

Open `/projects` to see and switch projects.

- **Skye** is the default project and is always there.
- **New project.** Give it a name and an emoji, and optionally some instructions. Instructions apply only to that project.
- **Switch.** The active project receives your next messages.
- **Reset.** Clears the selected thread, keeping the project, its instructions, and durable memory.
- **Delete.** With canonical threads enabled, removes the project but keeps its threads as unassigned chats. Without canonical threads, deletes the project's conversation too.

With canonical threads enabled, `/threads` selects a thread in the current project and `/threads new <title>` starts another. Opening a thread in the browser does not change Telegram's selection.

Example instructions:

- "Answer in Russian, briefly."
- "You are helping with a novel. Keep a careful, neutral tone."
- "Always return amounts in euros."

{% note info %}

Projects are private and live in direct chats, not in groups.

{% endnote %}

## In the browser

When the web chat is enabled, [chat.skye-bot.com](https://chat.skye-bot.com) uses the same account, projects, and threads:

- chats you can rename, pin, archive, move between projects, or delete;
- projects with names, emoji, and instructions;
- streaming answers and search by chat title and preview;
- file uploads with image thumbnails;
- dictation for voice input;
- stop for the active request.

First message the bot, then sign in with the same Telegram account. Group conversations do not appear in your personal web navigation. Imported older history may be incomplete.

## Keeping a thread useful

| Command | What it does |
| --- | --- |
| `/catchup` | A short summary of the current thread. |
| `/reset` | Clear the selected thread in the current project. |
| `/stop` | Cancel the running task. |

**[Commands](commands.md)**

The full command list.
