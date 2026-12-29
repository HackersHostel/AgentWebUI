"""A chat whose last reply has a question the page shows as a picker."""
from __future__ import annotations

import pytest

from agentwebui.server import _asks

from .conftest import events

PICK = 'Which one?\n```choices\n{"question": "Which one?", "options": ["A", "B"]}\n```'


@pytest.mark.parametrize(("text", "asks"), [
    (PICK, True), ('```choices\n[{"title": "A?"}]\n```\nmore', True), ("Shall I go on?", False), ("```choices\nnot json\n```", False),
    ('```choices\n{"options": ["A"]}\n```', False), ('```choices\n{"question": "cut o', False), ("```choices\n3\n```", False),
    ('````\n```choices\n{"question": "An example"}\n```\n````', False)])
def test_what_counts_as_a_question(text, asks):
    assert _asks(text) is asks


async def test_a_chat_asks_until_it_is_answered_or_cleared(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    client = await client_for(settings_for())
    chat = (await (await client.post("/api/chats", json={"target": "agent:fake"})).json())["id"]

    async def say(text: str) -> bool:
        await events(await client.post(f"/api/chats/{chat}/messages", json={"text": text}))
        return (await (await client.get("/api/chats")).json())[0]["asks"]

    assert await say("hi") is False
    assert await say(PICK) is True
    assert await say("A") is False
    assert await say(PICK) is True
    assert (await (await client.patch(f"/api/chats/{chat}", json={"asks": False})).json())["asks"] is False
    assert (await (await client.patch(f"/api/chats/{chat}", json={"asks": True})).json())["asks"] is False
