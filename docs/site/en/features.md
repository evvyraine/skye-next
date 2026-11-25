---
title: "What she can do"
description: "Everyday abilities, in plain words."
---

# What she can do

You do not need special phrases. Describe what you want and Skye chooses the right approach. Here is what she can do today.

## Conversation with the thread

Skye keeps the current conversation in mind, so follow-ups like "that one" or "make it shorter" just work. The thread is stored locally so she can continue across restarts.

- A new subject is a good moment for `/reset`. It starts a clean conversation and keeps what she remembers about you.
- `/catchup` gives you a short summary of the thread so far.

See [How Skye works](under-the-hood.md) for the two kinds of memory.

## Voice

Send a voice note and it is transcribed. Ask for an answer as a voice message and she speaks it, choosing a fitting tone and pace. Video notes are transcribed too; the video itself is not watched.

## Model choice

Use `/models` to choose your text model and image model. The choice belongs to your account, including in shared groups. Available models are set by the instance operator. Reasoning effort is a separate setting; support depends on the model.

## Images

- **Understand.** Send a photo or screenshot to describe it, read the text in it, or check a detail.
- **Create.** Ask for a picture. "A calm, minimal poster for a reading list."
- **Edit.** Reply to a photo with an instruction and she changes that photo.

Ask for several images when you want variants. Finished pictures arrive automatically as photos. You can also ask Skye to reuse or combine saved pictures by name.

<div class="skye-chat" role="group" aria-label="Example conversation">
<div class="skye-turn skye-turn-user"><strong>You</strong><p>Image: screenshot.png</p></div>
<div class="skye-turn"><strong>Skye</strong><p>This is an invoice for €148.20. Two rows repeat, so the correct total is €96.40.</p></div>
</div>

_Illustrative, not a real transcript._

## Documents and files

Send a file and Skye can work with it:

- PDF documents, sent as native files for the provider to parse.
- Word, Excel, and PowerPoint files.
- Plain text, Markdown, CSV, JSON, code, and config files.
- Photos of documents, read as images.

Typical asks: "summarise this", "pull every date and amount", "compare these two versions", "find the risks". Unusual formats are handled in her workspace, below.

## Search and the web

When Exa is configured, Skye searches the web and reads pages, then answers with sources. There is no built-in YouTube transcript tool. To discuss a video, send its transcript as text or a file.

## Files, code, and a private workspace

When a task needs real files or code, Skye uses an isolated workspace where she can:

- run shell commands and Python;
- read and write files;
- keep the workspace between messages, so a project from yesterday is still there;
- hand finished files back to you automatically.

The code workspace is optional and disabled by default on a fresh instance. Each person has their own workspace; a group shares one. Saved attachments remain available independently of the workspace, within retention and size limits.

{% note info %}

The workspace runs in a separate container with no access to the host. Whether it can reach the internet depends on how the instance is set up.

{% endnote %}

## Memory

Skye can remember small facts you want kept: a preference, a name, a recurring instruction.

- Say "remember that ..." or ask her to save something.
- Say "forget ..." to remove it.
- Private memories stay private; group memories are shared with the group.
- Turn memory off, or delete everything saved, in Settings.

## Projects

Keep separate threads for separate work and group them into projects with optional instructions. Read [Projects](projects.md).

## Groups and topics

Skye works in groups and forum topics. Each topic has its own conversation; the group shares its settings and memory. Read [Write to her](chat.md).

## Where she stops

- She does not watch video, only its transcript or a short placeholder.
- She does not run code on the host; code runs only in the isolated workspace.
- She can be wrong. Check important facts.

**[Extend her](tools.md)**

Connectors, skills, custom agents, and automations.
