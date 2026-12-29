"""The next message an agent suggests, which comes after its reply."""
from __future__ import annotations

from agentwebui import acp
from agentwebui.acp import Session

from .conftest import events


async def start(client, text: str = "hi") -> str:
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": text}))
    return f"/api/chats/{chat['id']}"


async def test_a_suggestion_that_comes_after_the_reply(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    client = await client_for(settings_for())
    chat = await start(client)
    assert await (await client.get(f"{chat}/suggestion")).json() == {"suggestion": "run the tests"}
    assert (await (await client.get(chat)).json())["agent"]["suggestion"] == "run the tests"


async def test_sending_a_message_drops_the_last_suggestion(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    client = await client_for(settings_for())
    chat = await start(client)
    await client.get(f"{chat}/suggestion")
    await events(await client.post(f"{chat}/messages", json={"text": "something else"}))
    assert (await (await client.get(chat)).json())["agent"]["suggestion"] == ""


async def test_an_agent_that_suggests_nothing(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setattr(acp, "SUGGESTION_WAIT", 0.05)
    client = await client_for(settings_for())
    chat = await start(client)
    assert await (await client.get(f"{chat}/suggestion")).json() == {"suggestion": ""}
    assert (await client.get("/api/chats/nope/suggestion")).status == 404


def test_only_short_plain_text_is_suggested():
    session = Session("/tmp")
    text = lambda t: {"prompt": [{"type": "text", "text": t}]}  # noqa: E731
    for raw, want in (([text(" yes ")], "yes"), ([text(" "), text("go on")], "go on"), ([], ""), (None, ""), (["x", {}], ""),
                      ([{"prompt": [{"type": "image", "data": ""}]}], ""), ([text("x" * 501)], "")):
        session.suggest(raw)
        assert session.suggestion == want
