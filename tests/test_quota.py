from __future__ import annotations

from agentwebui.acp import parse_quota
from agentwebui.server import AGENTS

from .conftest import events


def _used(quota: dict) -> int:
    return quota["pools"][0]["meters"][0]["usedPercent"]


async def _agent_chat(client):
    return await (await client.post("/api/chats", json={"target": "agent:fake"})).json()


def test_quota_parser_keeps_only_known_fields():
    raw = {
        "pools": [
            {"poolId": "codex", "state": "available", "extra": "drop", "meters": [
                {"meterId": "primary", "usedPercent": 14, "resetsAt": "2026-12-21T23:07:05.000Z", "extra": "drop"},
            ]},
            {"poolId": ""},
            {"notAPool": True},
        ],
        "extra": "drop",
    }
    assert parse_quota(raw) == {"pools": [
        {"poolId": "codex", "state": "available", "meters": [
            {"meterId": "primary", "usedPercent": 14, "resetsAt": "2026-12-21T23:07:05.000Z"},
        ]},
    ]}
    assert parse_quota(None) is None and parse_quota({"pools": "nope"}) is None


async def test_quota_is_sent_and_refreshed_after_a_reply(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_QUOTA", "refresh")
    client = await client_for(settings_for())
    chat = await _agent_chat(client)
    got = await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"}))
    quotas = [event["quota"] for event in got if event["type"] == "quota"]
    assert [_used(quota) for quota in quotas] == [14, 20]
    assert quotas[0]["pools"][1]["meters"] == [{"meterId": "balance", "remaining": 0, "unit": "credits",
                                                "status": "exceeded"}]
    assert "extra" not in quotas[0]["pools"][0]
    saved = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert saved["agent"]["quota"] == quotas[-1]

    await client.app[AGENTS].get("fake").stop()
    stopped = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert stopped["agent"]["quota"] is None and not stopped["agent"]["connected"]


async def test_a_quota_update_notification_reaches_the_running_reply(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_QUOTA", "update")
    client = await client_for(settings_for())
    chat = await _agent_chat(client)
    got = await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"}))
    quotas = [event["quota"] for event in got if event["type"] == "quota"]
    assert [_used(quota) for quota in quotas] == [14, 20]
    saved = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert saved["agent"]["quota"] == quotas[-1]


async def test_an_agent_without_quota_gets_no_quota_event_or_state(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.delenv("FAKE_QUOTA", raising=False)
    client = await client_for(settings_for())
    chat = await _agent_chat(client)
    got = await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"}))
    assert not any(event["type"] == "quota" for event in got)
    saved = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert saved["agent"]["quota"] is None
