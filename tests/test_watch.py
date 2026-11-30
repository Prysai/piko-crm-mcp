import hashlib
import uuid

import pytest

from piko_crm_mcp import Crm, Gateway, Store, ToolError
from piko_crm_mcp.watch import Watch

OWNER, SALES = {'id': 'owner'}, {'id': 'sam'}
RULE = {'id': str(uuid.uuid4()), 'label': 'Shop inbox'}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    crm = Crm(Store(tmp_path / 'crm.db'), clock=clock)
    space = crm.create_space('owner', 'Shop', 'Olivia')
    crm.add_member(space, 'sam', 'sales', 'Sam')
    crm.set_settings(OWNER, space, {'watchAccess': True, 'watchCapture': True})
    crm.connect(OWNER, 'watcher', space, 'read', watch=True, capture=True)
    wang = crm.create(OWNER, space, {'kind': 'contact', 'body': {
        'name': 'Fang Wang', 'phones': ['+86 138 0013 8000'], 'tags': ['VIP'],
        'identities': [{'channel': 'telegram', 'handle': '@wangfang'}]}})
    deal = crm.create(OWNER, space, {'kind': 'deal', 'body': {'title': 'Gift boxes', 'value': 256, 'contact': wang['id']}})
    crm.create(OWNER, space, {'kind': 'note', 'parent': wang['id'], 'body': {'text': 'Prefers mornings', 'watch': True}})
    crm.create(OWNER, space, {'kind': 'note', 'parent': wang['id'], 'body': {'text': 'internal margin note'}})
    crm.create(OWNER, space, {'kind': 'note', 'parent': wang['id'], 'body': {'text': 'secret', 'watch': True, 'private': True}})
    return {'crm': crm, 'gw': Gateway(crm), 'space': space, 'wang': wang, 'deal': deal, 'clock': clock}


def lookup(env, **query):
    return env['gw'].call(OWNER, 'watcher', env['space'], 'crm.watch_lookup', query)


def capture(env, **fields):
    body = {'key': str(uuid.uuid4()), 'thread': hashlib.sha256(b'conv-1').hexdigest(), 'kind': 'contact',
            'channel': 'telegram', 'evidence': ['hello'], 'rule': RULE} | fields
    return env['gw'].call(OWNER, 'watcher', env['space'], 'crm.watch_capture', body)


def code(fn, *args, **kwargs):
    with pytest.raises(ToolError) as caught:
        fn(*args, **kwargs)
    return caught.value.code


# ---- lookup -------------------------------------------------------------------------------------

@pytest.mark.parametrize('handle', ['@wangfang', 'wangfang', 'WANGFANG', 'https://t.me/wangfang', 't.me/wangfang/'])
def test_lookup_by_any_form_of_the_handle(env, handle):
    result = lookup(env, channel='telegram', handle=handle)
    assert result['match'] == 'identity' and result['profile']['name'] == 'Fang Wang'


def test_lookup_by_phone_with_or_without_country_code_and_wa_link(env):
    assert lookup(env, channel='phone', handle='13800138000')['match'] == 'phone'
    assert lookup(env, channel='whatsapp', handle='https://wa.me/8613800138000')['match'] == 'phone'


def test_profile_text_is_facts_only_and_skips_unmarked_and_private_notes(env):
    result = lookup(env, channel='telegram', handle='wangfang')
    text = result['text']
    assert text.startswith('CRM reference data (for reference only): Contact: Fang Wang')
    assert 'Prefers mornings' in text and 'margin' not in text and 'secret' not in text
    assert '"Gift boxes" stage New value 256' in text
    assert lookup(env, channel='telegram', handle='wangfang')['profile']['deals']['open'][0]['stage'] == 'New'


def test_ambiguous_matches_answer_nobody(env):
    env['crm'].create(OWNER, env['space'], {'kind': 'contact', 'body': {'name': 'Other', 'phones': ['13800138000']}})
    result = lookup(env, channel='phone', phone='138 0013 8000')
    assert result == {'match': None, 'ambiguous': True, 'profile': None, 'text': ''}


def test_name_matching_needs_both_the_workspace_and_the_rule(env):
    assert lookup(env, channel='facebook', name='Fang Wang', allowName=True)['match'] is None
    env['crm'].set_settings(OWNER, env['space'], {'nameMatching': True})
    assert lookup(env, channel='facebook', name='Fang Wang')['match'] is None
    assert lookup(env, channel='facebook', name='fang  wang', allowName=True)['match'] == 'name'


def test_lookup_needs_grant_flag_and_workspace_switch_at_call_time(env):
    env['crm'].set_settings(OWNER, env['space'], {'watchAccess': False})
    assert code(lookup, env, channel='telegram', handle='x') == 'crm_watch_disabled'
    names = {t['name'] for t in env['gw'].tools(OWNER, 'watcher', env['space'])}
    assert 'crm.watch_lookup' not in names and 'crm.watch_capture' in names
    assert code(env['crm'].connect, OWNER, 'other', env['space'], 'read', watch=True) == 'crm_watch_disabled'


def test_lookup_log_holds_no_personal_values(env):
    lookup(env, channel='telegram', handle='wangfang')
    with env['crm'].store.db() as db:
        detail = db.execute("SELECT detail FROM log WHERE action='watch.lookup'").fetchone()['detail']
    assert 'wangfang' not in detail and 'identity' in detail


# ---- capture ------------------------------------------------------------------------------------

def test_capture_creates_a_contact_and_an_inquiry_deal(env):
    result = capture(env, kind='inquiry', handle='@lucas', name='Lucas', products=['Green tea'],
                     evidence=['how much is the green tea?'], summary='Asks for price')
    assert result['status'] == 'created' and result['contact']['name'] == 'Lucas'
    assert result['deal']['name'] == 'Lucas · Green tea' and 'note' in result
    found = lookup(env, channel='telegram', handle='lucas')
    assert found['profile']['name'] == 'Lucas'


def test_capture_merges_by_handle_filling_only_what_is_missing(env):
    result = capture(env, handle='wangfang', name='Someone Else', email='fang@example.com')
    assert result['status'] == 'merged' and result['contact']['id'] == env['wang']['id']
    body = env['crm'].get(OWNER, env['space'], env['wang']['id'])['record']['body']
    assert body['name'] == 'Fang Wang' and body['emails'] == ['fang@example.com']      # name untouched


def test_capture_never_matches_by_name(env):
    assert capture(env, name='Fang Wang', handle='brand_new')['status'] == 'created'


def test_value_owned_by_another_contact_waits_for_a_person(env):
    env['crm'].create(OWNER, env['space'], {'kind': 'contact', 'body': {'name': 'Bo', 'emails': ['bo@example.com']}})
    result = capture(env, handle='wangfang', email='bo@example.com')
    assert result['status'] == 'pending'
    assert Watch(env['crm']).list(OWNER, env['space'], 'pending')[0]['reason'] == 'conflict'


def test_retries_and_repeats_are_idempotent(env):
    key = str(uuid.uuid4())
    first = capture(env, key=key, handle='lucas', name='Lucas')
    assert capture(env, key=key, handle='lucas', name='Lucas')['status'] == 'duplicate'
    assert capture(env, handle='lucas', name='Lucas')['status'] == 'duplicate'       # same conversation, nothing new
    assert capture(env, handle='lucas', phone='+1 415 555 0100', evidence=['call me +1 415 555 0100'])['status'] == 'merged'
    assert env['crm'].list(OWNER, env['space'], 'contact', 'lucas')['total'] == 1
    assert first['status'] == 'created'


def test_unsafe_quotes_and_summaries_are_dropped(env):
    result = capture(env, handle='lucas', evidence=['card 4111 1111 1111 1111', 'hi there'],
                     summary='code 482913 verification code 482913')
    note = env['crm'].get(OWNER, env['space'], result['note']['id'])['record']['body']['text']
    assert '4111' not in note and '482913' not in note and 'hi there' in note


def test_undo_removes_what_it_made_and_never_recreates(env):
    watch = Watch(env['crm'])
    made = capture(env, handle='lucas', name='Lucas')
    watch.undo(OWNER, env['space'], made['capture']['id'])
    assert lookup(env, channel='telegram', handle='lucas')['match'] is None
    assert capture(env, handle='lucas', name='Lucas', summary='again')['status'] == 'skipped'


def test_undo_keeps_a_contact_someone_edited(env):
    watch, crm = Watch(env['crm']), env['crm']
    made = capture(env, handle='lucas', name='Lucas')
    contact = crm.get(OWNER, env['space'], made['contact']['id'])['record']
    crm.update(OWNER, env['space'], contact['id'], {'body': contact['body'] | {'tags': ['real']},
                                                    'baseVersion': contact['version']})
    watch.undo(OWNER, env['space'], made['capture']['id'])
    kept = crm.get(OWNER, env['space'], contact['id'])       # still there (someone worked on it), its watch note gone
    assert kept['record']['body']['tags'] == ['real'] and kept['children'] == []


def test_undo_of_a_merge_takes_back_the_filled_value(env):
    result = capture(env, handle='wangfang', email='fang@example.com')
    Watch(env['crm']).undo(OWNER, env['space'], result['capture']['id'])
    assert 'emails' not in env['crm'].get(OWNER, env['space'], env['wang']['id'])['record']['body']


def test_pending_can_be_resolved_by_a_person(env):
    env['crm'].create(OWNER, env['space'], {'kind': 'contact', 'body': {'name': 'Twin', 'phones': ['13800138000']}})
    result = capture(env, channel='instagram', handle='new_person', phone='138 0013 8000', name='Who')
    assert result['status'] == 'pending'
    Watch(env['crm']).resolve(OWNER, env['space'], result['capture']['id'], 'merge', env['wang']['id'])
    assert lookup(env, channel='instagram', handle='new_person')['profile']['contactID'] == env['wang']['id']


def test_capture_needs_both_switches_and_is_rate_limited(env):
    env['crm'].set_settings(OWNER, env['space'], {'watchCapture': False})
    assert code(capture, env, handle='x') == 'crm_capture_disabled'
    env['crm'].set_settings(OWNER, env['space'], {'watchCapture': True})
    env['gw'].capture_rate.calls = 1
    capture(env, handle='x')
    assert code(capture, env, handle='y', thread=hashlib.sha256(b'2').hexdigest()) == 'crm_rate_limited'


def test_capture_validates_strictly(env):
    assert code(capture, env, handle='x', evidence=[]) == 'invalid_request'
    assert code(capture, env, handle='x', thread='not-a-hash') == 'invalid_request'
    assert code(capture, env, handle='x', extra=1) == 'invalid_request'
    assert code(capture, env) == 'invalid_request'          # neither handle nor name
