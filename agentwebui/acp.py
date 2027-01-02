"""Client side of the Agent Client Protocol: JSON-RPC 2.0, one JSON object per line, over an agent's stdio.

One process per configured agent serves every chat with it, each chat as its own ACP session. A process with no
reply in progress stops after AGENT_IDLE_MINUTES; the next message starts it again and reloads the session when the
agent supports `session/load`.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import __version__
from .config import Agent
from . import tasks
from .turns import Turn

log = logging.getLogger("agentwebui")
MAX_LINE = 10 * 1024 * 1024
PROTOCOL_VERSION = 1


class AgentError(Exception):
    pass


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


ASIDE_WAIT = 180  # seconds for the answer to a side question
READ_ONLY = ("readonly", "plan")  # modes that change nothing, by id or name, the strictest first
ASIDE_NOTE = ('<context from="AgentWebUI">\nThe next message is a side question about this conversation. Answer it briefly from '
              "what you already know, without using any tools. Don't carry on with the work: another copy of you is doing "
              "that, and it won't see this question or your answer. A tool call that looks interrupted here may still be "
              "running there.\n</context>")


class Rpc:
    """JSON-RPC over a reader and a writer. Requests from the agent run as their own tasks, so one that waits for a
    person (a permission question) does not stop the messages behind it."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer
        self.ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future[Any]] = {}
        self.handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {}
        self.on_notification: Callable[[str, dict[str, Any]], None] | None = None
        self.on_close: Callable[[], None] | None = None
        self.tasks: set[asyncio.Task[None]] = set()
        self.closed = False
        self.pump = asyncio.create_task(self._read())

    async def request(self, method: str, params: dict[str, Any], timeout: float | None = 120) -> Any:
        if self.closed:
            raise RpcError(-32000, "the agent is not running")
        number = next(self.ids)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending[number] = future
        self._send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(number, None)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        if not self.closed:
            self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _send(self, message: dict[str, Any]) -> None:
        self.writer.write(json.dumps(message, separators=(",", ":")).encode() + b"\n")

    async def _read(self) -> None:
        buffer = bytearray()
        try:
            while True:
                chunk = await self.reader.read(65536)
                if not chunk:
                    break
                buffer.extend(chunk)
                while (newline := buffer.find(b"\n")) >= 0:
                    line = bytes(buffer[:newline]).strip()
                    del buffer[:newline + 1]
                    if line:
                        self._dispatch(line)
                if len(buffer) > MAX_LINE:
                    log.warning("an agent sent a message over 10 MB; closing it")
                    break
        finally:
            self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for future in self.pending.values():
            if not future.done():
                future.set_exception(RpcError(-32000, "the agent stopped"))
        for task in self.tasks:
            task.cancel()
        if self.on_close:
            self.on_close()

    def _dispatch(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            log.debug("agent printed a line that is not JSON: %r", line[:200])
            return
        if not isinstance(message, dict):
            return
        if "method" in message and "id" in message:
            task = asyncio.create_task(self._answer(message))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        elif "id" in message:
            future = self.pending.get(message["id"])
            if future is None or future.done():
                return
            error = message.get("error")
            if isinstance(error, dict):
                future.set_exception(RpcError(int(error.get("code", -32000)), str(error.get("message", "error"))))
            else:
                future.set_result(message.get("result"))
        elif "method" in message and self.on_notification:
            self.on_notification(str(message["method"]), message.get("params") or {})

    async def _answer(self, message: dict[str, Any]) -> None:
        handler = self.handlers.get(str(message["method"]))
        try:
            if handler is None:
                raise RpcError(-32601, f"method not found: {message['method']}")
            reply: dict[str, Any] = {"result": await handler(message.get("params") or {})}
        except RpcError as exc:
            reply = {"error": {"code": exc.code, "message": str(exc)}}
        except Exception as exc:  # an agent's request must always get an answer
            log.exception("answering %s", message.get("method"))
            reply = {"error": {"code": -32603, "message": str(exc) or type(exc).__name__}}
        if not self.closed:
            self._send({"jsonrpc": "2.0", "id": message["id"], **reply})


MAX_SUGGESTION = 500  # characters; a longer one does not fit the message box
SUGGESTION_WAIT = 15  # seconds after a reply


class Session:
    def __init__(self, cwd: str, models: tuple[str, ...] = ()) -> None:
        self.cwd = cwd
        self.models = models  # AGENT_<ID>_MODELS: when set, the model choices offered, in this order
        self.turn: Turn | None = None
        self.chat_id = ""  # the chat it belongs to, for what arrives when no reply runs
        self.tasks: dict[str, dict[str, Any]] = {}  # background tasks, by id
        self.own = ""  # the id of the turn the agent started itself
        self.late: tuple[str, str] | None = None  # such a turn that began just as a reply ended
        self.loading = False
        self.fresh = True  # no prompt sent yet in this session
        self.modes: dict[str, Any] | None = None  # {"current": id, "available": [{id, name, description}]}
        self.config: list[dict[str, Any]] | None = None  # the agent's configOptions, as received
        self.legacy_model = False  # options came from the older `models` shape: switch with session/set_model
        self.commands: list[dict[str, Any]] = []
        self.suggestion = ""  # the next message the agent suggests, until a reply starts
        self.suggested = asyncio.Event()
        self.replied = -math.inf  # when the last reply ended

    def suggest(self, raw: Any) -> None:
        """Keep the first suggestion that is plain text. An empty list withdraws the last one."""
        self.suggestion = ""
        for entry in raw if isinstance(raw, list) else []:
            blocks = entry.get("prompt") if isinstance(entry, dict) else None
            if isinstance(blocks, list) and blocks and all(
                    isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str) for b in blocks):
                text = "".join(b["text"] for b in blocks).strip()
                if 0 < len(text) <= MAX_SUGGESTION:
                    self.suggestion = text
                    self.suggested.set()
                    return

    def set_modes(self, raw: Any) -> None:
        if isinstance(raw, dict) and isinstance(raw.get("availableModes"), list):
            self.modes = {"current": str(raw.get("currentModeId") or ""),
                          "available": [{"id": str(m.get("id")), "name": str(m.get("name") or m.get("id")),
                                         "description": str(m.get("description") or "")}
                                        for m in raw["availableModes"] if isinstance(m, dict) and m.get("id")]}

    def set_options(self, result: dict[str, Any]) -> None:
        """Read `configOptions` from a session/new or session/load result, or the legacy `models` shape."""
        options = parse_options(result.get("configOptions"))
        if options is not None:
            self.legacy_model = False
            self.config = options
        else:
            models = result.get("models")
            if isinstance(models, dict) and isinstance(models.get("availableModels"), list):
                choices = [{"value": str(m.get("modelId")), "name": str(m.get("name") or m.get("modelId")),
                            "description": str(m.get("description") or "")}
                           for m in models["availableModels"] if isinstance(m, dict) and m.get("modelId")]
                self.legacy_model = True
                self.config = [{"id": "model", "name": "Model", "category": "model", "type": "select",
                                "currentValue": str(models.get("currentModelId") or ""), "options": choices}]
        self._restrict_models()
        self._modes_from_config()

    def replace_options(self, raw: Any) -> None:
        options = parse_options(raw)
        if options is not None:
            self.config = options
            self.legacy_model = False
            self._restrict_models()
            self._modes_from_config()

    def _restrict_models(self) -> None:
        restrict_models(self.config, self.models)

    def _modes_from_config(self) -> None:
        # A `mode` option replaces the older `modes`, so the mode button doesn't show twice.
        mode = next((o for o in self.config or [] if o.get("category") == "mode" and o["type"] == "select"), None)
        if mode:
            self.modes = {"current": str(mode["currentValue"]), "option": mode["id"],
                          "available": [{"id": c["value"], "name": c["name"], "description": c.get("description", "")}
                                        for c in choices_of(mode)]}

    def read_only_mode(self) -> str:
        """The id of the agent's most restrictive mode, or "" when it offers none that changes nothing."""
        names = {re.sub(r"[^a-z]", "", name.lower()): m["id"]
                 for m in (self.modes or {}).get("available", []) for name in (m["name"], m["id"])}
        return next((names[want] for want in READ_ONLY if want in names), "")

    def option(self, config_id: str) -> dict[str, Any] | None:
        return next((o for o in self.config or [] if o["id"] == config_id), None)


def parse_options(raw: Any) -> list[dict[str, Any]] | None:
    """ACP `configOptions`, kept as received but with every field the client reads present."""
    if not isinstance(raw, list):
        return None
    out = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        kind = "boolean" if item.get("type") == "boolean" else "select"
        option = {"id": str(item["id"]), "name": str(item.get("name") or item["id"]),
                  "description": str(item.get("description") or ""), "category": str(item.get("category") or ""),
                  "type": kind}
        if kind == "boolean":
            option["currentValue"] = bool(item.get("currentValue"))
        else:
            option["currentValue"] = str(item.get("currentValue") or "")
            groups = []
            for entry in item.get("options") or []:
                if not isinstance(entry, dict):
                    continue
                if isinstance(entry.get("options"), list):
                    groups.append({"group": str(entry.get("group") or entry.get("name") or ""),
                                   "name": str(entry.get("name") or entry.get("group") or ""),
                                   "options": [_choice(c) for c in entry["options"] if isinstance(c, dict)]})
                else:
                    groups.append(_choice(entry))
            option["options"] = groups
        out.append(option)
    return out


def _choice(entry: dict[str, Any]) -> dict[str, str]:
    return {"value": str(entry.get("value")), "name": str(entry.get("name") or entry.get("value")),
            "description": str(entry.get("description") or "")}


def parse_quota(raw: Any) -> dict[str, Any] | None:
    """Keep only the account-quota fields the page can show.

    ACP calls this connection-wide snapshot `quota`; see the codex-acp account-quota
    documentation. Agent-provided extras stay in the process and never reach the page.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("pools"), list):
        return None
    pools: list[dict[str, Any]] = []
    for entry in raw["pools"][:32]:
        if not isinstance(entry, dict) or not isinstance(entry.get("poolId"), str) or not entry["poolId"]:
            continue
        pool: dict[str, Any] = {"poolId": entry["poolId"], "meters": []}
        for field in ("label", "description", "url", "state"):
            if isinstance(entry.get(field), str):
                pool[field] = entry[field]
        meters = entry.get("meters") if isinstance(entry.get("meters"), list) else []
        for raw_meter in meters[:32]:
            if not isinstance(raw_meter, dict) or not isinstance(raw_meter.get("meterId"), str) \
                    or not raw_meter["meterId"]:
                continue
            meter: dict[str, Any] = {"meterId": raw_meter["meterId"]}
            for field in ("label", "unit", "window", "status", "resetsAt"):
                if isinstance(raw_meter.get(field), str):
                    meter[field] = raw_meter[field]
            for field in ("usedPercent", "used", "limit", "remaining"):
                value = raw_meter.get(field)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    meter[field] = value
            pool["meters"].append(meter)
        pools.append(pool)
    return {"pools": pools}


def restrict_models(options: list[dict[str, Any]] | None, models: tuple[str, ...]) -> list[dict[str, Any]] | None:
    """Offer only `models` (AGENT_<ID>_MODELS) in the agent's model option, in place.

    The server owner, not the agent, decides which models are on offer. The agent's own name for a model is kept when
    it lists it; any other id is offered as written and the agent is asked for it by that id.
    """
    if models:
        for option in options or []:
            if option["type"] == "select" and (option["id"] == "model" or option.get("category") == "model"):
                named = {c["value"]: c for c in choices_of(option)}
                option["options"] = [named.get(m) or {"value": m, "name": m, "description": ""} for m in models]
    return options


def choices_of(option: dict[str, Any]) -> list[dict[str, str]]:
    """Every choice of a select option, flattening groups."""
    out: list[dict[str, str]] = []
    for entry in option.get("options") or []:
        out.extend(entry["options"] if "options" in entry else [entry])
    return out


def _steers(result: Any) -> bool:
    """Whether an agent's answer to `initialize` says that it has the `_session/steering` extension."""
    meta = result.get("_meta") if isinstance(result, dict) else None
    steering = meta.get("steering") if isinstance(meta, dict) else None
    return isinstance(steering, dict) and steering.get("supported") is True


class AgentProcess:
    def __init__(self, spec: Agent) -> None:
        self.spec = spec
        self.proc: asyncio.subprocess.Process | None = None
        self.outdated = False  # another process went on with a session this one had open
        self.rpc: Rpc | None = None
        self.capabilities: dict[str, Any] = {}
        self.steers = False  # takes a message into a running reply
        self.sessions: dict[str, Session] = {}
        self.branches: dict[str, dict[str, Any]] = {}  # side questions being answered, by session
        self.quota: dict[str, Any] | None = None
        self.quota_stale = False  # the snapshot is from an earlier connection, or the last read failed
        self.stderr = bytearray()
        self.last_used = time.monotonic()
        self.lock = asyncio.Lock()
        self.on_task: Callable[[str, dict[str, Any]], None] | None = None  # (chat id, task)
        self.on_own_turn: Callable[[str, str], Turn | None] | None = None  # (chat id, what made the agent start)
        self.on_options: Callable[[str, list[dict[str, Any]]], None] | None = None  # the server caches them
        self.on_quota: Callable[[str, dict[str, Any]], None] | None = None  # the server keeps the last snapshot
        self.on_title: Callable[[str, str, str], None] | None = None  # (agent id, session id, title)
        self.on_suggestion: Callable[[str, str, str], None] | None = None  # (agent id, session id, next message)
        self.early: dict[str, list[dict[str, Any]]] = {}  # updates that came before session/new answered

    @property
    def running(self) -> bool:
        return self.rpc is not None and not self.rpc.closed

    @property
    def busy(self) -> bool:
        return bool(self.branches) or any(session.turn is not None or session.loading for session in self.sessions.values())

    async def start(self) -> None:
        async with self.lock:
            if self.running:
                return
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    *self.spec.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, cwd=self.spec.cwd if os.path.isdir(self.spec.cwd) else None,
                    limit=MAX_LINE)
            except FileNotFoundError:
                raise AgentError(f"{self.spec.name}: the command {self.spec.command[0]!r} was not found. Install "
                                 f"it, or fix AGENT_{self.spec.id.upper()}_COMMAND in .env.") from None
            self.stderr.clear()
            asyncio.create_task(self._drain_stderr(self.proc))
            assert self.proc.stdout and self.proc.stdin
            self.rpc = Rpc(self.proc.stdout, self.proc.stdin)  # type: ignore[arg-type]
            self.rpc.handlers = {"session/request_permission": self._permission,
                                 "fs/read_text_file": self._read_file, "fs/write_text_file": self._write_file}
            self.rpc.on_notification = self._notification
            self.rpc.on_close = self._closed
            self.sessions.clear()
            self.outdated = False
            if self.quota is not None:
                self.quota_stale = True
            try:
                result = await self.rpc.request("initialize", {
                    "protocolVersion": PROTOCOL_VERSION,
                    "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}, "terminal": False,
                                           "_meta": tasks.CAPABILITY,
                                           **({"session": {"promptSuggestions": {}}} if self.spec.suggestions else {})},
                    "clientInfo": {"name": "agentwebui", "version": __version__}}, timeout=60)
            except (RpcError, TimeoutError) as exc:
                await self.stop()
                raise AgentError(self._why(exc)) from None
            self.capabilities = (result or {}).get("agentCapabilities") or {}
            if not isinstance(self.capabilities, dict):
                self.capabilities = {}
            self.steers = _steers(result)
            if self.capabilities.get("quota") is not None:
                await self.refresh_quota()
            log.info("started agent %s (pid %s)", self.spec.id, self.proc.pid)

    def _closed(self) -> None:
        self._lose()
        self.sessions.clear()
        if self.quota is not None:
            self.quota_stale = True

    def _set_quota(self, raw: Any) -> None:
        snapshot = parse_quota(raw)
        if snapshot is None or not any(pool.get("meters") for pool in snapshot["pools"]):
            self.quota_stale = self.quota is not None
            return
        was_stale = self.quota_stale
        changed = snapshot != self.quota
        self.quota = snapshot
        self.quota_stale = not self.running  # the agent may have stopped right after it answered
        if changed or was_stale:
            if self.on_quota:
                self.on_quota(self.spec.id, snapshot)
            for session in self.sessions.values():
                if session.turn is not None:
                    session.turn.emit("quota", quota=snapshot)

    async def refresh_quota(self) -> None:
        """Refresh quota when the agent advertised it; a failed read keeps the last snapshot, marked stale."""
        if self.rpc is None or not self.running or self.capabilities.get("quota") is None:
            return
        try:
            raw = await self.rpc.request("quota/status", {}, timeout=15)
        except (RpcError, TimeoutError) as exc:
            log.debug("quota/status from %s failed: %s", self.spec.id, exc)
            self.quota_stale = self.quota is not None
            return
        self._set_quota(raw)

    async def stop(self) -> None:
        if self.rpc:
            self.rpc.close()
        proc, self.proc = self.proc, None
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        self.sessions.clear()

    async def open(self, cwd: str, session_id: str = "", wait: int = 0) -> tuple[str, Session, bool]:
        """The chat's session: still open, reloaded, or new. The flag is True when earlier context was lost.
        wait: seconds to go on trying a load the agent refuses, for another process to let go of the session."""
        await self.start()
        assert self.rpc
        self.last_used = time.monotonic()
        if session_id in self.sessions:
            return session_id, self.sessions[session_id], False
        params = {"cwd": cwd, "mcpServers": []}
        if session_id and self.capabilities.get("loadSession"):
            session = Session(cwd, self.spec.models)
            session.loading = True  # the agent replays the history as updates; the chat already has it
            self.sessions[session_id] = session
            try:
                loaded = await self.rpc.request("session/load", {"sessionId": session_id, **params}) or {}
                session.set_modes(loaded.get("modes"))
                session.set_options(loaded)
                session.fresh = False
                self._cache(session)
                return session_id, session, False
            except (RpcError, TimeoutError) as exc:
                self.sessions.pop(session_id, None)
                again = wait > 0 and isinstance(exc, RpcError)
            finally:
                session.loading = False
            if again:
                await asyncio.sleep(1)
                return await self.open(cwd, session_id, wait - 1)
        try:
            result = await self.rpc.request("session/new", params)
        except (RpcError, TimeoutError) as exc:
            raise AgentError(self._why(exc)) from None
        new_id = str((result or {}).get("sessionId") or "")
        if not new_id:
            raise AgentError(f"{self.spec.name} did not return a session")
        session = Session(cwd, self.spec.models)
        session.set_modes((result or {}).get("modes"))
        session.set_options(result or {})
        self.sessions[new_id] = session
        for update in self.early.pop(new_id, []):
            self._notification("session/update", {"sessionId": new_id, "update": update})
        want = self.spec.mode.lower()
        mode = next((m for m in (session.modes or {}).get("available", []) if want in (m["id"].lower(), m["name"].lower())), None)
        if mode and mode["id"] != session.modes["current"]:
            try:
                await self.set_mode(new_id, mode["id"])
            except AgentError:
                pass  # the agent keeps its own default
        self._cache(session)
        return new_id, session, bool(session_id)

    async def forget(self, session_id: str) -> None:
        """Let go of a session that another process has continued, so the next open() loads it with what was added."""
        if self.sessions.pop(session_id, None) is None or self.rpc is None:
            return
        if "close" in (self.capabilities.get("sessionCapabilities") or {}):
            try:
                await self.rpc.request("session/close", {"sessionId": session_id}, timeout=15)
            except (RpcError, TimeoutError) as exc:
                log.debug("session/close in %s failed: %s", self.spec.id, exc)
        else:
            self.outdated = True  # without session/close only a new process reads the session again
            await self.renew()

    async def renew(self) -> None:
        """Stop a process that remembers an old version of a session, as soon as nothing goes on in it."""
        if self.running and self.outdated and not self.busy and not self.has_tasks:
            await self.stop()

    def _cache(self, session: Session) -> None:
        if session.config is not None and self.on_options:
            self.on_options(self.spec.id, session.config)

    @property
    def prompt_capabilities(self) -> dict[str, Any]:
        caps = self.capabilities.get("promptCapabilities")
        return caps if isinstance(caps, dict) else {}

    async def prompt(self, session_id: str, session: Session, turn: Turn,
                     blocks: list[dict[str, Any]]) -> dict[str, Any]:
        assert self.rpc
        session.tasks = {key: task for key, task in session.tasks.items() if task["state"] == "running"}
        session.turn = turn
        session.fresh = False
        session.suggestion = ""
        session.suggested.clear()
        try:
            result = await self.rpc.request("session/prompt", {"sessionId": session_id, "prompt": blocks},
                                            timeout=None)
            await self.refresh_quota()
            return result or {}
        except RpcError as exc:
            raise AgentError(self._why(exc)) from None
        finally:
            session.turn = None
            self.last_used = session.replied = time.monotonic()
            if session.late:  # once this reply is saved
                asyncio.get_running_loop().call_soon(self._late_turn, session)

    async def steer(self, session_id: str, blocks: list[dict[str, Any]]) -> bool:
        """Give the agent a message while it works, without stopping it. False when it didn't take it, such as
        when its reply had just ended."""
        assert self.rpc
        try:
            result = await self.rpc.request("_session/steering", {
                "sessionId": session_id, "prompt": blocks, "_meta": {"steering": {"idleBehavior": "promptRequired"}}})
        except (RpcError, TimeoutError) as exc:
            raise AgentError(self._why(exc)) from None
        return isinstance(result, dict) and result.get("outcome") == "injected"

    def cancel(self, session_id: str) -> None:
        if self.rpc:
            self.rpc.notify("session/cancel", {"sessionId": session_id})
            session = self.sessions.get(session_id)
            if session and session.own:  # the agent started this turn, so there is no prompt to cancel
                asyncio.create_task(self._stop_task(session_id, session.own))

    async def _stop_task(self, session_id: str, task_id: str) -> None:
        assert self.rpc
        try:
            await self.rpc.request("_session/async_task/stop", {"sessionId": session_id, "asyncTaskId": task_id}, timeout=15)
        except (RpcError, TimeoutError) as exc:
            log.debug("%s did not stop %s: %s", self.spec.id, task_id, exc)

    async def set_mode(self, session_id: str, mode_id: str) -> dict[str, Any] | None:
        session = self.sessions.get(session_id)
        if session is None or self.rpc is None or session.modes is None:
            raise AgentError(f"{self.spec.name} is not running this chat right now")
        if mode_id not in {m["id"] for m in session.modes["available"]}:
            raise AgentError(f"{self.spec.name} has no mode {mode_id!r}")
        if session.modes.get("option"):
            await self.set_config(session_id, session.modes["option"], mode_id)
            return session.modes
        try:
            await self.rpc.request("session/set_mode", {"sessionId": session_id, "modeId": mode_id})
        except (RpcError, TimeoutError) as exc:
            raise AgentError(self._why(exc)) from None
        session.modes["current"] = mode_id
        return session.modes

    async def set_config(self, session_id: str, config_id: str, value: Any) -> list[dict[str, Any]]:
        """Change one of the session's options. The agent answers with the whole new list, which replaces ours:
        options depend on each other (a model has its own effort levels)."""
        session = self.sessions.get(session_id)
        if session is None or self.rpc is None:
            raise AgentError(f"{self.spec.name} is not running this chat right now")
        option = session.option(config_id)
        if option is None:
            raise ValueError(f"{self.spec.name} has no option {config_id!r}")
        if option["type"] == "boolean":
            if not isinstance(value, bool):
                raise ValueError(f"{option['name']} is on or off")
            params: dict[str, Any] = {"sessionId": session_id, "configId": config_id, "type": "boolean", "value": value}
        else:
            if str(value) not in {c["value"] for c in choices_of(option)}:
                raise ValueError(f"{option['name']} has no choice {value!r}")
            value = str(value)
            params = {"sessionId": session_id, "configId": config_id, "value": value}
        try:
            if session.legacy_model:
                await self.rpc.request("session/set_model", {"sessionId": session_id, "modelId": value})
                option["currentValue"] = value
            else:
                result = await self.rpc.request("session/set_config_option", params) or {}
                if parse_options(result.get("configOptions")) is not None:
                    session.replace_options(result["configOptions"])
                else:
                    option["currentValue"] = value
        except (RpcError, TimeoutError) as exc:
            raise AgentError(self._why(exc)) from None
        session._modes_from_config()
        self._cache(session)
        return session.config or []

    def asides(self, session_id: str) -> bool | None:
        """Whether this chat can take a side question: the agent branches sessions and has a read-only mode for the
        branch. None while the agent doesn't run the chat: only it knows."""
        if not self.running:
            return None
        sessions = self.capabilities.get("sessionCapabilities")
        if not isinstance(sessions, dict) or not isinstance(sessions.get("fork"), dict):
            return False
        session = self.sessions.get(session_id)
        return bool(session.read_only_mode()) if session else None

    async def ask_aside(self, session_id: str, question: str, cwd: str, choices: dict[str, Any]) -> str:
        """Ask a branch of the conversation, so the chat itself never sees the question. The branch is read-only, gets
        no permissions, is stopped when it starts a tool, and is deleted after the answer. The session can be open in
        another process instead of this one; the chat's stored `choices` say which model it uses then."""
        assert self.rpc
        branch = ""
        if session := self.sessions.get(session_id):
            choices = {o["id"]: o["currentValue"] for o in session.config or []}
        aside: dict[str, Any] = {"text": "", "tool": False}
        try:
            result = await self.rpc.request("session/fork", {"sessionId": session_id, "cwd": cwd, "mcpServers": []})
            branch = str((result or {}).get("sessionId") or "")
            if not branch:
                raise AgentError(f"{self.spec.name} did not return a session")
            self.early.pop(branch, None)
            self.branches[branch] = aside
            copy = Session(cwd, self.spec.models)
            copy.set_modes(result.get("modes"))
            copy.set_options(result)
            await self._same_model(choices, branch, copy)
            await self._read_only(branch, copy)
            await self.rpc.request("session/prompt", {"sessionId": branch, "prompt": [
                {"type": "text", "text": ASIDE_NOTE}, {"type": "text", "text": question}]}, timeout=ASIDE_WAIT)
        except (RpcError, TimeoutError) as exc:
            if not aside["tool"]:
                self.cancel(branch) if branch else None
                raise AgentError(self._why(exc)) from None
        finally:
            self.last_used = time.monotonic()
            if branch:
                await self._drop(branch)
        if aside["tool"]:
            raise AgentError(f"{self.spec.name} needs its tools to answer that. Send it as a normal message instead.")
        return aside["text"].strip()

    async def _read_only(self, branch: str, copy: Session) -> None:
        """A branch keeps the chat's mode, and in one that approves by itself a tool would run before the page sees
        it. So nothing is asked until the agent has taken the read-only mode."""
        mode, option = copy.read_only_mode(), (copy.modes or {}).get("option")
        if not mode:
            raise AgentError(f"{self.spec.name} has no read-only mode for a side question")
        if option:
            result = await self.rpc.request("session/set_config_option",  # type: ignore[union-attr]
                                            {"sessionId": branch, "configId": option, "value": mode})
            copy.replace_options((result or {}).get("configOptions"))
            now = copy.modes["current"] if (result or {}).get("configOptions") else mode  # type: ignore[index]
        else:
            await self.rpc.request("session/set_mode", {"sessionId": branch, "modeId": mode})  # type: ignore[union-attr]
            now = mode
        # The agent can settle on another mode than the one asked for, and says so in an update.
        if now != mode or self.branches[branch].get("mode", mode) != mode:
            raise AgentError(f"{self.spec.name} did not take its read-only mode for the side question")

    async def _same_model(self, choices: dict[str, Any], branch: str, copy: Session) -> None:
        """A branch can start with the agent's default model instead of the chat's."""
        for option in list(copy.config or []):
            value = choices.get(option["id"])
            if option.get("category") != "model" or value in (None, option["currentValue"]):
                continue
            try:
                if copy.legacy_model:
                    await self.rpc.request("session/set_model", {"sessionId": branch, "modelId": value})  # type: ignore[union-attr]
                else:
                    await self.rpc.request("session/set_config_option",  # type: ignore[union-attr]
                                           {"sessionId": branch, "configId": option["id"], "value": value})
            except (RpcError, TimeoutError):
                pass  # the default model answers

    async def _drop(self, branch: str) -> None:
        can = self.capabilities.get("sessionCapabilities") or {}
        for what in ("close", "delete"):
            if can.get(what) is not None and self.rpc:
                try:
                    await self.rpc.request(f"session/{what}", {"sessionId": branch}, timeout=10)
                except (RpcError, TimeoutError) as exc:
                    log.debug("session/%s from %s failed: %s", what, self.spec.id, exc)
        self.branches.pop(branch, None)

    def state(self, session_id: str) -> dict[str, Any]:
        session = self.sessions.get(session_id) if self.running else None
        return {"connected": session is not None, "running": self.running, "asides": self.asides(session_id),
                "modes": session.modes if session else None,
                "config": session.config if session else None,
                "commands": session.commands if session else [],
                "suggesting": self._suggesting(session_id) > 0,
                "quota": self.quota, "quotaStale": self.quota_stale}

    def _suggesting(self, session_id: str) -> float:
        """For how many more seconds the agent can still suggest a message after its last reply."""
        session = self.sessions.get(session_id) if self.running else None
        if session is None or session.turn or session.suggested.is_set() or not self.spec.suggestions:
            return 0
        return max(session.replied + SUGGESTION_WAIT - time.monotonic(), 0)

    async def wait_for_suggestion(self, session_id: str) -> None:
        """A suggestion can come a moment after the reply."""
        if wait := self._suggesting(session_id):
            try:
                await asyncio.wait_for(self.sessions[session_id].suggested.wait(), wait)
            except TimeoutError:
                pass

    def _why(self, exc: Exception) -> str:
        if isinstance(exc, TimeoutError):
            return f"{self.spec.name} did not answer in time"
        tail = self.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        detail = f": {' / '.join(tail)}" if tail and not self.running else ""
        if isinstance(exc, RpcError) and "auth" in str(exc).lower():
            return f"{self.spec.name} needs you to sign in. Sign in with its own command in a terminal, then retry."
        return f"{self.spec.name}: {exc}{detail}"

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr
        while chunk := await proc.stderr.read(4096):
            self.stderr.extend(chunk)
            del self.stderr[:-8192]

    def _notification(self, method: str, params: dict[str, Any]) -> None:
        if method == "quota/status_update":
            self._set_quota(params)
            return
        if method != "session/update":
            return
        session = self.sessions.get(str(params.get("sessionId")))
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if aside := self.branches.get(str(params.get("sessionId"))):
            content = update.get("content")
            if kind == "agent_message_chunk" and isinstance(content, dict) and isinstance(content.get("text"), str):
                aside["text"] += content["text"]
            elif kind == "tool_call" and not aside["tool"]:
                aside["tool"] = True
                self.cancel(str(params.get("sessionId")))
            elif kind == "current_mode_update":
                aside["mode"] = str(update.get("currentModeId"))
            return
        if session is None:
            # An agent may describe a session in the same breath as creating it, before we know its id.
            if kind in ("available_commands_update", "config_option_update", "current_mode_update"):
                self.early.setdefault(str(params.get("sessionId")), []).append(update)
                if len(self.early) > 20:
                    del self.early[next(iter(self.early))]
            return
        if str(kind).startswith("async_task_"):
            if not session.loading:
                self._task(session, kind, update)
            return
        if kind == "tool_call_update" and not session.loading:
            self._task_output(session, update)
        if kind == "current_mode_update" and session.modes is not None:
            session.modes["current"] = str(update.get("currentModeId") or session.modes["current"])
            if session.turn:
                session.turn.emit("modes", modes=session.modes)
        elif kind == "config_option_update":
            session.replace_options(update.get("configOptions"))
            self._cache(session)
            if session.turn:
                session.turn.emit("config", config=session.config, modes=session.modes)
        elif kind == "prompt_suggestions_update" and self.spec.suggestions:
            session.suggest(update.get("suggestions"))
            if self.on_suggestion:
                self.on_suggestion(self.spec.id, str(params.get("sessionId")), session.suggestion)
        elif kind == "available_commands_update":
            session.commands = [{"name": str(c.get("name")), "description": str(c.get("description") or ""),
                                 "hint": str((c.get("input") or {}).get("hint") or "")
                                 if isinstance(c.get("input"), dict) else ""}
                                for c in update.get("availableCommands") or [] if isinstance(c, dict) and c.get("name")]
            if session.turn:
                session.turn.emit("commands", commands=session.commands)
        elif kind == "session_info_update":
            if isinstance(update.get("title"), str) and self.on_title:
                self.on_title(self.spec.id, str(params.get("sessionId")), update["title"])
        elif session.turn and not session.loading:
            session.turn.apply(update)

    @property
    def has_tasks(self) -> bool:
        """Whether a background task runs, which would end with the agent."""
        return any(task["state"] == "running" for session in self.sessions.values() for task in session.tasks.values())

    def _task(self, session: Session, kind: str, update: dict[str, Any]) -> None:
        task_id = str(update.get("asyncTaskId") or "")
        if not task_id:
            return
        ended = str(update.get("state")) in tasks.STATES
        if update.get("taskType") == "turn" or task_id in (session.own, session.late and session.late[0]):
            # Not a command: the agent went on by itself, for example to answer a task that ended.
            if kind == "async_task_spawned":
                if session.turn is None:
                    self._own_turn(session, task_id, str(update.get("description") or ""))
                else:
                    session.late = (task_id, str(update.get("description") or ""))
            elif ended and task_id == session.own:
                self._end_own_turn(session, "cancelled" if update["state"] == "stopped" else "end_turn")
            elif ended:
                session.late = None
            return
        task = session.tasks.get(task_id)
        if task is None:
            if kind != "async_task_spawned":
                return
            task = session.tasks[task_id] = tasks.new_task(task_id, update)
        tasks.merge(task, update)
        self._tell(session, task)

    def _task_output(self, session: Session, update: dict[str, Any]) -> None:
        for task in session.tasks.values():
            if task["tool"] and task["tool"] == update.get("toolCallId") and not task["path"]:
                tasks.collect(task, update)
                if task["state"] != "running":
                    self._tell(session, task)

    def _tell(self, session: Session, task: dict[str, Any]) -> None:
        if self.on_task and session.chat_id:
            self.on_task(session.chat_id, task)

    def _own_turn(self, session: Session, task_id: str, why: str) -> None:
        turn = self.on_own_turn(session.chat_id, why) if self.on_own_turn and session.chat_id else None
        if turn is not None:
            session.turn, session.own = turn, task_id
            session.suggestion = ""
            session.suggested.clear()

    def _end_own_turn(self, session: Session, reason: str = "", error: str = "") -> None:
        turn, session.turn, session.own = session.turn, None, ""
        self.last_used = session.replied = time.monotonic()
        if turn and turn.own and not turn.own.done():
            if error:
                turn.own.set_exception(AgentError(error))
            else:
                turn.own.set_result(reason)

    def release(self, session: Session, turn: Turn) -> None:
        """Nobody follows this turn of the agent's own any more."""
        if session.turn is turn:
            session.turn, session.own = None, ""

    def _late_turn(self, session: Session) -> None:
        late, session.late = session.late, None
        if late and session.turn is None:
            self._own_turn(session, *late)

    def _lose(self) -> None:
        """The agent is gone, so nothing will tell how its tasks end."""
        for session in list(self.sessions.values()):
            if session.own:
                self._end_own_turn(session, error=f"{self.spec.name} stopped")
            for task in session.tasks.values():
                if task["state"] == "running":
                    tasks.end(task, "lost")
                    self._tell(session, task)

    async def _permission(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self.sessions.get(str(params.get("sessionId")))
        if session is None or session.turn is None:
            return {"outcome": {"outcome": "cancelled"}}
        option = await session.turn.ask(params.get("toolCall") or {}, params.get("options") or [])
        if option is None:
            return {"outcome": {"outcome": "cancelled"}}
        return {"outcome": {"outcome": "selected", "optionId": option}}

    def _path(self, params: dict[str, Any]) -> Path:
        session = self.sessions.get(str(params.get("sessionId")))
        if session is None:
            raise RpcError(-32602, "unknown session")
        path = Path(str(params.get("path") or ""))
        root = Path(session.cwd).resolve()
        if not path.is_absolute():
            raise RpcError(-32602, "the path must be absolute")
        resolved = path.resolve()
        if resolved != root and root not in resolved.parents:
            raise RpcError(-32602, f"{path} is outside the chat's folder {root}")
        return resolved

    async def _read_file(self, params: dict[str, Any]) -> dict[str, Any]:
        path = self._path(params)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RpcError(-32603, f"cannot read {path}: {exc}") from None
        line, limit = params.get("line"), params.get("limit")
        if isinstance(line, int) or isinstance(limit, int):
            lines = text.splitlines(keepends=True)
            start = max((line or 1) - 1, 0)
            text = "".join(lines[start:start + limit] if isinstance(limit, int) else lines[start:])
        return {"content": text}

    async def _write_file(self, params: dict[str, Any]) -> None:
        path = self._path(params)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(str(params.get("content") or ""), encoding="utf-8")
        except OSError as exc:
            raise RpcError(-32603, f"cannot write {path}: {exc}") from None
        session = self.sessions.get(str(params.get("sessionId")))
        if session and session.turn:
            session.turn.touch(str(path))
        return None


class Agents:
    def __init__(self, specs: tuple[Agent, ...], idle_minutes: float) -> None:
        self.processes = {spec.id: AgentProcess(spec) for spec in specs}
        self.idle = idle_minutes * 60
        self._reaper: asyncio.Task[None] | None = None

    def get(self, agent_id: str) -> AgentProcess | None:
        return self.processes.get(agent_id)

    def start_reaper(self) -> None:
        self._reaper = asyncio.create_task(self._reap())

    async def _reap(self) -> None:
        while True:
            await asyncio.sleep(min(30, max(self.idle / 4, 1)))
            for process in self.processes.values():
                if process.running and not process.busy and not process.has_tasks and time.monotonic() - process.last_used > self.idle:
                    log.info("stopping idle agent %s", process.spec.id)
                    await process.stop()

    async def close(self) -> None:
        if self._reaper:
            self._reaper.cancel()
        await asyncio.gather(*(process.stop() for process in self.processes.values()))
