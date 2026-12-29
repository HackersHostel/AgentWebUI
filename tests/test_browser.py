"""The page in a real browser: what the other tests can't see, because the client has no build step to catch it.
Skipped without Playwright: `pip install -e '.[dev,browser]' && playwright install chromium`."""
from __future__ import annotations

import asyncio
import sys
from dataclasses import replace

import pytest

from agentwebui.config import Agent
from agentwebui.server import create_app

from .conftest import FAKE_AGENT

playwright = pytest.importorskip("playwright.async_api")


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


async def hold_a_message(page, chat: str) -> None:
    """Send "one", queue "two" behind it, and stop the reply, so that "two" is held."""
    await show(page, chat)
    await page.wait_for_selector(".msg-ai", state="detached")
    await say(page, "one")
    await page.wait_for_selector(".msg-ai >> text=Working")
    await say(page, "two")
    await page.wait_for_selector("text=Sent when this reply ends")
    await page.click("[aria-label='Stop reply']")
    await page.wait_for_selector("text=Not sent, because the reply before it stopped")


async def test_a_held_message_is_not_shown_as_waiting(page):
    await hold_a_message(page, await new_chat(page, "slow"))
    await say(page, "three")
    await page.wait_for_selector("[aria-label='Stop reply']")
    assert await page.locator(".queue-head").all_inner_texts() == ["Not sent, because the reply before it stopped"]
    await say(page, "four")
    await page.wait_for_selector("text=Sent when this reply ends")
    assert await page.get_by_role("list", name="Not sent").locator(".queue-text").all_inner_texts() == ["two"]
    assert await page.get_by_role("list", name="Sent when").locator(".queue-text").all_inner_texts() == ["four"]


@pytest.mark.parametrize("button", ["Send", "Edit"])
async def test_a_held_message_stays_with_its_chat_when_you_switch(page, button):
    other, held = await new_chat(page, "echo"), await new_chat(page, "slow")
    await hold_a_message(page, held)
    taken = asyncio.Event()

    async def wait(route):  # the server's answer comes only after the other chat is open
        await taken.wait()
        await route.continue_()

    await page.route("**/queue/*", wait)
    await page.locator(".queue-item").get_by_role("button", name=button).click()
    await show(page, other)
    await page.wait_for_selector(".queue", state="detached")
    await page.wait_for_selector("#composer")
    async with page.expect_response("**/queue/*"):
        taken.set()
    if button == "Send":
        await page.wait_for_function("async id => (await (await fetch(`/api/chats/${id}`)).json()).running", arg=held)
    else:
        await page.wait_for_function("id => (sessionStorage.getItem(`awl.draft.${id}`) || '').includes('two')", arg=held)
    messages = (await (await page.request.get(f"{page.url.split('#')[0]}api/chats/{other}")).json())["messages"]
    assert messages == [] and await page.input_value("#composer") == ""
    await show(page, held)
    if button == "Send":
        await page.wait_for_selector(".bubble >> text=two")
    else:
        await page.wait_for_function("() => document.querySelector('#composer')?.value === 'two'")


async def test_a_waiting_message_can_be_sent_while_the_agent_works(page, monkeypatch):
    monkeypatch.setenv("FAKE_STEER", "1")
    await show(page, await new_chat(page, "slow"))
    await page.wait_for_selector(".chat-screen .ab")
    await say(page, "one")
    await page.wait_for_selector(".msg-ai >> text=Working")
    await say(page, "two")
    await page.click(".queue >> text=Send now")
    await page.wait_for_selector(".msg-ai >> text=Also: two")
    assert await page.locator(".msg-ai .msg-user .bubble").all_inner_texts() == ["two"]
    assert await page.locator(".queue").count() == 0


async def test_send_now_is_not_offered_when_the_agent_can_not_take_it(page):
    await show(page, await new_chat(page, "slow"))
    await page.wait_for_selector(".chat-screen .ab")
    await say(page, "one")
    await page.wait_for_selector(".msg-ai >> text=Working")
    await say(page, "two")
    await page.wait_for_selector("text=Sent when this reply ends")
    assert await page.locator("text=Send now").count() == 0


async def test_a_waiting_message_can_replace_the_reply(page):
    await show(page, await new_chat(page, "slow"))
    await page.wait_for_selector(".chat-screen .ab")
    await say(page, "one")
    await page.wait_for_selector(".msg-ai >> text=Working")
    await say(page, "two")
    await page.click(".queue >> text=Interrupt")
    await page.wait_for_selector(".msg-user >> text=two")
    await page.wait_for_selector(".queue", state="detached")
    await page.wait_for_selector("[aria-label='Stop reply']")


async def test_a_side_question_shows_above_the_message_box(page, monkeypatch):
    monkeypatch.setenv("FAKE_FORK", "1")
    await show(page, await new_chat(page, "slow"))
    await page.wait_for_selector(".chat-screen .ab")
    await say(page, "one")
    await page.wait_for_selector(".msg-ai >> text=Working")
    await say(page, "/btw how far are you?")
    await page.wait_for_selector(".aside >> text=Aside: how far are you?")
    assert await page.locator(".msg-user").count() == 1
    await page.click("[aria-label='Close side question']")
    await page.wait_for_selector(".aside", state="detached")
