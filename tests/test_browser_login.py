"""In a real browser: a login in front of the server, such as a proxy with single sign-on, ends while the page is open."""
from __future__ import annotations

import pytest

from .test_browser import new_chat, page, say, show  # noqa: F401  (page is a fixture)


@pytest.fixture
async def proxy(page):  # noqa: F811
    """Answers the page's requests like a proxy once `ended` is set. Loading the page renews the login."""
    state = {"ended": "", "loads": 0}

    async def answer(route):
        if route.request.resource_type == "document":
            state["loads"] += 1
            state["ended"] = ""
            await route.continue_()
        elif not state["ended"] or "/api/" not in route.request.url:
            await route.continue_()
        elif state["ended"] == "401":
            await route.fulfill(status=401, json={})
        else:
            await route.fulfill(status=302, headers={"Location": "https://login.invalid/"})

    await page.route("**/*", answer)
    return state


@pytest.mark.parametrize("how", ["401", "redirect"])
async def test_the_page_renews_an_ended_login_and_keeps_your_place(page, proxy, how):  # noqa: F811
    first, second = await new_chat(page, "echo"), await new_chat(page, "echo")
    await show(page, second)
    await say(page, "two fish")
    await page.wait_for_selector(".msg-ai >> text=two fish")
    await show(page, first)
    await page.wait_for_selector(".msg-ai", state="detached")
    await page.fill("#composer", "not sent yet")
    proxy["ended"] = how
    await show(page, second)
    await page.wait_for_selector(".msg-ai >> text=two fish")
    assert proxy["loads"] == 1 and await page.locator(".signin").count() == 0
    await show(page, first)
    await page.wait_for_function("document.querySelector('#composer')?.value === 'not sent yet'")


async def test_it_asks_first_when_something_would_be_lost_or_it_just_tried(page, proxy):  # noqa: F811
    chat = await new_chat(page, "echo")
    await page.fill("#composer", "a new idea")  # on the home page, so in no chat yet
    proxy["ended"] = "401"
    await page.evaluate("window.dispatchEvent(new Event('online'))")  # looks at the chats
    await page.wait_for_selector(".login-ended >> text=isn’t kept")
    assert proxy["loads"] == 0
    await page.click("text=Sign in again")
    await page.wait_for_selector(".login-ended", state="detached")
    await page.wait_for_selector("#composer")
    assert proxy["loads"] == 1
    proxy["ended"] = "401"
    await page.evaluate("id => { location.hash = `#/c/${id}`; }", chat)  # not show(): the chat can't load now
    await page.wait_for_selector(".login-ended")
    await page.wait_for_timeout(300)
    assert proxy["loads"] == 1  # not again within a minute
