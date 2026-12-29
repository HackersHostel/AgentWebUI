"""The page in a real browser: what the other tests can't see, because the client has no build step to catch it.
Skipped without Playwright: `pip install -e '.[dev,browser]' && playwright install chromium`."""
from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from agentwebui.config import Agent
from agentwebui.server import create_app

from .conftest import FAKE_AGENT

playwright = pytest.importorskip("playwright.async_api")


async def test_the_sidebar_can_be_resized(page):
    async def width() -> int:
        return round(await page.evaluate("document.querySelector('.side').getBoundingClientRect().width"))

    async def drag(by: int):
        box = await page.locator(".side-grip").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + 300
        await page.mouse.move(x, y)
        await page.mouse.down()
        await page.mouse.move(x + by / 2, y)
        await page.mouse.move(x + by, y)
        await page.mouse.up()

    # With chats in the list: their links must not take over the drag.
    for n in range(12):
        await page.request.post(f"{page.url.split('#')[0]}api/chats", data={"target": "agent:echo", "title": f"A chat with a long title, number {n}"})
    await page.reload()
    await page.wait_for_selector(".side .row-wrap >> nth=11")
    assert await width() == 264
    await drag(100)
    await page.wait_for_function("document.querySelector('.side').offsetWidth === 364")
    await page.reload()
    await page.wait_for_function("document.querySelector('.side')?.offsetWidth === 364")
    await drag(-300)  # not narrower than its buttons need
    await page.wait_for_function("document.querySelector('.side').offsetWidth === 200")
    await page.focus(".side-grip")
    await page.keyboard.press("ArrowRight")
    await page.wait_for_function("document.querySelector('.side').offsetWidth === 216")
    await page.dblclick(".side-grip")
    await page.wait_for_function("document.querySelector('.side').offsetWidth === 264")


@pytest.fixture
async def page(settings_for, aiohttp_server, tmp_path):
    """The home page, open in Chromium, with an agent that echoes and one that never finishes. An error that nothing
    in the client caught fails the test."""
    agents = tuple(Agent(mode, mode.title(), ("env", f"FAKE_MODE={mode}", sys.executable, FAKE_AGENT), str(tmp_path))
                   for mode in ("echo", "slow"))
    server = await aiohttp_server(create_app(replace(settings_for(), agents=agents)))
    async with playwright.async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(10_000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(str(server.make_url("/")))
        await page.wait_for_selector("#composer")
        yield page
        await browser.close()
    assert errors == []


async def new_chat(page, agent: str) -> str:
    chat = await (await page.request.post(f"{page.url.split('#')[0]}api/chats", data={"target": f"agent:{agent}"})).json()
    return chat["id"]


async def show(page, chat: str) -> None:
    await page.evaluate("id => { location.hash = `#/c/${id}`; }", chat)


async def say(page, text: str) -> None:
    await page.fill("#composer", text)
    await page.press("#composer", "Enter")


async def test_a_reply_shows_and_is_there_after_switching_chats(page):
    first, second = await new_chat(page, "echo"), await new_chat(page, "echo")
    await show(page, first)
    await say(page, "one fish")
    await page.wait_for_selector(".msg-ai >> text=one fish")
    await show(page, second)
    await page.wait_for_selector(".msg-ai", state="detached")
    await say(page, "two fish")
    await page.wait_for_selector(".msg-ai >> text=two fish")
    await show(page, first)
    await page.wait_for_selector(".msg-ai >> text=one fish")


async def test_leaving_and_reopening_a_chat_that_is_still_running(page):
    done, running = await new_chat(page, "echo"), await new_chat(page, "slow")
    await show(page, done)
    await say(page, "one fish")
    await page.wait_for_selector(".msg-ai >> text=one fish")
    await show(page, running)
    await page.wait_for_selector(".msg-ai", state="detached")
    await say(page, "take your time")
    await page.wait_for_selector("[aria-label='Stop reply']")
    await show(page, done)
    await page.wait_for_selector(".msg-ai >> text=one fish")
    await show(page, running)
    await page.wait_for_selector("[aria-label='Stop reply']")
    await show(page, done)
    await page.wait_for_selector(".msg-ai >> text=one fish")
