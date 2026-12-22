"""Run the optional provider switcher configured for an agent.

The command is trusted server configuration. AgentWebUI calls it as `<command> state` to read the choices and
`<command> switch <id>` to change the provider for new sessions. It runs without a shell.
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from .config import Agent

STATE_TIMEOUT = 20
SWITCH_TIMEOUT = 90
MAX_PROVIDERS = 32
MAX_ID = 80
MAX_NAME = 120
MAX_DETAIL = 200


class ProviderSwitchError(Exception):
    pass


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def normalize_provider_state(raw: Any) -> dict[str, Any]:
    """Keep only the plain provider fields a picker needs; skip malformed choices."""
    if not isinstance(raw, dict):
        raise ProviderSwitchError("the provider switcher's state must be a JSON object")
    entries = raw.get("providers")
    if not isinstance(entries, list):
        raise ProviderSwitchError("the provider switcher's state needs a providers array")
    providers: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in entries[:MAX_PROVIDERS]:
        if isinstance(entry, str):
            entry = {"id": entry}
        if not isinstance(entry, dict):
            continue
        provider_id = _text(entry.get("id"))
        if (not provider_id or len(provider_id) > MAX_ID or any(ord(char) < 32 for char in provider_id)
                or provider_id in seen):
            continue
        name = _text(entry.get("name")) or provider_id
        item = {"id": provider_id, "name": name[:MAX_NAME]}
        detail = _text(entry.get("detail"))[:MAX_DETAIL]
        if detail:
            item["detail"] = detail
        providers.append(item)
        seen.add(provider_id)
    current = _text(raw.get("current"))
    return {"current": current if current in seen else None, "providers": providers}


async def _run(agent: Agent, *args: str, timeout: float) -> tuple[int, str, str]:
    command = (*agent.provider_command, *args)
    if not agent.provider_command:
        raise ProviderSwitchError("this agent has no provider switcher configured")
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=agent.cwd if os.path.isdir(agent.cwd) else None,
        )
    except OSError as exc:
        raise ProviderSwitchError(f"could not start the provider switcher: {exc}") from None
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise ProviderSwitchError("the provider switcher timed out") from None
    return process.returncode or 0, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")


def _failure(code: int, stdout: str, stderr: str) -> ProviderSwitchError:
    detail = _text(stderr) or _text(stdout) or f"it exited with status {code}"
    return ProviderSwitchError(f"the provider switcher failed: {detail[:400]}")


async def read_provider_state(agent: Agent) -> dict[str, Any]:
    code, stdout, stderr = await _run(agent, "state", timeout=STATE_TIMEOUT)
    if code != 0:
        raise _failure(code, stdout, stderr)
    try:
        raw = json.loads(stdout)
    except ValueError:
        raise ProviderSwitchError("the provider switcher's state is not valid JSON") from None
    return normalize_provider_state(raw)


async def switch_provider(agent: Agent, provider_id: str) -> None:
    code, stdout, stderr = await _run(agent, "switch", provider_id, timeout=SWITCH_TIMEOUT)
    if code != 0:
        raise _failure(code, stdout, stderr)
