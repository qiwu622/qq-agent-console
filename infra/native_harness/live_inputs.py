"""Durable, at-most-once input dispatch. Pipe writes are not consumption ACKs."""
import asyncio
import hashlib
import json
import time


class LiveInputs:
    def __init__(self, database):
        self.db = database
        self.writers, self.queues, self.locks = {}, {}, {}
        self.sealed = set()
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS run_inputs(job_id TEXT,local_id TEXT,fingerprint TEXT,status TEXT,updated REAL,PRIMARY KEY(job_id,local_id))')
            db.execute("UPDATE run_inputs SET status='cancelled' WHERE status='queued'")
            db.execute("UPDATE run_inputs SET status='indeterminate' WHERE status='dispatched'")

    def get(self, job, local):
        with self.db() as db:
            row = db.execute('SELECT status FROM run_inputs WHERE job_id=? AND local_id=?',(job,local)).fetchone()
        return row[0] if row else 'unknown'

    def set(self, job, local, status):
        with self.db() as db:
            db.execute("UPDATE run_inputs SET status=?,updated=? WHERE job_id=? AND local_id=? AND status!='invoked'",
                       (status,time.time(),job,local))

    async def submit(self, job, local, text, active):
        fingerprint = hashlib.sha256(text.encode()).hexdigest()
        with self.db() as db:
            old = db.execute('SELECT fingerprint,status FROM run_inputs WHERE job_id=? AND local_id=?',(job,local)).fetchone()
            if old:
                if old[0] != fingerprint:raise ValueError('input id reused with different text')
                return old[1]
            if db.execute('SELECT count(*) FROM run_inputs WHERE job_id=?',(job,)).fetchone()[0] >= 128:
                raise ValueError('live input limit reached')
            status = 'queued' if active and job not in self.sealed else 'cancelled'
            db.execute('INSERT INTO run_inputs VALUES(?,?,?,?,?)',(job,local,fingerprint,status,time.time()))
        if status == 'queued':
            self.queues.setdefault(job, {})[local] = text
            await self.flush(job)
        return self.get(job,local)

    async def attach(self, job, writer):
        self.writers[job] = writer
        await self.flush(job)

    async def flush(self, job):
        async with self.locks.setdefault(job, asyncio.Lock()):
            writer = self.writers.get(job)
            if not writer or job in self.sealed:return
            queue = self.queues.setdefault(job,{})
            while queue:
                local, text = next(iter(queue.items()));del queue[local]
                if self.get(job,local) != 'queued':continue
                # Persist uncertainty before crossing the process boundary.
                self.set(job,local,'dispatched')
                try:
                    writer.write((json.dumps(dict(type='steer',runId=job,localId=local,text=text))+'\n').encode())
                    await writer.drain()
                except (OSError, RuntimeError):
                    self.set(job,local,'indeterminate')
                    break

    def observe(self, job, event):
        if event.get('type') == 'qq_input' and event.get('status') in ('invoked','cancelled'):
            local=event.get('localId')
            if self.get(job,local) in ('dispatched','indeterminate'):
                self.set(job,local,event['status'])

    def pending(self, job):
        with self.db() as db:
            return db.execute("SELECT count(*) FROM run_inputs WHERE job_id=? AND status IN ('queued','dispatched','indeterminate')",(job,)).fetchone()[0]

    def cancel(self, job, local):
        status=self.get(job,local)
        if status=='queued':
            self.queues.get(job,{}).pop(local,None)
            self.set(job,local,'cancelled');return 'cancelled'
        return status if status in ('invoked','cancelled') else 'indeterminate'

    def seal(self, job):
        self.sealed.add(job)
        writer=self.writers.get(job)
        if writer:writer.close()

    def finish(self, job, clean):
        self.seal(job)
        with self.db() as db:
            db.execute("UPDATE run_inputs SET status='cancelled' WHERE job_id=? AND status='queued'",(job,))
            db.execute("UPDATE run_inputs SET status=? WHERE job_id=? AND status IN ('dispatched','indeterminate')",
                       ('cancelled' if clean else 'indeterminate',job))
        self.queues.pop(job,None);self.writers.pop(job,None);self.locks.pop(job,None)
