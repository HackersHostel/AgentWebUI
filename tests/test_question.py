"""A chat whose last reply has a question the page shows as a picker."""
from __future__ import annotations

import asyncio

import pytest
from aiohttp import web

from agentwebui.server import _asks, _asks_in

from .conftest import events

PICK = 'Which one?\n```choices\n{"question": "Which one?", "options": ["A", "B"]}\n```'


@pytest.mark.parametrize(("text", "asks"), [
    (PICK, True), ('```choices\n[{"title": "A?"}]\n```\nmore', True), ("Shall I go on?", False), ("```choices\nnot json\n```", False),
    ('```choices\n{"options": ["A"]}\n```', False), ('```choices\n{"question": "cut o', False), ("```choices\n3\n```", False),
    ('````\n```choices\n{"question": "An example"}\n```\n````', False)])
def test_what_counts_as_a_question(text, asks):
    assert _asks(text) is asks


def test_a_question_counts_wherever_it_is_shown_until_a_message_answers_it():
    text = lambda t: {"type": "text", "text": t}  # noqa: E731
    tool, files, user = {"type": "tool", "title": "x"}, {"type": "outputs", "paths": ["a"]}, {"type": "user", "text": "A"}
    assert _asks_in([text(PICK), tool, files])
    assert _asks_in([text("Done."), tool, text(PICK.partition("\n")[2])])  # the block starts a new text
    assert not _asks_in([text(PICK), user, text("Done.")])  # sent while the agent worked
    assert _asks_in([user, text(PICK)])
    assert not _asks_in([])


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


async def test_a_question_reaches_the_webhook_as_waiting(settings_for, client_for, aiohttp_server, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    heard: asyncio.Queue = asyncio.Queue()

    async def hook(request):
        heard.put_nowait((await request.json())["event"])
        return web.Response()

    app = web.Application()
    app.add_routes([web.post("/hook", hook)])
    receiver = await aiohttp_server(app)
    client = await client_for(settings_for(notify_webhook=str(receiver.make_url("/hook"))))
    chat = (await (await client.post("/api/chats", json={"target": "agent:fake"})).json())["id"]
    for text, event in ((PICK, "waiting"), ("A", "finished")):
        await events(await client.post(f"/api/chats/{chat}/messages", json={"text": text}))
        assert await asyncio.wait_for(heard.get(), 5) == event
