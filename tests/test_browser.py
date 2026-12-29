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


@pytest.fixture
async def page(settings_for, aiohttp_server, tmp_path):
    """The home page, open in Chromium, with an agent that echoes, one that never finishes and one that asks. An
    error that nothing in the client caught fails the test."""
    agents = tuple(Agent(mode, mode.title(), ("env", f"FAKE_MODE={mode}", sys.executable, FAKE_AGENT), str(tmp_path))
                   for mode in ("echo", "slow", "full"))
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


ICON = "document.querySelector('link[rel=icon]').getAttribute('href')"


async def test_the_tab_icon_shows_that_a_chat_waits_for_you(page):
    plain = await page.evaluate(ICON)
    asking, other = await new_chat(page, "full"), await new_chat(page, "echo")
    # A question: "?"
    await show(page, other)
    await page.wait_for_selector(".chat-screen .ab")
    await page.fill("#composer", PICK)
    await page.press("#composer", "Enter")
    await page.wait_for_function(f"{ICON}.startsWith('data:image/png')", polling=100)
    question = await page.evaluate(ICON)
    # An approval goes first: "!"
    await show(page, asking)
    await page.wait_for_selector(".chat-screen .ab")
    await page.fill("#composer", "write it")
    # It comes while the tab is in the background, where the page gets no animation frames.
    await page.evaluate("() => { window.frames_ = window.requestAnimationFrame; window.requestAnimationFrame = () => 0; }")
    await page.press("#composer", "Enter")
    await page.wait_for_function(f"![{plain!r}, {question!r}].includes({ICON})", polling=100)
    await page.evaluate("() => { window.requestAnimationFrame = window.frames_; }")
    assert (await page.evaluate(ICON)).startswith("data:image/png")
    await page.click(".perm button:has-text('Allow once')")
    await page.wait_for_function(f"{ICON} === {question!r}", polling=100)
    # Answering the question clears it.
    await show(page, other)
    await page.wait_for_selector(".chat-screen .ab")
    await page.wait_for_selector("[aria-label='Stop reply']", state="detached")
    await page.fill("#composer", "A")
    await page.press("#composer", "Enter")
    await page.wait_for_function(f"{ICON} === {plain!r}", polling=100)


async def new_chat(page, agent: str) -> str:
    chat = await (await page.request.post(f"{page.url.split('#')[0]}api/chats", data={"target": f"agent:{agent}"})).json()
    return chat["id"]


PICK = 'Which one?\n```choices\n{"question": "Which one?", "options": ["A", "B"]}\n```'


async def test_a_question_in_another_chat_pops_up_as_a_question(page):
    chat, other = await new_chat(page, "echo"), await new_chat(page, "echo")
    await show(page, chat)
    await page.wait_for_selector(".chat-screen .ab")
    await page.fill("#composer", PICK)
    # Send and leave at once, before the reply ends.
    await page.evaluate("""id => {
        document.querySelector('#composer').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
        location.hash = `#/c/${id}`;
    }""", other)
    await page.wait_for_selector(".toast:has(.flag.question) >> text=asked you a question")
    await page.click(".toast >> text=Open")
    await page.wait_for_selector(".ask >> text=Which one?")


async def test_a_question_is_flagged_until_you_answer_or_clear_it(page):
    chat, other = await new_chat(page, "echo"), await new_chat(page, "echo")
    await show(page, chat)
    await page.wait_for_selector(".chat-screen .ab")  # the chat has loaded
    await say(page, PICK)
    await page.wait_for_selector(".flag.question")
    await show(page, other)
    await page.wait_for_selector(".ask", state="detached")
    assert await page.locator(".flag.question").count() == 1  # looking at it is not an answer
    await show(page, chat)
    await page.click(".ask >> text=A")
    await page.wait_for_selector(".flag.question", state="detached")
    await page.wait_for_selector(".msg-ai >> text=You said: A")
    await page.wait_for_selector("[aria-label='Stop reply']", state="detached")  # until then, Enter doesn't send
    await say(page, PICK)
    await page.wait_for_selector(".flag.question")
    await page.hover(".row-wrap:has(.flag)")
    await page.click(".row-wrap:has(.flag) [aria-label^='Actions for']")
    await page.click("text=Clear question")
    await page.wait_for_selector(".flag.question", state="detached")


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
