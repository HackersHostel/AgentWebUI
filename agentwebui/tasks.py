"""Background tasks: commands an agent leaves running after its reply ended.

An agent reports them with the `asyncTasks` extension of ACP (`async_task_spawned`, `async_task_progress` and
`async_task_state_update`), which Claude Code's and Codex's adapters share. Other agents never send these updates, so
nothing changes for them. The output comes from the file the agent names, or from the updates of the command itself."""
from __future__ import annotations

import asyncio
import re
import tempfile
import time
from pathlib import Path
from typing import Any

# What a client declares to get the updates.
CAPABILITY = {"jetbrains": {"air": {"version": 1, "capabilities": ["asyncTasks"]}}}
OUTPUT_LIMIT = 64 * 1024  # the end of the output is what counts
TEMP = (tempfile.gettempdir(), "/tmp")  # an agent can use /tmp where TMPDIR names another folder, as on macOS
STATES = {"completed": "completed", "failed": "failed", "stopped": "stopped", "cancelled": "stopped", "killed": "stopped"}


def new_task(task_id: str, update: dict[str, Any]) -> dict[str, Any]:
    name = str(update.get("description") or update.get("name") or "Background task")
    return {"id": task_id, "name": name.strip()[:200], "state": "running", "tool": str(update.get("toolCallId") or ""),
            "path": str(update.get("outputFilePath") or ""), "output": "", "started_at": time.time(), "ended_at": None}


def merge(task: dict[str, Any], update: dict[str, Any]) -> None:
    for field, key in (("tool", "toolCallId"), ("path", "outputFilePath")):
        if isinstance(update.get(key), str) and update[key]:
            task[field] = update[key]
    if state := STATES.get(str(update.get("state"))):
        end(task, state)


def end(task: dict[str, Any], state: str) -> None:
    task["state"] = state
    task["ended_at"] = task["ended_at"] or time.time()


def collect(task: dict[str, Any], update: dict[str, Any]) -> None:
    """Keep the output that a `tool_call_update` of the task's command carries: all of it so far, or the next piece."""
    meta = update.get("_meta") if isinstance(update.get("_meta"), dict) else {}
    piece = meta.get("terminal_output_delta")
    if isinstance(piece, dict) and isinstance(piece.get("data"), str):
        task["output"] = (task["output"] + piece["data"])[-OUTPUT_LIMIT:]
        return
    texts = [item["content"]["text"] for item in update.get("content") or [] if isinstance(item, dict)
             and isinstance(item.get("content"), dict) and isinstance(item["content"].get("text"), str)]
    if texts:
        task["output"] = "\n".join(texts)[-OUTPUT_LIMIT:]


def _is_output(path: str, folders: tuple[str, ...]) -> bool:
    """The agent chooses this path, so only a file that is plainly a task's output is read, never one with settings,
    and only from the agent's own folder, the folders the page may open or the system's temp folder."""
    if not (len(path) < 1000 and path.startswith("/") and ".." not in path and path.isprintable()
            and re.search(r"/tasks/[\w-]+\.(output|log|txt)$", path)):
        return False
    places = [Path(folder) for folder in (*folders, *TEMP) if folder]
    return any(Path(path).is_relative_to(place) for folder in places for place in (folder, folder.resolve()))


async def read_output(task: dict[str, Any], folders: tuple[str, ...] = (), command: tuple[str, ...] = ()) -> str | None:
    """The end of the task's output, or None when it can't be reached from here."""
    if _is_output(task["path"], folders):
        text = await _ask(command, task["path"]) if command else _tail(task["path"], folders)
        if text is not None:
            return text
    return task["output"] or None


def _tail(path: str, folders: tuple[str, ...]) -> str | None:
    try:
        real = Path(path).resolve(strict=True)
        if not _is_output(str(real), folders) or not real.is_file():
            return None
        with real.open("rb") as file:
            file.seek(max(real.stat().st_size - OUTPUT_LIMIT, 0))
            return file.read(OUTPUT_LIMIT).decode("utf-8", "replace")
    except OSError:
        return None


async def _ask(command: tuple[str, ...], path: str) -> str | None:
    """Run AGENT_<ID>_OUTPUT, for an agent on another computer or in another container. It gets the path on its
    standard input, not as an argument, so no shell on the way can read it as a command."""
    try:
        process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
                                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(process.communicate(path.encode() + b"\n"), 10)
    except TimeoutError:
        process.kill()
        await process.wait()
        return None
    return out[-OUTPUT_LIMIT:].decode("utf-8", "replace") if process.returncode == 0 else None
