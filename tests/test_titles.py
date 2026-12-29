"""The chat takes the title its agent gives the session."""
from __future__ import annotations

import pytest

from agentwebui.server import AGENTS, STORE, TURNS

from .conftest import events

ASK = "Please look at why the backups on the file server stop halfway every night"


@pytest.fixture(autouse=True)
def echo(monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")


async def chat_with(client, text, files=()):
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": text, "files": list(files)}))
    return chat["id"]


def name(client, chat_id, title):
    session = client.app[STORE].get_chat(chat_id)["session_id"]
    client.app[AGENTS].get("fake")._notification("session/update", {"sessionId": session, "update": {
        "sessionUpdate": "session_info_update", "title": title}})
    return client.app[STORE].get_chat(chat_id)["title"]


async def test_the_agents_title_replaces_the_first_words(settings_for, client_for):
    client = await client_for(settings_for())
    chat = await chat_with(client, ASK)
    before = client.app[STORE].get_chat(chat)
    assert before["title"] == ASK[:60]
    assert name(client, chat, " Nightly backup\n failures ") == "Nightly backup failures"
    assert client.app[STORE].get_chat(chat)["updated_at"] == before["updated_at"]


async def test_a_typed_title_stays(settings_for, client_for):
    client = await client_for(settings_for())
    chat = await chat_with(client, ASK)
    await client.patch(f"/api/chats/{chat}", json={"title": "Mine"})
    assert name(client, chat, "Nightly backup failures") == "Mine"


async def test_titles_that_say_nothing_new_are_left_out(settings_for, client_for):
    client = await client_for(settings_for())
    chat = await chat_with(client, ASK)
    for title in ("", ASK, ASK[:40] + "…", '<context from="AgentWebUI"> You are talking'):
        assert name(client, chat, title) == ASK[:60]
    short = await chat_with(client, "Run date")
    assert name(client, short, "New AgentWebUI session") == "Run date"


async def test_the_agent_can_find_a_better_title_later(settings_for, client_for):
    client = await client_for(settings_for())
    chat = await chat_with(client, ASK)
    assert name(client, chat, "Backup problem") == "Backup problem"
    assert name(client, chat, ASK) == "Backup problem"  # only repeats the prompt
    assert name(client, chat, "Backup disk is full") == "Backup disk is full"
    await client.patch(f"/api/chats/{chat}", json={"title": "Backup disk is full"})  # typed, so it stays
    assert name(client, chat, "Backups fixed") == "Backup disk is full"


async def test_a_message_with_only_a_file(settings_for, client_for):
    client = await client_for(settings_for())
    file = await (await client.post("/api/files", json={"name": "report.csv", "data": "YSxi"})).json()
    chat = await chat_with(client, "", [file["id"]])
    assert name(client, chat, "(see the attached files)") == "report.csv"
    assert name(client, chat, "Sales by month") == "Sales by month"


async def test_a_long_title_is_cut(settings_for, client_for):
    client = await client_for(settings_for())
    title = name(client, await chat_with(client, ASK), "word " * 60)
    assert len(title) == 80 and title.endswith("…")


async def test_the_page_hears_about_it_during_the_reply(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    chat = await chat_with(client, ASK)
    seen = []

    class Turn:
        def emit(self, event, **data):
            seen.append((event, data))

    with monkeypatch.context() as patch:
        patch.setitem(client.app[TURNS], chat, Turn())
        name(client, chat, "Nightly backup failures")
    assert seen == [("title", {"title": "Nightly backup failures"})]
