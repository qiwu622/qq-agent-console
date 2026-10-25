from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class BridgeStore:
    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def _init_schema(self):
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    umo TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    peer_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    public_session_id TEXT,
                    admin_session_id TEXT,
                    mode TEXT NOT NULL DEFAULT 'normal',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    umo TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    sender_name TEXT NOT NULL,
                    sent_at INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    UNIQUE(umo, message_id)
                );
                CREATE INDEX IF NOT EXISTS idx_messages_umo_id
                    ON messages(umo, id DESC);
                CREATE TABLE IF NOT EXISTS attachments (
                    id TEXT PRIMARY KEY,
                    message_row_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                    umo TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    mime_type TEXT,
                    size INTEGER,
                    source_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_attachments_umo
                    ON attachments(umo, created_at DESC);
                CREATE TABLE IF NOT EXISTS context_tokens (
                    token_hash TEXT PRIMARY KEY,
                    umo TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_context_tokens_expiry
                    ON context_tokens(expires_at);
                CREATE TABLE IF NOT EXISTS request_claims (
                    message_row_id INTEGER PRIMARY KEY,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sent_at INTEGER NOT NULL,
                    umo TEXT,
                    sender_id TEXT,
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS admin_bindings (
                    umo TEXT PRIMARY KEY,
                    project_id TEXT,
                    task_id TEXT,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS admin_tasks (
                    id TEXT PRIMARY KEY,
                    umo TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    session_id TEXT,
                    machine_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ready',
                    progress TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_admin_tasks_chat_project
                    ON admin_tasks(umo, project_id, updated_at DESC);
                """
            )
            columns = {row[1] for row in db.execute('PRAGMA table_info(context_tokens)')}
            if 'max_message_row_id' not in columns:
                db.execute('ALTER TABLE context_tokens ADD COLUMN max_message_row_id INTEGER')

    @staticmethod
    def workspace_id(umo: str) -> str:
        return hashlib.sha256(umo.encode("utf-8")).hexdigest()

    def ensure_chat(self, umo: str, scope: str, peer_id: str) -> dict:
        now = int(time.time())
        wid = self.workspace_id(umo)
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO chats(umo, scope, peer_id, workspace_id, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(umo) DO UPDATE SET
                    scope=excluded.scope,
                    peer_id=excluded.peer_id,
                    updated_at=excluded.updated_at
                """,
                (umo, scope, peer_id, wid, now, now),
            )
            row = db.execute("SELECT * FROM chats WHERE umo=?", (umo,)).fetchone()
        return dict(row)

    def get_chat(self, umo: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM chats WHERE umo=?", (umo,)).fetchone()
        return dict(row) if row else None

    def set_mode(self, umo: str, mode: str):
        with self._connect() as db:
            db.execute(
                "UPDATE chats SET mode=?, updated_at=? WHERE umo=?",
                (mode, int(time.time()), umo),
            )

    def set_session(self, umo: str, mode: str, session_id: str | None):
        if mode == "server":
            column = "admin_session_id"
        elif mode == "normal":
            column = "public_session_id"
        else:
            raise ValueError(f"会话模式 {mode!r} 必须使用独立的会话存储")
        with self._connect() as db:
            db.execute(
                f"UPDATE chats SET {column}=?, updated_at=? WHERE umo=?",
                (session_id, int(time.time()), umo),
            )

    def get_admin_binding(self, umo: str) -> dict:
        with self._connect() as db:
            row = db.execute("SELECT * FROM admin_bindings WHERE umo=?", (umo,)).fetchone()
        return dict(row) if row else {"umo": umo, "project_id": None, "task_id": None}

    def retire_offline_session(self, umo, mode, sid, detail, *, now=None):
        """Detach an abandoned binding, without approving/aborting/replaying it.

        Offline alone is insufficient: no known task may be executable or have
        a live lease. Old waiting/blocked tasks keep their records and session
        references, but do not own the next chat. Missing evidence fails closed.
        """
        now = time.time() if now is None else now
        column = {'server': 'admin_session_id', 'normal': 'public_session_id'}.get(mode)
        if not column or not sid or detail.get('active') is not False or detail.get('thinking') is not False:
            return False
        pending = (detail.get('agentState') or {}).get('requests') or {}
        unresolved = [r for r in pending.values()
                      if r.get('status') not in ('approved', 'denied', 'cancelled', 'completed')]
        if not unresolved or any(not isinstance(r.get('createdAt'), (int, float))
                                 or not 0 < r['createdAt'] / 1000 <= now - 300 for r in unresolved):
            return False
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                rows = db.execute('SELECT status,updated_at,lease_until FROM tracked_tasks WHERE session_id=?',
                                  (sid,)).fetchall()
            except sqlite3.OperationalError:
                return False
            if not rows or any(r['status'] not in ('waiting', 'blocked', 'completed', 'failed', 'cancelled', 'interrupted')
                               or r['updated_at'] is None or r['updated_at'] > now - 300
                               or r['lease_until'] is None or r['lease_until'] > now for r in rows):
                return False
            changed = db.execute(f'UPDATE chats SET {column}=NULL,updated_at=? WHERE umo=? AND {column}=?',
                                 (int(now), umo, sid)).rowcount
            if changed:
                db.execute('INSERT INTO audit_log(sent_at,umo,sender_id,action,detail) VALUES(?,?,?,?,?)',
                           (int(now), umo, '', 'offline_session_detached',
                            f'mode={mode} sid={sid}; nonexecuting tasks and old approval retained; no replay'))
            return bool(changed)

    def select_admin_project(self, umo: str, project_id: str) -> dict | None:
        now = time.time_ns()
        with self._connect() as db:
            task = db.execute(
                """
                SELECT * FROM admin_tasks
                WHERE umo=? AND project_id=?
                ORDER BY updated_at DESC, rowid DESC LIMIT 1
                """,
                (umo, project_id),
            ).fetchone()
            task_id = str(task["id"]) if task else None
            db.execute(
                """
                INSERT INTO admin_bindings(umo, project_id, task_id, updated_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(umo) DO UPDATE SET
                    project_id=excluded.project_id,
                    task_id=excluded.task_id,
                    updated_at=excluded.updated_at
                """,
                (umo, project_id, task_id, now),
            )
        return dict(task) if task else None

    def create_admin_task(
        self,
        umo: str,
        project_id: str,
        title: str,
        machine_name: str,
    ) -> dict:
        now = time.time_ns()
        task_id = uuid.uuid4().hex[:10]
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO admin_tasks(
                    id, umo, project_id, title, machine_name, status, progress,
                    created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, 'ready', '', ?, ?)
                """,
                (task_id, umo, project_id, title[:80], machine_name, now, now),
            )
            db.execute(
                """
                INSERT INTO admin_bindings(umo, project_id, task_id, updated_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(umo) DO UPDATE SET
                    project_id=excluded.project_id,
                    task_id=excluded.task_id,
                    updated_at=excluded.updated_at
                """,
                (umo, project_id, task_id, now),
            )
            row = db.execute("SELECT * FROM admin_tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row)

    def get_admin_task(self, task_id: str | None, umo: str | None = None) -> dict | None:
        if not task_id:
            return None
        with self._connect() as db:
            if umo is None:
                row = db.execute("SELECT * FROM admin_tasks WHERE id=?", (task_id,)).fetchone()
            else:
                row = db.execute(
                    "SELECT * FROM admin_tasks WHERE id=? AND umo=?",
                    (task_id, umo),
                ).fetchone()
        return dict(row) if row else None

    def current_admin_task(self, umo: str) -> dict | None:
        binding = self.get_admin_binding(umo)
        return self.get_admin_task(binding.get("task_id"), umo)

    def list_admin_tasks(self, umo: str, project_id: str, limit: int = 8) -> list[dict]:
        limit = max(1, min(int(limit), 20))
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT * FROM admin_tasks
                WHERE umo=? AND project_id=?
                ORDER BY updated_at DESC, rowid DESC LIMIT ?
                """,
                (umo, project_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_admin_task(self, task_id: str, **changes) -> dict | None:
        allowed = {"session_id", "status", "progress", "title", "machine_name"}
        values = {key: value for key, value in changes.items() if key in allowed}
        if not values:
            return self.get_admin_task(task_id)
        values["updated_at"] = time.time_ns()
        assignments = ", ".join(f"{key}=?" for key in values)
        with self._connect() as db:
            db.execute(
                f"UPDATE admin_tasks SET {assignments} WHERE id=?",
                (*values.values(), task_id),
            )
            row = db.execute("SELECT * FROM admin_tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def clear_admin_task_session(self, task_id: str):
        self.update_admin_task(task_id, session_id=None, status="ready", progress="")

    def add_message(
        self,
        *,
        umo: str,
        message_id: str,
        sender_id: str,
        sender_name: str,
        sent_at: int,
        text: str,
        attachments: list[dict],
    ) -> int:
        now = int(time.time())
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO messages(umo, message_id, sender_id, sender_name, sent_at, text, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(umo, message_id) DO UPDATE SET
                    sender_id=excluded.sender_id,
                    sender_name=excluded.sender_name,
                    sent_at=excluded.sent_at,
                    text=excluded.text
                """,
                (umo, message_id, sender_id, sender_name, sent_at, text, now),
            )
            row = db.execute(
                "SELECT id FROM messages WHERE umo=? AND message_id=?", (umo, message_id)
            ).fetchone()
            message_row_id = int(row["id"])
            existing = db.execute(
                "SELECT COUNT(*) AS n FROM attachments WHERE message_row_id=?",
                (message_row_id,),
            ).fetchone()["n"]
            if not existing:
                for source in attachments:
                    attachment_id = uuid.uuid4().hex
                    kind = str(source.get("componentType") or source.get("kind") or "file")
                    name = str(
                        source.get("name")
                        or source.get("filename")
                        or source.get("path")
                        or source.get("url")
                        or "attachment"
                    ).rsplit("/", 1)[-1][:255]
                    db.execute(
                        """
                        INSERT INTO attachments(
                            id, message_row_id, umo, kind, name, mime_type, size,
                            source_json, created_at
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            attachment_id,
                            message_row_id,
                            umo,
                            kind,
                            name,
                            source.get("mimeType"),
                            source.get("size"),
                            json.dumps(source, ensure_ascii=False),
                            now,
                        ),
                    )
        return message_row_id

    def request_claimed(self, message_row_id: int) -> bool:
        """Read deduplication before intake can change task membership."""
        with self._connect() as db:
            return db.execute('SELECT 1 FROM request_claims WHERE message_row_id=? AND created_at>=?',
                              (message_row_id, int(time.time()) - 86400)).fetchone() is not None

    def claim_request(self, message_row_id: int) -> bool:
        """Ignore adapter redeliveries, including after a process restart (24 hours)."""
        now = int(time.time())
        with self._connect() as db:
            db.execute('DELETE FROM request_claims WHERE created_at<?', (now - 86400,))
            cursor = db.execute(
                'INSERT OR IGNORE INTO request_claims(message_row_id, created_at) VALUES(?, ?)',
                (message_row_id, now),
            )
            return cursor.rowcount == 1

    def recent_messages(self, umo: str, limit: int = 30, *, max_message_row_id: int | None = None) -> list[dict]:
        limit = max(1, min(int(limit), 100))
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT * FROM (
                    SELECT * FROM messages WHERE umo=? AND (? IS NULL OR id<=?) ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (umo, max_message_row_id, max_message_row_id, limit),
            ).fetchall()
            result = [dict(row) for row in rows]
            for item in result:
                item["attachments"] = [
                    self._public_attachment(dict(att))
                    for att in db.execute(
                        "SELECT * FROM attachments WHERE message_row_id=? ORDER BY created_at",
                        (item["id"],),
                    ).fetchall()
                ]
        return result

    def message_detail(self, umo: str, message_id: str, *, max_message_row_id: int | None = None) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM messages WHERE umo=? AND message_id=? AND (? IS NULL OR id<=?)",
                (umo, message_id, max_message_row_id, max_message_row_id),
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            result["attachments"] = [
                self._public_attachment(dict(att))
                for att in db.execute(
                    "SELECT * FROM attachments WHERE message_row_id=? ORDER BY created_at",
                    (result["id"],),
                ).fetchall()
            ]
        return result

    @staticmethod
    def _public_attachment(item: dict) -> dict:
        return {
            "id": item["id"],
            "kind": item["kind"],
            "name": item["name"],
            "mime_type": item["mime_type"],
            "size": item["size"],
        }

    def attachment_source(self, umo: str, attachment_id: str, *, max_message_row_id: int | None = None) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM attachments WHERE umo=? AND id=? AND (? IS NULL OR message_row_id<=?)",
                (umo, attachment_id, max_message_row_id, max_message_row_id),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["source"] = json.loads(result.pop("source_json"))
        return result

    def issue_context_token(self, umo: str, ttl_seconds: int = 600, *, max_message_row_id: int | None = None) -> str:
        raw = secrets.token_urlsafe(36)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        now = int(time.time())
        with self._connect() as db:
            db.execute("DELETE FROM context_tokens WHERE expires_at<?", (now,))
            db.execute(
                "INSERT INTO context_tokens(token_hash, umo, expires_at, created_at, max_message_row_id) VALUES(?, ?, ?, ?, ?)",
                (digest, umo, now + max(60, ttl_seconds), now, max_message_row_id),
            )
        return raw

    def verify_context_token(self, raw: str) -> str | None:
        scope = self.context_token_scope(raw)
        return scope['umo'] if scope else None

    def context_token_scope(self, raw: str) -> dict | None:
        if not raw:
            return None
        digest = hashlib.sha256(raw.encode()).hexdigest()
        now = int(time.time())
        with self._connect() as db:
            row = db.execute(
                "SELECT umo, max_message_row_id FROM context_tokens WHERE token_hash=? AND expires_at>=?",
                (digest, now),
            ).fetchone()
        return dict(row) if row else None

    def revoke_context_token(self, raw: str):
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self._connect() as db:
            db.execute("DELETE FROM context_tokens WHERE token_hash=?", (digest,))

    def renew_context_token(self, raw: str, ttl_seconds: int = 600):
        digest = hashlib.sha256(raw.encode()).hexdigest()
        now = int(time.time())
        with self._connect() as db:
            return bool(db.execute('UPDATE context_tokens SET expires_at=? WHERE token_hash=? AND expires_at>=?',
                (now+max(60,ttl_seconds),digest,now)).rowcount)

    def audit(self, action: str, detail: str, *, umo: str = "", sender_id: str = ""):
        with self._connect() as db:
            db.execute(
                "INSERT INTO audit_log(sent_at, umo, sender_id, action, detail) VALUES(?, ?, ?, ?, ?)",
                (int(time.time()), umo, sender_id, action[:80], detail[:2000]),
            )
