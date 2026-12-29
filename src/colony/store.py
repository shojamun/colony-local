"""SQLite-backed task queue, message bus and small key-value state.

One file, WAL mode, no server: cheap enough to run forever and fast enough for dozens of
agents. Claims use a single atomic UPDATE ... RETURNING, so two workers can never get the
same task, even from separate processes. Every claim carries a lease; a crashed worker's
task goes back on the queue when the lease runs out.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from colony.schemas import Message, Result, Role, TaskSpec, TaskStatus, new_id

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id            TEXT PRIMARY KEY,
    role          TEXT NOT NULL,
    spec          TEXT NOT NULL,
    status        TEXT NOT NULL,
    priority      INTEGER NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    max_attempts  INTEGER NOT NULL,
    timeout_s     INTEGER NOT NULL,
    lease_owner   TEXT,
    lease_expires REAL,
    result        TEXT,
    error         TEXT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    chat_id       TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_claim ON tasks (status, role, priority, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_lease ON tasks (status, lease_expires);

-- `summary` stands for the first `summed` messages that were answered
CREATE TABLE IF NOT EXISTS chats (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    pinned     INTEGER NOT NULL DEFAULT 0,
    archived   INTEGER NOT NULL DEFAULT 0,
    summary    TEXT NOT NULL DEFAULT '',
    summed     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    sender     TEXT,
    recipient  TEXT,
    task_id    TEXT,
    body       TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_recipient ON messages (recipient, created_at);

CREATE TABLE IF NOT EXISTS claude_calls (
    ts      REAL NOT NULL,
    purpose TEXT NOT NULL,
    ok      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_claude_calls_ts ON claude_calls (ts);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class TaskRecord(BaseModel):
    id: str
    role: Role
    status: TaskStatus
    attempts: int
    max_attempts: int
    lease_owner: str | None
    error: str | None
    result: Result | None
    spec: TaskSpec
    created_at: float
    updated_at: float
    chat_id: str | None = None


class Store:
    def __init__(self, path: str | Path = ":memory:", clock: Callable[[], float] = time.time):
        self.clock = clock
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(path), check_same_thread=False, isolation_level=None, timeout=10.0
        )
        self._conn.row_factory = sqlite3.Row
        if str(path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.executescript(_SCHEMA)
        columns = {r["name"] for r in self._all("PRAGMA table_info(tasks)")}
        if "chat_id" not in columns:  # a store from before there were chats
            # several programs start at once, and one of them is first
            with contextlib.suppress(sqlite3.OperationalError):
                self._run("ALTER TABLE tasks ADD COLUMN chat_id TEXT")
        self._run("CREATE INDEX IF NOT EXISTS idx_tasks_chat ON tasks (chat_id, created_at)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- low-level helpers -------------------------------------------------------------

    def _all(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def _run(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    # -- tasks -------------------------------------------------------------------------

    def enqueue(self, spec: TaskSpec, chat_id: str | None = None) -> str:
        now = self.clock()
        self._run(
            "INSERT INTO tasks (id, role, spec, status, priority, max_attempts, timeout_s,"
            " created_at, updated_at, chat_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                spec.id,
                spec.role.value,
                spec.model_dump_json(),
                TaskStatus.QUEUED.value,
                spec.priority,
                spec.max_attempts,
                spec.timeout_s,
                now,
                now,
                chat_id,
            ),
        )
        return spec.id

    def start(self, spec: TaskSpec, worker_id: str) -> str:
        """Record a task that `worker_id` is already doing (a step inside a job it holds).

        Unlike enqueue + claim, no other worker can take it in between.
        """
        now = self.clock()
        self._run(
            "INSERT INTO tasks (id, role, spec, status, priority, attempts, max_attempts,"
            " timeout_s, lease_owner, lease_expires, created_at, updated_at)"
            " VALUES (?, ?, ?, 'running', ?, 1, ?, ?, ?, ?, ?, ?)",
            (
                spec.id,
                spec.role.value,
                spec.model_dump_json(),
                spec.priority,
                spec.max_attempts,
                spec.timeout_s,
                worker_id,
                now + spec.timeout_s,
                now,
                now,
            ),
        )
        return spec.id

    def claim(self, role: Role, worker_id: str) -> TaskSpec | None:
        """Atomically take the most urgent queued task for `role`, or None. The messages of one
        chat go one after the other, as each builds on the answer before it."""
        now = self.clock()
        row = self._one(
            "UPDATE tasks SET status = 'running', attempts = attempts + 1, lease_owner = ?,"
            " lease_expires = ? + timeout_s, updated_at = ?"
            " WHERE id = (SELECT id FROM tasks WHERE status = 'queued' AND role = ?"
            "             AND (chat_id IS NULL OR chat_id NOT IN (SELECT chat_id FROM tasks"
            "                  WHERE status = 'running' AND chat_id IS NOT NULL))"
            "             ORDER BY priority, created_at, rowid LIMIT 1)"
            " RETURNING spec",
            (worker_id, now, now, role.value),
        )
        return TaskSpec.model_validate_json(row["spec"]) if row else None

    def heartbeat(self, task_id: str, worker_id: str) -> bool:
        """Extend the lease. False means the worker lost the task and must stop."""
        now = self.clock()
        return (
            self._run(
                "UPDATE tasks SET lease_expires = ? + timeout_s, updated_at = ?"
                " WHERE id = ? AND status = 'running' AND lease_owner = ?",
                (now, now, task_id, worker_id),
            )
            == 1
        )

    def complete(self, task_id: str, worker_id: str, result: Result) -> bool:
        now = self.clock()
        return (
            self._run(
                "UPDATE tasks SET status = 'done', result = ?, error = NULL, lease_owner = NULL,"
                " lease_expires = NULL, updated_at = ?"
                " WHERE id = ? AND status = 'running' AND lease_owner = ?",
                (result.model_dump_json(), now, task_id, worker_id),
            )
            == 1
        )

    def fail(self, task_id: str, worker_id: str, error: str) -> TaskStatus | None:
        """Record a failure. Requeues if attempts remain, otherwise marks the task dead."""
        now = self.clock()
        row = self._one(
            "UPDATE tasks SET status = CASE WHEN attempts < max_attempts"
            " THEN 'queued' ELSE 'dead' END,"
            " error = ?, lease_owner = NULL, lease_expires = NULL, updated_at = ?"
            " WHERE id = ? AND status = 'running' AND lease_owner = ?"
            " RETURNING status",
            (error[:4000], now, task_id, worker_id),
        )
        return TaskStatus(row["status"]) if row else None

    def requeue_expired(self) -> list[tuple[str, TaskStatus]]:
        """Recover tasks whose worker stopped sending heartbeats."""
        now = self.clock()
        rows = self._all(
            "UPDATE tasks SET status = CASE WHEN attempts < max_attempts"
            " THEN 'queued' ELSE 'dead' END,"
            " error = 'lease expired', lease_owner = NULL, lease_expires = NULL, updated_at = ?"
            " WHERE status = 'running' AND lease_expires < ?"
            " RETURNING id, status",
            (now, now),
        )
        return [(r["id"], TaskStatus(r["status"])) for r in rows]

    def get(self, task_id: str) -> TaskRecord | None:
        row = self._one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return None if row is None else self._record(row)

    def children(self, parent_id: str) -> list[TaskRecord]:
        """Subtasks of a task (build and prove rounds), oldest first."""
        rows = self._all(
            "SELECT * FROM tasks WHERE json_extract(spec, '$.parent_id') = ?"
            " ORDER BY created_at, rowid",
            (parent_id,),
        )
        return [self._record(r) for r in rows]

    def _record(self, row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=row["id"],
            role=Role(row["role"]),
            status=TaskStatus(row["status"]),
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            lease_owner=row["lease_owner"],
            error=row["error"],
            result=Result.model_validate_json(row["result"]) if row["result"] else None,
            spec=TaskSpec.model_validate_json(row["spec"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            chat_id=row["chat_id"],
        )

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in TaskStatus}
        for row in self._all("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"):
            out[row["status"]] = row["n"]
        return out

    def finished_since(self, since: float) -> tuple[int, int]:
        """(tasks that ended since then, how many of those ran out of attempts)."""
        row = self._one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(status = 'dead'), 0) AS dead FROM tasks"
            " WHERE status IN ('done', 'dead') AND updated_at > ?",
            (since,),
        )
        return (int(row["n"]), int(row["dead"])) if row else (0, 0)

    def last_activity(self) -> float:
        """When any task last changed (submitted, claimed, finished), or 0 with none."""
        row = self._one("SELECT MAX(updated_at) AS t FROM tasks")
        return float(row["t"]) if row and row["t"] is not None else 0.0

    def recent_done(self, title_prefix: str, limit: int) -> list[TaskRecord]:
        """The latest finished manager tasks whose title starts with `title_prefix`, newest
        first."""
        rows = self._all(
            "SELECT * FROM tasks WHERE status = 'done' AND role = 'manager'"
            " AND json_extract(spec, '$.title') LIKE ? ORDER BY updated_at DESC LIMIT ?",
            (title_prefix.replace("%", "") + "%", limit),
        )
        return [self._record(r) for r in rows]

    def latest(self, role: Role, limit: int, having: str = "") -> list[TaskRecord]:
        """The newest tasks for `role`, whatever became of them, or with `having` in the result."""
        rows = self._all(
            "SELECT * FROM tasks WHERE role = ? AND (? = '' OR instr(result, ?))"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (role.value, having, having, limit),
        )
        return [self._record(r) for r in rows]

    def expired_running(self) -> int:
        row = self._one(
            "SELECT COUNT(*) AS n FROM tasks WHERE status = 'running' AND lease_expires < ?",
            (self.clock(),),
        )
        return int(row["n"]) if row else 0

    def end(self, task_id: str, result: Result) -> bool:
        """End an open task from outside, with what there is. Whoever works on it loses it."""
        now = self.clock()
        return (
            self._run(
                "UPDATE tasks SET status = 'done', result = ?, error = NULL, lease_owner = NULL,"
                " lease_expires = NULL, updated_at = ?"
                " WHERE id = ? AND status IN ('queued', 'running')",
                (result.model_dump_json(), now, task_id),
            )
            == 1
        )

    def holds(self, task_id: str, worker_id: str) -> bool:
        """Whether the task is still this worker's."""
        row = self._one(
            "SELECT 1 FROM tasks WHERE id = ? AND status = 'running' AND lease_owner = ?",
            (task_id, worker_id),
        )
        return row is not None

    def serving(self) -> bool:
        """Whether someone's request is being worked on."""
        row = self._one(
            "SELECT 1 FROM tasks WHERE status = 'running' AND role = 'front_desk'"
            " AND lease_expires > ? LIMIT 1",
            (self.clock(),),
        )
        return row is not None

    def version(self) -> tuple[int, int]:
        """Changes whenever anyone changes anything here, this program or another. Cheap."""
        with self._lock:
            other = self._conn.execute("PRAGMA data_version").fetchone()[0]
            return int(other), self._conn.total_changes

    # -- chats -------------------------------------------------------------------------

    def chat_new(self, title: str, created_at: float | None = None) -> str:
        chat_id = new_id()
        now = self.clock() if created_at is None else created_at
        self._run(
            "INSERT INTO chats (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (chat_id, title, now, now),
        )
        return chat_id

    def chat_get(self, chat_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM chats WHERE id = ?", (chat_id,))
        return dict(row) if row else None

    def chats(self, words: str = "", archived: bool = False, limit: int = 200) -> list[Any]:
        """Pinned ones first, then the latest. `words`: only those where they were said."""
        like = "%" + words.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        rows = self._all(
            "SELECT c.id, c.title, c.pinned, c.archived, c.created_at,"
            " MAX(c.updated_at, COALESCE(MAX(t.updated_at), 0)) AS updated_at,"
            " COUNT(t.id) AS messages,"
            " COALESCE(SUM(t.status IN ('queued', 'running')), 0) AS open"
            " FROM chats c LEFT JOIN tasks t ON t.chat_id = c.id"
            " WHERE c.archived = ? AND (? = '' OR c.title LIKE ? ESCAPE '!' OR c.id IN"
            "  (SELECT chat_id FROM tasks WHERE chat_id IS NOT NULL AND"
            "   (json_extract(spec, '$.instructions') LIKE ? ESCAPE '!'"
            "    OR json_extract(result, '$.output') LIKE ? ESCAPE '!')))"
            " GROUP BY c.id ORDER BY c.pinned DESC, updated_at DESC LIMIT ?",
            (int(archived), words, like, like, like, limit),
        )
        return [dict(r) for r in rows]

    def chat_set(self, chat_id: str, **fields: str | float) -> bool:
        known = {"title", "pinned", "archived", "summary", "summed"}
        if not fields or not fields.keys() <= known:
            raise ValueError(f"a chat has no {sorted(fields.keys() - known)}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        return self._run(f"UPDATE chats SET {sets} WHERE id = ?", (*fields.values(), chat_id)) == 1

    def turns(self, chat_id: str) -> list[TaskRecord]:
        """The messages of a chat with their answers, oldest first."""
        sql = "SELECT * FROM tasks WHERE chat_id = ? ORDER BY created_at, rowid"
        return [self._record(r) for r in self._all(sql, (chat_id,))]

    def same_request(self, words: str, since: float) -> list[TaskRecord]:
        """Finished requests in exactly these words, newest first."""
        rows = self._all(
            "SELECT * FROM tasks WHERE role = 'front_desk' AND status = 'done' AND updated_at > ?"
            " AND json_extract(spec, '$.instructions') = ? ORDER BY updated_at DESC LIMIT 5",
            (since, words),
        )
        return [self._record(r) for r in rows]

    def without_chat(self, role: Role) -> list[TaskRecord]:
        sql = "SELECT * FROM tasks WHERE role = ? AND chat_id IS NULL ORDER BY created_at, rowid"
        return [self._record(r) for r in self._all(sql, (role.value,))]

    def put_in_chat(self, task_id: str, chat_id: str) -> None:
        self._run("UPDATE tasks SET chat_id = ? WHERE id = ?", (chat_id, task_id))

    # -- messages ----------------------------------------------------------------------

    def post(self, msg: Message) -> str:
        self._run(
            "INSERT INTO messages (id, kind, sender, recipient, task_id, body, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                msg.id,
                msg.kind,
                msg.sender.value if msg.sender else None,
                msg.recipient.value if msg.recipient else None,
                msg.task_id,
                json.dumps(msg.body),
                msg.created_at,
            ),
        )
        return msg.id

    def inbox(self, recipient: Role | None, since: float = 0.0, limit: int = 50) -> list[Message]:
        if recipient is None:
            sql = "SELECT * FROM messages WHERE recipient IS NULL AND created_at > ?"
            params: tuple[Any, ...] = (since,)
        else:
            sql = "SELECT * FROM messages WHERE recipient = ? AND created_at > ?"
            params = (recipient.value, since)
        rows = self._all(sql + " ORDER BY created_at, rowid LIMIT ?", (*params, limit))
        return [
            Message(
                id=r["id"],
                kind=r["kind"],
                sender=Role(r["sender"]) if r["sender"] else None,
                recipient=Role(r["recipient"]) if r["recipient"] else None,
                task_id=r["task_id"],
                body=json.loads(r["body"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def unread(self, recipient: Role, first_look_s: float = 24 * 3600.0) -> list[Message]:
        """Notes for an agent since it last asked, and marks them read."""
        key, now = f"inbox:read:{recipient.value}", self.clock()
        since = float(self.kv_get(key) or now - first_look_s)
        self.kv_set(key, str(now))
        return self.inbox(recipient, since, limit=1000)

    # -- Claude usage + key/value ------------------------------------------------------

    def record_claude_call(self, purpose: str, ok: bool) -> None:
        self._run(
            "INSERT INTO claude_calls (ts, purpose, ok) VALUES (?, ?, ?)",
            (self.clock(), purpose, int(ok)),
        )

    def count_claude_calls(self, since: float) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM claude_calls WHERE ts >= ?", (since,))
        return int(row["n"]) if row else 0

    def kv_get(self, key: str) -> str | None:
        row = self._one("SELECT value FROM kv WHERE key = ?", (key,))
        return str(row["value"]) if row else None

    def kv_prefix(self, prefix: str) -> dict[str, str]:
        rows = self._all(
            "SELECT key, value FROM kv WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)
        )
        return {str(r["key"]): str(r["value"]) for r in rows}

    def kv_drop(self, key: str) -> None:
        self._run("DELETE FROM kv WHERE key = ?", (key,))

    def kv_set(self, key: str, value: str) -> None:
        self._run(
            "INSERT INTO kv (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
