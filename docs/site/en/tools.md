---
title: "Your tools"
description: "Connect apps, teach jobs, build helpers, and run tasks on a schedule."
---

# Your tools

Skye is useful out of the box. You can also extend her: connect the apps you already use, teach her a repeatable job, build a helper with its own character, and let tasks run on their own.

## Connectors

Connectors let Skye use an outside service for you. Popular ones include Gmail, GitHub, Slack, Notion, Google Calendar, Google Drive, Linear, and Outlook, plus any custom MCP server you run.

- Open **Settings → Connectors**. Pick a service and connect it.
- Hosted app authorization is managed by Composio. Custom MCP authorization headers are stored by Skye; encryption at rest requires the operator's connector encryption key.
- Connectors are per person. Your private list is yours.
- A connector's owner can share it with a group they belong to. Anyone there can then ask Skye to use it; its owner or a group administrator can revoke the share.

Available apps depend on the instance's Composio configuration. Custom MCP servers must use a reachable public HTTPS endpoint; private-network addresses are rejected.

{% note warning %}

Connecting an account gives Skye the access that service grants. Start with read-only where the service allows it.

{% endnote %}

## Skills

A skill is a folder of instructions Skye reads before doing a job. It is a `SKILL.md` file, or a `.zip` bundle with a `SKILL.md` inside.

- Open **Settings → Skills** and upload one.
- Skills are scoped like memory: yours are private; group skills are shared with the group.
- When you ask for that job, Skye reads the skill and follows it.
- You can add up to 16 skills per chat.

A `SKILL.md` starts with a small header:

```md
---
name: reading-list
description: Turn a list of links into a tidy reading list.
---

Then the steps or rules she should follow.
```

## Custom agents

An agent is a helper with its own name, description, and instructions. Talk to it directly, or keep Skye in charge and let her hand work to it.

- Open `/agents` or **Settings → Agent**.
- **Create.** Give a name, a short description, and instructions (up to 12,000 characters). Choose which abilities it may use: web, images, and the code workspace.
- **Activate.** The selected agent leads the chat; the others stay available as specialists Skye can consult.
- **Share.** A share link installs an immutable copy. Later edits to your original do not change anyone's installed copy.
- **Remove.** Removes it from this chat.

Create and edit agents in the bot. See [Sparks and access](plans.md) for how usage is metered.

## Automations

Automations run a task later, without you asking.

- **Scheduled.** A cron rule with a timezone. "Every weekday at 9:00, send me a short plan for the day."
- **Webhook configurations.** Skye can store a URL and secret authorization header, but the current application does not expose an HTTP webhook receiver. Use scheduled tasks for automatic execution.
- Ask Skye to create one, or manage them in **Settings → Automations**. You can pause, edit, and delete them.
- A chat can hold up to 20 automations.
- Private automations are pinned to their thread when created. Switching projects does not move them.

{% note info %}

Anyone who can edit settings in a chat can manage its automations. The webhook URL and header are secrets; treat them like a password.

{% endnote %}

<div class="skye-chat" role="group" aria-label="Example conversation">
<div class="skye-turn skye-turn-user"><strong>You</strong><p>Every weekday at 8:00, send me a short plan for the day.</p></div>
<div class="skye-turn"><strong>Skye</strong><p>Done. It will arrive here at 8:00 on weekdays. Pause or edit it in Settings → Automations.</p></div>
</div>

_Illustrative, not a real transcript._

**[Sparks and access](plans.md)**

How free allowances and Sparks work.
