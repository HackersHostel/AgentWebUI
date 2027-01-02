# Changelog

Notable changes to AgentWebUI, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/): while the version starts with 0, a minor release may
change settings or behavior, and its entry says how.

## [Unreleased]

### Added

- **Tags** for chats: a name and a color, several per chat. Set them in the chat's menu, which now also opens with a
  right-click on the chat, or next to the project when you start one, and change them under **Settings › Tags**. New
  chats in a project start with the project's tags. **Tags** in the sidebar lists only the chats with the ones you pick.
- **Start a new chat with this** on a code block in a reply: pick an agent or model, and the block's text is in the
  message box of a new chat, ready to read, change and send. Nothing else from the chat goes along.
- **Google Antigravity** as an agent (`AGENT_ANTIGRAVITY_COMMAND=agy acp`), with its logo and a setup note.
- **Continue with another agent** in a chat's menu: a copy of the chat with the agent you pick, which gets the text of
  the conversation with your first message there, as a record that asks for nothing and approves nothing.
- A long chat opens with its newest 50 messages. Older ones load as you scroll up, or all at once with **Load all**.
  **Settings › Chat** changes the number or turns the limit off.
- `AGENT_<ID>_MODE`: new chats with that agent start in this mode (its id or name, e.g. "Accept all edits") instead of
  the agent's own default.
- `FOLDER_COMMAND`: a new agent chat starts in the folder this command prints, such as the project open in your editor.
- **Open** on a file a reply hands you: Markdown is shown rendered and any other text as it is, HTML included, with Copy
  and Download.
- Account quota from ACP agents: when an agent advertises `quota` (Codex does for ChatGPT subscriptions), the
  agent bar shows the remaining percentages and Context lists each meter with its reset time. The quota refreshes
  when the agent starts, when it reports an update, and after a reply. The last snapshot is kept across restarts
  and provider changes as a last-known value, so its reset time remains available while another provider is active.
  While the page is open and the agent is running, quota refreshes about once a minute even without a reply,
  including spend by other Codex sessions.
- `AGENT_<ID>_LOGO`: an agent's own logo, from a file or an `https://` address. Pointing at an agent chat in the sidebar
  also shows the agent's name.
- `PROXY_AUTH=chat.example.com`: behind a proxy that signs people in, the server listens on any `HOST` without a
  `PASSWORD` of its own, and answers only that host name and localhost.
- A provider menu in the agent bar for agents whose `AGENT_<ID>_PROVIDER` command lists choices, such as Codex
  with multiple model providers. Switching restarts the agent and opens a new chat; existing chats keep their
  original provider.
- Send messages while a reply is running: they wait above the message box, where you can edit or remove them, and are
  sent in order when it ends, even with the page closed. After a stop or an error they are held until you send them.
- **Send now** on a waiting message gives it to the agent while it works, without stopping it. It shows for agents that
  announce the ACP `_session/steering` extension. **Interrupt** stops the reply and sends the message instead.
- `/btw <question>`: a side question to an agent, also while it works. The answer shows above the message box and stays
  out of the chat. For agents that can branch a session (ACP `session/fork`) and have a read-only or plan mode, which
  the branch is put in first.
- Docs for running it on your own computer (a model, an agent, where agents work, how to tell it started and how
  to update), how `.env` is read, what stops it from starting, setting up each agent, what `DATA_DIR` holds, what a
  backup leaves out, and how to restore one. The HTTP API, its events and embed-link signing are in `docs/API.md`,
  and the README shows screenshots again.
- Background tasks: a command that an agent leaves running shows above the message box with its running time and its
  latest output, and then whether it finished, failed, was stopped or was cut off by a restart. This works with agents
  that report such tasks, such as Claude Code and Codex. `AGENT_<ID>_OUTPUT` reads the output of an agent on another
  computer.
- `AGENT_<ID>_SUGGESTIONS=true` shows the next message an agent suggests in the empty message box after its reply (Claude
  Code can do this). Tab, → or **Use suggestion** puts it in the box; nothing is sent until you send it. Off by default,
  because the agent makes an extra model request after most replies.
- Several servers can share one `DATA_DIR` on the same computer. A chat that one of them is answering in is locked in
  the others, and an agent reads a chat again when another server has continued it.
- Docs for which models count as local: the engines that are recognised, how an address is classed,
  `PROVIDER_<ID>_LOCAL` both ways for engines it doesn't recognise, and how to read the reason the picker gives.
- The tab's icon shows the same **!** or **?** as the sidebar while any chat waits for you, so you see it from another tab.
- Signed attestations for the published Docker images: `gh attestation verify` shows that this repository built them.
- A proxy can serve AgentWebUI under a path, such as `https://example.com/agents/`: the page asks for everything
  relative to its own address.

### Changed

- The sidebar marks a chat that needs you with a symbol: **!** when an agent waits for your approval (a dot before), and
  **?** when a reply asked you something with choices, until you answer or pick **Clear question** in the chat's menu.
- A chat with a reply you haven't looked at yet is bold in the sidebar.
- A reply's thinking and tool calls that follow each other fold into one block, closed until you open it. Text,
  plans and permission questions stay in view.
- The sidebar can be made wider or narrower: drag its edge, or double-click it for the normal width.
- A title you are typing in the sidebar stays when the chat list refreshes. Before, the old title replaced it.
- A new agent chat takes the short title its agent gives it (Claude Code does), a few seconds into the first reply.
  Before, it kept the first words of your message. A title you typed stays, and so does a first message of a few words.
- The Python package, the command, the systemd service and the install script's paths are all named `agentwebui`:
  run `agentwebui` (and `agentwebui backup`), and the install script uses `/opt/agentwebui`, `/etc/agentwebui` and
  `/var/lib/agentwebui`. Browser settings, sign-ins and `.env` settings are unchanged. Docker setups need nothing: the
  image, the volumes and the paths inside the container are the same.
- On a server set up by the install script of 0.3.0 or earlier: stop and disable the old service and delete its unit
  and its file in `/etc/cron.d`; move its `.env` to `/etc/agentwebui/.env` and its data folder to
  `/var/lib/agentwebui`, and set `DATA_DIR=/var/lib/agentwebui` in that `.env`; then run the script again. The chats,
  the password and the agents' sign-ins carry over.

### Fixed

- Menus open at their button at every text size. Before, they were off to the side unless the size was Default.
- The model picker's buttons stay in view when an agent lists many models. Before, they were cut off.
- The hidden “skip to content” link no longer casts its shadow into the top left corner of the page.
- A chat keeps your unsent message and attachments when you switch to another chat or reload the page, until the
  tab is closed. Before, they were lost.
- What an agent says after a command it left running has ended shows as a reply, and it can ask for approval then.
  Before, the text was dropped and the approval refused.
- An agent isn't stopped as idle while a command it left running hasn't ended. Before, that killed the command.
- Enter answers a permission request only through the button that has focus. Before, Enter allowed the request when
  its Deny button had focus, and when nothing on the page had focus.
- When a login in front of the server ends, such as a proxy with single sign-on, the page renews it and keeps your
  place. Before, it asked for the PASSWORD from `.env`, which couldn't help.
- A question with choices notifies you as waiting for you, also through `NOTIFY_WEBHOOK`. Before, it was announced as a
  finished reply. The messages at the bottom of the page have the sidebar's **!** and **?**.
- Behind a proxy with its own login, the browser can load the web app manifest. Before, it asked for it without the
  login cookie and got the login page.
- A failed reply is announced as failed, in the page's messages, browser notifications and to screen readers. Before,
  they said that it finished.
- In voice mode, "do not allow that", "don't approve" and "I refuse to allow that" deny a permission request. Before,
  they allowed it.
- A long chat opens much faster: its newest messages show at once, and the older ones are added above them right
  after. A new reply no longer draws the messages before it again.
- An agent's quota shows as last known when the agent stops right after reporting it. Before, it could still show as
  current.
- A permission request shows what the agent says the command is for, when it sends that (Claude Code and Hermes do).
  The opened tool row keeps it above the command, instead of in the output's place until the command ends.
- A permission request shows the whole command or input. Before, it was cut at 600 characters without a sign that
  anything was missing.
- Switching to a chat whose reply is still running, or switching chats with the side panel open, no longer stops
  every chat from showing until a reload.
- A restart keeps the text of a running reply, and the chat says that it was interrupted. Before, the reply was
  gone without a trace when the server was killed before it had stopped, as Docker does after 10 seconds.
- Messages waiting for a reply to end survive a restart. They are held then, until you send them or take them back.
  A chat whose reply or background task a restart cut off is marked as unread.
- A new agent chat starts with the model and options its bar shows. Before, it started with the agent's defaults when
  the choice shown came from an earlier chat instead of this browser's own last pick.

## [0.3.0] - 2026-10-25

### Added

- Contributor guide, Code of Conduct, security policy and support page; issue forms for bugs, features,
  agent or provider compatibility and docs; Discussions forms for Q&A, Ideas, Show and tell and General; a pull
  request template; and tests on Python 3.11 to 3.14 for every pull request.
- A published Docker image, `ghcr.io/hackershostel/agentwebui`, for amd64 and arm64: `latest` and each release with
  Claude Code and Codex, `slim` without agents, and `edge` from `main`. `docker compose up -d` now pulls it.

### Changed

- The Docker image no longer turns on `TRUST_PROXY` by itself; the compose file still does, for Caddy. Run on its
  own, the container could otherwise be told any client address and so get around the sign-in limit.
- AgentWebUI is released under the MIT license, copyright HackersHostel. It was proprietary. The project is now
  called AgentWebUI.
- The new AgentWebUI logo, in the ink of each theme and accent. The installed app gets 192, 512 and maskable icons.
  `BRAND_LOGO` still replaces it everywhere.
- The model picker lists connected agents first, has a Models tab with every model and no agents, and shows only the
  tabs that can have something in them.
- The picker's On this machine tab is now Local models, and lists a provider's models only when its address leads to
  this server or a network it is on and a known local engine answers there (Ollama, LM Studio, vLLM, llama.cpp's
  server). Ollama cloud models and gateways such as LiteLLM on localhost no longer count. The picker and
  Settings › Providers say why each one counts or not, and the new `PROVIDER_<ID>_LOCAL=true|false` overrides the
  check. With no local provider, the tab says how to add one.

### Fixed

- Every theme's button, muted, accent, status and code text meets 4.5:1 contrast. Paper no longer uses the dark
  theme's status and code colors, and pressed buttons keep the theme's own color.

### Removed

- The PyPI release workflow. AgentWebUI is not published to PyPI from this repository.
- The `docs/` folder of planning notes and screenshots.

## [0.2.0] - 2026-10-20

### Added

- `LOGIN_EMAIL`: with `PASSWORD`, sign-in asks for this email as well.
- `AGENT_<ID>_MODELS`: the agent's model menu offers only these models, in this order.

### Fixed

- `AGENT_IDLE_MINUTES` is read as a setting again. In 0.1.0, setting it stopped the server at start with
  "AGENT_IDLE_COMMAND is missing".

## [0.1.0] - 2026-10-20

The first release.

- Chat with any OpenAI-compatible API, and with any agent that speaks the Agent Client Protocol over stdio, all
  configured in `.env`.
- Agent chats with the agent's own models, effort, modes and slash commands, streamed thinking, plans, tool calls
  and diffs, and permission requests.
- Attachments in, files and images out, `choices` pickers, message versions and branching, projects, temporary
  chats, search, Files and Git, voice, notifications with a webhook, branding and themes.
- Managed mode for a site that frames the page: `FRAME_ANCESTORS`, one-time `/embed` links signed with
  `EMBED_SECRET`, `LOCK_MODEL` and `LOCK_FOLDER`.
- A VPS install script with systemd and Caddy, a Docker image and compose file, and `agentwebui backup`.

[Unreleased]: https://github.com/HackersHostel/AgentWebUI/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/HackersHostel/AgentWebUI/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/HackersHostel/AgentWebUI/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/HackersHostel/AgentWebUI/releases/tag/v0.1.0
