from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet


def now_iso(value=None):
    return datetime.fromtimestamp(time.time() if value is None else float(value), timezone.utc).isoformat()


def identity(value):
    return hashlib.sha256(value.encode()).hexdigest()


class ApiFailure(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


class PanelState:
    """Own panel metadata separately; keep the bot's existing ledger authoritative."""
    def __init__(self, directory, bridge_db):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / 'panel.db'
        self.bridge_path = Path(bridge_db)
        key = self.directory / 'vault.key'
        if not key.exists():
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(Fernet.generate_key())
        key_bytes = key.read_bytes()
        self.vault = Fernet(key_bytes)
        self.receipt_key = hashlib.sha256(b'panel-save-receipts\0' + key_bytes).digest()
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS entities(kind TEXT,id TEXT,body TEXT NOT NULL,version INTEGER NOT NULL,secret BLOB,PRIMARY KEY(kind,id));
            CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,actor TEXT NOT NULL,csrf TEXT NOT NULL,expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY,request_id TEXT UNIQUE NOT NULL,identity TEXT NOT NULL,body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,actor TEXT,action TEXT,target TEXT,status TEXT,ip TEXT,created REAL);
            CREATE TABLE IF NOT EXISTS attempts(ip TEXT NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,scope TEXT,umo TEXT,harness TEXT,model TEXT,status TEXT,body TEXT,created REAL,updated REAL);
            CREATE TABLE IF NOT EXISTS runtime_bindings(umo TEXT PRIMARY KEY,profile_version INTEGER NOT NULL,harness TEXT NOT NULL,model TEXT NOT NULL,session_id TEXT NOT NULL,updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS profile_history(profile_id TEXT NOT NULL,version INTEGER NOT NULL,body TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(profile_id,version));
            CREATE TABLE IF NOT EXISTS provider_routes(id TEXT PRIMARY KEY,scope TEXT NOT NULL,body TEXT NOT NULL,secret BLOB NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS save_receipts(request_id TEXT PRIMARY KEY,identity TEXT NOT NULL,body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS profile_save_receipts(request_id TEXT PRIMARY KEY,identity TEXT NOT NULL,body TEXT NOT NULL);
            ''')
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA journal_mode=WAL')
            yield db
            db.commit()
        finally:
            db.close()

    @contextmanager
    def bridge(self, writable=False):
        if not self.bridge_path.exists():
            raise ApiFailure(503, 'LEDGER_UNAVAILABLE', '任务账本暂不可用')
        db = sqlite3.connect(str(self.bridge_path) if writable else self.bridge_path.as_uri() + '?mode=ro', uri=not writable, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            if writable:
                db.commit()
        finally:
            db.close()

    def list(self, kind):
        with self.db() as db:
            return [json.loads(row['body']) for row in db.execute('SELECT body FROM entities WHERE kind=? ORDER BY id', (kind,))]

    def get(self, kind, item_id, required=True):
        with self.db() as db:
            row = db.execute('SELECT body FROM entities WHERE kind=? AND id=?', (kind, item_id)).fetchone()
        if row is None:
            if required:
                raise ApiFailure(404, 'NOT_FOUND', '记录不存在')
            return None
        return json.loads(row['body'])

    def save_identity(self, request_id, payload):
        self.validate_save_id(request_id)
        # The payload can contain a credential. Persist only a keyed digest,
        # never a plaintext draft or a guessable credential hash.
        return hmac.new(self.receipt_key, json.dumps(payload, sort_keys=True, ensure_ascii=False).encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def validate_save_id(request_id):
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 160:
            raise ApiFailure(400, 'REQUEST_ID_REQUIRED', '保存操作必须携带有效 requestId')

    @staticmethod
    def receipt_table(kind):
        if kind not in ('provider', 'profile'):
            raise ValueError('Unsupported save receipt kind')
        return 'profile_save_receipts' if kind == 'profile' else 'save_receipts'

    def knowledge_receipt(self, db, request_id, fingerprint=None, required=True):
        self.validate_save_id(request_id)
        present = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='panel_knowledge_receipts'").fetchone()
        row = db.execute('SELECT identity,body FROM panel_knowledge_receipts WHERE request_id=?', (request_id,)).fetchone() if present else None
        if row is None:
            if required:
                raise ApiFailure(404, 'SAVE_UNKNOWN', '尚未查到资料操作凭据；不能据此断定操作失败')
            return None
        if fingerprint is not None and not hmac.compare_digest(row['identity'], fingerprint):
            raise ApiFailure(409, 'IDEMPOTENCY_CONFLICT', '相同资料操作编号不能用于不同请求')
        return json.loads(row['body'])

    def saved_request(self, request_id, fingerprint=None, required=True, *, kind='provider'):
        self.validate_save_id(request_id)
        table = self.receipt_table(kind)
        with self.db() as db:
            row = db.execute(f'SELECT identity,body FROM {table} WHERE request_id=?', (request_id,)).fetchone()
        if not row:
            if required:
                raise ApiFailure(404, 'SAVE_UNKNOWN', '尚未查到保存凭据；不能据此断定保存失败')
            return None
        if fingerprint is not None and not hmac.compare_digest(row['identity'], fingerprint):
            raise ApiFailure(409, 'IDEMPOTENCY_CONFLICT', '相同保存编号不能用于不同请求')
        return json.loads(row['body'])

    def put(self, kind, item_id, body, expected=None, secret=None, create=False, receipt=None, route=None):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if receipt is not None:
                request_id, fingerprint = receipt
                self.validate_save_id(request_id)
                table = self.receipt_table(kind)
                prior = db.execute(f'SELECT identity,body FROM {table} WHERE request_id=?', (request_id,)).fetchone()
                if prior:
                    if not hmac.compare_digest(prior['identity'], fingerprint):
                        raise ApiFailure(409, 'IDEMPOTENCY_CONFLICT', '相同保存编号不能用于不同请求')
                    return json.loads(prior['body'])
            old = db.execute('SELECT * FROM entities WHERE kind=? AND id=?', (kind, item_id)).fetchone()
            if create and old:
                raise ApiFailure(409, 'ALREADY_EXISTS', '记录已存在')
            if expected is not None and (not old or old['version'] != expected):
                raise ApiFailure(409, 'VERSION_CONFLICT', '记录已更新，请刷新后再保存')
            clean = dict(body)
            if route is not None:
                if kind != 'profile':
                    raise ValueError('Only profiles may create a route')
                clean['runtimeModelId'] = self.create_route(*route, db=db)
            for key in ('apiKey', 'secret', 'expectedVersion'):
                clean.pop(key, None)
            clean.update(id=item_id, version=old['version'] + 1 if old else 1, updatedAt=now_iso())
            encrypted = self.vault.encrypt(secret.encode()) if secret is not None else old['secret'] if old else None
            if kind == 'profile' and old:
                db.execute('INSERT OR IGNORE INTO profile_history VALUES(?,?,?,?)', (item_id, old['version'], old['body'], time.time()))
            db.execute('INSERT OR REPLACE INTO entities VALUES(?,?,?,?,?)', (kind, item_id, json.dumps(clean, ensure_ascii=False), clean['version'], encrypted))
            if receipt is not None:
                db.execute(f'INSERT INTO {table} VALUES(?,?,?)', (request_id, fingerprint, json.dumps(clean, ensure_ascii=False)))
        return clean

    def profile_history(self, profile_id):
        with self.db() as db:
            rows = db.execute('SELECT body FROM profile_history WHERE profile_id=? ORDER BY version DESC LIMIT 30', (profile_id,)).fetchall()
        return [json.loads(row['body']) for row in rows]

    def create_route(self, scope, provider, model, fingerprint, *, db=None):
        """Immutable per-profile endpoint and credential. Never consult a mutable provider while forwarding."""
        if scope not in ('admin', 'public') or provider['protocol'] != 'openai_compatible':
            raise ApiFailure(422, 'ROUTE_UNSUPPORTED', '该执行器路由仅支持管理员或公共 Responses 协议')
        key = self.secret(provider['id'])
        if not key:
            raise ApiFailure(422, 'CREDENTIAL_REQUIRED', '服务商凭据缺失')
        route_id = 'qqroute_' + secrets.token_hex(16)
        value = dict(providerId=provider['id'], modelId=model, baseUrl=provider['baseUrl'],
                     protocol=provider['protocol'], trustedLocalEndpoint=bool(provider.get('trustedLocalEndpoint')),
                     fingerprint=fingerprint)
        values = (route_id, scope, json.dumps(value), self.vault.encrypt(key.encode()), time.time())
        if db is not None:
            db.execute('INSERT INTO provider_routes VALUES(?,?,?,?,?)', values)
        else:
            with self.db() as connection:
                connection.execute('INSERT INTO provider_routes VALUES(?,?,?,?,?)', values)
        return route_id

    def route(self, route_id, scope):
        with self.db() as db:
            row = db.execute('SELECT body,secret FROM provider_routes WHERE id=? AND scope=?', (route_id, scope)).fetchone()
        if not row:
            raise ApiFailure(404, 'ROUTE_UNKNOWN', '模型路由不存在或不属于当前执行范围')
        return {**json.loads(row['body']), 'apiKey': self.vault.decrypt(row['secret']).decode()}

    def secret(self, provider_id):
        with self.db() as db:
            row = db.execute("SELECT secret FROM entities WHERE kind='provider' AND id=?", (provider_id,)).fetchone()
        return self.vault.decrypt(row['secret']).decode() if row and row['secret'] else ''

    def session(self, raw):
        if not raw:
            return None
        with self.db() as db:
            row = db.execute('SELECT * FROM sessions WHERE token_hash=? AND expires>?', (identity(raw), time.time())).fetchone()
        return dict(row) if row else None

    def create_session(self, actor):
        raw, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE expires<=?', (time.time(),))
            db.execute('INSERT INTO sessions VALUES(?,?,?,?)', (identity(raw), actor, csrf, time.time() + 8 * 3600))
        return raw, csrf

    def logout(self, raw):
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE token_hash=?', (identity(raw),))

    def check_login_limit(self, ip):
        with self.db() as db:
            db.execute('DELETE FROM attempts WHERE created<?', (time.time() - 900,))
            count = db.execute('SELECT count(*) FROM attempts WHERE ip=?', (ip,)).fetchone()[0]
            if count >= 10:
                raise ApiFailure(429, 'RATE_LIMITED', '登录尝试过多，请 15 分钟后再试')
            db.execute('INSERT INTO attempts VALUES(?,?)', (ip, time.time()))

    def audit(self, actor, action, target='', status='success', ip=''):
        with self.db() as db:
            db.execute('INSERT INTO audit(actor,action,target,status,ip,created) VALUES(?,?,?,?,?,?)', (actor, action, target, status, ip, time.time()))

    def reserve_operation(self, request_id, payload):
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 160:
            raise ApiFailure(400, 'REQUEST_ID_REQUIRED', '操作必须携带唯一 requestId')
        fingerprint = identity(json.dumps(payload, sort_keys=True, ensure_ascii=False))
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT identity,body FROM operations WHERE request_id=?', (request_id,)).fetchone()
            if old:
                if old['identity'] != fingerprint:
                    raise ApiFailure(409, 'IDEMPOTENCY_CONFLICT', '相同操作编号不能用于不同请求')
                return json.loads(old['body']), False
            op = dict(id=uuid.uuid4().hex, status='pending', message='请求已受理，等待执行凭据', createdAt=now_iso(), actionType=payload['action'], resourceId=payload.get('taskId', ''))
            db.execute('INSERT INTO operations VALUES(?,?,?,?)', (op['id'], request_id, fingerprint, json.dumps(op)))
        return op, True

    def operation(self, operation_id):
        with self.db() as db:
            row = db.execute('SELECT body FROM operations WHERE id=? OR request_id=?', (operation_id, operation_id)).fetchone()
        if not row:
            raise ApiFailure(404, 'OPERATION_UNKNOWN', '没有找到操作凭据，不能据此重复执行')
        return json.loads(row['body'])

    def finish_operation(self, operation_id, status, message):
        op = self.operation(operation_id)
        op.update(status=status, message=message)
        with self.db() as db:
            db.execute('UPDATE operations SET body=? WHERE id=?', (json.dumps(op, ensure_ascii=False), op['id']))
        return op

    def recover(self):
        with self.db() as db:
            for row in db.execute('SELECT id,body FROM operations').fetchall():
                op = json.loads(row['body'])
                if op['status'] == 'pending':
                    op.update(status='unknown', message='管理服务已重启，执行结果需核对，未自动重放')
                    db.execute('UPDATE operations SET body=? WHERE id=?', (json.dumps(op, ensure_ascii=False), row['id']))
            db.execute("UPDATE runs SET status='unknown',updated=? WHERE status='running'", (time.time(),))
            for row in db.execute("SELECT id,body FROM entities WHERE kind='model_validation'").fetchall():
                value = json.loads(row['body'])
                if value.get('status') in ('queued', 'running'):
                    value.update(status='interrupted', completedAt=now_iso(), message='验证服务重启；原验证未自动重试')
                    db.execute("UPDATE entities SET body=? WHERE kind='model_validation' AND id=?", (json.dumps(value), row['id']))
