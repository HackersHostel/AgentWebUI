"""The next message an agent suggests, which comes after its reply."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from agentwebui import acp
from agentwebui.acp import Session
from agentwebui.config import load
from agentwebui.server import AGENTS, STORE

from .conftest import events


def on(settings):
    return replace(settings, agents=tuple(replace(agent, suggestions=True) for agent in settings.agents))


async def start(client, text: str = "hi") -> str:
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": text}))
    return f"/api/chats/{chat['id']}"


async def test_a_suggestion_that_comes_after_the_reply(settings_for, client_for, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    client = await client_for(on(settings_for()))
    chat = await start(client)
    assert "wants suggestions" in (tmp_path / "log").read_text()
    assert await (await client.get(f"{chat}/suggestion")).json() == {"suggestion": "run the tests"}
    assert (await (await client.get(chat)).json())["agent"]["suggestion"] == "run the tests"


async def test_sending_a_message_drops_the_last_suggestion(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    client = await client_for(on(settings_for()))
    chat = await start(client)
    await client.get(f"{chat}/suggestion")
    monkeypatch.setattr(Session, "suggest", lambda self, raw: None)  # the next one comes too late to matter here
    await events(await client.post(f"{chat}/messages", json={"text": "something else"}))
    assert (await (await client.get(chat)).json())["agent"]["suggestion"] == ""


async def test_an_agent_that_suggests_nothing(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setattr(acp, "SUGGESTION_WAIT", 0.05)
    client = await client_for(on(settings_for()))
    chat = await start(client)
    assert await (await client.get(f"{chat}/suggestion")).json() == {"suggestion": ""}
    assert (await client.get("/api/chats/nope/suggestion")).status == 404


async def test_suggestions_are_off_until_the_setting_turns_them_on(settings_for, client_for, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("FAKE_SUGGEST", "always")  # even from an agent that suggests without being asked
    client = await client_for(settings_for())
    chat = await start(client)
    async with asyncio.timeout(2):  # answers at once, without waiting for a suggestion
        assert await (await client.get(f"{chat}/suggestion")).json() == {"suggestion": ""}
    assert "wants suggestions" not in (tmp_path / "log").read_text()
    await asyncio.sleep(0.5)
    assert (await (await client.get(chat)).json())["agent"]["suggestion"] == ""


@pytest.mark.parametrize(("value", "want"), [(None, False), ("", False), ("false", False), ("true", True)])
def test_the_setting(value, want):
    env = {"AGENT_X_COMMAND": "x", "AGENT_X_LOGO": "/logo.svg", **({} if value is None else {"AGENT_X_SUGGESTIONS": value})}
    agent = load(Path("/nonexistent"), env).agents[0]
    assert (agent.suggestions, agent.logo) == (want, "/logo.svg")


def test_only_short_plain_text_is_suggested():
    session = Session("/tmp")
    text = lambda t: {"prompt": [{"type": "text", "text": t}]}  # noqa: E731
    for raw, want in (([text(" yes ")], "yes"), ([text(" "), text("go on")], "go on"), ([], ""), (None, ""), (["x", {}], ""),
                      ([{"prompt": [{"type": "image", "data": ""}]}], ""), ([text("x" * 501)], "")):
        session.suggest(raw)
        assert session.suggestion == want


async def test_a_suggestion_stays_when_the_agent_stops_or_the_server_restarts(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    settings = on(settings_for())
    client = await client_for(settings)
    chat = await start(client)
    await client.get(f"{chat}/suggestion")

    async def shown(client) -> list[str]:
        async with asyncio.timeout(2):  # nothing to wait for
            return [(await (await client.get(chat)).json())["agent"]["suggestion"],
                    (await (await client.get(f"{chat}/suggestion")).json())["suggestion"]]

    await client.app[AGENTS].get("fake").stop()  # as when it is idle
    assert await shown(client) == ["run the tests"] * 2
    await client.close()
    client = await client_for(settings)
    assert await shown(client) == ["run the tests"] * 2
    assert "suggestion" not in (await (await client.get("/api/chats")).json())[0]
    monkeypatch.setenv("FAKE_SUGGEST", "")
    monkeypatch.setattr(acp, "SUGGESTION_WAIT", 0.05)
    await events(await client.post(f"{chat}/messages", json={"text": "something else"}))
    assert await shown(client) == [""] * 2
    await client.close()
    assert await shown(await client_for(settings)) == [""] * 2


async def test_a_late_suggestion_is_dropped_when_another_server_went_on(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    first, second = await client_for(on(settings_for())), await client_for(on(settings_for()))
    chat = await start(first)
    await first.get(f"{chat}/suggestion")

    async def shown() -> list[str]:
        return [(await (await client.get(chat)).json())["agent"]["suggestion"] for client in (first, second)]

    assert await shown() == ["run the tests"] * 2
    monkeypatch.setenv("FAKE_SUGGEST", "")
    await events(await second.post(f"{chat}/messages", json={"text": "something else"}))
    assert await shown() == [""] * 2
    session = second.app[STORE].get_chat(chat.split("/")[-1])["session_id"]
    first.app[AGENTS].get("fake").on_suggestion("fake", session, "for the reply before")
    assert await shown() == [""] * 2


async def test_a_saved_suggestion_is_hidden_when_the_setting_is_turned_off(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    client = await client_for(on(settings_for()))
    chat = await start(client)
    await client.get(f"{chat}/suggestion")
    await client.close()
    client = await client_for(settings_for())
    assert (await (await client.get(chat)).json())["agent"]["suggestion"] == ""


async def test_the_page_learns_that_a_suggestion_can_still_come(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")
    client = await client_for(on(settings_for()))
    chat = await start(client)
    agent = (await (await client.get(chat)).json())["agent"]
    assert (agent["suggestion"], agent["suggesting"]) == ("", True)  # the fake agent waits a moment
    await client.get(f"{chat}/suggestion")
    agent = (await (await client.get(chat)).json())["agent"]
    assert (agent["suggestion"], agent["suggesting"]) == ("run the tests", False)
