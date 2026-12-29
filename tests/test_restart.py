"""What a restart leaves of the replies that were running."""
from __future__ import annotations

import asyncio

from agentwebui.store import Store


async def test_a_restart_keeps_the_reply_so_far_and_closes_its_question(settings_for, client_for):
    settings = settings_for()
    client = await client_for(settings)
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    response = await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "go"})
    async for line in response.content:  # a page that keeps following the reply
        if b'"permission"' in line:
            break
    async with asyncio.timeout(5):
        await client.close()
    again = await client_for(settings)
    body = await (await again.get(f"/api/chats/{chat['id']}")).json()
    reply = body["messages"][-1]
    assert reply["role"] == "assistant" and reply["meta"]["stop_reason"] == "cancelled" and reply["meta"]["restarted"]
    assert [p["state"] for p in reply["parts"] if p["type"] == "permission"] == ["cancelled"]
    assert len(body["messages"]) == 2 and not body["running"]


async def test_a_reply_lost_in_a_crash_is_marked_once(settings_for, client_for):
    settings = settings_for()
    store = Store(settings.data_dir / "chats.db")  # what a killed server leaves behind
    chat = store.create_chat("agent", "fake")
    message = store.add_message(chat["id"], "user", "go")
    store.set_replying(chat["id"], message["id"])
    store.close()
    for _ in range(2):
        client = await client_for(settings)
        messages = (await (await client.get(f"/api/chats/{chat['id']}")).json())["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"] and messages[1]["meta"]["restarted"] is True
        assert (await (await client.get(f"/api/chats/{chat['id']}")).json())["unread"]
        await client.close()


async def test_waiting_messages_are_held_after_a_restart(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    settings = settings_for()
    client = await client_for(settings)
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    response = await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "go"})
    await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "later", "queue": True})
    await client.close()
    response.close()
    again = await client_for(settings)
    body = await (await again.get(f"/api/chats/{chat['id']}")).json()
    assert [(i["text"], i["held"]) for i in body["queued"]] == [("later", True)] and body["unread"]
    assert (await again.delete(f"/api/chats/{chat['id']}/queue/{body['queued'][0]['id']}")).status == 200
    await again.close()
    third = await client_for(settings)
    assert (await (await third.get(f"/api/chats/{chat['id']}")).json())["queued"] == []


async def test_a_chat_whose_task_was_lost_is_unread(settings_for, client_for):
    settings = settings_for()
    store = Store(settings.data_dir / "chats.db")
    chat = store.create_chat("agent", "fake")
    store.save_task(chat["id"], {"id": "1", "name": "Run the tests", "state": "running", "tool": "", "path": "",
                                 "output": "", "started_at": 1.0, "ended_at": 0.0})
    store.close()
    client = await client_for(settings)
    body = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert body["unread"] and [t["state"] for t in body["tasks"]] == ["lost"]
