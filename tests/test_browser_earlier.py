"""Older messages in a real browser: they load as you scroll up, or all at once. Skipped without Playwright."""
from __future__ import annotations

import json
import sys
from dataclasses import replace

import pytest

from agentwebui.config import Agent
from agentwebui.server import STORE, create_app

from .conftest import FAKE_AGENT
from .test_browser import playwright, say, show

COUNT = "document.querySelectorAll('.msg-user').length"


@pytest.fixture
async def long_chat(settings_for, aiohttp_server, tmp_path):
    agent = Agent("echo", "Echo", ("env", "FAKE_MODE=echo", sys.executable, FAKE_AGENT), str(tmp_path))
    app = create_app(replace(settings_for(), agents=(agent,)))
    store = app[STORE]
    chat = store.create_chat("agent", "echo", str(tmp_path))["id"]
    for n in range(100):
        store.add_message(chat, "user", f"question {n}")
        store.add_message(chat, "assistant", f"answer {n}", [{"type": "text", "text": f"answer {n}\n\n" + "more text\n\n" * 8}])
    server = await aiohttp_server(app)
    async with playwright.async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(15_000)
        await page.goto(str(server.make_url("/")))
        await page.wait_for_selector("#composer")
        yield page, chat
        await browser.close()


async def test_older_messages_load_as_you_scroll_up(long_chat):
    page, chat = long_chat
    await show(page, chat)
    await page.wait_for_selector(".earlier >> text=150 older messages")
    await page.wait_for_function(f"{COUNT} === 25")
    await page.wait_for_timeout(500)
    assert await page.evaluate(COUNT) == 25  # nothing more until you scroll
    # Near the top, the next ones come, and what you were reading stays where it was.
    at = await page.evaluate("""() => {
      const box = document.querySelector('.messages'); box.scrollTop = 300;
      window.mark = [...document.querySelectorAll('.msg-user')].find((m) => m.getBoundingClientRect().top > 100);
      return mark.getBoundingClientRect().top; }""")
    await page.wait_for_selector(".earlier >> text=100 older messages")
    await page.wait_for_function(f"{COUNT} === 50")
    assert abs(await page.evaluate("mark.getBoundingClientRect().top") - at) < 3
    # A new reply doesn't drop them.
    await say(page, "one fish")
    await page.wait_for_selector(".msg-ai >> text=one fish")
    await page.wait_for_selector("[aria-label='Stop reply']", state="detached")
    assert await page.evaluate(COUNT) == 51
    # Everything at once, also without moving the page.
    at = await page.evaluate("""() => { window.mark = [...document.querySelectorAll('.msg-user')].pop(); return mark.getBoundingClientRect().top; }""")
    await page.evaluate("document.querySelector('.earlier button').click()")
    await page.wait_for_function(f"{COUNT} === 101")
    await page.wait_for_selector(".earlier", state="detached")
    assert abs(await page.evaluate("mark.getBoundingClientRect().top") - at) < 3
    questions = await page.locator(".msg-user .bubble").all_inner_texts()
    assert questions == [*(f"question {n}" for n in range(100)), "one fish"]


async def test_the_limit_can_be_turned_off(long_chat):
    page, chat = long_chat
    await page.evaluate("localStorage.setItem('awl.chat', JSON.stringify({ openWith: 0 }))")
    await page.reload()
    await page.wait_for_selector("#composer")
    await show(page, chat)
    await page.wait_for_function(f"{COUNT} === 100")
    assert await page.locator(".earlier").count() == 0


async def test_an_error_waits_for_you_and_an_export_has_everything(long_chat):
    page, chat = long_chat
    await page.route("**/messages?before=*", lambda route: route.abort())
    await show(page, chat)
    await page.wait_for_function(f"{COUNT} === 25")
    await page.evaluate("document.querySelector('.messages').scrollTop = 0")
    await page.wait_for_selector(".earlier >> text=Couldn’t load older messages")
    await page.unroute("**/messages?before=*")
    await page.click("button >> text=Export")
    async with page.expect_download() as download:
        await page.click("text=JSON")
    exported = json.loads(open(await (await download.value).path()).read())
    assert len(exported["messages"]) == 200
    await page.click(".earlier >> text=Load all")
    await page.wait_for_function(f"{COUNT} === 100")
