"""A small reference CRM on SQLite: workspaces, members, records, connection grants.

It exists so the gateway (gateway.py) has something real to guard. Every method takes the
signed-in user (`who`: {"id": ...}) and decides access itself, never trusting a caller:
non-members get 404, missing permissions 403. Methods that write accept `db=` so a caller can
run them inside its own transaction -- which is how the gateway's dry run works.
"""
import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

from . import perms as P
from .errors import bad
from .safety import digits, fold

KINDS = ('contact', 'organization', 'deal', 'task', 'note', 'stage')
MODULE_OF = {'stage': 'deal'}
PARENTS = {'note': ('contact', 'organization', 'deal'), 'task': ('contact', 'organization', 'deal')}
MANAGED = {'deal': ('closedAt',)}
TASK_STATUS = ('backlog', 'todo', 'doing', 'done', 'cancelled')
PRIORITIES = ('low', 'medium', 'high')
STAGE_TYPES = ('open', 'won', 'lost')
DEFAULT_STAGES = (('New', 'open', 10), ('Qualified', 'open', 30), ('Proposal', 'open', 60),
                  ('Won', 'won', 100), ('Lost', 'lost', 0))
MAX_BODY, MAX_TEXT, MAX_STRING, MAX_LIST = 64_000, 8_000, 2_000, 50
CHANNELS = ('wechat', 'whatsapp', 'telegram', 'instagram', 'facebook', 'messenger', 'tiktok', 'xiaohongshu', 'douyin',
            'x', 'line', 'email', 'phone', 'other')
# Workspace switches. Everything an unattended agent may do is off until a manager turns it on.
SETTINGS = {'watchAccess': False,        # auto-watch may look people up (grants with `watch` too)
            'watchCapture': False,       # auto-watch may record people (grants with `capture` too)
            'nameMatching': False,       # lookups may match by display name (the watch rule must allow it too)
            'watchNotesDefault': 'marked'}   # notes auto-watch reads: 'marked' (note.watch) or 'all' shared notes

_S, _N, _B, _L, _I = 'string', 'number', 'boolean', 'strings', 'identities'
SCHEMA = {
    'contact': {'name': _S, 'company': _S, 'title': _S, 'emails': _L, 'phones': _L, 'tags': _L, 'address': _S,
                'organization': _S, 'source': _S, 'identities': _I},
    'organization': {'name': _S, 'website': _S, 'industry': _S, 'tags': _L, 'phones': _L, 'address': _S},
    'deal': {'title': _S, 'contact': _S, 'organization': _S, 'stage': _S, 'value': _N, 'probability': _N,
             'expectedClose': _N, 'assignee': _S, 'tags': _L, 'lostReason': _S, 'closedAt': _N},
    'task': {'title': _S, 'description': _S, 'status': _S, 'priority': _S, 'due': _N, 'assignee': _S, 'tags': _L},
    'note': {'title': _S, 'text': _S, 'pinned': _B, 'private': _B, 'watch': _B},
    'stage': {'label': _S, 'type': _S, 'order': _N, 'probability': _N},
}
REQUIRED = {'contact': 'name', 'organization': 'name', 'deal': 'title', 'task': 'title', 'note': 'text', 'stage': 'label'}
ENUMS = {('task', 'status'): TASK_STATUS, ('task', 'priority'): PRIORITIES, ('stage', 'type'): STAGE_TYPES}

TABLES = '''
CREATE TABLE IF NOT EXISTS spaces(id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'enabled', settings TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS members(space TEXT NOT NULL, user_id TEXT NOT NULL, role TEXT NOT NULL, name TEXT,
    created REAL NOT NULL, PRIMARY KEY(space, user_id));
CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, space TEXT NOT NULL, kind TEXT NOT NULL, parent TEXT,
    created_by TEXT NOT NULL, private_to TEXT, body TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL, updated REAL NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS records_by_kind ON records(space, kind, deleted, updated);
CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY, space TEXT NOT NULL, user_id TEXT NOT NULL,
    session TEXT NOT NULL, access TEXT NOT NULL, watch INTEGER NOT NULL DEFAULT 0, capture INTEGER NOT NULL DEFAULT 0,
    label TEXT, created REAL NOT NULL, last_used REAL, revoked REAL, mode TEXT NOT NULL DEFAULT 'confirm',
    limits TEXT, frozen_until REAL, expires REAL);
CREATE UNIQUE INDEX IF NOT EXISTS grants_live ON grants(space, user_id, session) WHERE revoked IS NULL;
CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, space TEXT NOT NULL, user_id TEXT NOT NULL,
    session TEXT NOT NULL, grant_id TEXT NOT NULL, payload TEXT, created REAL NOT NULL, expires REAL NOT NULL,
    used REAL, origin TEXT NOT NULL DEFAULT 'agent');
CREATE TABLE IF NOT EXISTS delegated_ops(id TEXT PRIMARY KEY, space TEXT NOT NULL, user_id TEXT NOT NULL,
    session TEXT NOT NULL, grant_id TEXT NOT NULL, tool TEXT NOT NULL, record_kind TEXT, record_id TEXT,
    before_json TEXT, after_json TEXT, payload_json TEXT, review TEXT, status TEXT NOT NULL, reason TEXT,
    operation TEXT, created_at REAL NOT NULL, release_at REAL, undone_at REAL, conflicts TEXT);
CREATE INDEX IF NOT EXISTS delegated_ops_session ON delegated_ops(session, created_at);
CREATE INDEX IF NOT EXISTS delegated_ops_status ON delegated_ops(status, created_at);
CREATE TABLE IF NOT EXISTS captures(id TEXT PRIMARY KEY, space TEXT NOT NULL, user_id TEXT NOT NULL,
    grant_id TEXT NOT NULL, key TEXT NOT NULL, thread TEXT NOT NULL, kind TEXT NOT NULL, channel TEXT NOT NULL,
    status TEXT NOT NULL, resolution TEXT, reason TEXT, contact TEXT, deal TEXT, note TEXT, made_contact TEXT,
    made_deal TEXT, filled TEXT, products TEXT, candidates TEXT, rule_id TEXT, rule_label TEXT, payload TEXT,
    versions TEXT, created REAL NOT NULL, resolved REAL, UNIQUE(space, grant_id, key));
CREATE INDEX IF NOT EXISTS captures_thread ON captures(space, thread);
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY AUTOINCREMENT, space TEXT NOT NULL, user_id TEXT,
    action TEXT NOT NULL, target TEXT, detail TEXT, at REAL NOT NULL);
'''


def session_key(session):
    """Sessions are stored hashed: the database never holds a usable session secret."""
    return hashlib.sha256(str(session).encode('utf-8')).hexdigest()


def handle_key(handle):
    """One form per account: folded, lower case, no leading '@', no query or trailing '/'; a known profile link gives
    its user name. `@lucas_demo`, `lucas_demo`, `https://t.me/lucas_demo` and `LUCAS_DEMO` are the same account."""
    text = fold(handle).lower()
    if '://' in text or re.match(r'(www\.)?[a-z0-9-]+\.[a-z]{2,}/', text):
        parts = urlsplit(text if '://' in text else 'https://' + text)
        host, path = parts.netloc.removeprefix('www.').removeprefix('m.'), [p for p in parts.path.split('/') if p]
        if host == 'facebook.com' and path[:1] == ['profile.php']:
            return (parse_qs(parts.query).get('id') or [''])[0]
        if host in ('instagram.com', 'tiktok.com', 't.me', 'telegram.me', 'facebook.com', 'x.com', 'twitter.com',
                    'threads.net') and path:
            text = path[0]
        elif host in ('xiaohongshu.com', 'douyin.com') and path[:1] == ['user'] and len(path) > 1:
            text = path[-1]
        else:
            text = host + '/' + '/'.join(path)
    return text.split('?')[0].split('#')[0].rstrip('/').removeprefix('@')


def whatsapp_phone(handle):
    """wa.me/<number> and api.whatsapp.com/send?phone=<number> are phone numbers."""
    text = fold(handle).lower()
    match = re.search(r'(?:wa\.me/|whatsapp\.com/send\?phone=)\+?([0-9]{5,})', text)
    return '+' + match.group(1) if match else ''


def phone_key(phone):
    number = digits(phone)
    return number if len(number) >= 5 else ''


def same_phone(a, b):
    """Equal digits, or one is the other with a country prefix of up to three digits (at least nine digits shared)."""
    a, b = phone_key(a), phone_key(b)
    if not a or not b:
        return False
    short, long = sorted((a, b), key=len)
    return short == long or len(short) >= 9 and len(long) - len(short) <= 3 and long.endswith(short)


def email_key(email):
    text = fold(email).lower()
    return text if '@' in text else ''


def display(kind, body):
    body = body or {}
    if kind == 'note' and not body.get('title'):
        text = ' '.join(str(body.get('text', '')).split())
        return text if len(text) <= 40 else text[:39] + '…'
    return str(body.get('name') or body.get('title') or body.get('label') or '')


def clean(kind, body):
    """Validate a record body strictly against SCHEMA and return it without empty values."""
    if kind not in SCHEMA or not isinstance(body, dict) or not set(body) <= set(SCHEMA[kind]):
        raise bad()
    out = {}
    for key, value in body.items():
        if value is None:
            continue
        kind_of = SCHEMA[kind][key]
        if kind_of == _S:
            if not isinstance(value, str) or len(value) > (MAX_TEXT if key in ('text', 'description') else MAX_STRING):
                raise bad()
            value = value.strip()
            if not value:
                continue
            if (kind, key) in ENUMS and value not in ENUMS[kind, key]:
                raise bad()
        elif kind_of == _N:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
                raise bad()
            if key == 'probability' and not 0 <= value <= 100 or key == 'value' and value < 0:
                raise bad()
        elif kind_of == _B:
            if not isinstance(value, bool):
                raise bad()
        elif kind_of == _I:
            if not isinstance(value, list) or len(value) > MAX_LIST:
                raise bad()
            items = []
            for item in value:
                if not isinstance(item, dict) or not set(item) <= {'channel', 'handle', 'name'} or \
                        item.get('channel') not in CHANNELS or \
                        not all(isinstance(item.get(k, ''), str) and len(item.get(k, '')) <= MAX_STRING
                                for k in ('handle', 'name')):
                    raise bad()
                entry = {'channel': item['channel']} | {k: fold(item[k]) for k in ('handle', 'name') if fold(item.get(k))}
                if len(entry) > 1:
                    items.append(entry)
            if not items:
                continue
            value = items
        elif kind_of == _L:
            if not isinstance(value, list) or len(value) > MAX_LIST or \
                    not all(isinstance(item, str) and len(item) <= MAX_STRING for item in value):
                raise bad()
            value = [item.strip() for item in value if item.strip()]
            if not value:
                continue
        out[key] = value
    if REQUIRED[kind] not in out:
        raise bad()
    if len(json.dumps(out, ensure_ascii=False)) > MAX_BODY:
        raise bad('request_too_large', 413)
    return out


# Columns added after a release: created on old databases at open (tables above have them for new databases).
MIGRATIONS = (('grants', 'mode', "TEXT NOT NULL DEFAULT 'confirm'"), ('grants', 'limits', 'TEXT'),
              ('grants', 'frozen_until', 'REAL'), ('operations', 'origin', "TEXT NOT NULL DEFAULT 'agent'"),
              ('grants', 'expires', 'REAL'))
DELEGATION_DAYS = 90            # a delegated connection falls back to confirmation after this many days, unless renewed
RETENTION_DAYS = 90             # logs and undo snapshots older than this are pruned (`Crm.prune`)
MODES = ('confirm', 'delegated')
# Full-delegation limits (paper appendix A): writes an hour, at most `burst_max` writes in `burst_window` seconds or
# the session freezes for `freeze` seconds, and a deal value change beyond `deal_delta_pct` % or `deal_delta_abs`
# goes to a person.
LIMITS = {'max_writes_hour': 15, 'burst_max': 4, 'burst_window': 120, 'freeze': 900, 'deal_delta_pct': 20,
          'deal_delta_abs': 1000}
LIMIT_RANGES = {'max_writes_hour': (1, 120), 'burst_max': (1, 20), 'burst_window': (10, 3600),
                'freeze': (60, 86400), 'deal_delta_pct': (0, 100), 'deal_delta_abs': (0, 10_000_000)}


def grant_limits(grant):
    return LIMITS | json.loads(grant['limits'] or '{}')


class Store:
    def __init__(self, path):
        self.path = str(path)
        with self.db() as db:
            for table, column, _ in MIGRATIONS:         # an old table must have its new columns before the indexes
                if db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', table)).fetchone() and \
                        column not in {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {column} ' +
                               next(d for t, c, d in MIGRATIONS if (t, c) == (table, column)))
            db.executescript(TABLES)
            db.execute('PRAGMA journal_mode=WAL')       # the watch loop and the MCP server can work at the same time
            # delegated connections made before expiry existed lapse 90 days after they were made
            db.execute("UPDATE grants SET expires=created+? WHERE mode='delegated' AND expires IS NULL",
                       (DELEGATION_DAYS * 86400,))

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            if connection.in_transaction:
                connection.rollback()
            connection.close()


class Crm:
    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock

    # ---- administration (local CLI; no agent ever reaches these) ------------------------

    def create_space(self, owner, name, owner_name=None):
        space, now = str(uuid.uuid4()), self.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO spaces(id,owner,name,created) VALUES(?,?,?,?)', (space, owner, name, now))
            db.execute('INSERT INTO members(space,user_id,role,name,created) VALUES(?,?,?,?,?)',
                       (space, owner, 'owner', owner_name, now))
            for order, (label, kind, probability) in enumerate(DEFAULT_STAGES):
                self._insert(db, space, owner, 'stage', None, None,
                             {'label': label, 'type': kind, 'order': order, 'probability': probability}, now)
            db.commit()
        return space

    def add_member(self, space, user, role, name=None):
        P.perms_of(role)
        with self.store.db() as db:
            db.execute('INSERT OR REPLACE INTO members(space,user_id,role,name,created) VALUES(?,?,?,?,?)',
                       (space, user, role, name, self.clock()))

    def set_status(self, space, status):
        if status not in ('enabled', 'paused'):
            raise bad()
        with self.store.db() as db:
            db.execute('UPDATE spaces SET status=? WHERE id=?', (status, space))

    def settings(self, row):
        return SETTINGS | json.loads(row['settings'] or '{}')

    def prune(self, now=None):
        """Drop what is old: logs, finished operations, and undo snapshots past RETENTION_DAYS (those writes are no
        longer undoable). Safe to run any time; the CLI runs it with `digest` and `serve`."""
        now = self.clock() if now is None else now
        cutoff = now - RETENTION_DAYS * 86400
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM log WHERE at<?', (cutoff,))
            db.execute('DELETE FROM operations WHERE expires<?', (now - 86400,))
            db.execute("UPDATE delegated_ops SET status='expired', before_json=NULL, after_json=NULL, payload_json=NULL "
                       "WHERE status='committed' AND created_at<?", (cutoff,))
            db.execute("DELETE FROM delegated_ops WHERE status IN ('undone','cancelled','pending') AND created_at<?",
                       (cutoff,))
            # an expired row still says what ran (for the digest) for another period, without its data
            db.execute("DELETE FROM delegated_ops WHERE status='expired' AND created_at<?", (cutoff - RETENTION_DAYS * 86400,))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='watch_outbox'").fetchone():
                db.execute("DELETE FROM watch_outbox WHERE status!='held' AND created_at<?", (cutoff,))
            db.commit()

    def set_settings(self, who, space, changes):
        """Workspace switches; only members holding `settings` may change them."""
        if not isinstance(changes, dict) or not set(changes) <= set(SETTINGS):
            raise bad()
        for key, value in changes.items():
            if (key == 'watchNotesDefault' and value not in ('marked', 'all')) or \
                    (key != 'watchNotesDefault' and not isinstance(value, bool)):
                raise bad()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._member(db, space, who)
            self._allow(row, 'settings')
            merged = self.settings(row) | changes
            db.execute('UPDATE spaces SET settings=? WHERE id=?', (json.dumps(merged), space))
            self._log(db, row, who['id'], 'settings.update', None, keys=sorted(changes))
            db.commit()
        return merged

    def connect(self, who, session, space, access, label=None, watch=False, capture=False, mode='confirm', limits=None,
                expires_days=DELEGATION_DAYS):
        """Create or change this session's grant: `read` or `write`, plus the auto-watch flags `watch` (look people
        up) and `capture` (record people). A viewer cannot ask for `write`; the watch flags need the workspace
        switches on, and `capture` needs contact·create.

        `mode='delegated'` (full delegation, explicit) lets ordinary single-record writes run without a per-write
        approval, under snapshots, limits and red lines (delegation.py). It needs a write grant, and it lapses back to
        confirmation after `expires_days` (default 90, at most 365); connecting again renews it."""
        if type(expires_days) is not int or not 1 <= expires_days <= 365:
            raise bad()
        if access not in ('read', 'write') or not isinstance(watch, bool) or not isinstance(capture, bool) or \
                mode not in MODES or (mode == 'delegated' and access != 'write'):
            raise bad()
        limits = dict(limits or {})
        if not set(limits) <= set(LIMITS) or not all(
                type(v) in (int, float) and not isinstance(v, bool) and LIMIT_RANGES[k][0] <= v <= LIMIT_RANGES[k][1]
                for k, v in limits.items()):
            raise bad()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._member(db, space, who)
            if access == 'write' and P.effective_access(row['perms'], 'write') != 'write':
                raise bad('crm_forbidden', 403)
            settings = self.settings(row)
            if watch and not settings['watchAccess']:
                raise bad('crm_watch_disabled', 403)
            if capture and not settings['watchCapture']:
                raise bad('crm_capture_disabled', 403)
            if capture and not P.allows(row['perms'], 'create:contact'):
                raise bad('crm_forbidden', 403)
            key = session_key(session)
            expires = self.clock() + expires_days * 86400 if mode == 'delegated' else None
            found = db.execute('SELECT id FROM grants WHERE space=? AND user_id=? AND session=? AND revoked IS NULL',
                               (space, who['id'], key)).fetchone()
            if found:
                grant = found['id']
                db.execute('UPDATE grants SET access=?, label=?, watch=?, capture=?, mode=?, limits=?, expires=? WHERE id=?',
                           (access, label, int(watch), int(capture), mode, json.dumps(limits), expires, grant))
            else:
                grant = str(uuid.uuid4())
                db.execute('INSERT INTO grants(id,space,user_id,session,access,label,watch,capture,mode,limits,expires,'
                           'created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                           (grant, space, who['id'], key, access, label, int(watch), int(capture), mode,
                            json.dumps(limits), expires, self.clock()))
            self._log(db, row, who['id'], 'grant.set', grant, access=access, watch=watch, capture=capture, mode=mode)
            db.commit()
        return grant

    def disconnect(self, who, session, space):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._member(db, space, who)
            key = session_key(session)
            db.execute('UPDATE grants SET revoked=? WHERE space=? AND user_id=? AND session=? AND revoked IS NULL',
                       (self.clock(), space, who['id'], key))
            db.execute('DELETE FROM operations WHERE space=? AND user_id=? AND session=?', (space, who['id'], key))
            db.execute("UPDATE delegated_ops SET status='cancelled', reason='disconnected' WHERE space=? AND user_id=? "
                       "AND session=? AND status IN ('pending','held')", (space, who['id'], key))
            self._log(db, row, who['id'], 'grant.revoke', None)
            db.commit()

    # ---- gates ---------------------------------------------------------------------------

    def _member(self, db, space, who):
        found = db.execute('SELECT s.id, s.owner, s.status, s.settings, m.role FROM spaces s JOIN members m '
                           'ON m.space=s.id AND m.user_id=? WHERE s.id=?', (who['id'], space)).fetchone()
        if not found:
            raise bad('not_found', 404)         # a workspace I am not in does not exist for me
        return dict(found) | {'me': who['id'], 'perms': P.perms_of(found['role'])}

    @staticmethod
    def _allow(row, need):
        if not P.allows(row['perms'], need):
            raise bad('crm_forbidden', 403)

    def _grant(self, db, row, who, session, need='read'):
        grant = db.execute('SELECT * FROM grants WHERE space=? AND user_id=? AND session=? AND revoked IS NULL',
                           (row['id'], who['id'], session_key(session))).fetchone()
        if not grant:
            raise bad('crm_not_connected', 403)
        access = P.effective_access(row['perms'], grant['access'])
        if need == 'write' and access != 'write':
            raise bad('crm_forbidden', 403)
        grant = dict(grant)
        if grant['mode'] == 'delegated' and grant['expires'] is not None and grant['expires'] <= self.clock():
            grant['mode'], grant['delegation_expired'] = 'confirm', True      # lapsed: back to confirmation
        return grant, access

    @staticmethod
    def sees(row, record):
        module = MODULE_OF.get(record['kind'], record['kind'])
        return not record['deleted'] and record['private_to'] in (None, row['me']) and \
            P.allows(row['perms'], 'view:' + module)

    def _record(self, db, row, identity, who=None):
        found = db.execute('SELECT * FROM records WHERE id=? AND space=?', (str(identity), row['id'])).fetchone() \
            if isinstance(identity, str) else None
        if not found or not self.sees(row, found):
            raise bad('not_found', 404)
        return found

    def _log(self, db, row, user, action, target, **detail):
        db.execute('INSERT INTO log(space,user_id,action,target,detail,at) VALUES(?,?,?,?,?,?)',
                   (row['id'], user, action, target, json.dumps(detail) if detail else None, self.clock()))

    # ---- reads ---------------------------------------------------------------------------

    @staticmethod
    def view(record):
        return {'id': record['id'], 'kind': record['kind'], 'parent': record['parent'], 'body': json.loads(record['body']),
                'version': record['version'], 'createdBy': record['created_by'], 'createdAt': record['created'],
                'updatedAt': record['updated']}

    def _visible(self, db, row, kind):
        self._allow(row, 'view:' + MODULE_OF.get(kind, kind))
        rows = db.execute('SELECT * FROM records WHERE space=? AND kind=? AND deleted=0 ORDER BY updated DESC, id',
                          (row['id'], kind)).fetchall()
        return [record for record in rows if self.sees(row, record)]

    def stages(self, db, row):
        found = [self.view(r) for r in db.execute('SELECT * FROM records WHERE space=? AND kind=? AND deleted=0',
                                                  (row['id'], 'stage')).fetchall()]
        return sorted(({'id': s['id']} | s['body'] for s in found), key=lambda s: (s.get('order', 0), s['label']))

    def list(self, who, space, kind, q='', offset=0, limit=20, stage=None, assignee=None, status=None):
        if kind not in KINDS:
            raise bad()
        needle = ' '.join(str(q or '').lower().split())
        with self.store.db() as db:
            row = self._member(db, space, who)
            views = [self.view(r) for r in self._visible(db, row, kind)]
        def values(body):
            for value in body.values():
                yield from (value if isinstance(value, list) else [value])
        views = [v for v in views if
                 (not needle or any(needle in str(value).lower() for value in values(v['body']))) and
                 (stage is None or v['body'].get('stage') == stage) and
                 (assignee is None or v['body'].get('assignee') == assignee) and
                 (status is None or v['body'].get('status') == status)]
        return {'records': views[offset:offset + limit], 'total': len(views), 'hasMore': offset + limit < len(views)}

    def get(self, who, space, identity):
        with self.store.db() as db:
            row = self._member(db, space, who)
            record = self._record(db, row, identity)
            children = [self.view(r) for r in db.execute(
                'SELECT * FROM records WHERE space=? AND parent=? AND deleted=0 ORDER BY updated DESC',
                (row['id'], record['id'])).fetchall() if self.sees(row, r)]
            return {'record': self.view(record), 'children': children}

    def open_tasks(self, who, space, mine=False, offset=0, limit=20):
        with self.store.db() as db:
            row = self._member(db, space, who)
            tasks = [self.view(r) for r in self._visible(db, row, 'task')]
        tasks = [t for t in tasks if t['body'].get('status', 'todo') not in ('done', 'cancelled') and
                 (not mine or t['body'].get('assignee') == who['id'])]
        tasks.sort(key=lambda t: (t['body'].get('due') is None, t['body'].get('due') or 0, t['createdAt']))
        return {'records': tasks[offset:offset + limit], 'total': len(tasks)}

    def pipeline(self, who, space, mine=False, top=5):
        with self.store.db() as db:
            row = self._member(db, space, who)
            board = self.stages(db, row)
            deals = [self.view(r) for r in self._visible(db, row, 'deal')]
        if mine:
            deals = [d for d in deals if d['body'].get('assignee') == who['id']]
        stages, weighted, open_value = [], 0.0, 0.0
        for stage in board:
            here = [d for d in deals if d['body'].get('stage') == stage['id']]
            value = sum(d['body'].get('value', 0) for d in here)
            stages.append({'stage': stage['id'], 'label': stage['label'], 'type': stage['type'], 'count': len(here),
                           'value': value})
            if stage['type'] == 'open':
                open_value += value
                weighted += sum(d['body'].get('value', 0) * d['body'].get('probability', stage.get('probability', 0)) / 100
                                for d in here)
        open_ids = {s['id'] for s in board if s['type'] == 'open'}
        largest = sorted((d for d in deals if d['body'].get('stage') in open_ids),
                         key=lambda d: -d['body'].get('value', 0))[:top]
        return {'stages': stages, 'weighted': round(weighted, 2), 'open': open_value, 'topDeals': largest}

    # ---- writes ----------------------------------------------------------------------------

    @contextmanager
    def _writing(self, db):
        if db is not None:          # the caller owns the transaction (the gateway's dry run and confirm)
            yield db
            return
        with self.store.db() as own:
            own.execute('BEGIN IMMEDIATE')
            yield own
            own.commit()

    def _insert(self, db, space, user, kind, parent, private_to, body, now, identity=None):
        identity = identity or str(uuid.uuid4())
        db.execute('INSERT INTO records(id,space,kind,parent,created_by,private_to,body,created,updated) '
                   'VALUES(?,?,?,?,?,?,?,?,?)',
                   (identity, space, kind, parent, user, private_to, json.dumps(body, ensure_ascii=False), now, now))
        return identity

    def _references(self, db, row, kind, body, before=None):
        """Ids in a body must name things in this workspace the writer can see. Unchanged old values are not re-checked."""
        before = before or {}

        def check(key, expected):
            value = body.get(key)
            if value is None or value == before.get(key):
                return
            if self._record(db, row, value)['kind'] != expected:
                raise bad()
        if kind == 'contact':
            check('organization', 'organization')
        if kind == 'deal':
            check('contact', 'contact')
            check('organization', 'organization')
        if body.get('assignee') and body['assignee'] != before.get('assignee') and not db.execute(
                'SELECT 1 FROM members WHERE space=? AND user_id=?', (row['id'], body['assignee'])).fetchone():
            raise bad()

    def _deal_stage(self, db, row, body, before=None):
        """A deal always stands in a stage; entering won or lost stamps closedAt, lost needs a reason."""
        board = {s['id']: s for s in self.stages(db, row)}
        if not body.get('stage'):
            body['stage'] = next(s['id'] for s in board.values() if s['type'] == 'open')
        stage = board.get(body['stage'])
        if stage is None:
            raise bad()
        if stage['type'] == 'lost' and not body.get('lostReason'):
            raise bad('crm_lost_reason_required')
        if before is None or body['stage'] != before.get('stage'):
            body.pop('closedAt', None)
            if stage['type'] in ('won', 'lost'):
                body['closedAt'] = self.clock()
        return body

    def create(self, who, space, payload, db=None):
        kind = payload.get('kind') if isinstance(payload, dict) else None
        if kind not in KINDS or kind == 'stage':
            raise bad()
        with self._writing(db) as db:
            row = self._member(db, space, who)
            if row['status'] != 'enabled':
                raise bad('crm_paused', 409)
            self._allow(row, 'create:' + kind)
            body = clean(kind, {k: v for k, v in (payload.get('body') or {}).items() if k not in MANAGED.get(kind, ())})
            parent = payload.get('parent')
            if parent is not None:
                if kind not in PARENTS or self._record(db, row, parent)['kind'] not in PARENTS[kind]:
                    raise bad()
            elif kind == 'note':
                raise bad()
            self._references(db, row, kind, body)
            if kind == 'deal':
                body = self._deal_stage(db, row, body)
            identity = payload.get('id')
            if identity is not None and db.execute('SELECT 1 FROM records WHERE id=?', (identity,)).fetchone():
                raise bad('conflict', 409)
            private_to = who['id'] if kind == 'note' and body.get('private') else None
            identity = self._insert(db, row['id'], who['id'], kind, parent, private_to, body, self.clock(), identity)
            self._log(db, row, who['id'], 'record.create', identity, kind=kind)
            return self.view(self._record(db, row, identity))

    def update(self, who, space, identity, payload, db=None):
        if not isinstance(payload, dict) or type(payload.get('baseVersion')) is not int:
            raise bad()
        with self._writing(db) as db:
            row = self._member(db, space, who)
            if row['status'] != 'enabled':
                raise bad('crm_paused', 409)
            record = self._record(db, row, identity)
            kind = record['kind']
            self._allow(row, 'edit:' + MODULE_OF.get(kind, kind))
            if record['version'] != payload['baseVersion']:
                raise bad('conflict', 409)
            before = json.loads(record['body'])
            body = clean(kind, {k: v for k, v in (payload.get('body') or {}).items() if k not in MANAGED.get(kind, ())})
            self._references(db, row, kind, body, before)
            if kind == 'deal':
                body = self._deal_stage(db, row, body | ({'closedAt': before['closedAt']} if 'closedAt' in before else {}),
                                        before)
            private_to = record['private_to']
            if kind == 'note' and 'private' in body or kind == 'note' and before.get('private'):
                if record['created_by'] != who['id']:
                    raise bad('crm_forbidden', 403)
                private_to = who['id'] if body.get('private') else None
            db.execute('UPDATE records SET body=?, version=version+1, updated=?, private_to=? WHERE id=?',
                       (json.dumps(body, ensure_ascii=False), self.clock(), private_to, record['id']))
            self._log(db, row, who['id'], 'record.update', record['id'], kind=kind)
            return self.view(self._record(db, row, record['id']))

    def move(self, who, space, identity, payload, db=None):
        """Move a deal to another stage; the same rules as an update of `stage`."""
        if not isinstance(payload, dict) or not set(payload) <= {'stage', 'lostReason'} or 'stage' not in payload:
            raise bad()
        with self._writing(db) as db:
            row = self._member(db, space, who)
            record = self._record(db, row, identity)
            if record['kind'] != 'deal':
                raise bad('not_found', 404)
            body = json.loads(record['body']) | {k: v for k, v in payload.items() if v is not None}
            return self.update(who, space, identity, {'body': body, 'baseVersion': record['version']}, db=db)
