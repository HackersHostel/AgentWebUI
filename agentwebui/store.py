"""Chats, messages, attached files, projects, tags and cached agent options in one SQLite file. Calls are short and local,
so they run on the event loop.

Messages form a tree: each one records the message it follows (`parent`), and a chat points at the last message of
the thread on screen (`leaf`). Editing a message or regenerating a reply adds a sibling instead of replacing it."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO, Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL CHECK (kind IN ('model', 'agent')),
    target TEXT NOT NULL,
    cwd TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL DEFAULT '',
    parts TEXT NOT NULL DEFAULT '[]',
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT 'application/octet-stream',
    size INTEGER NOT NULL DEFAULT 0,
    origin TEXT NOT NULL DEFAULT 'upload',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    folder TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    config TEXT NOT NULL DEFAULT '{}',
    instructions TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tags (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    color TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_tags (
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (chat_id, tag_id)
);
CREATE TABLE IF NOT EXISTS project_tags (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (project_id, tag_id)
);
CREATE TABLE IF NOT EXISTS tasks (
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    state TEXT NOT NULL,
    tool TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    output TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    ended_at REAL,
    PRIMARY KEY (chat_id, id)
);
CREATE TABLE IF NOT EXISTS agent_options (
    agent_id TEXT PRIMARY KEY,
    options TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_quota (
    agent_id TEXT PRIMARY KEY,
    quota TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages (chat_id, id);
CREATE INDEX IF NOT EXISTS chats_updated ON chats (updated_at DESC);
CREATE INDEX IF NOT EXISTS files_chat ON files (chat_id);
CREATE INDEX IF NOT EXISTS chat_tags_tag ON chat_tags (tag_id);
CREATE INDEX IF NOT EXISTS project_tags_tag ON project_tags (tag_id);
"""

# Columns added after the first release, so an existing chats.db gains them on start.
COLUMNS = {
    "chats": [("replying", "INTEGER NOT NULL DEFAULT 0"),  # the message a reply is running for
              ("config", "TEXT NOT NULL DEFAULT '{}'"), ("pinned", "INTEGER NOT NULL DEFAULT 0"),
              ("archived", "INTEGER NOT NULL DEFAULT 0"), ("project_id", "TEXT NOT NULL DEFAULT ''"),
              ("leaf", "INTEGER NOT NULL DEFAULT 0"),
              ("asks", "INTEGER NOT NULL DEFAULT 0"),
              ("unread", "INTEGER NOT NULL DEFAULT 0"),
              ("queue", "TEXT NOT NULL DEFAULT '[]'"),
              ("suggestion", "TEXT NOT NULL DEFAULT ''"),  # the next message its agent suggests
              ("answering", "TEXT NOT NULL DEFAULT ''"),  # the server whose reply is running
              ("server", "TEXT NOT NULL DEFAULT ''")],  # the server that replied last, or has its agent session open since
    "messages": [("parent", "INTEGER NOT NULL DEFAULT 0")],
}
CHAT_FIELDS = ("title", "session_id", "target", "config", "pinned", "archived", "project_id", "leaf", "asks",
               "unread", "queue", "server", "suggestion")
TAG_COLORS = ("blue", "green", "orange", "purple", "red", "teal", "yellow", "pink", "gray")  # --tag-* in tokens.css


@contextmanager
def _one_at_a_time(folder: Path | None) -> Iterator[None]:
    """Servers that start together set up the database one after the other. SQLite doesn't wait for another one to
    switch to WAL, and two that both miss a column would both add it."""
    if folder is None:
        yield
        return
    lock = os.open(folder, os.O_RDONLY)
    try:
        with suppress(OSError):  # a file system without locks
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)  # and with it the lock


class Store:
    def __init__(self, path: Path | str) -> None:
        self.server = secrets.token_hex(8)  # names this process where several share the file
        # The servers that run now, each with a file it keeps locked. None: this system can't tell, so there is only one.
        self.servers = Path(path).parent / "servers" if fcntl and str(path) != ":memory:" else None
        self.lock: IO[str] | None = None
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with _one_at_a_time(Path(path).parent if self.servers else None):
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        for table, columns in COLUMNS.items():
            have = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
            for name, spec in columns:
                if name in have:
                    continue
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {spec}")
                if (table, name) == ("messages", "parent"):  # older chats are one straight thread
                    self.db.execute("UPDATE messages SET parent = COALESCE((SELECT MAX(m.id) FROM messages m WHERE "
                                    "m.chat_id = messages.chat_id AND m.id < messages.id), 0)")
                if (table, name) == ("chats", "leaf"):
                    self.db.execute("UPDATE chats SET leaf = COALESCE((SELECT MAX(id) FROM messages m WHERE "
                                    "m.chat_id = chats.id), 0)")

    def close(self) -> None:
        self.db.close()
        if self.lock and self.servers:
            (self.servers / self.server).unlink(missing_ok=True)
            self.lock.close()
            self.lock = None

    # --- chats ---
    def list_chats(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM chats ORDER BY pinned DESC, updated_at DESC").fetchall()
        return [_chat(row) for row in rows]

    def get_chat(self, chat_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return _chat(row) if row else None

    def session_chats(self, target: str, session_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM chats WHERE kind = 'agent' AND target = ? AND session_id = ?",
                               (target, session_id)).fetchall()
        return [_chat(row) for row in rows]

    def create_chat(self, kind: str, target: str, cwd: str = "", title: str = "", config: dict | None = None,
                    project_id: str = "", prefix: str = "") -> dict[str, Any]:
        now = time.time()
        chat_id = prefix + secrets.token_hex(8)
        self.db.execute("INSERT INTO chats (id, title, kind, target, cwd, config, project_id, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (chat_id, title, kind, target, cwd, json.dumps(config or {}), project_id, now, now))
        return self.get_chat(chat_id)  # type: ignore[return-value]

    def update_chat(self, chat_id: str, touch: bool = True, **fields: Any) -> None:
        allowed = {key: (json.dumps(value) if key == "config" else value)
                   for key, value in fields.items() if key in CHAT_FIELDS}
        if touch:
            allowed["updated_at"] = time.time()
        if not allowed:
            return
        assignments = ", ".join(f"{key} = ?" for key in allowed)
        self.db.execute(f"UPDATE chats SET {assignments} WHERE id = ?", (*allowed.values(), chat_id))

    def delete_chat(self, chat_id: str) -> list[str]:
        """Remove the chat; the ids of its files are returned so their bytes can go too."""
        files = [row["id"] for row in self.db.execute("SELECT id FROM files WHERE chat_id = ?", (chat_id,))]
        self.db.execute("DELETE FROM files WHERE chat_id = ?", (chat_id,))
        self.db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        return files

    def search(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        """Chats whose title or messages contain `query`, newest first, with a snippet around the first hit."""
        needle = query.strip()
        if not needle:
            return []
        like = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self.db.execute(
            "SELECT c.*, (SELECT content FROM messages m WHERE m.chat_id = c.id AND m.content LIKE ? ESCAPE '\\' "
            "ORDER BY m.id LIMIT 1) AS hit FROM chats c WHERE c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM "
            "messages m WHERE m.chat_id = c.id AND m.content LIKE ? ESCAPE '\\') ORDER BY c.updated_at DESC LIMIT ?",
            (like, like, like, limit)).fetchall()
        out = []
        for row in rows:
            chat = _chat(row)
            hit = chat.pop("hit") or ""
            snippet = ""
            if hit and needle.lower() not in chat["title"].lower():
                at = hit.lower().find(needle.lower())
                start = max(at - 40, 0)
                snippet = ("…" if start else "") + " ".join(hit[start:at + len(needle) + 60].split()) + "…"
            out.append({**chat, "snippet": snippet, "in_title": needle.lower() in chat["title"].lower()})
        return out

    def clone_chat(self, chat_id: str, title: str, upto: int | None = None,
                   agent: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """A copy of the thread on screen (up to and including `upto`), as a new chat with no agent session.
        With `agent` (`target`, `cwd`, `config`) the copy is for that agent, and its messages are marked `carried`."""
        chat = self.get_chat(chat_id)
        if chat is None:
            return None
        to = {"kind": "agent", **agent} if agent else chat
        copy = self.create_chat(to["kind"], to["target"], to["cwd"], title, to["config"], chat["project_id"])
        for message in self.messages(chat_id):
            meta = {k: v for k, v in message["meta"].items() if k != "carried"} | ({"carried": True} if agent else {})
            self.add_message(copy["id"], message["role"], message["content"], message["parts"], meta)
            if message["id"] == upto:
                break
        self.set_chat_tags(copy["id"], self.chat_tags(chat_id))
        return self.get_chat(copy["id"])

    def set_replying(self, chat_id: str, message_id: int) -> None:
        """Note that a reply to this message is running. Saving the reply clears it."""
        self.db.execute("UPDATE chats SET replying = ? WHERE id = ?", (message_id, chat_id))

    def interrupted(self) -> list[tuple[str, int]]:
        """The chats whose reply never ended because its server is gone, each with the message it was for. A chat is
        listed once, also when several servers ask."""
        rows = self.db.execute("SELECT id, replying, answering FROM chats WHERE replying").fetchall()
        return [(row["id"], row["replying"]) for row in rows if not self.runs(row["answering"]) and self.db.execute(
            "UPDATE chats SET replying = 0, answering = '' WHERE id = ? AND replying = ? AND answering = ?",
            tuple(row)).rowcount]

    # --- several servers on one file: only one of them answers in a chat at a time ---
    def claim(self, chat_id: str, column: str = "answering") -> bool:
        """Take the chat for a reply. False while another server answers in it. With `server` as the column, take only
        its agent session, to load it without a reply. False while the server that has it runs."""
        self._announce()
        row = self.db.execute(f"SELECT {column} AS now FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if row is None or (row["now"] != self.server and self.runs(row["now"])):
            return False
        return self.db.execute(f"UPDATE chats SET {column} = ? WHERE id = ? AND {column} = ?",
                               (self.server, chat_id, row["now"])).rowcount > 0

    def release(self, chat_id: str) -> None:
        self.db.execute("UPDATE chats SET answering = '' WHERE id = ? AND answering = ?", (chat_id, self.server))

    def elsewhere(self) -> set[str]:
        """The chats another server is answering in."""
        rows = self.db.execute("SELECT id, answering FROM chats WHERE answering NOT IN ('', ?)", (self.server,))
        return {row["id"] for row in rows.fetchall() if self.runs(row["answering"])}

    def continued(self, sessions: list[str]) -> set[tuple[str, str]]:
        """Which of these agent sessions another server has gone on with, each with its agent."""
        marks = ", ".join("?" * len(sessions))
        rows = self.db.execute(f"SELECT target, session_id FROM chats WHERE session_id IN ({marks}) AND "
                               "(answering NOT IN ('', ?) OR (answering = '' AND server NOT IN ('', ?)))",
                               (*sessions, self.server, self.server))
        return {(row["target"], row["session_id"]) for row in rows}

    def _announce(self) -> None:
        """Hold a lock for as long as this server runs. The system drops it when the process ends, however it ends."""
        if self.lock or self.servers is None:
            return
        self.servers.mkdir(exist_ok=True)
        new = self.servers / f".{self.server}"
        self.lock = new.open("w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            new.rename(self.servers / self.server)  # only now can another server find it, and it is locked
            for left in self.servers.glob("[!.]*"):  # a server that was killed leaves its file
                self.runs(left.name)
        except OSError:  # a file system without locks
            new.unlink(missing_ok=True)
            self.servers = None

    def runs(self, server: str) -> bool:
        """Whether that server still runs."""
        if server == self.server:
            return True
        if not server or self.servers is None:
            return False
        try:
            with (self.servers / server).open() as file:
                fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        (self.servers / server).unlink(missing_ok=True)
        return False

    def suggestion(self, chat_id: str) -> str:
        """The next message its agent suggested, until a reply starts."""
        row = self.db.execute("SELECT suggestion FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return row["suggestion"] if row else ""

    # --- messages ---
    def _all(self, chat_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()
        return [_message(row) for row in rows]

    def _thread(self, chat_id: str) -> list[dict[str, Any]]:
        """The thread on screen, oldest first: only each message's `id` and its `siblings` (other versions) by id."""
        everything = [dict(row) for row in self.db.execute(
            "SELECT id, parent, role FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,))]
        if not everything:
            return []
        by_id = {m["id"]: m for m in everything}
        versions: dict[tuple[int, str], list[int]] = {}
        for m in everything:
            versions.setdefault((m["parent"], m["role"]), []).append(m["id"])
        chat = self.get_chat(chat_id)
        node = by_id.get(chat["leaf"] if chat else None) or everything[-1]
        thread = []
        while node is not None:
            thread.append({"id": node["id"], "siblings": versions[node["parent"], node["role"]]})
            node = by_id.get(node["parent"])
        thread.reverse()
        return thread

    def _read(self, chat_id: str, thread: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not thread:
            return []
        rows = self.db.execute("SELECT * FROM messages WHERE chat_id = ? AND id BETWEEN ? AND ?",
                               (chat_id, thread[0]["id"], thread[-1]["id"]))
        wanted = {m["id"] for m in thread}
        found = {row["id"]: _message(row) for row in rows if row["id"] in wanted}
        return [{**found[m["id"]], "siblings": list(m["siblings"])} for m in thread]

    def messages(self, chat_id: str) -> list[dict[str, Any]]:
        """The thread on screen, oldest first. Each message lists its siblings (other versions) by id."""
        return self._read(chat_id, self._thread(chat_id))

    def newest(self, chat_id: str, limit: int, start: int | None = None,
               before: int | None = None) -> tuple[list[dict[str, Any]], int]:
        """The last `limit` messages of the thread (0: all), and how many came earlier. With `start`, at least from that
        message on; with `before`, only what came before that message."""
        thread = self._thread(chat_id)
        at = {m["id"]: i for i, m in enumerate(thread)}
        if before is not None:
            thread = thread[:at.get(before, 0)]
        first = max(0, len(thread) - limit) if limit else 0
        if start in at:
            first = min(first, at[start])
        return self._read(chat_id, thread[first:]), first

    def get_message(self, chat_id: str, message_id: int) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM messages WHERE chat_id = ? AND id = ?", (chat_id, message_id)).fetchone()
        return _message(row) if row else None

    def add_message(self, chat_id: str, role: str, content: str, parts: list | None = None,
                    meta: dict | None = None, parent: int | None = None) -> dict[str, Any]:
        """Add a message after `parent` (the end of the thread on screen when None) and show its thread."""
        now = time.time()
        if parent is None:
            chat = self.get_chat(chat_id)
            thread = self.messages(chat_id) if chat else []
            parent = thread[-1]["id"] if thread else 0
        cursor = self.db.execute(
            "INSERT INTO messages (chat_id, role, content, parts, meta, parent, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, role, content, json.dumps(parts or []), json.dumps(meta or {}), parent, now))
        self.db.execute("UPDATE chats SET updated_at = ?, leaf = ?, replying = 0 WHERE id = ?", (now, cursor.lastrowid, chat_id))
        row = self.db.execute("SELECT * FROM messages WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _message(row)

    def show_version(self, chat_id: str, message_id: int) -> bool:
        """Show the thread through `message_id`: the newest path below it becomes the chat's leaf."""
        everything = self._all(chat_id)
        if not any(m["id"] == message_id for m in everything):
            return False
        leaf = message_id
        while True:
            children = [m["id"] for m in everything if m["parent"] == leaf]
            if not children:
                break
            leaf = max(children)
        self.db.execute("UPDATE chats SET leaf = ? WHERE id = ?", (leaf, chat_id))
        return True

    # --- files people attach and agents produce ---
    def add_file(self, chat_id: str, name: str, mime: str, size: int, origin: str = "upload") -> dict[str, Any]:
        file_id = secrets.token_hex(12)
        self.db.execute("INSERT INTO files (id, chat_id, name, mime, size, origin, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (file_id, chat_id, name, mime, size, origin, time.time()))
        return self.get_file(file_id)  # type: ignore[return-value]

    def get_file(self, file_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        return dict(row) if row else None

    def claim_files(self, file_ids: list[str], chat_id: str) -> None:
        for file_id in file_ids:
            self.db.execute("UPDATE files SET chat_id = ? WHERE id = ? AND chat_id = ''", (chat_id, file_id))

    # --- background tasks ---
    def save_task(self, chat_id: str, task: dict[str, Any]) -> None:
        self.db.execute("INSERT OR REPLACE INTO tasks (chat_id, id, name, state, tool, path, output, started_at, ended_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (chat_id, *(task[k] for k in (
                            "id", "name", "state", "tool", "path", "output", "started_at", "ended_at"))))

    def tasks(self, chat_id: str) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute("SELECT * FROM tasks WHERE chat_id = ? ORDER BY started_at", (chat_id,))]

    def clear_tasks(self, chat_id: str) -> None:
        """Forget the tasks that ended."""
        self.db.execute("DELETE FROM tasks WHERE chat_id = ? AND state != 'running'", (chat_id,))

    def lose_tasks(self, gone: bool = False, chat_id: str = "") -> list[str]:
        """After a restart: no agent is left that could report how a task ended. The chats that had one. With `gone`,
        only those whose server doesn't run any more; with `chat_id`, only that chat."""
        rows = self.db.execute("SELECT DISTINCT chat_id, server FROM tasks JOIN chats ON chats.id = chat_id "
                               "WHERE state = 'running'").fetchall()
        chats = [row["chat_id"] for row in rows if chat_id in ("", row["chat_id"]) and not (gone and self.runs(row["server"]))]
        for chat in chats:
            self.db.execute("UPDATE tasks SET state = 'lost', ended_at = ? WHERE state = 'running' AND chat_id = ?",
                            (time.time(), chat))
        return chats

    # --- projects ---
    def list_projects(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM projects ORDER BY name COLLATE NOCASE").fetchall()
        return [{**_project(row), "tags": self.project_tags(row["id"])} for row in rows]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return {**_project(row), "tags": self.project_tags(project_id)} if row else None

    def save_project(self, project_id: str | None, **fields: Any) -> dict[str, Any]:
        now = time.time()
        values = {key: (json.dumps(value) if key == "config" else value) for key, value in fields.items()
                  if key in ("name", "folder", "target", "config", "instructions")}
        if project_id is None:
            project_id = secrets.token_hex(6)
            self.db.execute("INSERT INTO projects (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                            (project_id, values.get("name", ""), now, now))
        if values:
            assignments = ", ".join(f"{key} = ?" for key in values)
            self.db.execute(f"UPDATE projects SET {assignments}, updated_at = ? WHERE id = ?",
                            (*values.values(), now, project_id))
        return self.get_project(project_id)  # type: ignore[return-value]

    def delete_project(self, project_id: str) -> bool:
        self.db.execute("UPDATE chats SET project_id = '' WHERE project_id = ?", (project_id,))
        return self.db.execute("DELETE FROM projects WHERE id = ?", (project_id,)).rowcount > 0

    # --- tags ---
    def list_tags(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT id, name, color FROM tags").fetchall()
        return sorted((dict(row) for row in rows), key=lambda tag: tag["name"].casefold())

    def save_tag(self, tag_id: str | None, **fields: str) -> dict[str, Any]:
        """Add a tag, or change its `name` or `color`. A new tag without a color gets the one used least."""
        if tag_id is None:
            tag_id = secrets.token_hex(6)
            used = [tag["color"] for tag in self.list_tags()]
            self.db.execute("INSERT INTO tags (id, name, color, created_at) VALUES (?, ?, ?, ?)",
                            (tag_id, fields["name"], fields.get("color") or min(TAG_COLORS, key=used.count), time.time()))
        else:
            for key in ("name", "color"):
                if key in fields:
                    self.db.execute(f"UPDATE tags SET {key} = ? WHERE id = ?", (fields[key], tag_id))
        return next(tag for tag in self.list_tags() if tag["id"] == tag_id)

    def delete_tag(self, tag_id: str) -> bool:
        return self.db.execute("DELETE FROM tags WHERE id = ?", (tag_id,)).rowcount > 0

    def chat_tags(self, chat_id: str) -> list[str]:
        return self._tags_of("chat", chat_id)

    def set_chat_tags(self, chat_id: str, tags: list[str]) -> None:
        self._set_tags("chat", chat_id, tags)

    def project_tags(self, project_id: str) -> list[str]:
        return self._tags_of("project", project_id)

    def set_project_tags(self, project_id: str, tags: list[str]) -> None:
        self._set_tags("project", project_id, tags)

    def _tags_of(self, kind: str, owner: str) -> list[str]:
        return [row["tag_id"] for row in self.db.execute(
            f"SELECT tag_id FROM {kind}_tags WHERE {kind}_id = ? ORDER BY rowid", (owner,))]

    def _set_tags(self, kind: str, owner: str, tags: list[str]) -> None:
        with self._together():
            self.db.execute(f"DELETE FROM {kind}_tags WHERE {kind}_id = ?", (owner,))
            self.db.executemany(f"INSERT INTO {kind}_tags ({kind}_id, tag_id) VALUES (?, ?)",
                                [(owner, tag) for tag in tags])

    @contextmanager
    def _together(self) -> Iterator[None]:
        """All the changes inside, or none of them."""
        self.db.execute("BEGIN")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- what each agent offers (model, effort, …), so the home screen can show it before a session exists ---
    def agent_options(self, agent_id: str) -> list[dict[str, Any]] | None:
        row = self.db.execute("SELECT options FROM agent_options WHERE agent_id = ?", (agent_id,)).fetchone()
        return json.loads(row["options"]) if row else None

    def set_agent_options(self, agent_id: str, options: list[dict[str, Any]]) -> None:
        self.db.execute("INSERT INTO agent_options (agent_id, options, updated_at) VALUES (?, ?, ?) ON CONFLICT"
                        "(agent_id) DO UPDATE SET options = excluded.options, updated_at = excluded.updated_at",
                        (agent_id, json.dumps(options), time.time()))

    def clear_agent_options(self, agent_id: str) -> None:
        self.db.execute("DELETE FROM agent_options WHERE agent_id = ?", (agent_id,))

    def agent_quota(self, agent_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT quota FROM agent_quota WHERE agent_id = ?", (agent_id,)).fetchone()
        return json.loads(row["quota"]) if row else None

    def set_agent_quota(self, agent_id: str, quota: dict[str, Any]) -> None:
        self.db.execute("INSERT INTO agent_quota (agent_id, quota, updated_at) VALUES (?, ?, ?) ON CONFLICT"
                        "(agent_id) DO UPDATE SET quota = excluded.quota, updated_at = excluded.updated_at",
                        (agent_id, json.dumps(quota), time.time()))

    def backup(self, target: Path) -> None:
        """A consistent copy of the database, safe while the server runs."""
        destination = sqlite3.connect(str(target))
        with destination:
            self.db.backup(destination)
        destination.close()


def _chat(row: sqlite3.Row) -> dict[str, Any]:
    chat = dict(row)
    chat.pop("replying", None)  # only for a restart: the server knows what is running
    chat.pop("suggestion", None)
    if "config" in chat:
        chat["config"] = json.loads(chat["config"] or "{}")
    if "queue" in chat:
        chat["queue"] = json.loads(chat["queue"])
    for key in ("pinned", "archived", "asks", "unread"):
        if key in chat:
            chat[key] = bool(chat[key])
    return chat


def _message(row: sqlite3.Row) -> dict[str, Any]:
    message = dict(row)
    message["parts"] = json.loads(message["parts"])
    message["meta"] = json.loads(message["meta"])
    return message


def _project(row: sqlite3.Row) -> dict[str, Any]:
    project = dict(row)
    project["config"] = json.loads(project["config"] or "{}")
    return project
