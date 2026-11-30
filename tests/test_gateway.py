import pytest

from piko_crm_mcp import Crm, Gateway, Store, ToolError
from piko_crm_mcp.gateway import RateLimit

OWNER, SALES, VIEWER = {'id': 'owner'}, {'id': 'sam'}, {'id': 'vic'}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    crm = Crm(Store(tmp_path / 'crm.db'), clock=clock)
    space = crm.create_space('owner', 'Test', 'Olivia')
    crm.add_member(space, 'sam', 'sales', 'Sam')
    crm.add_member(space, 'vic', 'viewer', 'Vic')
    crm.connect(OWNER, 'laptop', space, 'write')
    crm.connect(SALES, 'phone', space, 'write')
    crm.connect(VIEWER, 'tablet', space, 'read')
    contact = crm.create(OWNER, space, {'kind': 'contact', 'body': {'name': 'Fang Wang', 'tags': ['VIP']}})
    deal = crm.create(OWNER, space, {'kind': 'deal', 'body': {'title': 'Gift boxes', 'value': 4800,
                                                              'contact': contact['id']}})
    return {'crm': crm, 'gw': Gateway(crm), 'space': space, 'contact': contact, 'deal': deal, 'clock': clock}


def codes(fn, *args):
    with pytest.raises(ToolError) as caught:
        fn(*args)
    return caught.value.code


def names(env, who, session):
    return {t['name'] for t in env['gw'].tools(who, session, env['space'])}


def test_tool_list_follows_grant_and_role(env):
    assert 'crm.create_contact' in names(env, OWNER, 'laptop')
    assert names(env, VIEWER, 'tablet') == {'crm.search', 'crm.get', 'crm.tasks', 'crm.pipeline'}
    env['crm'].connect(OWNER, 'laptop', env['space'], 'read')        # narrowing the grant hides every write tool
    assert not any(t['write'] for t in env['gw'].tools(OWNER, 'laptop', env['space']))


def test_viewer_cannot_ask_for_write_and_unknown_session_is_not_connected(env):
    assert codes(env['crm'].connect, VIEWER, 'tablet', env['space'], 'write') == 'crm_forbidden'
    assert codes(env['gw'].tools, OWNER, 'other-device', env['space']) == 'crm_not_connected'
    assert codes(env['gw'].tools, {'id': 'stranger'}, 'x', env['space']) == 'not_found'


def test_reads_are_compact_and_name_what_they_mention(env):
    found = env['gw'].call(OWNER, 'laptop', env['space'], 'crm.search', {'kind': 'deal', 'q': 'gift'})
    assert found['total'] == 1 and found['more'] is False
    row = found['records'][0]
    assert row['names'][env['contact']['id']] == 'Fang Wang'
    board = env['gw'].call(VIEWER, 'tablet', env['space'], 'crm.pipeline', {})
    assert board['open'] == 4800 and board['topDeals'][0]['name'] == 'Gift boxes'


def test_writes_cannot_go_through_call_and_reads_cannot_be_prepared(env):
    assert codes(env['gw'].call, OWNER, 'laptop', env['space'], 'crm.create_contact', {'name': 'X'}) == 'invalid_request'
    assert codes(env['gw'].prepare, OWNER, 'laptop', env['space'], 'crm.search', {}) == 'invalid_request'


def test_prepare_writes_nothing_and_confirm_applies_once(env):
    gw, space = env['gw'], env['space']
    op = gw.prepare(OWNER, 'laptop', space, 'crm.update_contact',
                    {'id': env['contact']['id'], 'changes': {'company': 'Acme', 'tags': None}})
    assert op['review'] == 'Change contact "Fang Wang": Company empty → Acme; Tags VIP → empty'
    assert env['crm'].get(OWNER, space, env['contact']['id'])['record']['body'] == {'name': 'Fang Wang', 'tags': ['VIP']}
    done = gw.confirm(OWNER, 'laptop', space, op['operationID'])
    assert done['result']['body'] == {'name': 'Fang Wang', 'company': 'Acme'}
    assert codes(gw.confirm, OWNER, 'laptop', space, op['operationID']) == 'crm_operation_expired'


def test_review_is_localized(env):
    op = env['gw'].prepare(OWNER, 'laptop', env['space'], 'crm.move_deal',
                           {'id': env['deal']['id'], 'stage': 'Proposal'}, 'zh-Hans')
    assert op['review'] == '把商机「Gift boxes」从「New」移到「Proposal」'
    assert op['title'] == '移动商机'


def test_dry_run_catches_rules_the_real_write_would_hit(env):
    gw, space = env['gw'], env['space']
    # a lost stage needs a reason: refused at prepare time, not after the person said yes
    assert codes(gw.prepare, OWNER, 'laptop', space, 'crm.move_deal',
                 {'id': env['deal']['id'], 'stage': 'Lost'}) == 'crm_lost_reason_required'
    assert codes(gw.prepare, OWNER, 'laptop', space, 'crm.create_deal',
                 {'title': 'X', 'contact': env['deal']['id']}) == 'invalid_request'      # wrong kind of id
    assert gw.pending(OWNER, 'laptop', space) == []
    op = gw.prepare(OWNER, 'laptop', space, 'crm.move_deal', {'id': env['deal']['id'], 'stage': 'Lost',
                                                             'lostReason': 'Budget'})
    assert [c['field'] for c in op['changes']] == ['stage', 'lostReason']


def test_only_the_same_session_can_confirm(env):
    op = env['gw'].prepare(OWNER, 'laptop', env['space'], 'crm.create_contact', {'name': 'New person'})
    env['crm'].connect(OWNER, 'desktop', env['space'], 'write')
    assert codes(env['gw'].confirm, OWNER, 'desktop', env['space'], op['operationID']) == 'not_found'


def test_operations_expire(env):
    op = env['gw'].prepare(OWNER, 'laptop', env['space'], 'crm.create_contact', {'name': 'Late'})
    env['clock'].now += 601
    assert codes(env['gw'].confirm, OWNER, 'laptop', env['space'], op['operationID']) == 'crm_operation_expired'


def test_gate_is_checked_again_at_confirm(env):
    crm, gw, space = env['crm'], env['gw'], env['space']
    op = gw.prepare(SALES, 'phone', space, 'crm.create_contact', {'name': 'Someone'})
    crm.add_member(space, 'sam', 'viewer', 'Sam')           # role lowered after prepare
    assert codes(gw.confirm, SALES, 'phone', space, op['operationID']) == 'crm_forbidden'
    crm.add_member(space, 'sam', 'sales', 'Sam')
    crm.set_status(space, 'paused')
    assert codes(gw.confirm, SALES, 'phone', space, op['operationID']) == 'crm_paused'
    crm.set_status(space, 'enabled')
    crm.disconnect(SALES, 'phone', space)                    # revoked: gone, with its pending operations
    assert codes(gw.confirm, SALES, 'phone', space, op['operationID']) == 'crm_not_connected'


def test_reconnecting_does_not_revive_old_operations(env):
    crm, gw, space = env['crm'], env['gw'], env['space']
    op = gw.prepare(SALES, 'phone', space, 'crm.create_contact', {'name': 'Someone'})
    crm.disconnect(SALES, 'phone', space)
    crm.connect(SALES, 'phone', space, 'write')
    assert codes(gw.confirm, SALES, 'phone', space, op['operationID']) == 'not_found'


def test_private_notes_stay_private_through_tools(env):
    crm, gw, space = env['crm'], env['gw'], env['space']
    op = gw.prepare(SALES, 'phone', space, 'crm.add_note', {'parent': env['contact']['id'], 'text': 'mine', 'private': True})
    gw.confirm(SALES, 'phone', space, op['operationID'])
    assert gw.call(SALES, 'phone', space, 'crm.get', {'id': env['contact']['id']})['childrenTotal'] == 1
    assert gw.call(OWNER, 'laptop', space, 'crm.get', {'id': env['contact']['id']})['childrenTotal'] == 0


def test_rate_limit_counts_calls_per_connection(env):
    env['gw'].rate = RateLimit(calls=2, window=60)
    for _ in range(2):
        env['gw'].call(OWNER, 'laptop', env['space'], 'crm.tasks', {})
    with pytest.raises(ToolError) as caught:
        env['gw'].call(OWNER, 'laptop', env['space'], 'crm.tasks', {})
    assert caught.value.code == 'crm_rate_limited' and caught.value.status == 429
    env['gw'].tools(OWNER, 'laptop', env['space'])          # listing tools is not a call
    env['gw'].call(VIEWER, 'tablet', env['space'], 'crm.tasks', {})      # another connection has its own budget


def test_pending_operations_per_connection_are_bounded(env):
    for index in range(25):
        env['gw'].prepare(OWNER, 'laptop', env['space'], 'crm.create_contact', {'name': f'P{index}'})
    assert len(env['gw'].pending(OWNER, 'laptop', env['space'])) == 20
