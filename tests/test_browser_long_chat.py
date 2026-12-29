"""In a real browser: a long chat shows its newest messages first, and the others follow."""
from __future__ import annotations

import json

from .test_browser import new_chat, page, say, show  # noqa: F401  (page is a fixture)

COUNT = "document.querySelectorAll('.msg-user').length"


async def long_chat(page, agent: str) -> str:  # noqa: F811
    """A chat that looks 60 messages long to the page."""
    chat = await new_chat(page, agent)
    pairs = [[{"id": 9000 + 2 * i, "role": "user", "content": f"question {i}", "parts": [], "meta": {}, "siblings": []},
              {"id": 9001 + 2 * i, "role": "assistant", "content": f"answer {i}", "meta": {}, "siblings": [],
               "parts": [{"type": "text", "text": f"answer {i}\n\n" + "more text\n\n" * 8}]}] for i in range(30)]

    async def answer(route):
        if route.request.method != "GET":
            return await route.continue_()
        response = await route.fetch()
        body = await response.json()
        body["messages"] = [m for pair in pairs for m in pair] + body["messages"]
        await route.fulfill(response=response, body=json.dumps(body))

    await page.route(f"**/api/chats/{chat}?*", answer)
    return chat


async def test_the_newest_messages_come_first_and_older_ones_do_not_move_the_page(page):  # noqa: F811
    chat = await long_chat(page, "echo")
    # Notes what the first drawing had, then scrolls up a little while the older messages are still being added.
    await page.evaluate("""id => {
      window.seen = null;
      const look = () => {
        const box = document.querySelector('.messages'), n = document.querySelectorAll('.msg-user').length;
        if (!n) return requestAnimationFrame(look);
        box.scrollTop -= 400;
        const last = [...document.querySelectorAll('.msg-user')].pop();
        window.seen = { n, end: last.innerText.includes('question 29'), at: last.getBoundingClientRect().top, last };
      };
      look();
      location.hash = `#/c/${id}`;
    }""", chat)
    await page.wait_for_function(f"{COUNT} === 30")
    first = await page.evaluate("({ n: seen.n, end: seen.end, moved: Math.abs(seen.last.getBoundingClientRect().top - seen.at) })")
    assert first["n"] < 30 and first["end"] and first["moved"] < 2
    questions = await page.locator(".msg-user .bubble").all_inner_texts()
    assert questions == [f"question {i}" for i in range(30)]


async def test_a_new_reply_leaves_the_other_messages_alone(page):  # noqa: F811
    await show(page, await long_chat(page, "echo"))
    await page.wait_for_function(f"{COUNT} === 30")
    await page.evaluate("""() => {
      window.drawn = 0;
      const rows = [...document.querySelectorAll('.msg-user, .msg-ai')].slice(0, 58);
      new MutationObserver((all) => { drawn += all.length; }).observe(rows[0], { subtree: true, childList: true, attributes: true, characterData: true });
      window.kept = rows;
    }""")
    await say(page, "one fish")
    await page.wait_for_selector(".msg-ai >> text=one fish")
    await page.wait_for_selector("[aria-label='Stop reply']", state="detached")
    assert await page.evaluate("kept.every((row) => row.isConnected) && drawn === 0")
    assert await page.evaluate(COUNT) == 31
    box = await page.evaluate("(({ scrollHeight, scrollTop, clientHeight }) => scrollHeight - scrollTop - clientHeight)(document.querySelector('.messages'))")
    assert box < 80
