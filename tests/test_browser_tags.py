"""Tags in the page: the list in a chat's menu, the marks in the sidebar and the page that changes the tags."""
from __future__ import annotations

from .test_browser import new_chat, page, playwright, show  # noqa: F401 (page is a fixture)

ITEM = "[role=menuitemcheckbox]"


async def _api(page, path: str, **body) -> dict:
    return await (await page.request.post(f"{page.url.split('#')[0]}api/{path}", data=body)).json()


async def _chats(page) -> dict[str, list[str]]:
    base = f"{page.url.split('#')[0]}api/"
    names = {t["id"]: t["name"] for t in await (await page.request.get(base + "tags")).json()}
    return {c["id"]: sorted(names[t] for t in c["tags"]) for c in await (await page.request.get(base + "chats")).json()}


async def _saved(page, chat: str, tags: list[str]) -> None:
    for _ in range(100):
        if (await _chats(page))[chat] == tags:
            return
        await page.wait_for_timeout(50)
    raise AssertionError((await _chats(page))[chat])


async def test_right_click_a_chat_to_create_pick_and_remove_tags(page):
    chat = await new_chat(page, "echo")
    await _api(page, "tags", name="Work")
    await page.reload()
    await page.click(".side .row-wrap a", button="right", position={"x": 60, "y": 10})
    box = await page.locator(".menu").bounding_box()
    row = await page.locator(".side .row-wrap a").bounding_box()
    assert abs(box["x"] - row["x"] - 60) < 3 and box["y"] > row["y"]  # where you clicked
    await page.click(".menu >> text=Tags")
    await page.wait_for_function("document.activeElement.id === 'tag-find'")
    await page.click(f"{ITEM} >> text=Work")
    await page.fill("#tag-find", "Urgent")
    await page.click("text=Create “Urgent”")
    await page.wait_for_selector(f"{ITEM}[aria-checked=true] >> text=Urgent")  # it stays open
    await _saved(page, chat, ["Urgent", "Work"])
    assert await page.locator(".side .row-wrap .tag-mark").count() >= 2
    await page.click("text=Remove all tags")
    await page.wait_for_selector(".menu", state="detached")
    await _saved(page, chat, [])
    await page.click(".toast >> text=Undo")
    await _saved(page, chat, ["Urgent", "Work"])
    await show(page, chat)
    await page.wait_for_selector(".chat-header .tag >> text=Urgent")


async def test_the_tag_list_works_with_the_keyboard(page):
    chat = await new_chat(page, "echo")
    for name in ("Home", "Work"):
        await _api(page, "tags", name=name)
    await page.reload()
    await page.focus(".side .row-more")
    await page.keyboard.press("Enter")
    await page.wait_for_function("document.activeElement.textContent === 'Rename'")
    for _ in range(3):
        await page.keyboard.press("ArrowDown")
    await page.keyboard.press("ArrowRight")
    await page.wait_for_function("document.activeElement.id === 'tag-find'")
    await page.keyboard.type("wo")
    await page.keyboard.press("Enter")  # the first match
    await _saved(page, chat, ["Work"])
    await page.keyboard.press("ArrowDown")
    await page.wait_for_function("document.activeElement.textContent === 'Home'")
    await page.keyboard.press("Space")
    await _saved(page, chat, ["Home", "Work"])
    await page.keyboard.press("Escape")  # closes the list, then the menu
    await page.wait_for_function("document.querySelectorAll('.menu').length === 1 && document.activeElement.textContent.startsWith('Tags')")
    await page.keyboard.press("Escape")
    await page.wait_for_selector(".menu", state="detached")


async def test_the_tag_list_opens_and_closes_as_the_pointer_rests(page):
    await new_chat(page, "echo")
    await page.reload()
    await page.hover(".side .row-wrap")
    await page.click(".side .row-more")
    await page.hover(".menu >> text=Tags")
    await page.wait_for_selector(".menu .menu")
    await page.hover("#tag-find")
    await page.wait_for_timeout(400)
    assert await page.locator(".menu .menu").count() == 1
    await page.hover(".menu >> text=Rename")
    await page.wait_for_selector(".menu .menu", state="detached")


async def test_on_a_phone_the_tag_list_takes_the_place_of_the_menu(page):
    chat = await new_chat(page, "echo")
    await _api(page, "tags", name="Work")
    await page.set_viewport_size({"width": 390, "height": 700})
    await page.reload()
    await page.click("[aria-label='Open menu']")
    await page.click(".side.drawer .row-more", force=True)
    await page.click(".menu >> text=Tags")
    await page.wait_for_selector(".menu >> text=Rename", state="detached")
    await page.click(f"{ITEM} >> text=Work")
    await _saved(page, chat, ["Work"])
    await page.click(".tag-back")
    await page.wait_for_selector(".menu >> text=Rename")


async def test_tags_are_changed_in_settings(page):
    chat = await new_chat(page, "echo")
    await page.click(".account")
    await page.click(".menu >> text=Tags")
    await page.fill("#tag-new", "Work")
    await page.click("[aria-label^='Color: ']")
    await page.click("[role=menuitemradio] >> text=Pink")
    await page.click("text=Add tag")
    await page.wait_for_selector(".tag-row >> text=Work")
    tag, = await (await page.request.get(f"{page.url.split('#')[0]}api/tags")).json()
    assert tag["color"] == "pink"
    await page.request.patch(f"{page.url.split('#')[0]}api/chats/{chat}", data={"tags": [tag["id"]]})
    await page.click("[aria-label='Edit Work']")
    await page.fill("#tag-name", "Job")
    await page.click(".tag-colors [aria-label=Teal]")
    await page.keyboard.press("Tab")
    await page.click("text=Save")
    await page.wait_for_selector(".tag-row .tag >> text=Job")
    await _saved(page, chat, ["Job"])
    await page.reload()
    await page.wait_for_selector(".tag-row >> text=1 chat")
    await page.click("[aria-label='Delete Job']")
    await page.wait_for_selector("text=1 chat will lose it")
    await page.click(".dlg >> text=Delete tag >> nth=-1")
    await page.wait_for_selector("text=No tags yet")
    await _saved(page, chat, [])


async def test_menus_open_at_their_button_at_every_text_size(page):
    await new_chat(page, "echo")
    await page.set_viewport_size({"width": 1100, "height": 900})
    for size in ("s", "xl"):
        await page.evaluate("size => localStorage.setItem('awl.appearance', JSON.stringify({ size }))", size)
        await page.reload()
        await page.hover(".side .row-wrap")
        await page.click(".side .row-more")
        await page.wait_for_timeout(200)  # it grows into place
        menu, button = await page.locator(".menu").bounding_box(), await page.locator(".side .row-more").bounding_box()
        assert abs(menu["x"] - button["x"]) < 2 and 0 < menu["y"] - button["y"] - button["height"] < 10
        await page.click(".menu >> text=Tags")
        await page.wait_for_timeout(200)
        tags = await page.locator(".menu .menu").bounding_box()
        assert 0 <= tags["x"] - menu["x"] - menu["width"] < 5 and tags["y"] + tags["height"] <= 900


async def _start(page, text: str = "echo") -> str:
    await page.fill("#composer", text)
    await page.keyboard.press("Enter")
    await page.wait_for_function("location.hash.startsWith('#/c/')")
    return (await page.evaluate("location.hash")).removeprefix("#/c/")


async def test_pick_tags_for_a_new_chat(page):
    await _api(page, "tags", name="Work")
    await page.reload()
    await page.click(".composer >> [aria-label=Tags]")
    await page.wait_for_function("document.activeElement.id === 'tag-find'")
    await page.click(f"{ITEM} >> text=Work")
    await page.fill("#tag-find", "Urgent")
    await page.keyboard.press("Enter")
    await page.wait_for_selector("[aria-label='Tags: Urgent, Work']")
    await page.keyboard.press("Escape")
    await page.click("text=Temporary chat")  # those have no tags
    await page.wait_for_selector("[aria-label^=Tags]", state="detached")
    await page.click("text=Temporary chat >> nth=0")
    await page.wait_for_selector("[aria-label='Tags: Urgent, Work']")
    await _saved(page, await _start(page), ["Urgent", "Work"])
    await page.click("text=New chat >> nth=0")
    await page.wait_for_selector(".composer >> [aria-label=Tags]")  # only for that one


async def test_a_new_chat_starts_with_the_tags_of_its_project(page):
    tags = {name: (await _api(page, "tags", name=name))["id"] for name in ("Mine", "Site", "Garden")}
    await _api(page, "projects", name="Website", tags=[tags["Site"]])
    await _api(page, "projects", name="Plants", tags=[tags["Garden"]])
    await page.reload()

    async def put_in(project: str) -> None:
        await page.click(".composer .chip >> nth=0")
        await page.click(f"[role=menuitemradio] >> text={project}")

    await put_in("Website")
    await page.wait_for_selector("[aria-label='Tags: Site']")
    await page.click("[aria-label='Tags: Site']")
    await page.click(f"{ITEM} >> text=Mine")
    await page.keyboard.press("Escape")
    await put_in("Plants")  # your own pick stays, the project's tags change along
    await page.wait_for_selector("[aria-label='Tags: Garden, Mine']")
    await _saved(page, await _start(page), ["Garden", "Mine"])
    await page.click("text=New chat >> nth=0")
    await put_in("Website")
    await _saved(page, await _start(page), ["Site"])


async def test_a_project_s_tags_are_set_in_its_dialog(page):
    await _api(page, "tags", name="Site")
    await page.reload()
    await page.click(".composer .chip >> nth=0")
    await page.click("text=New project…")
    await page.fill("#pj-name", "Website")
    await page.evaluate("document.querySelector('#tag-field').click()")  # at once, while the dialog still moves
    await page.wait_for_function("""() => { const at = (q) => document.querySelector(q).getBoundingClientRect();
        return document.querySelector('.menu') && Math.abs(at('.menu').left - at('#tag-field').left) < 2; }""")
    await page.click(f"{ITEM} >> text=Site")
    await page.fill("#tag-find", "Later")
    await page.keyboard.press("Enter")
    await page.wait_for_selector(".dlg .tag >> text=Later")
    await page.keyboard.press("Escape")  # closes the list, not the dialog
    await page.wait_for_function("document.activeElement.id === 'tag-field'")
    await page.click("text=Create project")
    await page.wait_for_selector("[aria-label='Tags: Later, Site']")  # the new chat is in it
    assert await page.locator(".side .row-wrap .tag-mark").count() == 2
    await page.evaluate("location.hash = '#/settings/tags'")
    await page.wait_for_selector(".tag-row >> text=1 project >> nth=0")
    await page.click("[aria-label='Delete Later']")
    await page.wait_for_selector("text=1 project will lose it")
    await page.click(".dlg >> text=Delete tag >> nth=-1")
    await page.click("text=Back to chats")
    await page.wait_for_selector("[aria-label='Tags: Site']")
    assert await page.locator(".side .row-wrap .tag-mark").count() == 1


async def _shown(page) -> list[str]:
    return sorted(await page.locator(".side .row-wrap a .t").all_inner_texts())


async def _waits_for(page, titles: list[str]) -> None:
    for _ in range(100):
        if await _shown(page) == titles:
            return
        await page.wait_for_timeout(50)
    raise AssertionError(await _shown(page))


async def test_the_sidebar_filters_by_tags(page):
    assert await page.locator(".side .nav >> text=Tags").count() == 0  # nothing to filter by yet
    tags = {name: (await _api(page, "tags", name=name))["id"] for name in ("Work", "Urgent", "Unused")}
    project = (await _api(page, "projects", name="Website"))["id"]
    for title, names, fields in (("Both", ("Work", "Urgent"), {"project_id": project}), ("One", ("Work",), {}), ("None", (), {}),
                                 ("Old", ("Work",), {"archived": True})):
        chat = await _api(page, "chats", target="agent:echo", title=title, tags=[tags[n] for n in names])
        await page.request.patch(f"{page.url.split('#')[0]}api/chats/{chat['id']}", data=fields)
    await page.reload()
    await _waits_for(page, ["None", "One"])
    await page.click(".side .nav >> text=Tags")
    assert await page.locator(f"{ITEM} >> text=Unused").is_disabled()
    await page.click(f"{ITEM} >> text=Work")
    await _waits_for(page, ["Both", "One"])  # also the one inside a project, which has no list of its own now
    assert await page.locator(".side >> text=Website").count() == 0
    assert await page.locator(f"{ITEM}:has-text('Urgent') .k").inner_text() == "1"
    await page.click(f"{ITEM} >> text=Urgent")
    await _waits_for(page, ["Both"])
    await page.keyboard.press("Escape")
    await page.click("[aria-label='Stop filtering by Urgent']")
    await page.click(".side >> text=Archived")
    await _waits_for(page, ["Old"])
    await page.click(".side >> text=Done")
    await page.click("[aria-label='Stop filtering by Work']")
    await _waits_for(page, ["None", "One"])
    await page.click(".side .nav >> text=Tags")
    await page.click(f"{ITEM} >> text=Work")
    await page.reload()  # clears it
    await _waits_for(page, ["None", "One"])


async def test_a_new_chat_gets_the_tags_of_the_filter(page):
    await _api(page, "chats", target="agent:echo", title="Old", tags=[(await _api(page, "tags", name="Work"))["id"]])
    await page.reload()
    await page.click(".side .nav >> text=Tags")
    await page.click(f"{ITEM} >> text=Work")
    await page.keyboard.press("Escape")
    await page.click("text=New chat >> nth=0")
    await page.wait_for_selector("[aria-label='Tags: Work']")
    chat = await _start(page)
    await _saved(page, chat, ["Work"])
    assert len(await _shown(page)) == 2
    await page.request.delete(f"{page.url.split('#')[0]}api/tags/{(await _tag_ids(page))['Work']}")
    await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    await page.wait_for_selector(".tag-filter", state="detached")  # a deleted tag filters nothing
    assert len(await _shown(page)) == 2


async def _tag_ids(page) -> dict[str, str]:
    return {t["name"]: t["id"] for t in await (await page.request.get(f"{page.url.split('#')[0]}api/tags")).json()}


async def test_a_chat_that_waits_for_you_shows_whatever_the_filter(page):
    asking = await new_chat(page, "full")
    await _api(page, "chats", target="agent:echo", title="Tagged", tags=[(await _api(page, "tags", name="Work"))["id"]])
    await page.reload()
    await show(page, asking)
    await page.click(".side .nav >> text=Tags")
    await page.click(f"{ITEM} >> text=Work")
    await page.keyboard.press("Escape")
    await _waits_for(page, ["Tagged"])
    await page.fill("#composer", "write it")
    await page.press("#composer", "Enter")
    await page.wait_for_selector(".side .row-wrap .flag.wait")
    await page.click(".perm button:has-text('Allow once')")
    await _waits_for(page, ["Tagged"])
