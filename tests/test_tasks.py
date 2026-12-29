"""Background tasks: commands an agent leaves running after its reply."""
import asyncio
from pathlib import Path

import pytest

from agentwebui import tasks
from agentwebui.config import load
from agentwebui.server import AGENTS, STORE, TURNS
from agentwebui.tasks import new_task, read_output


@pytest.fixture
def start(settings_for, client_for, tmp_path, monkeypatch):
    async def make(task, **settings):
        monkeypatch.setenv("FAKE_MODE", "tasks")
        monkeypatch.setenv("FAKE_TASK", task)
        client = await client_for(settings_for(**settings))
        chat = await (await client.post("/api/chats", json={"target": "agent:fake", "cwd": str(tmp_path)})).json()
        reply = await client.post(f"/api/chats/{chat['id']}/messages", json={"text": "test it"})
        return client, chat["id"], await reply.text()
    return make


async def _until(client, chat, test):
    async with asyncio.timeout(10):
        while not test(body := await (await client.get(f"/api/chats/{chat}")).json()):
            await asyncio.sleep(0.05)
    return body


def _ended(body):
    return body["tasks"] and body["tasks"][0]["state"] != "running"


async def test_a_task_shows_and_the_agent_going_on_is_a_reply(start):
    client, chat, events = await start("follow")
    assert '"type": "tasks"' in events and "Started." in events
    body = await (await client.get(f"/api/chats/{chat}")).json()
    assert [(t["name"], t["state"]) for t in body["tasks"]] == [("Run the tests", "running")]
    assert "path" not in body["tasks"][0]
    output = await (await client.get(f"/api/chats/{chat}/tasks/b1/output")).json()
    assert output == {"output": "step 1\n", "state": "running"}
    body = await _until(client, chat, lambda b: len(b["messages"]) == 3 and not b["running"])
    assert body["tasks"][0]["state"] == "completed" and body["tasks"][0]["ended_at"]
    reply = body["messages"][-1]
    assert reply["role"] == "assistant" and reply["content"] == "The tests passed."
    assert reply["parts"][0] == {"type": "notice", "text": "Went on by itself: Run the tests completed"} and not reply["meta"].get("error")
    # The next message clears what ended.
    await (await client.post(f"/api/chats/{chat}/messages", json={"text": "again"})).text()
    tasks = (await (await client.get(f"/api/chats/{chat}")).json())["tasks"]
    assert [t["state"] for t in tasks] == ["running"]


async def test_an_agent_that_goes_on_can_ask_for_approval(start):
    client, chat, _ = await start("ask")
    await _until(client, chat, lambda b: b["waiting"])
    part = next(p for p in client.app[TURNS][chat].parts if p["type"] == "permission")
    answer = await client.post(f"/api/chats/{chat}/permissions/{part['id']}", json={"option": "allow"})
    assert answer.status < 300, await answer.text()
    body = await _until(client, chat, lambda b: not b["running"] and len(b["messages"]) == 3)
    assert body["messages"][-1]["content"] == "allow: The tests passed."


async def test_output_that_comes_with_the_command(start):
    client, chat, _ = await start("output")
    body = await _until(client, chat, _ended)
    assert body["tasks"][0]["state"] == "completed" and len(body["messages"]) == 2
    assert (await (await client.get(f"/api/chats/{chat}/tasks/b1/output")).json())["output"] == "all passed"
    assert (await client.get(f"/api/chats/{chat}/tasks/other/output")).status == 404


@pytest.mark.parametrize(("task", "state"), [("fail", "failed"), ("die", "lost")])
async def test_a_task_that_goes_wrong(start, task, state):
    client, chat, _ = await start(task)
    assert (await _until(client, chat, _ended))["tasks"][0]["state"] == state


async def test_an_agent_with_a_running_task_is_not_idle(start):
    client, chat, _ = await start("hang", agent_idle_minutes=0.01)
    await asyncio.sleep(2.5)
    assert client.app[AGENTS].get("fake").running
    assert (await (await client.get(f"/api/chats/{chat}")).json())["tasks"][0]["state"] == "running"


async def test_a_restart_loses_the_task(start):
    client, chat, _ = await start("hang")
    assert client.app[STORE].lose_tasks() == [chat]
    assert client.app[STORE].tasks(chat)[0]["state"] == "lost" and client.app[STORE].lose_tasks() == []


async def test_stopping_the_turn_an_agent_started(start):
    client, chat, _ = await start("hang")
    process = client.app[AGENTS].get("fake")
    session = next(iter(process.sessions.values()))
    process._own_turn(session, "own-1", "a task ended")
    turn = client.app[TURNS][chat]
    assert turn.own is not None and (await client.post(f"/api/chats/{chat}/messages", json={"text": "x"})).status in (200, 409)
    await asyncio.sleep(0.05)
    turn.task.cancel()
    body = await _until(client, chat, lambda b: not b["running"])
    assert body["messages"][-1]["meta"]["stop_reason"] == "cancelled" and session.turn is None


async def test_an_agent_without_tasks_is_as_before(settings_for, client_for, tmp_path):
    client = await client_for(settings_for())
    chat = await (await client.post("/api/chats", json={"target": "agent:fake", "cwd": str(tmp_path)})).json()
    assert chat["tasks"] == []


async def test_only_a_tasks_output_file_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "TEMP", (str(tmp_path / "temp"),))
    folder = tmp_path / "tasks"
    folder.mkdir()
    (tmp_path / "secret.txt").write_text("secret")
    (folder / "b1.output").write_text("x" * 70000 + "end")
    (folder / "b2.output").symlink_to(tmp_path / "secret.txt")
    (folder / "env").write_text("secret")

    async def read(path, command=()):
        return await read_output(new_task("b", {"outputFilePath": str(path)}), (str(tmp_path), "/far"), command)

    text = await read(folder / "b1.output")
    assert len(text) == 64 * 1024 and text.endswith("end")
    for path in ("secret.txt", "tasks/b2.output", "tasks/env", "tasks/../tasks/b1.output", "tasks/none.log"):
        assert await read(f"{tmp_path}/{path}") is None, path
    # An agent elsewhere: a command gets the path on its standard input.
    assert await read("/far/tasks/b9.output", ("cat",)) == "/far/tasks/b9.output\n"
    assert await read("/far/tasks/b9.output", ("false",)) is None
    assert await read("/far/tasks/b9.output", ("no-such-command",)) is None


async def test_output_is_read_only_from_folders_the_agent_may_use(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "TEMP", (str(tmp_path / "temp"),))
    for name in ("mine", "other", "temp", "mine-too"):
        (tmp_path / name / "tasks").mkdir(parents=True)
        (tmp_path / name / "tasks" / "b1.log").write_text(name)
    (tmp_path / "mine" / "tasks" / "b2.log").symlink_to(tmp_path / "other" / "tasks" / "b1.log")
    (tmp_path / "link").symlink_to(tmp_path / "mine")

    async def read(path, folder="mine", command=()):
        return await read_output(new_task("b", {"outputFilePath": f"{tmp_path}/{path}"}), (f"{tmp_path}/{folder}", ""), command)

    assert await read("mine/tasks/b1.log") == "mine" and await read("temp/tasks/b1.log") == "temp"
    assert await read("link/tasks/b1.log", "link") == "mine"  # the agent's folder can be a link itself
    for path in ("other/tasks/b1.log", "mine-too/tasks/b1.log", "mine/tasks/b2.log"):
        assert await read(path) is None, path
    assert await read("other/tasks/b1.log", command=("cat",)) is None  # nor through a command


def test_the_output_command_does_not_move_the_other_settings():
    env = {"AGENT_X_COMMAND": "x", "AGENT_X_LOGO": "/logo.svg", "AGENT_X_OUTPUT": "show it", "AGENT_X_PROVIDER": "switch"}
    agent = load(Path("/nonexistent"), env).agents[0]
    assert (agent.logo, agent.output_command, agent.provider_command) == ("/logo.svg", ("show", "it"), ("switch",))
