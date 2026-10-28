import json
import sqlite3
import time


class Journal:
    """Claim BEFORE dispatch. Uncertain sends are never replayed on restart."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS messages (
              id TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL,
              created REAL NOT NULL, receipt TEXT);
            CREATE TABLE IF NOT EXISTS notices (
              id TEXT PRIMARY KEY, state TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS diagnostics (
              id INTEGER PRIMARY KEY, created REAL NOT NULL, state TEXT NOT NULL,
              failures TEXT NOT NULL, result TEXT);
        ''')
        self.db.execute("UPDATE messages SET state='interrupted_unknown' WHERE state IN ('claimed','sending')")
        self.db.execute("UPDATE diagnostics SET state='interrupted' WHERE state='checking'")
        self.db.commit()

    def claim(self, key, owner, now=None):
        with self.db:
            cur = self.db.execute('INSERT OR IGNORE INTO messages VALUES (?,?,?,?,NULL)',
                                  (key, owner, 'claimed', time.time() if now is None else now))
        return cur.rowcount == 1

    def mark(self, key, state, receipt=None):
        with self.db:
            self.db.execute('UPDATE messages SET state=?,receipt=? WHERE id=?',
                            (state, json.dumps(receipt) if receipt is not None else None, key))

    def notice(self, key):
        with self.db:
            cur = self.db.execute('INSERT OR IGNORE INTO notices VALUES (?,?,?)',
                                  (key, 'attempted', time.time()))
        return cur.rowcount == 1

    def notice_result(self, key, state):
        with self.db:
            self.db.execute('UPDATE notices SET state=? WHERE id=?', (state, key))

    def begin_diagnostic(self, failures, now=None, cooldown=600):
        now = time.time() if now is None else now
        with self.db:
            if self.db.execute('SELECT 1 FROM diagnostics WHERE created>?', (now-cooldown,)).fetchone():
                return None
            cur = self.db.execute('INSERT INTO diagnostics(created,state,failures) VALUES (?,?,?)',
                                  (now, 'checking', json.dumps(failures)))
            return cur.lastrowid

    def finish_diagnostic(self, key, state, result):
        with self.db:
            self.db.execute('UPDATE diagnostics SET state=?,result=? WHERE id=?', (state, result, key))

    def diagnostics(self):
        return [dict(zip(('id','at','state','failures','result'), row)) for row in self.db.execute(
            'SELECT id,created,state,failures,result FROM diagnostics ORDER BY id DESC LIMIT 10')]


def message_key(event):
    # IDs are account scoped. No text hashes: identical user messages are distinct.
    if event.get('message_id') is None or not event.get('self_id'):
        return None
    return f"{event['self_id']}:{event['message_id']}"


def text_of(event):
    parts = event.get('message')
    if not isinstance(parts, list):
        return ''
    return ''.join(str(p.get('data', {}).get('text', '')) for p in parts
                   if isinstance(p, dict) and p.get('type') == 'text').strip()


def addressed(event, config):
    if event.get('post_type') != 'message' or str(event.get('user_id')) == str(event.get('self_id')):
        return False
    user = str(event.get('user_id', ''))
    if not user.isdigit():
        return False
    if event.get('message_type') == 'private':
        # Temporary group sessions must not become an admin/private backdoor.
        return event.get('sub_type') in ('friend', None) and (
            config.get('allow_private', True) or user == str(config['admin_id']))
    if event.get('message_type') != 'group':
        return False
    allowed = config.get('groups')
    if allowed is not None and str(event.get('group_id')) not in allowed:
        return False
    parts = event.get('message')
    return isinstance(parts, list) and any(
        isinstance(p, dict) and p.get('type') == 'at'
        and str(p.get('data', {}).get('qq')) == str(event.get('self_id')) for p in parts)


def passive_presence(event):
    """No UI presence or empty message should reach either conversation lane."""
    if event.get('post_type') == 'notice':
        return event.get('notice_type') in ('input_status','friend_input_status','client_status') or (
            event.get('notice_type') == 'notify' and event.get('sub_type') in ('input_status','typing','enter_chat','leave_chat'))
    if event.get('post_type') != 'message':
        return False  # Lifecycle/heartbeats and other QQ capabilities still work.
    parts=event.get('message')
    if isinstance(parts,str):return not parts.strip()
    if not isinstance(parts,list):return False
    if any(isinstance(p,dict) and p.get('type') not in ('text','at','reply') for p in parts):
        return False  # Attachments, stickers and other content are real input.
    return not text_of(event)


def circuit(old, ok, now, fail_threshold=3, recover_threshold=3):
    out = dict(old)
    out['observed_at'] = now
    out['failures'] = 0 if ok else int(old.get('failures', 0)) + 1
    out['successes'] = int(old.get('successes', 0)) + 1 if ok else 0
    out['down'] = bool(old.get('down', False))
    if out['failures'] >= fail_threshold:
        out['down'] = True
    if out['successes'] >= recover_threshold:
        out['down'] = False
    return out


def recovery_allowed(history, *, state, now, allow):
    attempts = [x for x in history if now - x < 21600]
    # Preserve manually stopped services; do not restart an active long task.
    if not allow or state != 'failed':
        return False
    return len(attempts) < 2 and (not attempts or now - attempts[-1] >= 900)
