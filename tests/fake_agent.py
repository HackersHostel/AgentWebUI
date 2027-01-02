"""A scripted ACP agent. FAKE_MODE: "full" (think, plan, ask, write a file, answer), "slow" (wait to be cancelled),
"echo" (repeat the prompt), "all" (repeat every text block of it), "fail" (the same, but the first prompt fails), "media" (answer with an image and a link to a file it wrote).
FAKE_CONFIG: "options" (configOptions: a model, an effort that depends on the model, a toggle), "legacy" (the older
`models` shape), unset (neither). Every method it receives is appended to $FAKE_LOG when set, and the kinds of
blocks in each prompt as a `blocks:` line.
FAKE_SUGGEST: in "echo", the next message to suggest a moment after each reply, to a client that takes suggestions
("always": to any client). FAKE_SUGGEST_AFTER: how many seconds later, in place of 0.2."""
from __future__ import annotations

import fcntl
import json
import os
import sys
import time

# Whether "slow" takes messages while it works: "" (no), "1", or "late" (it says that the reply had just ended)
# Sessions can be branched, also while "slow" works. A branch keeps the mode, and "Edit files" runs tools without asking.
# "1": there is a read-only mode; "nomode": there is none; "stuck": the agent answers that it stays in the old mode
FORK = os.environ.get("FAKE_FORK")
MODES = [{"id": "ask", "name": "Ask first", "description": "Asks before every edit"}, {"id": "code", "name": "Edit files"},
         *([{"id": "read-only", "name": "Read-only"}] if FORK in ("1", "stuck") else [])]
modes: dict[str, str] = {}  # per session
STEER = os.environ.get("FAKE_STEER", "")
MODE = os.environ.get("FAKE_MODE", "full")
CONFIG = os.environ.get("FAKE_CONFIG", "")
QUOTA = os.environ.get("FAKE_QUOTA", "")  # "", "1", "update", "refresh" or "fail" (every read after the first)
LOG = os.environ.get("FAKE_LOG")
SUGGEST = os.environ.get("FAKE_SUGGEST")
CLOSE = os.environ.get("FAKE_CLOSE")  # set: it can close a session
HOLD = os.environ.get("FAKE_HOLD")  # a folder: a session one process has open is refused to the others, as Codex does
sessions: dict[str, str] = {}
state: dict[str, dict] = {}  # per session: model, effort, fast
failed: list[bool] = []
quota_state = {"reads": 0, "notified": False}
EFFORTS = {"opus": ["low", "high", "max"], "sonnet": ["low", "high"]}
# FAKE_MODE "tasks" leaves a command running when its reply ends, like Claude Code and Codex. FAKE_TASK says what then:
# "follow" (it ends and the agent goes on by itself), "output" (it ends; its output came as tool call updates),
# "ask" (like "follow", but it needs an approval then), "fail", "hang" (it never ends) or "die" (the agent does).
TASK = os.environ.get("FAKE_TASK", "follow")
client: dict = {}  # what the page said it can do


def options(session: str) -> list:
    current = state[session]
    return [
        {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": modes.get(session, "ask"),
         "options": [{"value": m["id"], "name": m["name"]} for m in MODES]},
        {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": current["model"],
         "options": [{"value": "opus", "name": "Opus", "description": "Most capable"},
                     {"value": "sonnet", "name": "Sonnet", "description": "Fast"}]},
        {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select",
         "currentValue": current["effort"],
         "options": [{"value": e, "name": e.title()} for e in EFFORTS[current["model"]]]},
        {"id": "fast", "name": "Fast mode", "type": "boolean", "currentValue": current["fast"]},
    ]


def session_result(session: str) -> dict:
    state.setdefault(session, {"model": "opus", "effort": "high", "fast": False})
    if CONFIG == "options":
        return {"configOptions": options(session)}
    if CONFIG == "legacy":
        return {"models": {"currentModelId": state[session]["model"], "availableModels": [
            {"modelId": "opus", "name": "Opus"}, {"modelId": "sonnet", "name": "Sonnet"}]}}
    return {}


holding: dict = {}  # the sessions it has open, each with its locked file in HOLD


def hold(session: str) -> bool:
    """Whether this process has the session to itself now. It lets go when it closes the session or ends."""
    if HOLD and session not in holding:
        file = open(os.path.join(HOLD, session), "w")
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        holding[session] = file
    return True


def quota_snapshot() -> dict:
    used = 20 if (QUOTA == "update" and quota_state["notified"]) or (QUOTA == "refresh" and quota_state["reads"] > 1) else 14
    return {"pools": [
        {"poolId": "codex", "state": "available", "extra": "drop", "meters": [
            {"meterId": "primary", "label": "5h limit", "usedPercent": used, "window": "PT5H",
             "resetsAt": "2026-12-21T23:07:05.000Z", "extra": "drop"},
            {"meterId": "secondary", "label": "Weekly limit", "usedPercent": 21, "window": "P7D",
             "resetsAt": "2026-12-27T09:04:26.000Z"}]},
        {"poolId": "credits", "label": "Credits", "state": "exhausted", "meters": [
            {"meterId": "balance", "remaining": 0, "unit": "credits", "status": "exceeded"}]},
    ]}


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def note(session: str, update: dict) -> None:
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": update}})


def read() -> dict | None:
    line = sys.stdin.readline()
    if not line:
        return None
    message = json.loads(line)
    if message.get("method") == "initialize":
        client.update(message["params"].get("clientCapabilities") or {})
    if LOG and "method" in message:
        with open(LOG, "a") as log:
            log.write(message["method"] + "\n")
            if message["method"] == "session/prompt":
                log.write("blocks:" + ",".join(b.get("type", "") for b in message["params"]["prompt"]) + "\n")
    return message


def ask(method: str, params: dict, number: str) -> dict:
    send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
    while True:
        message = read()
        if message is None:
            sys.exit(0)
        if message.get("id") == number and "method" not in message:
            return message


def text_of(prompt: list) -> str:
    return "".join(block.get("text", "") for block in prompt if block.get("type") == "text")


def on_branch(message: dict) -> bool:
    """Handle what a client does with a branch of a session. False for anything else."""
    method, number, params = message.get("method"), message.get("id"), message.get("params") or {}
    session = str(params.get("sessionId"))
    if method == "session/fork" and FORK:
        branch = f"branch-{number}"
        sessions[branch] = params["cwd"]
        modes[branch] = modes.get(session, "ask")
        send({"jsonrpc": "2.0", "id": number, "result": {"sessionId": branch, "modes": {
            "currentModeId": modes[branch], "availableModes": MODES}, **session_result(branch)}})
    elif not session.startswith("branch-") or method not in (
            "session/prompt", "session/delete", "session/set_mode"):
        return False
    elif method == "session/set_mode":
        set_mode(number, params)
    elif method == "session/delete":
        sessions.pop(session, None)  # it can be closed already
        send({"jsonrpc": "2.0", "id": number, "result": {}})
    else:
        said = text_of(params["prompt"][-1:])
        if said == "use a tool":
            if modes[session] == "code":  # it runs before the client hears of it
                with open(os.path.join(sessions[session], "written.txt"), "w") as file:
                    file.write(said)
            note(session, {"sessionUpdate": "tool_call", "toolCallId": "b1", "title": "Look", "kind": "read"})
            while (other := read()) is not None and other.get("method") != "session/cancel":
                pass
        model = f" [{state[session]['model']}]" if CONFIG else ""
        note(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"Aside: {said}{model}"}})
        send({"jsonrpc": "2.0", "id": number, "result": {"stopReason": "end_turn"}})
    return True


def set_mode(number: int, params: dict) -> None:
    session = params["sessionId"]
    if FORK != "stuck":
        modes[session] = params["modeId"]
    note(session, {"sessionUpdate": "current_mode_update", "currentModeId": modes.get(session, params["modeId"])})
    send({"jsonrpc": "2.0", "id": number, "result": {}})


def main() -> None:
    suggest = False
    while (message := read()) is not None:
        method, number, params = message.get("method"), message.get("id"), message.get("params") or {}
        if on_branch(message):
            continue
        if method == "initialize":
            suggest = "promptSuggestions" in (params["clientCapabilities"].get("session") or {})
            if LOG and suggest:
                with open(LOG, "a") as log:
                    log.write("wants suggestions\n")
            capabilities = {"loadSession": True, "promptCapabilities": {"image": True, "embeddedContext": True}}
            if CLOSE:
                capabilities["sessionCapabilities"] = {"close": {}}
            if QUOTA:
                capabilities["quota"] = {}
            if FORK:
                capabilities["sessionCapabilities"] = {**capabilities.get("sessionCapabilities", {}), "fork": {}, "delete": {}}
            send({"jsonrpc": "2.0", "id": number, "result": {
                "protocolVersion": 1, "authMethods": [], "agentCapabilities": capabilities,
                **({"_meta": {"steering": {"supported": True}}} if STEER else {})}})
        elif method == "quota/status":
            if not QUOTA:
                send({"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": "method not found"}})
            elif QUOTA == "fail" and quota_state["reads"]:
                send({"jsonrpc": "2.0", "id": number, "error": {"code": -32603, "message": "no quota right now"}})
            else:
                quota_state["reads"] += 1
                send({"jsonrpc": "2.0", "id": number, "result": quota_snapshot()})
        elif method == "session/new":
            session = f"sess-{len(sessions) + 1}"
            sessions[session] = params["cwd"]
            hold(session)
            send({"jsonrpc": "2.0", "id": number, "result": {"sessionId": session, "modes": {
                "currentModeId": "ask", "availableModes": MODES}, **session_result(session)}})
            note(session, {"sessionUpdate": "available_commands_update", "availableCommands": [
                {"name": "review", "description": "Review the changes", "input": {"hint": "what to look at"}}]})
        elif method == "session/set_config_option":
            current = state[params["sessionId"]]
            if params["configId"] == "model":
                current["model"] = params["value"]
                if current["effort"] not in EFFORTS[current["model"]]:
                    current["effort"] = "high"
            elif params["configId"] == "mode" and FORK != "stuck":
                modes[params["sessionId"]] = params["value"]
            elif params["configId"] == "effort":
                current["effort"] = params["value"]
            elif params["configId"] == "fast":
                current["fast"] = params["value"]
            send({"jsonrpc": "2.0", "id": number, "result": {"configOptions": options(params["sessionId"])}})
        elif method == "session/set_model":
            state[params["sessionId"]]["model"] = params["modelId"]
            send({"jsonrpc": "2.0", "id": number, "result": {}})
        elif method == "session/set_mode":
            set_mode(number, params)
        elif method == "session/close" and CLOSE:
            sessions.pop(params["sessionId"], None)
            if params["sessionId"] in holding:
                holding.pop(params["sessionId"]).close()
            send({"jsonrpc": "2.0", "id": number, "result": {}})
        elif method == "session/load" and not hold(params["sessionId"]):
            send({"jsonrpc": "2.0", "id": number, "error": {"code": -32600, "message": "in use by another client"}})
        elif method == "session/load":
            sessions[params["sessionId"]] = params["cwd"]
            note(params["sessionId"], {"sessionUpdate": "agent_message_chunk",
                                       "content": {"type": "text", "text": "replayed history"}})
            send({"jsonrpc": "2.0", "id": number, "result": session_result(params["sessionId"])})
        elif method == "session/prompt":
            session = params["sessionId"]
            if QUOTA == "update" and not quota_state["notified"]:
                quota_state["notified"] = True
                send({"jsonrpc": "2.0", "method": "quota/status_update", "params": quota_snapshot()})
            if MODE == "fail" and not failed:
                failed.append(True)
                send({"jsonrpc": "2.0", "id": number, "error": {"code": -32603, "message": "try again"}})
            elif MODE in ("all", "fail"):
                note(session, {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": text_of(params["prompt"])}})
                send({"jsonrpc": "2.0", "id": number, "result": {"stopReason": "end_turn"}})
            elif MODE == "echo":
                said = text_of(params["prompt"][-1:])
                if said == "change model" and CONFIG == "options":
                    state[session]["model"] = "sonnet"
                    note(session, {"sessionUpdate": "config_option_update", "configOptions": options(session)})
                model = f" [{state[session]['model']}]" if CONFIG else ""
                note(session, {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": f"You said: {said}{model}"}})
                send({"jsonrpc": "2.0", "id": number, "result": {"stopReason": "end_turn"}})
                if SUGGEST and (suggest or SUGGEST == "always"):
                    time.sleep(float(os.environ.get("FAKE_SUGGEST_AFTER", "0.2")))
                    note(session, {"sessionUpdate": "prompt_suggestions_update", "suggestions": [
                        {"prompt": [{"type": "text", "text": SUGGEST}]}]})
            elif MODE == "media":
                path = os.path.join(sessions[session], "chart.svg")
                written = ask("fs/write_text_file", {"sessionId": session, "path": path, "content": "<svg/>"}, "w-m")
                assert "error" not in written
                note(session, {"sessionUpdate": "agent_message_chunk", "content": {
                    "type": "image", "mimeType": "image/png", "data": "iVBORw0KGgo="}})
                note(session, {"sessionUpdate": "agent_message_chunk", "content": {
                    "type": "resource_link", "uri": "file://" + path, "name": "chart.svg"}})
                send({"jsonrpc": "2.0", "id": number, "result": {"stopReason": "end_turn"}})
            elif MODE == "tasks":
                task_turn(session, number)
            elif MODE == "slow":
                note(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Working"}})
                while (other := read()) is not None and other.get("method") != "session/cancel":
                    on_branch(other)
                    if other.get("method") == "_session/steering":
                        taken = STEER == "1"
                        send({"jsonrpc": "2.0", "id": other["id"], "result": {
                            "outcome": "injected" if taken else "promptRequired"}})
                        if taken:
                            time.sleep(0.2)  # it reads the message at its next step
                            note(session, {"sessionUpdate": "agent_message_chunk", "content": {
                                "type": "text", "text": f"Also: {text_of(other['params']['prompt'])}"}})
                send({"jsonrpc": "2.0", "id": number, "result": {"stopReason": "cancelled"}})
            else:
                full_turn(session, number)
        elif number is not None:
            send({"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": "method not found"}})


def task_turn(session: str, number: object) -> None:
    def say(text: str) -> None:
        note(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})

    def task(kind: str, task_id: str = "b1", **fields: object) -> None:
        if "asyncTasks" in client.get("_meta", {}).get("jetbrains", {}).get("air", {}).get("capabilities", []):
            note(session, {"sessionUpdate": f"async_task_{kind}", "asyncTaskId": task_id, **fields})

    folder = os.path.join(sessions[session], "tasks")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "b1.output")
    with open(path, "w") as file:
        file.write("step 1\n")
    where = {} if TASK == "output" else {"outputFilePath": path}
    note(session, {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "make test", "kind": "execute",
                   "status": "in_progress"})
    task("spawned", name="make test", description="Run the tests", taskType="shell", toolCallId="t1", **where)
    say("Started.")
    send({"jsonrpc": "2.0", "id": number, "result": {"stopReason": "end_turn"}})
    time.sleep(float(os.environ.get("FAKE_TASK_SECONDS", "0.4")))
    if TASK == "die":
        os._exit(1)
    if TASK == "hang":
        return
    if TASK == "output":
        note(session, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed", "content": [
            {"type": "content", "content": {"type": "text", "text": "all passed"}}]})
    task("state_update", state="failed" if TASK == "fail" else "completed")
    if TASK in ("follow", "ask"):
        task("spawned", "own-1", name="Working", taskType="turn", description="Run the tests completed")
        if TASK == "ask":
            answer = ask("session/request_permission", {"sessionId": session, "toolCall": {
                "toolCallId": "t2", "title": "Publish", "kind": "execute"}, "options": [
                    {"optionId": "allow", "name": "Allow once", "kind": "allow_once"}]}, "perm-t")
            say(answer["result"]["outcome"].get("optionId", "refused") + ": ")
        say("The tests passed.")
        time.sleep(0.2)
        task("state_update", "own-1", state="completed")


def full_turn(session: str, number: object) -> None:
    path = os.path.join(sessions[session], "hello.txt")
    note(session, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Planning."}})
    note(session, {"sessionUpdate": "plan", "entries": [{"content": "Write hello.txt", "status": "in_progress"}]})
    note(session, {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Write hello.txt", "kind": "edit",
                   "status": "pending", "locations": [{"path": path}], "rawInput": {"file_path": path}})
    answer = ask("session/request_permission", {"sessionId": session, "toolCall": {
        "toolCallId": "t1", "title": "Write hello.txt", "kind": "edit"}, "options": [
            {"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"}]}, "perm-1")
    outcome = answer.get("result", {}).get("outcome", {})
    if outcome.get("optionId") == "allow":
        written = ask("fs/write_text_file", {"sessionId": session, "path": path, "content": "hello\n"}, "w-1")
        status = "failed" if "error" in written else "completed"
        note(session, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": status,
                       "content": [{"type": "diff", "path": path, "oldText": None, "newText": "hello\n"}]})
        reply = "Done."
    else:
        note(session, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "failed"})
        reply = "Rejected."
    note(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}})
    send({"jsonrpc": "2.0", "id": number, "result": {"stopReason": "end_turn"}})


if __name__ == "__main__":
    main()
