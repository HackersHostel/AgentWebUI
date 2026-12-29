"""Side questions: answered by a branch of the agent's session, and never part of the chat."""
from __future__ import annotations

import asyncio

from agentwebui.server import AGENTS

from .conftest import events


async def chat_with(client, monkeypatch, mode="echo", fork="1"):
    monkeypatch.setenv("FAKE_MODE", mode)
    monkeypatch.setenv("FAKE_FORK", fork)
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    return f"/api/chats/{chat['id']}"


async def ask(client, url, text):
    response = await client.post(f"{url}/aside", json={"text": text})
    return response.status, await response.json()


async def test_a_side_question_stays_out_of_the_chat(settings_for, client_for, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_CONFIG", "options")
    client = await client_for(settings_for())
    url = await chat_with(client, monkeypatch)
    assert (await ask(client, url, "too early"))[0] == 409
    await events(await client.post(f"{url}/messages", json={"text": "change model"}))
    assert await ask(client, url, "why?") == (200, {"answer": "Aside: why? [sonnet]"})  # the chat's model, not the default
    body = await (await client.get(url)).json()
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"] and body["agent"]["asides"] is True
    process = client.app[AGENTS].get("fake")
    assert not process.branches and not process.busy
    assert (await ask(client, url, " "))[0] == 400


async def test_a_side_question_does_not_wait_for_the_reply(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    url = await chat_with(client, monkeypatch, mode="slow")
    first = await client.post(f"{url}/messages", json={"text": "work"})
    async with asyncio.timeout(10):
        while not client.app[AGENTS].get("fake").busy:
            await asyncio.sleep(0.02)
    assert await ask(client, url, "how far?") == (200, {"answer": "Aside: how far?"})
    assert (await (await client.get(url)).json())["running"] is True
    await client.post(f"{url}/cancel")
    text = "".join(e["text"] for e in await events(first) if e["type"] == "text")
    assert "Aside" not in text


async def test_a_side_question_that_starts_a_tool_is_stopped(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    url = await chat_with(client, monkeypatch)
    await events(await client.post(f"{url}/messages", json={"text": "hi"}))
    status, body = await ask(client, url, "use a tool")
    assert status == 502 and "needs its tools" in str(body)
    assert await ask(client, url, "again") == (200, {"answer": "Aside: again"})


async def test_an_agent_that_can_not_branch_says_so(settings_for, client_for, monkeypatch):
    client = await client_for(settings_for())
    url = await chat_with(client, monkeypatch, fork="")
    await events(await client.post(f"{url}/messages", json={"text": "hi"}))
    status, body = await ask(client, url, "why?")
    assert status == 409 and "can't answer side questions" in str(body)
    assert (await (await client.get(url)).json())["agent"]["asides"] is False
