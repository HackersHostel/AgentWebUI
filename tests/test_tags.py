"""Tags: a name and a color, several per chat, in a table of their own."""
from __future__ import annotations

import sqlite3

from agentwebui.store import TAG_COLORS, Store


async def _tag(client, name: str, **fields) -> dict:
    response = await client.post("/api/tags", json={"name": name, **fields})
    assert response.status == 201
    return await response.json()


async def _chat(client, **fields) -> dict:
    return await (await client.post("/api/chats", json={"target": "agent:fake", **fields})).json()


async def _tags_of(client, chat: dict) -> list[str]:
    listed = {c["id"]: c["tags"] for c in await (await client.get("/api/chats")).json()}
    alone = (await (await client.get(f"/api/chats/{chat['id']}")).json())["tags"]
    assert listed[chat["id"]] == alone
    return alone


async def test_tags_are_added_renamed_recolored_and_deleted(settings_for, client_for):
    client = await client_for(settings_for())
    assert await (await client.get("/api/tags")).json() == []
    work, home = await _tag(client, "  Work   stuff "), await _tag(client, "home", color="pink")
    assert work["name"] == "Work stuff" and home["color"] == "pink"
    assert [t["name"] for t in await (await client.get("/api/tags")).json()] == ["home", "Work stuff"]
    changed = await client.patch(f"/api/tags/{work['id']}", json={"name": "Work", "color": "red"})
    assert changed.status == 200 and await changed.json() == {"id": work["id"], "name": "Work", "color": "red"}
    only_case = await client.patch(f"/api/tags/{work['id']}", json={"name": "WORK"})
    assert (await only_case.json()) == {"id": work["id"], "name": "WORK", "color": "red"}
    assert (await client.delete(f"/api/tags/{home['id']}")).status == 204
    assert [t["id"] for t in await (await client.get("/api/tags")).json()] == [work["id"]]


async def test_a_tag_needs_a_name_of_its_own_and_a_known_color(settings_for, client_for):
    client = await client_for(settings_for())
    tag, other = await _tag(client, "Élan"), await _tag(client, "Other")
    assert (await client.post("/api/tags", json={"name": "  "})).status == 422
    assert (await client.post("/api/tags", json={"name": "élan"})).status == 409
    assert (await client.patch(f"/api/tags/{other['id']}", json={"name": "ÉLAN"})).status == 409
    assert (await client.post("/api/tags", json={"name": "New", "color": "#ff0000"})).status == 422
    assert (await client.patch(f"/api/tags/{tag['id']}", json={"color": ["red"]})).status == 422
    assert (await client.patch("/api/tags/none", json={"name": "x"})).status == 404
    assert (await client.delete("/api/tags/none")).status == 404
    assert len((await _tag(client, "x" * 90))["name"]) == 40


async def test_a_new_tag_gets_a_color_that_is_not_in_use_yet(settings_for, client_for):
    client = await client_for(settings_for())
    tags = [await _tag(client, f"Tag {n}") for n in range(len(TAG_COLORS) + 1)]
    assert [t["color"] for t in tags] == [*TAG_COLORS, TAG_COLORS[0]]


async def test_a_chat_can_have_several_tags_and_stays_where_it_is_in_the_list(settings_for, client_for):
    client = await client_for(settings_for())
    a, b = await _tag(client, "A"), await _tag(client, "B")
    chat, newer = await _chat(client), await _chat(client)
    assert chat["tags"] == []
    changed = await client.patch(f"/api/chats/{chat['id']}", json={"tags": [b["id"], a["id"], b["id"]]})
    assert changed.status == 200 and (await changed.json())["tags"] == [b["id"], a["id"]]
    assert await _tags_of(client, chat) == [b["id"], a["id"]] and await _tags_of(client, newer) == []
    assert [c["id"] for c in await (await client.get("/api/chats")).json()] == [newer["id"], chat["id"]]
    await client.patch(f"/api/chats/{chat['id']}", json={"title": "Renamed"})  # other changes leave them alone
    assert await _tags_of(client, chat) == [b["id"], a["id"]]
    found = await (await client.get("/api/search", params={"q": "renamed"})).json()
    assert found[0]["tags"] == [b["id"], a["id"]]
    await client.patch(f"/api/chats/{chat['id']}", json={"tags": []})
    assert await _tags_of(client, chat) == []


async def test_a_wrong_tag_changes_nothing(settings_for, client_for):
    client = await client_for(settings_for())
    tag, chat = await _tag(client, "A"), await _chat(client, title="Before")
    await client.patch(f"/api/chats/{chat['id']}", json={"tags": [tag["id"]]})
    for wrong in ([tag["id"], "none"], "A", None, [1], [[tag["id"]]], {"a": 1}):
        assert (await client.patch(f"/api/chats/{chat['id']}", json={"title": "After", "tags": wrong})).status == 422
    after = await (await client.get(f"/api/chats/{chat['id']}")).json()
    assert after["title"] == "Before" and after["tags"] == [tag["id"]]
    temporary = await _chat(client, temporary=True)
    assert (await client.patch(f"/api/chats/{temporary['id']}", json={"tags": [tag["id"]]})).status == 422


async def test_deleting_a_tag_or_a_chat_cleans_up_after_it(settings_for, client_for, tmp_path):
    client = await client_for(settings_for())
    a, b = await _tag(client, "A"), await _tag(client, "B")
    chat, other = await _chat(client), await _chat(client)
    for one in (chat, other):
        await client.patch(f"/api/chats/{one['id']}", json={"tags": [a["id"], b["id"]]})
    await client.delete(f"/api/tags/{a['id']}")
    assert await _tags_of(client, chat) == [b["id"]]
    await client.delete(f"/api/chats/{chat['id']}")
    with sqlite3.connect(tmp_path / "data" / "chats.db") as db:
        assert db.execute("SELECT chat_id, tag_id FROM chat_tags").fetchall() == [(other["id"], b["id"])]


async def test_copies_of_a_chat_keep_its_tags(settings_for, client_for):
    client = await client_for(settings_for())
    tag, chat = await _tag(client, "A"), await _chat(client)
    await client.patch(f"/api/chats/{chat['id']}", json={"tags": [tag["id"]]})
    for body in ({}, {"target": "agent:fake"}):
        copy = await (await client.post(f"/api/chats/{chat['id']}/clone", json=body)).json()
        assert copy["tags"] == [tag["id"]]


def test_an_older_database_gains_tags(tmp_path):
    path = tmp_path / "chats.db"
    store = Store(path)
    chat = store.create_chat("model", "p/m")
    store.db.executescript("DROP TABLE chat_tags; DROP TABLE tags;")
    store.close()
    store = Store(path)
    tag = store.save_tag(None, name="A")
    store.set_chat_tags(chat["id"], [tag["id"]])
    assert store.chat_tags(chat["id"]) == [tag["id"]]


async def _project(client, **fields) -> dict:
    return await (await client.post("/api/projects", json={"name": "Site", **fields})).json()


async def test_a_new_chat_gets_the_tags_you_pick_or_those_of_its_project(settings_for, client_for):
    client = await client_for(settings_for())
    a, b = (await _tag(client, "A"))["id"], (await _tag(client, "B"))["id"]
    project = await _project(client, tags=[a])
    assert project["tags"] == [a]
    assert (await _chat(client, tags=[b, a, b]))["tags"] == [b, a]
    inside = await _chat(client, project_id=project["id"])
    assert inside["tags"] == [a] and await _tags_of(client, inside) == [a]
    assert (await _chat(client, project_id=project["id"], tags=[b]))["tags"] == [b]
    assert (await _chat(client, project_id=project["id"], tags=[]))["tags"] == []
    assert (await _chat(client, project_id=project["id"], temporary=True))["tags"] == []
    before = len(await (await client.get("/api/chats")).json())
    for wrong in ({"tags": ["none"]}, {"tags": None}, {"tags": [a], "temporary": True}):
        assert (await client.post("/api/chats", json={"target": "agent:fake", **wrong})).status == 422
    assert len(await (await client.get("/api/chats")).json()) == before


async def test_a_project_s_tags_only_go_to_its_new_chats(settings_for, client_for):
    client = await client_for(settings_for())
    a, b = (await _tag(client, "A"))["id"], (await _tag(client, "B"))["id"]
    project, outside = await _project(client), await _chat(client)
    assert project["tags"] == []
    url, inside = f"/api/projects/{project['id']}", await _chat(client, project_id=project["id"])
    changed = await client.patch(url, json={"tags": [b, a]})
    assert changed.status == 200 and (await changed.json())["tags"] == [b, a]
    await client.patch(f"/api/chats/{outside['id']}", json={"project_id": project["id"]})
    assert await _tags_of(client, inside) == await _tags_of(client, outside) == []
    assert (await client.patch(url, json={"name": "After", "tags": ["none"]})).status == 422
    assert (await client.post("/api/projects", json={"name": "New", "tags": "A"})).status == 422
    await client.patch(url, json={"instructions": "Be brief."})  # other changes leave them alone
    after, = await (await client.get("/api/projects")).json()
    assert after["name"] == "Site" and after["tags"] == [b, a]


async def test_deleting_a_tag_or_a_project_cleans_up_after_it(settings_for, client_for, tmp_path):
    client = await client_for(settings_for())
    a, b = (await _tag(client, "A"))["id"], (await _tag(client, "B"))["id"]
    project, other = await _project(client, tags=[a, b]), await _project(client, tags=[a, b])
    chat = await _chat(client, project_id=project["id"])
    await client.delete(f"/api/tags/{a}")
    await client.delete(f"/api/projects/{project['id']}")
    with sqlite3.connect(tmp_path / "data" / "chats.db") as db:
        assert db.execute("SELECT project_id, tag_id FROM project_tags").fetchall() == [(other["id"], b)]
    assert await _tags_of(client, chat) == [b]  # its chats keep theirs
