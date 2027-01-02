"""The page in a real browser: what the other tests can't see, because the client has no build step to catch it.
Skipped without Playwright: `pip install -e '.[dev,browser]' && playwright install chromium`."""
from __future__ import annotations

import asyncio
import sys
from dataclasses import replace

import aiohttp
import pytest
from aiohttp import web

from agentwebui.acp import AgentError, AgentProcess
from agentwebui.config import Agent
from agentwebui.server import STORE, create_app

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
    """The home page, open in Chromium, with an agent that echoes, one that never finishes and one that asks. An
    error that nothing in the client caught fails the test."""
    agents = tuple(Agent(mode, mode.title(), ("env", f"FAKE_MODE={mode}", sys.executable, FAKE_AGENT), str(tmp_path), suggestions=True)
                   for mode in ("echo", "slow", "full"))
    agents += (Agent("options", "Options", ("env", "FAKE_MODE=echo", "FAKE_CONFIG=options", sys.executable, FAKE_AGENT),
                     str(tmp_path)),)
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


async def test_a_proxy_can_serve_the_page_under_a_path(settings_for, aiohttp_server, tmp_path):
    logo = tmp_path / "logo.svg"
    logo.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>')
    agent = Agent("echo", "Echo", ("env", "FAKE_MODE=echo", sys.executable, FAKE_AGENT), str(tmp_path), logo=str(logo))
    server = await aiohttp_server(create_app(replace(settings_for(), agents=(agent,), brand_logo=str(logo))))
    outside: list[str] = []
    refused: set[str] = set()

    async def forward(request):
        if not request.path.startswith("/agents/"):
            outside.append(request.path)
            return web.Response(status=404)
        if request.path in refused:
            return web.Response(status=401)
        async with aiohttp.ClientSession(auto_decompress=False) as http, http.request(
                request.method, server.make_url(request.path_qs.removeprefix("/agents")), data=await request.read(),
                headers={k: v for k, v in request.headers.items() if k != "Accept-Encoding"}) as answer:
            response = web.StreamResponse(status=answer.status, headers={
                k: v for k, v in answer.headers.items() if k not in ("Transfer-Encoding", "Content-Length")})
            await response.prepare(request)
            async for piece in answer.content.iter_any():
                await response.write(piece)
            return response

    proxy = web.Application()
    proxy.router.add_route("*", "/{path:.*}", forward)
    async with playwright.async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(10_000)
        await page.goto(str((await aiohttp_server(proxy)).make_url("/agents/")))
        await page.wait_for_selector("#composer")
        await show(page, await new_chat(page, "echo"))
        await say(page, "hello")
        await page.wait_for_selector(".msg-ai >> text=You said: hello")
        await page.wait_for_function("[...document.images].length && [...document.images].every(i => i.complete && i.naturalWidth)")
        refused.add("/agents/api/chats")
        async with page.expect_response("**/api/session"):  # the page asks whether the proxy's login has ended
            await page.evaluate("window.dispatchEvent(new Event('online'))")
        await browser.close()
    assert outside == []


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


async def test_a_reply_is_unread_until_you_look_at_it(page):
    seen, missed = await new_chat(page, "echo"), await new_chat(page, "echo")
    await show(page, seen)
    await page.wait_for_selector(".composer:not(.big)")
    await say(page, "one fish")
    await page.wait_for_selector(".msg-ai >> text=one fish")
    await page.request.post(f"{page.url.split('#')[0]}api/chats/{missed}/messages", data={"text": "two fish"})
    await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # back in the tab
    await page.wait_for_selector(".nav .unread >> text=two fish")
    assert await page.locator(".nav .unread").count() == 1
    await show(page, missed)
    await page.wait_for_selector(".nav .unread", state="detached")
    await page.reload()
    await page.wait_for_selector(".row-wrap >> text=two fish")
    assert await page.locator(".nav .unread").count() == 0


async def show(page, chat: str) -> None:
    async with page.expect_response(lambda response: response.url.split("?")[0].endswith(f"/api/chats/{chat}")):
        await page.evaluate("id => { location.hash = `#/c/${id}`; }", chat)
    await page.wait_for_selector(".chat-screen .skeleton", state="detached")  # until then, Enter doesn't send
    await page.wait_for_selector(".chat-screen .ab")


async def test_a_failed_reply_is_announced_as_failed(page, monkeypatch):
    async def fail(*_):
        raise AgentError("out of order")
    monkeypatch.setattr(AgentProcess, "prompt", fail)
    chat, other = await new_chat(page, "echo"), await new_chat(page, "echo")
    await show(page, chat)
    await page.wait_for_selector(".chat-screen .ab")
    await say(page, "hello")
    await page.wait_for_selector("[aria-live] >> text=The reply failed.", state="attached")
    await page.fill("#composer", "hello again")
    # Send and leave at once, before the reply ends.
    await page.evaluate("""id => {
        document.querySelector('#composer').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
        location.hash = `#/c/${id}`;
    }""", other)
    await page.wait_for_selector(".toast >> text=The reply in")


async def test_a_suggested_message_fills_the_box_but_is_not_sent(page, monkeypatch):
    monkeypatch.setenv("FAKE_SUGGEST", "run the tests")  # the agent starts with the first message
    await show(page, await new_chat(page, "echo"))
    await page.wait_for_selector(".composer:not(.big)")
    await say(page, "one fish")
    for take in (lambda: page.press("#composer", "Tab"), lambda: page.click("text=Use suggestion")):
        await page.wait_for_selector("#composer[placeholder='run the tests']")
        await take()
        await page.wait_for_selector("text=Use suggestion", state="detached")
        assert await page.input_value("#composer") == "run the tests"
        await page.fill("#composer", "")
    assert await page.locator(".msg-ai").count() == 1
    await say(page, "two fish")
    await page.wait_for_selector(".msg-ai >> text=two fish")
    await page.wait_for_selector("#composer[placeholder='run the tests']")


async def say(page, text: str) -> None:
    await page.fill("#composer", text)
    await page.press("#composer", "Enter")


async def test_continuing_a_chat_with_another_agent(page):
    chat = await new_chat(page, "echo")
    await show(page, chat)
    await say(page, "one fish")
    await page.wait_for_selector(".msg-ai >> text=one fish")
    await page.reload()
    await page.hover(".row-wrap")
    await page.click("[aria-label^='Actions for']")
    await page.click("text=Continue with another agent")
    await page.click(".picker .row >> text=Slow")
    await page.wait_for_selector("text=Continue with Slow?")
    await page.click(".dlg >> text='Continue'")
    await page.wait_for_selector("text=From an earlier chat. Slow gets it")
    await page.wait_for_selector(".msg-ai >> text=one fish")
    assert await page.locator(".agent-head").all_inner_texts() == ["Echo\nfrom an earlier chat"]
    assert chat not in page.url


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


async def test_opening_a_file_from_a_reply(page):
    await show(page, await new_chat(page, "echo"))
    await say(page, 'Here:\n\n```file name="notes.md"\n# Title\n\n- one\n```\n\n'
                    '```file name="page.html"\n<h1 id="made">Hi</h1>\n```')
    await page.wait_for_selector(".msg-actions")  # the finished reply replaces the one being written
    await page.click(".msg-ai .filecard:has-text('notes.md') >> text=Open")
    await page.wait_for_selector("[aria-label='notes.md'] h2 >> text=Title")
    await page.click(".dlg [aria-label='Close']")
    await page.wait_for_selector(".dlg", state="detached")
    await page.click(".msg-ai .filecard:has-text('page.html') >> text=Open")
    await page.wait_for_selector("[aria-label='page.html'] pre >> text=<h1 id=\"made\">Hi</h1>")
    assert await page.query_selector("#made") is None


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


async def test_a_new_chat_runs_with_the_model_its_bar_shows(page):
    await show(page, await new_chat(page, "options"))
    await say(page, "change model")  # to Sonnet, in this chat and not as this browser's choice for new ones
    await page.wait_for_selector(".msg-ai >> text=change model")
    await page.reload()  # the page learns an agent's last choice when it loads
    await page.wait_for_selector("#composer")
    await page.keyboard.press("Control+k")
    await page.fill("#cq", "New chat with Options")
    await page.keyboard.press("Enter")
    await page.wait_for_selector(".home >> text=Sonnet")
    await say(page, "which one")
    await page.wait_for_selector(".msg-ai >> text=which one [sonnet]")


async def test_a_question_can_be_answered_when_files_are_listed_after_it(settings_for, aiohttp_server, tmp_path):
    agent = Agent("echo", "Echo", ("env", "FAKE_MODE=echo", sys.executable, FAKE_AGENT), str(tmp_path))
    app = create_app(replace(settings_for(), agents=(agent,)))
    store = app[STORE]
    ids = []
    for after in ([{"type": "outputs", "id": "outputs", "paths": ["notes.md"]}],
                  [{"type": "user", "id": "u", "text": "A", "files": []}, {"type": "text", "text": "Thanks."}]):
        ids.append(store.create_chat("agent", "echo", str(tmp_path))["id"])
        store.add_message(ids[-1], "user", "hi")
        store.add_message(ids[-1], "assistant", PICK, [{"type": "text", "text": PICK}, *after])
    server = await aiohttp_server(app)
    async with playwright.async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(10_000)
        await page.goto(str(server.make_url(f"/#/c/{ids[1]}")))  # answered while the agent worked
        await page.wait_for_selector(".msg-ai >> text=Thanks.")
        assert await page.locator(".ask").count() == 0
        await show(page, ids[0])
        await page.click(".ask-opt >> text=B")
        await page.wait_for_selector(".msg-ai >> text=You said: B")
        assert await page.locator(".ask").count() == 0
        await browser.close()
