"""Independent host for the shared conversation engine and management API."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from aiohttp import web

from plugin.astrbot_plugin_codex_qq_bridge.engine import QQConversationEngine
from infra.admin_panel.app import create_app as panel_app
from .onebot import OneBotConnection, OneBotContext, OneBotEvent
from .lock import InstanceLock

LOG = logging.getLogger('qq-agent.standalone')


class DurableIngress:
    """A small raw-event spool. The shared ledger owns deduplication and recovery.

    Re-entering the engine with an already persisted message cannot rerun its
    tools. Running/uncertain goals are blocked by engine startup recovery.
    """
    def __init__(self, engine, connection):
        self.engine, self.connection = engine, connection
        self.active = {}
        self.changed = asyncio.Event()
        with engine.store._connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS standalone_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT NOT NULL,
                message_id TEXT NOT NULL, payload TEXT NOT NULL, received REAL NOT NULL,
                state TEXT NOT NULL DEFAULT 'queued', error TEXT NOT NULL DEFAULT '',
                UNIQUE(origin,message_id))''')

    def _save(self, raw):
        event = OneBotEvent(raw, self.connection, self.connection.platform_id)
        if not event.message_obj.message_id: raise ValueError('Message ID is required')
        with self.engine.store._connect() as db:
            db.execute('INSERT OR IGNORE INTO standalone_events(origin,message_id,payload,received) VALUES(?,?,?,?)',
                (event.unified_msg_origin, event.message_obj.message_id, json.dumps(raw, ensure_ascii=False), time.time()))

    async def ingest(self, raw):
        await asyncio.to_thread(self._save, raw)
        self.changed.set()

    async def _dispatch(self, row):
        try:
            raw = await self.connection.prepare_attachments(json.loads(row['payload']))
            event = OneBotEvent(raw, self.connection, self.connection.platform_id)
            await self.engine.bridge_all_messages(event)
        except asyncio.CancelledError: raise
        except Exception as error:
            # Keep diagnostics; never automatically rerun a partially handled event.
            self.engine.store.audit('standalone_dispatch_error', type(error).__name__, umo=row['origin'])
            with self.engine.store._connect() as db:
                db.execute("UPDATE standalone_events SET state='blocked',error=? WHERE id=?",(type(error).__name__,row['id']))
            return
        finally:
            self.active.pop(row['id'], None)
            self.changed.set()
        with self.engine.store._connect() as db:
            db.execute('DELETE FROM standalone_events WHERE id=?', (row['id'],))

    async def run(self):
        try:
            while True:
                await self.connection.ready.wait()
                self.changed.clear()
                with self.engine.store._connect() as db:
                    rows = [dict(row) for row in db.execute("SELECT * FROM standalone_events WHERE state='queued' ORDER BY id LIMIT 128")]
                for row in rows:
                    if row['id'] not in self.active and len(self.active) < 64:
                        self.active[row['id']] = asyncio.create_task(self._dispatch(row))
                try: await asyncio.wait_for(self.changed.wait(), 1)
                except asyncio.TimeoutError: pass
        finally:
            tasks = list(self.active.values())
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def create_app(config, *, engine_factory=QQConversationEngine):
    bridge = json.loads(Path(config['bridgeConfig']).read_text(encoding='utf-8-sig'))
    connection = OneBotConnection(config['onebot'])
    lock = InstanceLock(bridge['data_dir'])
    try:
        engine = engine_factory(OneBotContext(connection), bridge)
        ingress = DurableIngress(engine, connection)
        panel = json.loads(Path(config['panelConfig']).read_text(encoding='utf-8-sig'))
        app = panel_app(panel)
    except BaseException:
        lock.close()
        raise
    app['engine'], app['onebot'], app['ingress'] = engine, connection, ingress

    async def lifecycle(app):
        tasks = []
        try:
            await engine.initialize()
            tasks = [asyncio.create_task(connection.run(ingress.ingest)), asyncio.create_task(ingress.run())]
            yield
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try: await engine.terminate()
            finally: lock.close()
    app.cleanup_ctx.append(lifecycle)
    return app
