"""A chat with a reply nobody has looked at."""
from __future__ import annotations

from .conftest import events


async def unread(client) -> bool:
    return (await (await client.get("/api/chats")).json())[0]["unread"]


async def test_a_new_reply_is_unread_until_the_page_says_otherwise(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    client = await client_for(settings_for())
    chat = (await (await client.post("/api/chats", json={"target": "agent:fake"})).json())["id"]
    assert await unread(client) is False
    await events(await client.post(f"/api/chats/{chat}/messages", json={"text": "hi"}))
    assert await unread(client) is True
    before = (await (await client.get(f"/api/chats/{chat}")).json())["updated_at"]
    assert (await (await client.patch(f"/api/chats/{chat}", json={"unread": False})).json())["unread"] is False
    assert (await (await client.get(f"/api/chats/{chat}")).json())["updated_at"] == before  # reading doesn't move it up


async def test_a_reply_you_stopped_is_not_unread(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    client = await client_for(settings_for())
    chat = (await (await client.post("/api/chats", json={"target": "agent:fake"})).json())["id"]
    reply = await client.post(f"/api/chats/{chat}/messages", json={"text": "hi"})
    while b"Working" not in await reply.content.readline():
        pass
    await client.post(f"/api/chats/{chat}/cancel")
    await events(reply)
    assert await unread(client) is False
