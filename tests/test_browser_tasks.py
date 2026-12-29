"""Background tasks in a real browser. Skipped without Playwright, like test_browser.py."""
import sys
from dataclasses import replace

from agentwebui.config import Agent
from agentwebui.server import create_app

from .conftest import FAKE_AGENT
from .test_browser import new_chat, playwright, say, show


async def test_a_background_task_and_what_the_agent_says_when_it_ends(settings_for, aiohttp_server, tmp_path):
    agents = tuple(Agent(task, task.title(), ("env", "FAKE_MODE=tasks", f"FAKE_TASK={task}", "FAKE_TASK_SECONDS=2",
                                              sys.executable, FAKE_AGENT), str(tmp_path)) for task in ("follow", "fail"))
    server = await aiohttp_server(create_app(replace(settings_for(), agents=agents)))
    async with playwright.async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(15_000)
        await page.goto(str(server.make_url("/")))
        await page.wait_for_selector("#composer")
        follow, fail = await new_chat(page, "follow"), await new_chat(page, "fail")
        await show(page, follow)
        await page.wait_for_selector(".chat-screen .ab")
        await say(page, "test it")
        await page.wait_for_selector(".task >> [aria-label=Running]")
        await page.click(".task >> text=Output")
        await page.wait_for_selector(".task-output >> text=step 1")
        await page.keyboard.press("Escape")
        await page.wait_for_selector(".msg-ai .nt >> text=Run the tests completed")
        await page.wait_for_selector(".msg-ai >> text=The tests passed.")
        await page.wait_for_selector(".task >> text=Finished")
        await show(page, fail)
        await page.wait_for_selector(".msg-ai", state="detached")
        await say(page, "test it")
        await page.wait_for_selector(".task >> [aria-label=Running]")
        await show(page, follow)
        await page.wait_for_selector(".toast >> text=failed")
        await browser.close()
