from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

from agentwebui import config
from agentwebui.provider_switch import normalize_provider_state
from agentwebui.server import AGENTS, STORE

from .conftest import events

FAKE_PROVIDER = str(Path(__file__).with_name("fake_provider.py"))
PROVIDERS = [
    {"id": "one", "name": "One"},
    {"id": "two", "name": "Two", "detail": "Second provider"},
]


def provider_settings(tmp_path, settings_for, **extra):
    state_path = tmp_path / "provider-state.json"
    state_path.write_text(json.dumps({"current": "one", "providers": PROVIDERS, **extra}), encoding="utf-8")
    base = settings_for()
    agent = replace(base.agents[0], provider_command=(sys.executable, FAKE_PROVIDER, str(state_path)))
    return replace(base, agents=(agent,)), state_path


def test_agent_provider_command_is_read_from_env(tmp_path):
    env = tmp_path / ".env"
    env.write_text("AGENT_CODEX_COMMAND=codex-acp\n"
                   "AGENT_CODEX_PROVIDER=/usr/local/bin/codex-provider --quiet\n", encoding="utf-8")
    agent = config.load(env, environ={}).agent("codex")
    assert agent.provider_command == ("/usr/local/bin/codex-provider", "--quiet")
    assert config.load(tmp_path / "missing.env", environ={"AGENT_CODEX_COMMAND": "codex-acp"}).agent(
        "codex").provider_command == ()


def test_provider_state_keeps_only_safe_choices():
    state = normalize_provider_state({
        "current": " two ",
        "providers": [
            {"id": " one ", "name": "One"},
            {"id": "one", "name": "Duplicate"},
            {"id": "two", "name": "", "detail": "Second provider", "secret": "drop me"},
            "two",
            {"id": ""},
            {"id": "bad\nid", "name": "Bad id"},
            {"id": "x" * 81},
        ],
        "secret": "drop me",
    })
    assert state == {
        "current": "two",
        "providers": [{"id": "one", "name": "One"}, {"id": "two", "name": "two", "detail": "Second provider"}],
    }


async def test_config_lists_the_agent_provider_choices(tmp_path, settings_for, client_for):
    settings, _ = provider_settings(tmp_path, settings_for)
    client = await client_for(settings)
    body = await (await client.get("/api/config")).json()
    assert body["agents"][0]["provider"] == {"current": "one", "providers": PROVIDERS}


async def test_an_agent_without_a_provider_switcher_has_no_provider_state(settings_for, client_for):
    client = await client_for(settings_for())
    body = await (await client.get("/api/config")).json()
    assert body["agents"][0]["provider"] is None
    response = await client.post("/api/agents/fake/provider", json={"provider": "two"})
    assert response.status == 409
    assert (await response.json())["error"] == "this agent has no provider switcher configured"


async def test_switching_provider_restarts_the_agent_and_clears_cached_options(tmp_path, settings_for, client_for):
    settings, state_path = provider_settings(tmp_path, settings_for)
    client = await client_for(settings)
    assert (await client.get("/api/agents/fake/options?refresh=1")).status == 200
    process = client.app[AGENTS].get("fake")
    assert process.running
    assert client.app[STORE].agent_options("fake") is not None

    response = await client.post("/api/agents/fake/provider", json={"provider": "two"})
    assert response.status == 200
    assert (await response.json())["provider"] == {"current": "two", "providers": PROVIDERS}
    assert json.loads(state_path.read_text(encoding="utf-8"))["current"] == "two"
    assert json.loads(state_path.read_text(encoding="utf-8"))["switches"] == ["two"]
    assert not process.running
    assert client.app[STORE].agent_options("fake") is None
    assert (await (await client.get("/api/config")).json())["agents"][0]["provider"]["current"] == "two"

    # Asking for the current provider again does not restart anything or call the helper twice.
    assert (await client.post("/api/agents/fake/provider", json={"provider": "two"})).status == 200
    assert json.loads(state_path.read_text(encoding="utf-8"))["switches"] == ["two"]
    assert (await client.get("/api/agents/fake/options?refresh=1")).status == 200
    assert process.running
    assert client.app[STORE].agent_options("fake") is not None


async def test_switch_provider_rejects_an_unknown_choice(tmp_path, settings_for, client_for):
    settings, state_path = provider_settings(tmp_path, settings_for)
    client = await client_for(settings)
    response = await client.post("/api/agents/fake/provider", json={"provider": "three"})
    assert response.status == 422
    assert (await response.json())["error"] == "unknown provider"
    assert "switches" not in json.loads(state_path.read_text(encoding="utf-8"))


async def test_a_failed_provider_switch_leaves_the_agent_untouched(tmp_path, settings_for, client_for):
    settings, state_path = provider_settings(tmp_path, settings_for, fail_switch=True)
    client = await client_for(settings)
    assert (await client.get("/api/agents/fake/options?refresh=1")).status == 200
    process = client.app[AGENTS].get("fake")
    assert process.running
    response = await client.post("/api/agents/fake/provider", json={"provider": "two"})
    assert response.status == 502
    assert "could not be changed" in (await response.json())["error"]
    assert process.running
    assert client.app[STORE].agent_options("fake") is not None
    assert json.loads(state_path.read_text(encoding="utf-8"))["current"] == "one"


async def test_a_broken_provider_switcher_does_not_break_the_config(tmp_path, settings_for, client_for):
    settings, _ = provider_settings(tmp_path, settings_for, fail_state=True)
    client = await client_for(settings)
    response = await client.get("/api/config")
    assert response.status == 200
    provider = (await response.json())["agents"][0]["provider"]
    assert provider["current"] is None and provider["providers"] == []
    assert "provider list is unavailable" in provider["error"]


async def test_a_provider_cannot_change_during_a_running_reply(tmp_path, settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    settings, state_path = provider_settings(tmp_path, settings_for)
    client = await client_for(settings)
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    response = await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "go"})
    refused = False
    async for line in response.content:
        if line.startswith(b"data: ") and json.loads(line[6:])["type"] == "delta":
            switched = await client.post("/api/agents/fake/provider", json={"provider": "two"})
            assert switched.status == 409
            assert "stop the running reply" in (await switched.json())["error"]
            refused = True
            await client.post(f"/api/chats/{chat['id']}/cancel")
    assert refused
    assert json.loads(state_path.read_text(encoding="utf-8"))["current"] == "one"
    assert client.app[AGENTS].get("fake").running


async def test_switching_provider_keeps_the_last_known_quota(tmp_path, settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_QUOTA", "1")
    settings, _ = provider_settings(tmp_path, settings_for)
    client = await client_for(settings)
    chat = await (await client.post("/api/chats", json={"target": "agent:fake"})).json()
    got = await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"}))
    snapshot = next(event["quota"] for event in got if event["type"] == "quota")
    process = client.app[AGENTS].get("fake")
    assert process.quota == snapshot and process.quota_stale is False

    switched = await client.post("/api/agents/fake/provider", json={"provider": "two"})
    assert switched.status == 200
    body = await (await client.get("/api/config")).json()
    agent = body["agents"][0]
    assert agent["provider"]["current"] == "two"
    assert agent["quota"] == snapshot and agent["quotaStale"] is True
    saved = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert saved["agent"]["quota"] == snapshot and saved["agent"]["quotaStale"] is True
