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
    assert saved["agent"]["quotaStale"] is False

    await client.app[AGENTS].get("fake").stop()
    stopped = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert stopped["agent"]["quota"] == quotas[-1]
    assert stopped["agent"]["quotaStale"] is True
    assert not stopped["agent"]["connected"]


async def test_last_quota_survives_stop_restart_and_is_available_before_a_chat(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_QUOTA", "1")
    settings = settings_for()
    client = await client_for(settings)
    chat = await _agent_chat(client)
    await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"}))
    process = client.app[AGENTS].get("fake")
    snapshot = process.quota
    assert snapshot is not None and process.quota_stale is False

    await client.get("/api/agents/fake/options")
    await process.stop()
    body = await (await client.get("/api/config")).json()
    agent = body["agents"][0]
    assert agent["quota"] == snapshot and agent["quotaStale"] is True

    restarted = await client_for(settings)
    body = await (await restarted.get("/api/config")).json()
    agent = body["agents"][0]
    assert agent["quota"] == snapshot and agent["quotaStale"] is True
    cached = await (await restarted.get("/api/agents/fake/options")).json()
    assert cached["quota"] == snapshot and cached["quotaStale"] is True

    fresh = await (await restarted.get("/api/agents/fake/options?refresh=1")).json()
    assert fresh["quota"] == snapshot and fresh["quotaStale"] is False
    body = await (await restarted.get("/api/config")).json()
    assert body["agents"][0]["quota"] == snapshot and body["agents"][0]["quotaStale"] is False


async def test_an_empty_quota_update_keeps_the_last_known_snapshot(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_QUOTA", "1")
    client = await client_for(settings_for())
    chat = await _agent_chat(client)
    await events(await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"}))
    process = client.app[AGENTS].get("fake")
    snapshot = process.quota
    assert snapshot is not None

    process._notification("quota/status_update", {"pools": []})
    assert process.quota == snapshot and process.quota_stale is True
    saved = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert saved["agent"]["quota"] == snapshot and saved["agent"]["quotaStale"] is True


async def test_the_page_can_refresh_quota_without_a_reply(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_QUOTA", "refresh")
    client = await client_for(settings_for())
    process = client.app[AGENTS].get("fake")
    before = await (await client.get("/api/agents/fake/quota")).json()
    assert before == {"quota": None, "quotaStale": False}
    assert not process.running

    first = await (await client.get("/api/agents/fake/quota?refresh=1")).json()
    assert _used(first["quota"]) == 14 and first["quotaStale"] is False
    assert process.running
    body = await (await client.get("/api/config")).json()
    assert body["agents"][0]["quota"] == first["quota"]

    # No prompt was sent: this is a second poll, like a quota used by another Codex session.
    second = await (await client.get("/api/agents/fake/quota?refresh=1")).json()
    assert _used(second["quota"]) == 20 and second["quotaStale"] is False
    body = await (await client.get("/api/config")).json()
    assert body["agents"][0]["quota"] == second["quota"]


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
