"""Several servers on one DATA_DIR: one chat list, one reply at a time per chat, and no agent that answers from an old
memory of a chat another server has continued."""
from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from agentwebui.server import AGENTS, STORE, TURNS
from agentwebui.store import Store

from .conftest import events


async def _new(client) -> str:
    return (await (await client.post("/api/chats", json={"target": "agent:fake"})).json())["id"]


async def _say(client, chat: str, text: str) -> str:
    got = await events(await client.post(f"/api/chats/{chat}/messages", json={"text": text}))
    return "".join(e["text"] for e in got if e["type"] == "delta")


async def _listed(client, chat: str) -> dict:
    return next(c for c in await (await client.get("/api/chats")).json() if c["id"] == chat)


async def _until(test):
    async with asyncio.timeout(10):
        while not (found := await test()):
            await asyncio.sleep(0.05)
    return found


@pytest.mark.parametrize("close", ["1", ""])
async def test_an_agent_reads_a_chat_again_that_another_server_continued(settings_for, client_for, monkeypatch, tmp_path,
                                                                         close):
    log, held = tmp_path / "methods.log", tmp_path / "held"
    held.mkdir()
    for key, value in {"FAKE_MODE": "echo", "FAKE_LOG": str(log), "FAKE_CLOSE": close,
                       "FAKE_HOLD": str(held) if close else ""}.items():
        monkeypatch.setenv(key, value)
    first, second = await client_for(settings_for()), await client_for(settings_for())
    chat = await _new(first)
    assert await _say(first, chat, "one") == "You said: one"
    assert await _say(first, chat, "two") == "You said: two"
    assert log.read_text().split().count("session/load") == 0
    assert await _say(second, chat, "three") == "You said: three"
    assert (await _listed(first, chat))["moved"] and not (await _listed(second, chat))["moved"]
    assert await _say(first, chat, "four") == "You said: four"
    methods = log.read_text().split()
    assert methods.count("session/new") == 1 and methods.count("session/load") >= 2
    assert not close or methods.count("session/close") >= 2
    saved = await (await second.get(f"/api/chats/{chat}")).json()
    assert [m["content"] for m in saved["messages"] if m["role"] == "user"] == ["one", "two", "three", "four"]
    assert "server" not in saved and "answering" not in saved


async def test_a_chat_another_server_answers_in_is_locked(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    first = await client_for(settings_for())
    chat = await _new(first)
    reply = await first.post(f"/api/chats/{chat}/messages", json={"text": "go"})
    await reply.content.readline()
    second = await client_for(settings_for())  # one that starts now leaves the running reply alone
    seen = await _listed(second, chat)
    assert seen["elsewhere"] and not seen["running"] and not (await _listed(first, chat))["elsewhere"]
    for body in ({"text": "me too"}, {"text": "me too", "queue": True}):
        assert (await second.post(f"/api/chats/{chat}/messages", json=body)).status == 409
    assert (await second.post(f"/api/chats/{chat}/retry")).status == 409
    assert (await second.delete(f"/api/chats/{chat}")).status == 409
    # A message that waits in the first server keeps the chat there when the reply ends.
    turn = first.app[TURNS][chat]
    await first.post(f"/api/chats/{chat}/messages", json={"text": "next", "queue": True})
    item = (await _listed(first, chat))["queued"][0]["id"]
    await asyncio.sleep(0.3)
    await first.post(f"/api/chats/{chat}/queue/{item}/interrupt")
    await events(reply)
    assert first.app[TURNS][chat] is not turn and (await _listed(second, chat))["elsewhere"]
    await first.post(f"/api/chats/{chat}/cancel")
    await _until(lambda: _not_running(first, chat))
    assert not (await _listed(second, chat))["elsewhere"]
    messages = (await (await second.get(f"/api/chats/{chat}")).json())["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"] * 2 and not any(m["meta"].get("restarted") for m in messages)


async def test_messages_that_wait_belong_to_the_chat_and_not_to_a_server(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    first, second = await client_for(settings_for()), await client_for(settings_for())
    chat = await _new(first)
    url = f"/api/chats/{chat}"

    async def reply_with(client, *waiting: str) -> None:
        reply = await client.post(f"{url}/messages", json={"text": "go"})
        await reply.content.readline()
        for text in waiting:
            assert (await client.post(f"{url}/messages", json={"text": text, "queue": True})).status == 200
        await asyncio.sleep(0.3)

    async def stop(client) -> None:
        await client.post(f"{url}/cancel")
        await _until(lambda: _not_running(client, chat))

    async def held(client) -> list:
        return [(i["text"], i["held"]) for i in (await _listed(client, chat))["queued"]]

    await reply_with(first, "one", "two")
    item = (await _listed(first, chat))["queued"][0]["id"]
    assert await held(second) == [] and (await second.delete(f"{url}/queue/{item}")).status == 409
    await stop(first)
    assert await held(first) == await held(second) == [("one", True), ("two", True)]
    assert (await second.delete(f"{url}/queue/{item}")).status == 200
    assert await held(first) == [("two", True)] and (await first.delete(f"{url}/queue/{item}")).status == 404
    await reply_with(second, "three")
    await stop(second)
    await reply_with(first)  # with what the second one left, and nothing it took back
    assert await held(first) == [("two", True), ("three", True)]
    await stop(first)


@pytest.mark.parametrize("mode", ["echo", "slow"])  # between replies, and while the other server answers
async def test_a_side_question_about_a_chat_another_server_has_open(settings_for, client_for, monkeypatch, tmp_path, mode):
    held = tmp_path / "held"
    held.mkdir()
    for key, value in {"FAKE_MODE": mode, "FAKE_CONFIG": "options", "FAKE_FORK": "1", "FAKE_CLOSE": "1",
                       "FAKE_HOLD": str(held), "FAKE_LOG": str(tmp_path / "log")}.items():
        monkeypatch.setenv(key, value)
    first, second = await client_for(settings_for()), await client_for(settings_for())
    chat = (await (await first.post("/api/chats", json={"target": "agent:fake", "config": {"model": "sonnet"}})).json())["id"]
    reply = await first.post(f"/api/chats/{chat}/messages", json={"text": "go"})
    await (events(reply) if mode == "echo" else _until(lambda: _busy(first)))
    answer = await second.post(f"/api/chats/{chat}/aside", json={"text": "why?"})
    assert (answer.status, await answer.json()) == (200, {"answer": "Aside: why? [sonnet]"})
    assert "session/load" not in (tmp_path / "log").read_text() and not second.app[AGENTS].get("fake").sessions
    if mode == "slow":
        assert (await _listed(second, chat))["elsewhere"]
        await first.post(f"/api/chats/{chat}/cancel")
        await events(reply)


@pytest.mark.parametrize("close", ["1", ""])
async def test_a_side_question_after_a_restart_keeps_the_session_open(settings_for, client_for, monkeypatch, tmp_path, close):
    log = tmp_path / "log"
    for key, value in {"FAKE_MODE": "echo", "FAKE_CONFIG": "options", "FAKE_FORK": "1", "FAKE_CLOSE": close,
                       "FAKE_LOG": str(log)}.items():
        monkeypatch.setenv(key, value)
    server = await client_for(settings_for())
    chat = await _new(server)
    await _say(server, chat, "one")
    await server.close()
    server = await client_for(settings_for())
    assert (await server.post(f"/api/chats/{chat}/aside", json={"text": "why?"})).status == 200
    await asyncio.sleep(1.5)  # long enough for a look at the other servers
    assert server.app[AGENTS].get("fake").sessions
    assert (await _say(server, chat, "two")).startswith("You said: two")
    methods = log.read_text().split()
    assert [methods.count(f"session/{name}") for name in ("new", "load")] == [1, 1] and methods.count("initialize") == 2


@pytest.mark.parametrize("upgrade", [False, True])  # a chat from before the servers were noted has none
async def test_a_chat_goes_on_where_another_server_only_asked_aside(settings_for, client_for, monkeypatch, tmp_path, upgrade):
    log, held = tmp_path / "log", tmp_path / "held"
    held.mkdir()
    for key, value in {"FAKE_MODE": "echo", "FAKE_CONFIG": "options", "FAKE_FORK": "1", "FAKE_CLOSE": "1",
                       "FAKE_HOLD": str(held), "FAKE_LOG": str(log)}.items():
        monkeypatch.setenv(key, value)
    gone = await client_for(settings_for())
    chat = await _new(gone)
    await _say(gone, chat, "one")
    if upgrade:
        gone.app[STORE].update_chat(chat, server="")
    await gone.close()
    first, second = await client_for(settings_for()), await client_for(settings_for())
    for client in (first, second):  # the first one loads the session, so the second one can't
        assert (await client.post(f"/api/chats/{chat}/aside", json={"text": "why?"})).status == 200
    assert (await _say(second, chat, "two")).startswith("You said: two")
    assert log.read_text().split().count("session/new") == 1  # another one would know nothing of the chat


async def test_an_agent_that_cannot_close_a_session_starts_again_after_its_reply(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    first, second = await client_for(settings_for()), await client_for(settings_for())
    moved, busy = await _new(first), await _new(first)

    async def ask(chat: str):
        reply = await first.post(f"/api/chats/{chat}/messages", json={"text": "go"})
        await reply.content.readline()
        await asyncio.sleep(0.3)
        return reply

    async def stop(chat: str, reply) -> None:
        await first.post(f"/api/chats/{chat}/cancel")
        await events(reply)

    await stop(moved, await ask(moved))
    reply = await ask(busy)
    monkeypatch.setenv("FAKE_MODE", "echo")
    assert await _say(second, moved, "two") == "You said: two"
    await asyncio.sleep(1.5)  # long enough for a look at the other servers
    agent = first.app[AGENTS].get("fake")
    assert agent.running and agent.busy  # the reply in the other chat goes on
    await stop(busy, reply)

    async def stopped():
        return not agent.running

    await _until(stopped)
    assert await _say(first, moved, "three") == "You said: three"


async def _busy(client) -> bool:
    return client.app[AGENTS].get("fake").busy


async def _not_running(client, chat: str) -> bool:
    return not (await _listed(client, chat))["running"]


async def test_a_killed_server_gives_its_chats_back(settings_for, client_for, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "echo")
    client = await client_for(settings_for())
    chat = await _new(client)
    other = subprocess.Popen([sys.executable, "-c", """if True:
        import sys, time
        from pathlib import Path
        from agentwebui.store import Store
        store, chat = Store(Path(sys.argv[1])), sys.argv[2]
        assert store.claim(chat)
        message = store.add_message(chat, "user", "go")
        store.update_chat(chat, server=store.server)
        store.set_replying(chat, message["id"])
        store.save_task(chat, {"id": "b1", "name": "Build", "state": "running", "tool": "", "path": "", "output": "",
                               "started_at": time.time(), "ended_at": None})
        print("ready", flush=True)
        time.sleep(60)""", str(settings_for().data_dir / "chats.db"), chat], stdout=subprocess.PIPE)
    try:
        assert await asyncio.to_thread(other.stdout.readline) == b"ready\n"
        await asyncio.sleep(1.5)  # long enough for a look at the other servers
        seen = await _listed(client, chat)
        assert seen["elsewhere"] and [t["state"] for t in seen["tasks"]] == ["running"]
        assert (await client.post(f"/api/chats/{chat}/messages", json={"text": "me too"})).status == 409
    finally:
        other.kill()
        other.wait()

    async def closed():
        body = await (await client.get(f"/api/chats/{chat}")).json()
        return body if len(body["messages"]) == 2 and body["tasks"][0]["state"] == "lost" else None

    body = await _until(closed)
    assert body["messages"][-1]["meta"]["restarted"] and not body["elsewhere"]
    assert await _say(client, chat, "hello") == "You said: hello"
    assert [p.name for p in (settings_for().data_dir / "servers").iterdir()] == [client.app[STORE].server]


async def test_a_task_ends_when_the_chat_goes_on_in_another_server(settings_for, client_for, monkeypatch):
    for key, value in {"FAKE_MODE": "tasks", "FAKE_TASK": "hang", "FAKE_CLOSE": "1"}.items():
        monkeypatch.setenv(key, value)
    first, second = await client_for(settings_for()), await client_for(settings_for())
    chat = await _new(first)
    await _say(first, chat, "build it")
    await asyncio.sleep(1.5)
    assert [t["state"] for t in (await _listed(second, chat))["tasks"]] == ["running"]  # the first one still has it
    monkeypatch.setenv("FAKE_MODE", "echo")
    assert await _say(second, chat, "go on") == "You said: go on"
    assert [t["state"] for t in (await _listed(second, chat))["tasks"]] == ["lost"]

    async def let_go():
        return not first.app[AGENTS].get("fake").has_tasks

    await _until(let_go)


@pytest.mark.parametrize("upgrade", [False, True])
async def test_servers_that_start_together_set_up_one_database(tmp_path, upgrade):
    path = tmp_path / "chats.db"
    if upgrade:  # a database from before the last column
        old = Store(path)
        old.db.execute("ALTER TABLE chats DROP COLUMN replying")
        old.close()
    servers = [subprocess.Popen([sys.executable, "-c", """if True:
        import sys
        from agentwebui.store import Store
        print("ready", flush=True)
        sys.stdin.readline()
        Store(sys.argv[1]).create_chat("agent", "fake")""", str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        for _ in range(6)]
    for server in servers:
        assert await asyncio.to_thread(server.stdout.readline) == b"ready\n"
    for server in servers:
        server.stdin.write(b"\n")
        server.stdin.flush()
    assert [await asyncio.to_thread(server.wait, 20) for server in servers] == [0] * 6
    store = Store(path)
    assert len(store.list_chats()) == 6
    store.close()


async def test_only_one_of_several_servers_reports_a_lost_reply(tmp_path):
    first, second = Store(tmp_path / "chats.db"), Store(tmp_path / "chats.db")
    (tmp_path / "servers").mkdir()
    (tmp_path / "servers" / "killed").touch()
    chat = first.create_chat("agent", "fake")["id"]
    first.set_replying(chat, first.add_message(chat, "user", "go")["id"])
    assert [len(store.interrupted()) for store in (first, second)] == [1, 0]
    assert first.claim(chat) and first.claim(chat) and not second.claim(chat)
    first.close()
    assert second.claim(chat)
    second.close()
    assert not list((tmp_path / "servers").iterdir())


async def test_the_page_follows_a_chat_in_another_server(settings_for, aiohttp_server, client_for, monkeypatch):
    playwright = pytest.importorskip("playwright.async_api")
    from agentwebui.server import create_app
    monkeypatch.setenv("FAKE_MODE", "slow")
    first, shown = await client_for(settings_for()), await aiohttp_server(create_app(settings_for()))
    chat = await _new(first)
    async with playwright.async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(10_000)
        look = "window.dispatchEvent(new Event('online'))"  # what the page does every 15 seconds
        await page.goto(str(shown.make_url(f"/#/c/{chat}")))
        await page.wait_for_selector(".chat-screen #composer")
        reply = await first.post(f"/api/chats/{chat}/messages", json={"text": "a question"})
        await reply.content.readline()
        await page.evaluate(look)
        await page.wait_for_selector(".pill >> text=In another session")
        await page.wait_for_selector(".msg-user >> text=a question")
        await page.fill("#composer", "me too")
        assert await page.locator("[aria-label='Send']").is_disabled()
        await asyncio.sleep(0.3)
        await first.post(f"/api/chats/{chat}/cancel")
        await events(reply)
        await page.evaluate(look)
        await page.wait_for_selector(".pill >> text=In another session", state="detached")
        await page.wait_for_selector(".msg-ai")
        assert not await page.locator("[aria-label='Send']").is_disabled()
        await browser.close()
