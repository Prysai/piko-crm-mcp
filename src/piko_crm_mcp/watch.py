"""Auto-watch ⇄ CRM: look the counterpart up before replying, record them after.

**Lookup** (`lookup`). Before an auto-reply is composed, find the person behind the conversation: by the channel
account (handle), then the phone number, then the e-mail address, and by display name only when the workspace allows
it *and* the watch rule asks for it. Each step stops at the first that finds anybody: exactly one contact is a match,
more than one is ambiguous and answers nobody -- it never guesses. The answer is a compact profile and one short
paragraph of facts, labelled as reference data, holding no private notes and nothing the member's role may not see.
The paragraph never contains instructions; the auto-watch prompt places it *after* the user's own rules.

**Capture** (`capture`). Auto-watch runs unattended, so instead of a confirmation it gets a narrow power:

* three switches, all off by default: the workspace's `watchCapture`, the connection's `capture` flag, and the watch
  rule itself; plus contact·create in the member's role;
* it may only create a contact (and, for an inquiry, a deal), fill an EMPTY handle / phone / e-mail of an existing
  contact, and append one note marked for auto-watch. It never edits names, tags, stages, amounts or owners, never
  deletes, and never matches by name;
* anything unsure -- several matches, a value that belongs to another contact, a person outside the member's scope --
  is not written but waits as `pending` for a person to merge, create or discard (30 days);
* every capture is one row that can be undone; a person the user deleted or undid is never recreated;
* retries with the same `key` answer the earlier result; one note per conversation a day unless something is new;
* a conversation known only by a display name (`threadBy: "name"`) may add notes to the person it recorded before, but
  a new phone, e-mail or account for them waits for a person (`unconfirmed`): two people can share a name;
* card numbers, ID numbers and codes are dropped from every quote and summary before anything is stored.
"""
import hashlib
import json
import time
import uuid

from . import perms as P
from .crm import CHANNELS, email_key, fold, handle_key, phone_key, same_phone, whatsapp_phone
from .errors import bad
from .i18n import say
from .safety import unsafe

QUERY_KEYS = ('channel', 'handle', 'phone', 'email', 'name', 'allowName')
MAX_QUERY, NOTES, NOTE_CUT, TASKS, DEALS, TEXT_MAX = 300, 5, 400, 3, 5, 1500
OPEN_TASKS = ('backlog', 'todo', 'doing')
PHONE_CHARS = set('+0123456789 -().')

CAPTURE_KEYS = ('key', 'thread', 'threadBy', 'kind', 'channel', 'handle', 'phone', 'email', 'name', 'products', 'summary',
                'evidence', 'why', 'rule', 'observedAt')
CAPTURE_REQUIRED = ('key', 'thread', 'kind', 'channel', 'evidence', 'rule')
CAPTURE_KINDS = ('contact', 'inquiry')
MAX_VALUE, MAX_NAME, MAX_PRODUCTS, MAX_PRODUCT, MAX_SUMMARY, MAX_QUOTES, MAX_QUOTE, MAX_WHY, MAX_LABEL = \
    300, 200, 8, 100, 400, 3, 200, 200, 80
PENDING_DAYS, NOTE_GAP = 30, 86400

WORDS = {
    'label': ('CRM 参考资料（仅供参考）', 'CRM 參考資料（僅供參考）', 'CRM reference data (for reference only)'),
    'contact': ('联系人：{name}', '聯絡人：{name}', 'Contact: {name}'),
    'company': ('公司：{text}', '公司：{text}', 'company: {text}'),
    'organization': ('组织：{text}', '組織：{text}', 'organization: {text}'),
    'tags': ('标签：{text}', '標籤：{text}', 'tags: {text}'),
    'deals': ('进行中的商机：{text}', '進行中的商機：{text}', 'Open deals: {text}'),
    'stage': ('阶段 {text}', '階段 {text}', 'stage {text}'),
    'value': ('金额 {text}', '金額 {text}', 'value {text}'),
    'close': ('预计成交 {text}', '預計成交 {text}', 'expected close {text}'),
    'won': ('已成交 {n} 次', '已成交 {n} 次', 'Won {n} times'),
    'lastWon': ('最近一次 {date}', '最近一次 {date}', 'last on {date}'),
    'notes': ('备注：{text}', '備註：{text}', 'Notes: {text}'),
    'note': ('（{date}）{text}', '（{date}）{text}', '({date}) {text}'),
    'tasks': ('待办：{text}', '待辦：{text}', 'Open tasks: {text}'),
    'due': ('（截止 {date}）', '（截止 {date}）', ' (due {date})'),
    'last': ('最近联系：{date}', '最近聯絡：{date}', 'Last contact: {date}'),
    'sep': ('、', '、', ', '), 'part': ('，', '，', ', '), 'item': ('；', '；', '; '), 'end': ('。', '。', '. '),
    'colon': ('：', '：', ': '),
    'title': ('值守记录', '值守記錄', 'Auto-watch record'),
    'quotes': ('原话：', '原話：', 'Quotes: '),
    'products': ('提到的产品：', '提到的產品：', 'Products mentioned: '),
    'open': ('「', '「', '"'), 'shut': ('」', '」', '"'), 'gap': ('', '', ' '),
}


def _w(key, lang, **values):
    words = say(WORDS[key], lang)
    return words.format(**values) if values else words


def _date(ts):
    return time.strftime('%Y-%m-%d', time.gmtime(ts))


def _flat(text, size):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= size else text[:size - 1] + '…'


def _amount(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(round(value, 2) if isinstance(value, float) else value)


def _digest(kind, text):
    return hashlib.sha256((kind + '\n' + text).encode('utf-8')).hexdigest()


def watch_query(payload):
    """Validate a lookup: {channel, handle?, phone?, email?, name?, allowName?}; at least one of the four values.
    A numeric handle on phone / WhatsApp is a phone, a handle on e-mail is an address, a wa.me link is a phone."""
    if not isinstance(payload, dict) or not set(payload) <= set(QUERY_KEYS) or payload.get('channel') not in CHANNELS:
        raise bad()
    query = {'channel': payload['channel'], 'allowName': payload.get('allowName', False)}
    if not isinstance(query['allowName'], bool):
        raise bad()
    for key in ('handle', 'phone', 'email', 'name'):
        value = payload.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > MAX_QUERY):
            raise bad()
        query[key] = fold(value)
    if not any(query[key] for key in ('handle', 'phone', 'email', 'name')):
        raise bad()
    handle = query['handle']
    if handle and not query['phone']:
        linked = whatsapp_phone(handle)
        if linked:
            query['phone'], query['handle'] = linked, ''
        elif query['channel'] in ('phone', 'whatsapp') and set(handle) <= PHONE_CHARS and phone_key(handle):
            query['phone'] = handle
    if query['channel'] == 'email' and handle and not query['email'] and '@' in handle:
        query['email'] = handle
    return query


def capture_body(payload):
    """Validate a capture (extra keys → 400) and apply the safety floor: a summary, `why` or quote holding a card
    number, an ID number or a code is dropped; a phone without five digits or an e-mail without '@' is left out."""
    if not isinstance(payload, dict) or not set(payload) <= set(CAPTURE_KEYS) or \
            not set(CAPTURE_REQUIRED) <= set(payload):
        raise bad()

    def text(value, limit):
        if value is None:
            return ''
        if not isinstance(value, str) or len(value) > limit:
            raise bad()
        return fold(value)

    def as_uuid(value):
        try:
            return str(uuid.UUID(value)) if isinstance(value, str) and len(value) <= 64 else None
        except ValueError:
            return None
    key, thread, rule = as_uuid(payload['key']), payload['thread'], payload['rule']
    if not key or not isinstance(thread, str) or len(thread) != 64 or not all(c in '0123456789abcdef' for c in thread):
        raise bad()
    if payload['kind'] not in CAPTURE_KINDS or payload['channel'] not in CHANNELS:
        raise bad()
    if not isinstance(rule, dict) or set(rule) != {'id', 'label'} or not as_uuid(rule['id']) or \
            not isinstance(rule['label'], str) or len(rule['label']) > MAX_LABEL:
        raise bad()
    body = {'key': key, 'thread': thread, 'kind': payload['kind'], 'channel': payload['channel'],
            'handle': text(payload.get('handle'), MAX_VALUE), 'phone': text(payload.get('phone'), MAX_VALUE),
            'email': text(payload.get('email'), MAX_VALUE), 'name': text(payload.get('name'), MAX_NAME),
            'summary': text(payload.get('summary'), MAX_SUMMARY), 'why': text(payload.get('why'), MAX_WHY),
            'rule': {'id': as_uuid(rule['id']), 'label': fold(rule['label'])},
            'threadBy': payload.get('threadBy', 'id')}
    if body['threadBy'] not in ('id', 'name'):
        raise bad()
    products, evidence = payload.get('products', []), payload['evidence']
    if not isinstance(products, list) or len(products) > MAX_PRODUCTS or \
            not all(isinstance(p, str) and fold(p) and len(p) <= MAX_PRODUCT for p in products):
        raise bad()
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_QUOTES or \
            not all(isinstance(q, str) and fold(q) and len(q) <= MAX_QUOTE for q in evidence):
        raise bad()
    observed = payload.get('observedAt')
    if observed is not None and (isinstance(observed, bool) or not isinstance(observed, (int, float)) or
                                 not 0 < observed < 1e11):
        raise bad()
    if not (body['handle'] or body['name']):
        raise bad()
    body['products'] = list(dict.fromkeys(fold(p) for p in products))
    body['evidence'] = [fold(q) for q in evidence if not unsafe(q)]
    for key in ('summary', 'why'):
        if unsafe(body[key]):
            body[key] = ''
    if body['phone'] and not phone_key(body['phone']):
        body['phone'] = ''
    if body['email'] and not email_key(body['email']):
        body['email'] = ''
    body['observedAt'] = observed
    return body


class Watch:
    """Lookup and capture over a `Crm`. The gateway gates every call first (member, enabled, grant flags, rate)."""

    def __init__(self, crm):
        self.crm, self.store = crm, crm.store

    # ---- finding the person (shared by lookup and capture) --------------------------------------

    def _contacts(self, db, row, visible_only=True):
        rows = db.execute("SELECT * FROM records WHERE space=? AND kind='contact' AND deleted=0 ORDER BY created",
                          (row['id'],)).fetchall()
        return [r for r in rows if not visible_only or self.crm.sees(row, r)]

    @staticmethod
    def _owners(contacts, query):
        """Contacts behind each identity field: {'identity': [ids], 'phone': [...], 'email': [...]}."""
        found = {'identity': [], 'phone': [], 'email': []}
        handle = handle_key(query.get('handle', ''))
        for record in contacts:
            body = json.loads(record['body'])
            identities = body.get('identities', [])
            if handle and any(i['channel'] == query['channel'] and handle_key(i.get('handle', '')) == handle
                              for i in identities):
                found['identity'].append(record['id'])
            if query.get('phone') and (any(same_phone(query['phone'], p) for p in body.get('phones', [])) or
                                       any(i['channel'] in ('phone', 'whatsapp') and same_phone(query['phone'], i.get('handle'))
                                           for i in identities)):
                found['phone'].append(record['id'])
            if query.get('email') and email_key(query['email']) in \
                    {email_key(e) for e in body.get('emails', [])} | \
                    {email_key(i.get('handle')) for i in identities if i['channel'] == 'email'}:
                found['email'].append(record['id'])
        return found

    @staticmethod
    def _chain(owners):
        """Handle → phone → e-mail; the first step that finds anybody decides."""
        for step in ('identity', 'phone', 'email'):
            if len(owners[step]) == 1:
                return 'one', owners[step], step
            if owners[step]:
                return 'many', owners[step], step
        return 'none', [], None

    # ---- lookup ---------------------------------------------------------------------------------

    def lookup(self, db, row, query, lang):
        self.crm._allow(row, 'view:contact')
        settings = self.crm.settings(row)
        contacts = self._contacts(db, row)
        found, ids, step = self._chain(self._owners(contacts, query))
        if found == 'none' and query['name'] and query['allowName'] and settings['nameMatching']:
            name = query['name'].lower()
            ids = [r['id'] for r in contacts
                   if fold(json.loads(r['body']).get('name', '')).lower() == name or
                   any(i['channel'] == query['channel'] and fold(i.get('name', '')).lower() == name
                       for i in json.loads(r['body']).get('identities', []))]
            found, step = ('one' if len(ids) == 1 else 'many' if ids else 'none'), 'name'
        if found == 'many':
            return {'match': None, 'ambiguous': True, 'profile': None, 'text': ''}
        if found == 'none':
            return {'match': None, 'ambiguous': False, 'profile': None, 'text': ''}
        record = next(r for r in contacts if r['id'] == ids[0])
        profile = self._profile(db, row, record, query['channel'], settings)
        return {'match': step, 'ambiguous': False, 'profile': profile, 'text': self._text(profile, lang)}

    def _profile(self, db, row, record, channel, settings):
        crm, body = self.crm, json.loads(record['body'])
        stages = {s['id']: s for s in crm.stages(db, row)}
        deals = []
        if P.allows(row['perms'], 'view:deal'):
            deals = [crm.view(r) for r in crm._visible(db, row, 'deal') if json.loads(r['body']).get('contact') == record['id']]
        open_deals = [d for d in deals if stages.get(d['body'].get('stage'), {}).get('type') == 'open']
        won = [d for d in deals if stages.get(d['body'].get('stage'), {}).get('type') == 'won']
        parents = {record['id']} | {d['id'] for d in deals}
        children = [r for r in db.execute('SELECT * FROM records WHERE space=? AND deleted=0 AND parent IN (%s)'
                                          % ','.join('?' * len(parents)), [row['id'], *parents]).fetchall()
                    if crm.sees(row, r)]
        every = settings['watchNotesDefault'] == 'all'
        notes = sorted((crm.view(r) for r in children if r['kind'] == 'note' and r['private_to'] is None and
                        (every or json.loads(r['body']).get('watch'))), key=lambda n: -n['updatedAt'])[:NOTES]
        tasks = sorted((crm.view(r) for r in children if r['kind'] == 'task' and
                        json.loads(r['body']).get('status', 'todo') in OPEN_TASKS),
                       key=lambda t: (t['body'].get('due') is None, t['body'].get('due') or 0))[:TASKS]
        organization = None
        if body.get('organization'):
            org = db.execute('SELECT * FROM records WHERE id=? AND space=?', (body['organization'], row['id'])).fetchone()
            organization = json.loads(org['body']).get('name') if org and crm.sees(row, org) else None
        moments = [record['updated']] + [d['createdAt'] for d in deals] + [n['createdAt'] for n in notes]
        return {
            'contactID': record['id'], 'name': body.get('name', ''), 'company': body.get('company'),
            'organizationName': organization, 'channel': channel, 'source': body.get('source'),
            'tags': body.get('tags', []),
            'deals': {'open': [{'title': d['body'].get('title', ''),
                                'stage': stages.get(d['body'].get('stage'), {}).get('label'),
                                'value': d['body'].get('value'), 'expectedClose': d['body'].get('expectedClose')}
                               for d in sorted(open_deals, key=lambda d: -d['createdAt'])[:DEALS]],
                      'won': len(won), 'lastWonAt': max((d['body'].get('closedAt') or 0 for d in won), default=None) or None},
            'notes': [{'title': n['body'].get('title'), 'text': _flat(n['body'].get('text'), NOTE_CUT),
                       'at': n['updatedAt']} for n in notes],
            'tasks': [{'title': t['body'].get('title', ''), 'due': t['body'].get('due'),
                       'status': t['body'].get('status', 'todo')} for t in tasks],
            'lastContactAt': max(moments)}

    @staticmethod
    def _text(profile, lang):
        """One paragraph of facts, labelled as reference data. No instructions, nothing but what the profile holds."""
        part, sep, item, end = _w('part', lang), _w('sep', lang), _w('item', lang), _w('end', lang)
        first = [_w('contact', lang, name=_flat(profile['name'], 80))]
        for key, value in (('company', profile['company']), ('organization', profile['organizationName'])):
            if value:
                first.append(_w(key, lang, text=_flat(value, 80)))
        if profile['tags']:
            first.append(_w('tags', lang, text=sep.join(_flat(t, 30) for t in profile['tags'][:8])))
        lines = [part.join(first)]
        deals = profile['deals']
        if deals['open']:
            rows = []
            for d in deals['open']:
                bits = ['"' + _flat(d['title'], 60) + '"']
                if d['stage']:
                    bits.append(_w('stage', lang, text=_flat(d['stage'], 30)))
                if d['value'] is not None:
                    bits.append(_w('value', lang, text=_amount(d['value'])))
                if d['expectedClose']:
                    bits.append(_w('close', lang, text=_date(d['expectedClose'])))
                rows.append(' '.join(bits))
            lines.append(_w('deals', lang, text=item.join(rows)))
        if deals['won']:
            won = _w('won', lang, n=deals['won'])
            lines.append(won + (part + _w('lastWon', lang, date=_date(deals['lastWonAt'])) if deals['lastWonAt'] else ''))
        if profile['tasks']:
            lines.append(_w('tasks', lang, text=item.join(
                _flat(t['title'], 60) + (_w('due', lang, date=_date(t['due'])) if t['due'] else '') for t in profile['tasks'])))
        lines.append(_w('last', lang, date=_date(profile['lastContactAt'])))
        if profile['notes']:
            lines.append(_w('notes', lang, text=item.join(
                _w('note', lang, date=_date(n['at']), text=n['text']) for n in profile['notes'])))
        text = _w('label', lang) + _w('colon', lang) + end.join(line.rstrip('。. ') for line in lines) + end.strip()
        return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 1] + '…'

    # ---- capture --------------------------------------------------------------------------------

    def _live(self, db, row, identity, kind='contact'):
        if not identity:
            return None
        return db.execute('SELECT * FROM records WHERE id=? AND space=? AND kind=? AND deleted=0',
                          (identity, row['id'], kind)).fetchone()

    def _note_text(self, body, lang):
        parts = []
        if body['summary']:
            parts.append(body['summary'])
        if body['evidence']:
            parts.append(_w('quotes', lang) + _w('gap', lang).join(
                _w('open', lang) + quote + _w('shut', lang) for quote in body['evidence']))
        if body['products']:
            parts.append(_w('products', lang) + _w('sep', lang).join(body['products']))
        return '\n'.join(parts)

    def _note(self, db, row, who, parent, body, lang):
        if not P.allows(row['perms'], 'create:note'):
            return None
        text = self._note_text(body, lang)
        if not text.strip():
            return None
        return self.crm.create(who, row['id'], {'kind': 'note', 'parent': parent, 'body': {
            'title': _w('title', lang), 'text': text, 'watch': True}}, db=db)['id']

    def _open_deal(self, db, row, contact):
        types = {s['id']: s['type'] for s in self.crm.stages(db, row)}
        for record in db.execute("SELECT * FROM records WHERE space=? AND kind='deal' AND deleted=0 ORDER BY created DESC",
                                 (row['id'],)).fetchall():
            deal = json.loads(record['body'])
            if deal.get('contact') == contact and types.get(deal.get('stage')) == 'open' and self.crm.sees(row, record):
                return record['id']
        return None

    def _deal(self, db, row, who, contact, name, body):
        if not P.allows(row['perms'], 'create:deal'):
            return None
        title = (name + ' · ' + body['products'][0] if body['products'] else name)[:200]
        return self.crm.create(who, row['id'], {'kind': 'deal', 'body': {'title': title, 'contact': contact,
                                                                        'assignee': who['id']}}, db=db)['id']

    def _fills(self, target, body):
        """What a merge would add to a contact: only what is missing."""
        fills = {}
        identities = target.get('identities', [])
        if body['handle'] and not any(i['channel'] == body['channel'] and i.get('handle') for i in identities):
            fills['identity'] = {'channel': body['channel'], 'handle': body['handle']}
        if body['phone'] and not any(same_phone(body['phone'], p) for p in target.get('phones', [])):
            fills['phone'] = body['phone']
        if body['email'] and email_key(body['email']) not in {email_key(e) for e in target.get('emails', [])}:
            fills['email'] = email_key(body['email'])
        return fills

    def capture(self, db, row, who, grant, body, lang):
        """Runs inside the caller's transaction, gates already passed. Returns {status, capture, contact?, deal?, note?}."""
        crm, now = self.crm, self.crm.clock()
        db.execute("UPDATE captures SET status='discarded', resolution='auto', payload=NULL, resolved=? "
                   "WHERE space=? AND status='pending' AND created<?", (now, row['id'], now - PENDING_DAYS * 86400))
        earlier = db.execute('SELECT * FROM captures WHERE space=? AND grant_id=? AND key=?',
                             (row['id'], grant['id'], body['key'])).fetchone()
        if earlier:         # a retry answers what happened the first time
            return self._result(db, row, earlier, 'duplicate')
        thread = db.execute('SELECT * FROM captures WHERE space=? AND thread=? ORDER BY created, rowid',
                            (row['id'], body['thread'])).fetchall()
        if any(r['status'] == 'undone' or r['status'] == 'discarded' and r['resolution'] != 'auto' for r in thread):
            return {'status': 'skipped', 'capture': None}       # the user said no to this conversation once
        waiting = next((r for r in reversed(thread) if r['status'] == 'pending'), None)
        if waiting:
            return self._refresh(db, row, waiting, body)
        query = {'channel': body['channel'], 'handle': body['handle'], 'phone': body['phone'], 'email': body['email']}
        contacts = self._contacts(db, row, visible_only=False)       # duplicates are found even outside my scope
        owners = self._owners(contacts, query)
        recorded = next((r for r in reversed(thread) if r['contact'] and r['status'] in ('created', 'merged')), None)
        reason, candidates, target = None, [], None
        if recorded:
            target = self._live(db, row, recorded['contact'])
            if target is None:
                return {'status': 'skipped', 'capture': None}   # deleted by the user: never recreated
        else:
            found, ids, _ = self._chain(owners)
            if found == 'many':
                reason, candidates = 'ambiguous', ids
            elif found == 'one':
                target = self._live(db, row, ids[0])
        if target is not None and not reason:
            if not crm.sees(row, target):
                reason, candidates, target = 'conflict', [target['id']], None      # outside my scope: no hint why
            elif recorded and body['threadBy'] == 'name' and self._fills(json.loads(target['body']), body):
                # The conversation is only known by a display name, and two people can share one. Recognising the
                # person this "conversation" recorded is fine for a note, but adding a new phone, e-mail or account
                # to them could attach a stranger's details to the wrong customer: a person confirms that.
                reason, candidates, target = 'unconfirmed', [target['id']], None
            else:
                fills = self._fills(json.loads(target['body']), body)
                steps = {'identity': 'identity', 'phone': 'phone', 'email': 'email'}
                others = [o for step in steps if step in fills for o in owners[step] if o != target['id']]
                if others:
                    reason, candidates, target = 'conflict', [target['id']] + others, None
        products = sorted(_digest('product', p.lower()) for p in body['products'])
        if reason:
            write, status = {}, 'pending'
        elif target is not None:
            write = self._merge(db, row, who, target, body, lang,
                                [r for r in thread if r['contact'] == target['id']], products)
            if write is None:
                return self._result(db, row, thread[-1], 'duplicate') if thread else {'status': 'duplicate', 'capture': None}
            status = 'merged'
        else:
            write, status = self._create(db, row, who, body, lang, owners), 'created'
        identity = str(uuid.uuid4())
        payload = json.dumps({k: body[k] for k in ('kind', 'channel', 'handle', 'phone', 'email', 'name', 'products',
                                                   'summary', 'evidence', 'why')}, ensure_ascii=False) \
            if status == 'pending' else None
        db.execute('INSERT INTO captures(id,space,user_id,grant_id,key,thread,kind,channel,status,reason,contact,deal,'
                   'note,made_contact,made_deal,filled,products,candidates,rule_id,rule_label,payload,versions,created) '
                   'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (identity, row['id'], who['id'], grant['id'], body['key'], body['thread'], body['kind'],
                    body['channel'], status, reason, write.get('contact'), write.get('deal'), write.get('note'),
                    write.get('made_contact'), write.get('made_deal'), json.dumps(write.get('filled') or {}),
                    json.dumps(products), json.dumps(candidates), body['rule']['id'], body['rule']['label'], payload,
                    json.dumps(self._versions(db, write)), now))
        crm._log(db, row, who['id'], 'watch.capture', write.get('contact'), status=status, grant=grant['id'])
        return self._result(db, row, db.execute('SELECT * FROM captures WHERE id=?', (identity,)).fetchone(), status)

    def _versions(self, db, write):
        versions = {}
        for key in ('contact', 'deal'):
            if write.get(key):
                found = db.execute('SELECT version FROM records WHERE id=?', (write[key],)).fetchone()
                if found:
                    versions[key] = found['version']
        return versions

    def _create(self, db, row, who, body, lang, owners):
        name = (body['name'] or body['handle'])[:MAX_NAME]
        person = {'name': name, 'source': body['channel']}
        if body['handle'] or body['name']:
            person['identities'] = [{'channel': body['channel']} | ({'handle': body['handle']} if body['handle'] else {}) |
                                    ({'name': body['name']} if body['name'] else {})]
        if body['phone'] and not owners['phone']:       # a number someone has is never put on a second person
            person['phones'] = [body['phone']]
        if body['email'] and not owners['email']:
            person['emails'] = [email_key(body['email'])]
        contact = self.crm.create(who, row['id'], {'kind': 'contact', 'body': person}, db=db)['id']
        deal = self._deal(db, row, who, contact, name, body) if body['kind'] == 'inquiry' else None
        note = self._note(db, row, who, deal or contact, body, lang)
        return {'contact': contact, 'deal': deal, 'note': note, 'made_contact': contact, 'made_deal': deal, 'filled': {}}

    def _merge(self, db, row, who, record, body, lang, thread, products):
        previous = json.loads(record['body'])
        fills = self._fills(previous, body) if P.allows(row['perms'], 'edit:contact') else {}
        seen = set()
        inquired = False
        for r in thread:
            seen |= set(json.loads(r['products'] or '[]'))
            inquired = inquired or r['kind'] == 'inquiry'
        upgrade = body['kind'] == 'inquiry' and bool(thread) and not inquired
        fresh = bool(fills) or upgrade or bool(set(products) - seen)
        if thread and not fresh:
            return None
        if fills:
            merged = dict(previous)
            if 'identity' in fills:
                merged['identities'] = previous.get('identities', []) + [fills['identity']]
            if 'phone' in fills:
                merged['phones'] = previous.get('phones', []) + [fills['phone']]
            if 'email' in fills:
                merged['emails'] = previous.get('emails', []) + [fills['email']]
            self.crm.update(who, row['id'], record['id'], {'body': merged, 'baseVersion': record['version']}, db=db)
        deal = made = None
        if body['kind'] == 'inquiry':
            deal = self._open_deal(db, row, record['id'])
            if deal is None:
                deal = made = self._deal(db, row, who, record['id'], previous.get('name') or body['name'], body)
        last_note = max((r['created'] for r in thread if r['note']), default=None)
        note = None
        if made or not thread or fresh or last_note is None or last_note <= self.crm.clock() - NOTE_GAP:
            note = self._note(db, row, who, deal or record['id'], body, lang)
        if not fills and not made and not note:
            return None
        return {'contact': record['id'], 'deal': deal, 'note': note, 'made_deal': made, 'filled': fills}

    def _refresh(self, db, row, waiting, body):
        """A pending capture of the same conversation takes in what is new; nothing new → duplicate."""
        stored = json.loads(waiting['payload'] or '{}')
        merged = dict(stored)
        for key in ('handle', 'phone', 'email', 'name'):
            if body[key] and not stored.get(key):
                merged[key] = body[key]
        merged['products'] = list(dict.fromkeys(stored.get('products', []) + body['products']))[:MAX_PRODUCTS]
        if body['kind'] == 'inquiry':
            merged['kind'] = 'inquiry'
        if merged == stored:
            return self._result(db, row, waiting, 'duplicate')
        for key in ('summary', 'why'):
            merged[key] = body[key] or stored.get(key, '')
        merged['evidence'] = body['evidence'] or stored.get('evidence', [])
        db.execute('UPDATE captures SET payload=?, kind=? WHERE id=?',
                   (json.dumps(merged, ensure_ascii=False), merged['kind'], waiting['id']))
        return self._result(db, row, waiting, 'pending')

    def _result(self, db, row, item, status):
        result = {'status': status, 'capture': {'id': item['id'], 'status': item['status'], 'createdAt': item['created']}}
        for key, kind in (('contact', 'contact'), ('deal', 'deal')):
            record = self._live(db, row, item[key], kind)
            if record and self.crm.sees(row, record):
                body = json.loads(record['body'])
                result[key] = {'id': record['id'], 'name': body.get('name') or body.get('title') or ''}
        if item['note'] and self._live(db, row, item['note'], 'note'):
            result['note'] = {'id': item['note']}
        return result

    # ---- people review what auto-watch did: list, undo, resolve -----------------------------------

    @staticmethod
    def _manager(row):
        return P.allows(row['perms'], 'settings') or P.allows(row['perms'], 'members')

    def _row(self, db, row, capture):
        item = db.execute('SELECT * FROM captures WHERE id=? AND space=?', (str(capture), row['id'])).fetchone()
        if not item or not self._manager(row) and item['user_id'] != row['me']:
            raise bad('not_found', 404)
        return item

    def list(self, who, space, status=None):
        with self.store.db() as db:
            row = self.crm._member(db, space, who)
            self.crm._allow(row, 'view:contact')
            items = db.execute('SELECT * FROM captures WHERE space=? ORDER BY created DESC LIMIT 200', (space,)).fetchall()
            out = []
            for item in items:
                if (status and item['status'] != status) or (not self._manager(row) and item['user_id'] != who['id']):
                    continue
                view = self._result(db, row, item, item['status']) | {
                    'kind': item['kind'], 'channel': item['channel'], 'reason': item['reason'], 'rule': item['rule_label']}
                if item['status'] == 'pending':
                    view['proposed'] = json.loads(item['payload'] or '{}')
                    view['candidates'] = [c for c in json.loads(item['candidates'] or '[]')
                                          if self._live(db, row, c) and self.crm.sees(row, self._live(db, row, c))]
                out.append(view)
            return out

    def _delete(self, db, row, identity):
        now = self.crm.clock()
        db.execute('UPDATE records SET deleted=1, updated=? WHERE space=? AND (id=? OR parent=?)',
                   (now, row['id'], identity, identity))

    def _untouched(self, db, row, item, key):
        """Nobody changed what the capture made: same version, and no children but the capture's own notes."""
        record = self._live(db, row, item[key], key)
        if not record:
            return False
        versions = json.loads(item['versions'] or '{}')
        if key in versions and record['version'] != versions[key]:
            return False
        ours = {r['note'] for r in db.execute('SELECT note FROM captures WHERE space=? AND thread=? AND note IS NOT NULL',
                                               (row['id'], item['thread']))}
        made = {r['made_deal'] for r in db.execute('SELECT made_deal FROM captures WHERE space=? AND thread=? '
                                                   'AND made_deal IS NOT NULL', (row['id'], item['thread']))}
        for child in db.execute('SELECT id, kind FROM records WHERE space=? AND parent=? AND deleted=0',
                                (row['id'], record['id'])):
            if child['id'] not in ours:
                return False
        if key == 'contact':
            for deal in db.execute("SELECT id, body FROM records WHERE space=? AND kind='deal' AND deleted=0", (row['id'],)):
                if deal['id'] not in made and json.loads(deal['body']).get('contact') == record['id']:
                    return False
        return True

    def undo(self, who, space, capture):
        """`created`: delete what it made unless someone changed it since (then only its note goes);
        `merged`: delete its note, its new deal if untouched, and the handle / phone / e-mail it filled in."""
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.crm._member(db, space, who)
            item = self._row(db, row, capture)
            if item['status'] not in ('created', 'merged'):
                raise bad('crm_capture_not_undoable', 409)
            if item['made_deal'] and self._untouched(db, row, item, 'deal'):
                self._delete(db, row, item['made_deal'])
            if item['status'] == 'created' and item['made_contact'] and self._untouched(db, row, item, 'contact'):
                self._delete(db, row, item['made_contact'])
            elif item['note']:
                self._delete(db, row, item['note'])
            filled = json.loads(item['filled'] or '{}')
            contact = self._live(db, row, item['contact']) if filled else None
            if contact:
                body = json.loads(contact['body'])
                if 'identity' in filled:
                    body['identities'] = [i for i in body.get('identities', []) if i != filled['identity']]
                if 'phone' in filled:
                    body['phones'] = [p for p in body.get('phones', []) if p != filled['phone']]
                if 'email' in filled:
                    body['emails'] = [e for e in body.get('emails', []) if e != filled['email']]
                db.execute('UPDATE records SET body=?, version=version+1, updated=? WHERE id=?',
                           (json.dumps({k: v for k, v in body.items() if v != []}, ensure_ascii=False),
                            self.crm.clock(), contact['id']))
            db.execute("UPDATE captures SET status='undone', resolved=? WHERE id=?", (self.crm.clock(), item['id']))
            self.crm._log(db, row, who['id'], 'watch.undo', item['id'])
            db.commit()
        return {'status': 'undone'}

    def resolve(self, who, space, capture, action, contact=None, lang='en'):
        """A pending capture: `discard`, `create` a new contact from it, or `merge` it into `contact`."""
        if action not in ('discard', 'create', 'merge') or (action == 'merge') != (contact is not None):
            raise bad()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.crm._member(db, space, who)
            item = self._row(db, row, capture)
            if item['status'] != 'pending':
                raise bad('crm_capture_not_pending', 409)
            now = self.crm.clock()
            if action == 'discard':
                db.execute("UPDATE captures SET status='discarded', resolution='user', payload=NULL, resolved=? WHERE id=?",
                           (now, item['id']))
            else:
                body = json.loads(item['payload']) | {'key': item['key'], 'thread': item['thread'],
                                                      'rule': {'id': item['rule_id'], 'label': item['rule_label']}}
                if action == 'create':
                    write, status = self._create(db, row, who, body, lang,
                                                 self._owners(self._contacts(db, row, False), body)), 'created'
                else:
                    target = self.crm._record(db, row, contact)
                    if target['kind'] != 'contact':
                        raise bad('not_found', 404)
                    write, status = self._merge(db, row, who, target, body, lang, [], []) or {'contact': target['id']}, 'merged'
                db.execute('UPDATE captures SET status=?, resolution=?, contact=?, deal=?, note=?, made_contact=?, '
                           'made_deal=?, filled=?, payload=NULL, versions=?, resolved=? WHERE id=?',
                           (status, 'user', write.get('contact'), write.get('deal'), write.get('note'),
                            write.get('made_contact'), write.get('made_deal'), json.dumps(write.get('filled') or {}),
                            json.dumps(self._versions(db, write)), now, item['id']))
            self.crm._log(db, row, who['id'], 'watch.resolve', item['id'], choice=action)
            db.commit()
        return {'status': 'resolved', 'action': action}
