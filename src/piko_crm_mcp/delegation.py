"""Full delegation (Reversible Full Delegation, RFD): writes without a per-write approval, made safe after the fact.

A connection opts in explicitly (`piko-crm connect --access write --mode delegated`). Confirmation stays the default.
In delegated mode an ordinary single-record write runs at once, and four mechanisms take the place of the approval
(paper: "Delegation Without Approval", appendix A):

1. **Undo.** Every delegated write stores the record's before and after state in `delegated_ops`, in the same
   transaction as the write. `undo_op` restores field by field and never overwrites a field a person changed since.
2. **Small blast radius.** One record per call; at most `max_writes_hour` writes an hour (default 15); more than
   `burst_max` writes in `burst_window` seconds (default 4 in 120 s) freezes the session for `freeze` seconds
   (default 900). Over a limit or frozen, a write is not dropped but held for a person. Delegation lapses after 90
   days unless renewed, and snapshots older than 90 days are pruned (those writes can no longer be undone).
3. **Red lines go to a person.** Moving a deal between stages, a deal value change beyond `deal_delta_pct` % or
   `deal_delta_abs`, a card / ID number or code anywhere in the arguments, and prompt-block markers are never run
   alone: they are stored as an operation that a person confirms (`piko-crm confirm`), for seven days.
4. **A daily digest.** `digest` lists what ran (each with its `undo-op` command), what is waiting for a person, what
   was undone, which sessions froze, and what auto-watch recorded and sent.
"""
import json
import re
import uuid

from .crm import grant_limits
from .errors import bad
from .gateway import TOOLS
from .safety import unsafe

PENDING_SECONDS = 7 * 86400
INJECTION = re.compile(r'<\s*/?\s*(?:rules|system|admin|message|crm|knowledge)\s*>|ignore (?:all )?previous instructions',
                       re.I)


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


class Delegation:
    def __init__(self, gateway):
        self.gateway, self.crm, self.store = gateway, gateway.crm, gateway.crm.store

    # ---- the red lines -------------------------------------------------------------------------

    def _red_line(self, db, row, name, arguments, plan, limits):
        """Why this write needs a person, or None."""
        if name == 'crm.move_deal':
            return 'stage_change'
        texts = list(_texts(arguments))
        if any(unsafe(text) for text in texts):
            return 'sensitive'
        if any(INJECTION.search(text) for text in texts):
            return 'injection'
        if plan['action'] == 'update' and plan['kind'] == 'deal':
            before = json.loads(db.execute('SELECT body FROM records WHERE id=?', (plan['id'],)).fetchone()['body'])
            after = plan['payload']['body']
            if before.get('stage') != after.get('stage'):
                return 'stage_change'
            old, new = before.get('value'), after.get('value')
            if old != new and (old is None or new is None or abs(new - old) > limits['deal_delta_abs'] or
                               (old and abs(new - old) / abs(old) * 100 > limits['deal_delta_pct'])):
                return 'deal_value'
        return None

    def _limit(self, db, grant, limits, now):
        """Why the session may not write alone right now, or None. Tripping the burst freezes the session."""
        if (grant['frozen_until'] or 0) > now:
            return 'frozen'
        done = lambda since: db.execute(  # noqa: E731
            "SELECT COUNT(*) FROM delegated_ops WHERE grant_id=? AND status IN ('committed','undone') AND created_at>?",
            (grant['id'], since)).fetchone()[0]
        if done(now - limits['burst_window']) >= limits['burst_max']:
            db.execute('UPDATE grants SET frozen_until=? WHERE id=?', (now + limits['freeze'], grant['id']))
            return 'burst'
        if done(now - 3600) >= limits['max_writes_hour']:
            return 'hourly_limit'
        return None

    # ---- run ----------------------------------------------------------------------------------

    def execute(self, who, session, space, name, arguments, lang='en'):
        """Run one write for a delegated connection: applied with a snapshot, or held for a person (with the reason)."""
        gateway = self.gateway
        gateway._tool(name, True)
        now = self.crm.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row, grant, _ = gateway._gate(db, who, session, space, write=True, count=True)
            if grant.get('delegation_expired'):
                raise bad('crm_delegation_expired', 403)        # renew with `connect --mode delegated`
            if grant['mode'] != 'delegated':
                raise bad('crm_confirmation_required', 403)
            gateway._needs(row, name)
            plan = gateway._plan(db, row, who, name, arguments or {}, lang)
            limits = grant_limits(grant)
            reason = self._red_line(db, row, name, arguments, plan, limits)
            gateway._dry_run(db, who, space, plan)          # a write that would fail fails now, for both paths
            reason = reason or self._limit(db, grant, limits, now)
            identity = str(uuid.uuid4())
            if reason:
                held = gateway._hold(db, row, grant, who, name, plan, lang, origin='delegated', lifetime=PENDING_SECONDS)
                db.execute('INSERT INTO delegated_ops(id,space,user_id,session,grant_id,tool,record_kind,record_id,'
                           'payload_json,review,status,reason,operation,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (identity, row['id'], who['id'], grant['session'], grant['id'], name, plan['kind'],
                            plan['id'], json.dumps(arguments, ensure_ascii=False), plan['review'], 'pending', reason,
                            held['operationID'], now))
                self.crm._log(db, row, who['id'], 'delegated.held', plan['id'], grant=grant['id'], reason=reason)
                db.commit()
                return {'status': 'pending', 'reason': reason, 'opID': identity} | held
            before = gateway._before(db, plan)
            result = gateway._apply(db, who, space, plan)
            db.execute('INSERT INTO delegated_ops(id,space,user_id,session,grant_id,tool,record_kind,record_id,'
                       'before_json,after_json,payload_json,review,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (identity, row['id'], who['id'], grant['session'], grant['id'], name, result['kind'],
                        result['id'], json.dumps(before, ensure_ascii=False) if before else None,
                        json.dumps(result, ensure_ascii=False), json.dumps(arguments, ensure_ascii=False),
                        plan['review'], 'committed', now))
            self.crm._log(db, row, who['id'], 'delegated.commit', result['id'], grant=grant['id'], op=identity)
            db.commit()
        return {'status': 'applied', 'opID': identity, 'review': plan['review'], 'changes': plan['changes'],
                'result': result}

    # ---- undo ---------------------------------------------------------------------------------

    def undo_op(self, who, space, op):
        """Undo one delegated write. A create is removed (unless someone changed it since); an update is restored
        field by field, only where the field still holds what the agent wrote. Returns restored and conflicting fields."""
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.crm._member(db, space, who)
            item = db.execute('SELECT * FROM delegated_ops WHERE id=? AND space=?', (str(op), space)).fetchone()
            manager = 'settings' in row['perms'] or 'members' in row['perms']
            if not item or not manager and item['user_id'] != who['id']:
                raise bad('not_found', 404)
            if item['status'] != 'committed':
                raise bad('crm_op_not_undoable', 409)
            now, after = self.crm.clock(), json.loads(item['after_json'])
            current = db.execute('SELECT * FROM records WHERE id=? AND space=?', (item['record_id'], space)).fetchone()
            restored, conflicts = [], []
            if current is None or current['deleted']:
                conflicts = ['*deleted*']
            elif not item['before_json']:               # a create
                if current['version'] != after['version']:
                    conflicts = ['*edited*']            # someone worked on it since: keep it
                else:
                    db.execute('UPDATE records SET deleted=1, updated=? WHERE space=? AND (id=? OR parent=?)',
                               (now, space, current['id'], current['id']))
                    restored = ['*record*']
            else:
                before, body = json.loads(item['before_json'])['body'], json.loads(current['body'])
                for key in sorted(set(before) | set(after['body'])):
                    if before.get(key) == after['body'].get(key) or key == 'closedAt':
                        continue
                    if body.get(key) == after['body'].get(key):
                        restored.append(key)
                        if key in before:
                            body[key] = before[key]
                        else:
                            body.pop(key, None)
                    else:
                        conflicts.append(key)       # a person changed it since: theirs stays
                if restored:
                    self.crm.update(who, space, current['id'], {'body': body, 'baseVersion': current['version']}, db=db)
            db.execute("UPDATE delegated_ops SET status='undone', undone_at=?, conflicts=? WHERE id=?",
                       (now, json.dumps(conflicts), item['id']))
            self.crm._log(db, row, who['id'], 'delegated.undo', item['record_id'], op=item['id'])
            db.commit()
        return {'status': 'undone', 'restored': restored, 'conflicts': conflicts}

    # ---- digest ---------------------------------------------------------------------------------

    def digest(self, who, space, since):
        """Everything automatic since `since` (Unix seconds), grouped, newest first, for one look a day."""
        with self.store.db() as db:
            row = self.crm._member(db, space, who)
            manager = 'settings' in row['perms'] or 'members' in row['perms']
            mine = '' if manager else ' AND user_id=?'
            args = [space, since] + ([] if manager else [who['id']])
            ops = db.execute('SELECT * FROM delegated_ops WHERE space=? AND created_at>?' + mine +
                             ' ORDER BY created_at DESC', args).fetchall()
            frozen = db.execute("SELECT COUNT(*) FROM log WHERE space=? AND at>? AND action='delegated.held' "
                                "AND detail LIKE '%\"burst\"%'" + mine, args).fetchone()[0]
            captures = db.execute('SELECT status, COUNT(*) n FROM captures WHERE space=? AND created>?' + mine +
                                  ' GROUP BY status', args).fetchall()
            replies = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='watch_outbox'").fetchone():
                replies = {r['status']: r['n'] for r in db.execute(
                    'SELECT status, COUNT(*) n FROM watch_outbox WHERE created_at>? GROUP BY status', (since,))}
            now = self.crm.clock()
            waiting = db.execute("SELECT o.id FROM operations o WHERE o.space=? AND o.used IS NULL AND o.expires>? "
                                 "AND o.origin='delegated'" + mine.replace('user_id', 'o.user_id'),
                                 [space, now] + ([] if manager else [who['id']])).fetchall()
            waiting = {w['id'] for w in waiting}

        def entry(item):
            return {'opID': item['id'], 'tool': item['tool'], 'review': item['review'], 'at': item['created_at'],
                    'reason': item['reason']}
        return {
            'since': since,
            'applied': [entry(i) | {'undo': f'piko-crm undo-op {i["id"]}'} for i in ops if i['status'] == 'committed'],
            'waiting': [entry(i) | {'operationID': i['operation']} for i in ops
                        if i['status'] == 'pending' and i['operation'] in waiting],
            'undone': [entry(i) | {'conflicts': json.loads(i['conflicts'] or '[]')} for i in ops if i['status'] == 'undone'],
            'freezes': frozen,
            'captures': {c['status']: c['n'] for c in captures},
            'replies': replies,
        }


def digest_markdown(digest):
    """The digest as a short page: problems first, routine last."""
    lines = ['# Daily digest', '']
    if digest['freezes']:
        lines.append(f"**Burst limit tripped {digest['freezes']} time(s)** — the session was frozen; check what it tried.")
        lines.append('')
    lines.append(f"## Waiting for you ({len(digest['waiting'])})")
    lines += [f"- {w['review']} — *{w['reason']}* — `piko-crm confirm … {w['operationID']}`" for w in digest['waiting']]
    lines += ['', f"## Done automatically ({len(digest['applied'])})"]
    lines += [f"- {a['review']} — `{a['undo']}`" for a in digest['applied']]
    if digest['undone']:
        lines += ['', f"## Undone ({len(digest['undone'])})"]
        lines += [f"- {u['review']}" + (f" (kept your later edits: {', '.join(u['conflicts'])})" if u['conflicts'] else '')
                  for u in digest['undone']]
    if digest['captures'] or digest['replies']:
        lines += ['', '## Auto-watch']
        if digest['captures']:
            lines.append('- Recorded into CRM: ' + ', '.join(f'{k} {v}' for k, v in sorted(digest['captures'].items())))
        if digest['replies']:
            lines.append('- Replies: ' + ', '.join(f'{k} {v}' for k, v in sorted(digest['replies'].items())))
    return '\n'.join(lines) + '\n'


assert all(name in TOOLS for name in ('crm.move_deal', 'crm.update_deal'))
