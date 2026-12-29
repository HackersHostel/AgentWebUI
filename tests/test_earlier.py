"""A long chat opens with its newest messages; the older ones are read when they are needed."""
from __future__ import annotations

from agentwebui.server import STORE


async def chat_with(client, count: int):
    store = client.app[STORE]
    chat = store.create_chat("agent", "fake", "/tmp")
    ids = [store.add_message(chat["id"], "assistant" if n % 2 else "user", f"message {n}")["id"] for n in range(count)]
    return store, f"/api/chats/{chat['id']}", ids


async def read(client, url: str):
    body = await (await client.get(url)).json()
    return [m["id"] for m in body["messages"]], body["earlier"]


async def test_the_newest_messages_and_then_the_ones_before(settings_for, client_for):
    client = await client_for(settings_for())
    _, url, ids = await chat_with(client, 25)
    assert await read(client, url) == (ids, 0)  # without a limit, all of it as before
    assert await read(client, f"{url}?limit=10") == (ids[15:], 15)
    assert await read(client, f"{url}/messages?before={ids[15]}&limit=10") == (ids[5:15], 5)
    assert await read(client, f"{url}/messages?before={ids[5]}&limit=10") == (ids[:5], 0)
    assert await read(client, f"{url}/messages?before={ids[15]}") == (ids[:15], 0)
    assert await read(client, f"{url}?limit=40") == (ids, 0)
    # Reading the chat again keeps what was loaded, also when messages were added.
    assert await read(client, f"{url}?limit=10&from={ids[5]}") == (ids[5:], 5)
    assert await read(client, f"{url}?limit=10&from={ids[20]}") == (ids[15:], 15)
    assert await read(client, f"{url}?limit=10&from=999999") == (ids[15:], 15)


async def test_other_versions_are_not_mixed_in(settings_for, client_for):
    client = await client_for(settings_for())
    store, url, ids = await chat_with(client, 6)
    chat = url.rsplit("/", 1)[1]
    edited = store.add_message(chat, "user", "message 2, edited", parent=ids[1])["id"]
    answer = store.add_message(chat, "assistant", "another answer")["id"]
    body = await (await client.get(f"{url}?limit=2")).json()
    assert [m["id"] for m in body["messages"]] == [edited, answer] and body["earlier"] == 2
    assert body["messages"][0]["siblings"] == [ids[2], edited]
    assert await read(client, f"{url}/messages?before={edited}&limit=1") == ([ids[1]], 1)
    assert await read(client, f"{url}/messages?before={ids[4]}") == ([], 0)  # not in the thread on screen


async def test_what_is_refused(settings_for, client_for):
    client = await client_for(settings_for())
    _, url, _ = await chat_with(client, 2)
    for query in ("?limit=-1", "?limit=x", "?from=1.5", "/messages?before="):
        response = await client.get(url + query)
        assert response.status == 422 and "whole number" in (await response.json())["error"]
    assert (await client.get("/api/chats/nope/messages")).status == 404
