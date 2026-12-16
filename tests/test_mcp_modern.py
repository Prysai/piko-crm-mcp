"""MCP 2026-07-28: no handshake, version and capabilities on every request, approval via input_required."""
import io
import json

import pytest

from piko_crm_mcp import Crm, Gateway, Store
from piko_crm_mcp.mcp_server import Seal, Server

ME = {'id': 'me'}
FORM = {'elicitation': {'form': {}}}


def meta(caps=None, version='2026-07-28'):
    return {'io.modelcontextprotocol/protocolVersion': version,
            'io.modelcontextprotocol/clientInfo': {'name': 'test', 'version': '0'},
            'io.modelcontextprotocol/clientCapabilities': FORM if caps is None else caps}


@pytest.fixture
def env(tmp_path):
    crm = Crm(Store(tmp_path / 'crm.db'))
    space = crm.create_space('me', 'Demo', 'Me')
    crm.connect(ME, 'agent', space, 'write')
    return crm, space


def server(env, **options):
    crm, space = env
    return Server(Gateway(crm), ME, 'agent', space, reader=io.StringIO(), writer=io.StringIO(), errors=io.StringIO(),
                  **options)


def call(srv, identity, method, params=None, caps=None, version='2026-07-28'):
    params = dict(params or {}) | {'_meta': meta(caps, version)}
    return srv.handle({'jsonrpc': '2.0', 'id': identity, 'method': method, 'params': params})


def create(srv, identity, extra=None, caps=None, name='Ada'):
    return call(srv, identity, 'tools/call', {'name': 'crm.create_contact', 'arguments': {'name': name}} | (extra or {}),
                caps)


def contacts(env):
    crm, space = env
    return crm.list(ME, space, 'contact')['total']


def test_discover_needs_no_handshake(env):
    reply = call(server(env), 'd', 'server/discover')['result']
    assert reply['resultType'] == 'complete'
    assert reply['supportedVersions'][0] == '2026-07-28' and '2025-11-25' in reply['supportedVersions']
    assert reply['capabilities'] == {'tools': {}}
    assert reply['_meta']['io.modelcontextprotocol/serverInfo']['name'] == 'piko-crm-mcp'
    assert reply['cacheScope'] == 'public' and reply['ttlMs'] > 0


def test_tools_list_without_initialize(env):
    reply = call(server(env), 1, 'tools/list')['result']
    assert reply['resultType'] == 'complete' and reply['cacheScope'] == 'private' and reply['ttlMs'] > 0
    names = {t['name'] for t in reply['tools']}
    assert 'crm.search' in names and 'crm.create_contact' in names


def test_capabilities_are_per_request_not_remembered(env):
    srv = server(env)
    assert 'crm.create_contact' in {t['name'] for t in call(srv, 1, 'tools/list')['result']['tools']}
    bare = call(srv, 2, 'tools/list', caps={})['result']['tools']
    assert all(t['annotations']['readOnlyHint'] for t in bare)


def test_unsupported_version(env):
    error = call(server(env), 1, 'tools/list', version='1900-01-01')['error']
    assert error['code'] == -32022
    assert error['data']['requested'] == '1900-01-01' and '2026-07-28' in error['data']['supported']


def test_missing_capabilities_is_invalid_params(env):
    reply = server(env).handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {
        '_meta': {'io.modelcontextprotocol/protocolVersion': '2026-07-28'}}})
    assert reply['error']['code'] == -32602


def test_removed_methods_are_not_found(env):
    srv = server(env)
    assert call(srv, 1, 'ping')['error']['code'] == -32601
    assert call(srv, 2, 'logging/setLevel', {'level': 'info'})['error']['code'] == -32601


def test_write_asks_then_applies_on_accept(env):
    srv = server(env)
    first = create(srv, 1)['result']
    assert first['resultType'] == 'input_required' and contacts(env) == 0
    ask = first['inputRequests']['approve_write']
    assert ask['method'] == 'elicitation/create' and ask['params']['mode'] == 'form'
    assert ask['params']['message'].startswith('Create contact "Ada"')
    assert ask['params']['requestedSchema']['required'] == ['confirm']
    second = create(srv, 2, {'requestState': first['requestState'],
                             'inputResponses': {'approve_write': {'action': 'accept', 'content': {'confirm': True}}}})
    result = second['result']
    assert result['resultType'] == 'complete' and result['structuredContent']['status'] == 'applied'
    assert json.loads(result['content'][0]['text'])['status'] == 'applied'
    assert contacts(env) == 1


@pytest.mark.parametrize('answer', [{'action': 'decline'}, {'action': 'cancel'},
                                    {'action': 'accept', 'content': {'confirm': False}},
                                    {'action': 'accept', 'content': {'confirm': 'yes'}}, {'action': 'accept'}])
def test_anything_but_an_explicit_yes_writes_nothing(env, answer):
    srv = server(env)
    state = create(srv, 1)['result']['requestState']
    result = create(srv, 2, {'requestState': state, 'inputResponses': {'approve_write': answer}})['result']
    assert result['structuredContent']['status'] == 'declined' and contacts(env) == 0


def test_retry_without_answer_asks_again(env):
    srv = server(env)
    state = create(srv, 1)['result']['requestState']
    again = create(srv, 2, {'requestState': state})['result']
    assert again['resultType'] == 'input_required' and again['requestState'] == state
    assert contacts(env) == 0


def test_approval_is_single_use(env):
    srv = server(env)
    state = create(srv, 1)['result']['requestState']
    yes = {'requestState': state, 'inputResponses': {'approve_write': {'action': 'accept', 'content': {'confirm': True}}}}
    assert create(srv, 2, yes)['result']['structuredContent']['status'] == 'applied'
    replay = create(srv, 3, yes)['result']
    assert replay['isError'] is True and replay['structuredContent']['error']['code'] == 'crm_operation_expired'
    assert contacts(env) == 1


def test_state_cannot_be_forged_edited_or_moved(env):
    srv = server(env)
    state = create(srv, 1)['result']['requestState']
    yes = {'approve_write': {'action': 'accept', 'content': {'confirm': True}}}
    body, mac = state.split('.')
    tampered = body[:-2] + ('AA' if body[-2:] != 'AA' else 'BB') + '.' + mac
    forged = Seal().make({'op': 'x', 'tool': 'crm.create_contact', 'exp': 2 ** 40})
    for bad in (tampered, forged, 'nonsense', 42):
        assert create(srv, 2, {'requestState': bad, 'inputResponses': yes})['error']['code'] == -32602
    # the same state cannot approve different arguments
    assert create(srv, 3, {'requestState': state, 'inputResponses': yes}, name='Eve')['error']['code'] == -32602
    # nor survive a server restart (the key lives only in that process)
    assert create(server(env), 4, {'requestState': state, 'inputResponses': yes})['error']['code'] == -32602
    assert contacts(env) == 0


def test_expired_state_is_refused(env, monkeypatch):
    import piko_crm_mcp.mcp_server as module
    srv = server(env)
    state = create(srv, 1)['result']['requestState']
    real = module.time.time
    monkeypatch.setattr(module.time, 'time', lambda: real() + module.STATE_SECONDS + 5)
    reply = create(srv, 2, {'requestState': state,
                            'inputResponses': {'approve_write': {'action': 'accept', 'content': {'confirm': True}}}})
    assert reply['error']['code'] == -32602 and contacts(env) == 0


def test_write_without_elicitation_needs_the_capability(env):
    error = create(server(env), 1, caps={})['error']
    assert error['code'] == -32021 and 'elicitation' in error['data']['requiredCapabilities']
    url_only = create(server(env), 2, caps={'elicitation': {'url': {}}})['error']
    assert url_only['code'] == -32021 and contacts(env) == 0


def test_cli_approval_still_works_statelessly(env):
    crm, space = env
    content = create(server(env, cli_approval=True), 1, caps={})['result']['structuredContent']
    assert content['status'] == 'awaiting_approval' and contacts(env) == 0
    Gateway(crm).confirm(ME, 'agent', space, content['operationID'])
    assert contacts(env) == 1


def test_never_writes_requests_to_stdout(env):
    srv = server(env)
    create(srv, 1)
    assert srv.writer.getvalue() == ''           # input_required is a result, not a server-to-client request


def test_delegated_red_line_asks_via_input_required(env):
    crm, space = env
    crm.connect(ME, 'agent', space, 'write', mode='delegated')
    contact = crm.create(ME, space, {'kind': 'contact', 'body': {'name': 'Fang'}})
    deal = crm.create(ME, space, {'kind': 'deal', 'body': {'title': 'Boxes', 'value': 10, 'contact': contact['id']}})
    srv = server(env)
    applied = create(srv, 1, name='Direct')['result']
    assert applied['resultType'] == 'complete' and applied['structuredContent']['status'] == 'applied'
    move = {'name': 'crm.move_deal', 'arguments': {'id': deal['id'], 'stage': 'Proposal'}}
    first = call(srv, 2, 'tools/call', move)['result']
    assert first['resultType'] == 'input_required'
    assert first['inputRequests']['approve_write']['params']['message'].startswith('[stage_change]')
    done = call(srv, 3, 'tools/call', move | {'requestState': first['requestState'], 'inputResponses': {
        'approve_write': {'action': 'accept', 'content': {'confirm': True}}}})['result']
    assert done['structuredContent']['status'] == 'applied'
    assert done['structuredContent']['result']['id'] == deal['id']


def test_one_process_serves_both_eras(env):
    crm, space = env
    lines = [{'jsonrpc': '2.0', 'id': 1, 'method': 'server/discover', 'params': {'_meta': meta()}},
             {'jsonrpc': '2.0', 'id': 2, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25',
                                                                            'capabilities': {}}},
             {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
             {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'},
             {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/list', 'params': {'_meta': meta()}}]
    reader = io.StringIO(''.join(json.dumps(line) + '\n' for line in lines))
    writer = io.StringIO()
    Server(Gateway(crm), ME, 'agent', space, reader=reader, writer=writer, errors=io.StringIO()).serve()
    out = [json.loads(line) for line in writer.getvalue().splitlines()]
    assert out[1]['result']['protocolVersion'] == '2025-11-25' and 'resultType' not in out[1]['result']
    assert all(t['annotations']['readOnlyHint'] for t in out[2]['result']['tools'])        # legacy: no elicitation
    assert 'crm.create_contact' in {t['name'] for t in out[3]['result']['tools']}         # modern: declared per request


def test_initialize_asking_for_the_new_version_gets_the_newest_legacy(env):
    reply = server(env).handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                                'params': {'protocolVersion': '2026-07-28', 'capabilities': {}}})
    assert reply['result']['protocolVersion'] == '2025-11-25'
