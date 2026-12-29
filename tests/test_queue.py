"""Messages sent while a reply is running: they wait on the server and are sent when it ends."""
from __future__ import annotations

import asyncio

from agentwebui.server import AGENTS, QUEUES, TURNS, _send_next
from agentwebui.turns import Turn

from .conftest import events


async def start(client, monkeypatch, mode="slow"):
    monkeypatch.setenv("FAKE_MODE", mode)
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    url = f"/api/chats/{chat['id']}"
    first = await client.post(f"{url}/messages", json={"text": "first"})
    async with asyncio.timeout(10):
        while not client.app[AGENTS].get("fake").busy:  # a stop before the agent has the message takes much longer
            await asyncio.sleep(0.02)
    return chat["id"], url, first


async def queue(client, url, text):
    response = await client.post(f"{url}/messages", json={"text": text, "queue": True})
    assert response.status == 200
    return (await response.json())["queued"]


async def idle(client, chat_id):
    async with asyncio.timeout(10):
        while chat_id in client.app[TURNS]:
            await asyncio.sleep(0.02)


async def test_waiting_messages_are_sent_in_order_with_nobody_watching(settings_for, client_for, monkeypatch, fake_openai):
    client = await client_for(settings_for(fake_openai=fake_openai))
    chat = await (await client.post("/api/chats", json={"target": "model:local/small"})).json()
    url = f"/api/chats/{chat['id']}"
    client.app[TURNS][chat["id"]] = turn = Turn(chat["id"])
    await queue(client, url, "one")
    assert [i["text"] for i in await queue(client, url, "two")] == ["one", "two"]
    assert (await client.post(f"{url}/messages", json={"text": "no"})).status == 409
    assert turn.events[-1]["type"] == "queue"
    del client.app[TURNS][chat["id"]]
    assert _send_next(client.app, chat, hold=False)
    await idle(client, chat["id"])
    body = await (await client.get(url)).json()
    assert [m["content"] for m in body["messages"]] == ["one", "Hello there", "two", "Hello there"]
    assert body["queued"] == [] and [m["content"] for m in fake_openai.seen[-1]["messages"]][-1] == "two"


async def test_a_stop_holds_waiting_messages(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    chat_id, url, first = await start(client, monkeypatch)
    item, = await queue(client, url, "next")
    assert item["held"] is False
    await client.post(f"{url}/cancel")
    got = await events(first)
    assert got[-1] == {"type": "end", "next": False}
    body = await (await client.get(url)).json()
    assert body["running"] is False and [(i["text"], i["held"]) for i in body["queued"]] == [("next", True)]
    assert (await (await client.delete(f"{url}/queue/{item['id']}")).json())["text"] == "next"
    assert (await client.delete(f"{url}/queue/{item['id']}")).status == 404
    assert (await (await client.get(url)).json())["queued"] == []


async def test_the_end_of_a_reply_says_that_another_follows(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    chat_id, url, first = await start(client, monkeypatch, mode="full")
    item, = await queue(client, url, "second")
    async with asyncio.timeout(10):
        while not (await (await client.get(url)).json())["waiting"]:
            await asyncio.sleep(0.02)
    await client.post(f"{url}/permissions/{next(iter(client.app[TURNS][chat_id].questions))}", json={"option": "reject"})
    got = await events(first)
    assert got[-1] == {"type": "end", "next": True} and got[-2] == {"type": "message", "message": got[-2]["message"]}
    body = await (await client.get(url)).json()
    assert body["running"] is True and body["queued"] == [] and body["messages"][-1]["content"] == "second"
    async with asyncio.timeout(10):  # a stop before the agent asks takes much longer
        while not (await (await client.get(url)).json())["waiting"]:
            await asyncio.sleep(0.02)
    await client.post(f"{url}/cancel")
    await idle(client, chat_id)


async def test_deleting_a_chat_forgets_its_waiting_messages(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    chat_id, url, first = await start(client, monkeypatch)
    await queue(client, url, "never")
    await client.post(f"{url}/cancel")
    await idle(client, chat_id)
    assert (await client.delete(url)).status == 204 and chat_id not in client.app[QUEUES]


async def test_a_waiting_message_can_go_to_the_agent_while_it_works(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_STEER", "1")
    client = await client_for(settings_for())
    chat_id, url, first = await start(client, monkeypatch)
    one, two = [(await queue(client, url, text))[-1] for text in ("one", "two")]
    assert (await client.post(f"{url}/queue/{two['id']}/send")).status == 204
    assert (await client.post(f"{url}/queue/{two['id']}/send")).status == 404
    body = await (await client.get(url)).json()
    assert body["running"] is True and [i["id"] for i in body["queued"]] == [one["id"]]
    await client.post(f"{url}/cancel")
    got = await events(first)
    assert {"type": "steers"} in got
    reply = (await (await client.get(url)).json())["messages"][-1]
    assert [(p["type"], p["text"]) for p in reply["parts"]][:3] == [("text", "Working"), ("user", "two"), ("text", "Also: two")]
    assert "two" not in reply["content"].replace("Also: two", "")


async def test_a_message_the_agent_did_not_take_keeps_its_place(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_STEER", "late")
    client = await client_for(settings_for())
    chat_id, url, first = await start(client, monkeypatch)
    one, _ = [(await queue(client, url, text))[-1] for text in ("one", "two")]
    assert (await client.post(f"{url}/queue/{one['id']}/send")).status == 409
    assert [i["text"] for i in (await (await client.get(url)).json())["queued"]] == ["one", "two"]
    await client.post(f"{url}/cancel")
    await events(first)
    assert (await client.post(f"{url}/queue/{one['id']}/send")).status == 409  # nothing runs


async def test_an_agent_that_can_not_take_messages_is_not_asked(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    chat_id, url, first = await start(client, monkeypatch)
    item, = await queue(client, url, "next")
    assert (await client.post(f"{url}/queue/{item['id']}/send")).status == 409
    assert [i["text"] for i in (await (await client.get(url)).json())["queued"]] == ["next"]
    await client.post(f"{url}/cancel")
    assert {"type": "steers"} not in await events(first)


async def test_interrupting_sends_that_message_first_and_then_the_others(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    chat_id, url, first = await start(client, monkeypatch)
    one, two = [(await queue(client, url, text))[-1] for text in ("one", "two")]
    assert (await client.post(f"{url}/queue/{two['id']}/interrupt")).status == 202
    assert (await events(first))[-1] == {"type": "end", "next": True}
    body = await (await client.get(url)).json()
    assert body["running"] is True and body["messages"][-1]["content"] == "two"
    assert [(i["text"], i["held"]) for i in body["queued"]] == [("one", False)]
    assert (await client.post(f"{url}/queue/{two['id']}/interrupt")).status == 404
    async with asyncio.timeout(10):
        while not client.app[AGENTS].get("fake").busy:
            await asyncio.sleep(0.02)
    await client.post(f"{url}/cancel")
    await idle(client, chat_id)
    assert (await client.post(f"{url}/queue/{one['id']}/interrupt")).status == 409  # nothing runs
