import io
import json

import pytest

from piko_crm_mcp import Crm, Gateway, Store
from piko_crm_mcp.mcp_server import Server

ME = {'id': 'me'}


class Pipe(io.StringIO):
    """Feeds one client message per readline (a str is sent raw); a callable answers a server request."""

    def __init__(self, messages):
        super().__init__()
        self.messages, self.out = list(messages), []

    def readline(self, size=-1):
        if not self.messages:
            return ''
        message = self.messages.pop(0)
        if callable(message):
            message = message(json.loads(self.out[-1]))
        return message if isinstance(message, str) else json.dumps(message) + '\n'

    def write(self, text):
        self.out.append(text)
        return len(text)


@pytest.fixture
def setup(tmp_path):
    crm = Crm(Store(tmp_path / 'crm.db'))
    space = crm.create_space('me', 'Demo', 'Me')
    crm.connect(ME, 'agent', space, 'write')
    return crm, space


def run(setup, messages, elicitation=True, cli_approval=False, raw=None):
    crm, space = setup
    init = {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize',
            'params': {'protocolVersion': '2025-06-18', 'capabilities': {'elicitation': {}} if elicitation else {},
                       'clientInfo': {'name': 'test', 'version': '0'}}}
    pipe = Pipe(raw if raw is not None else [init, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}] + messages)
    Server(Gateway(crm), ME, 'agent', space, reader=pipe, writer=pipe, cli_approval=cli_approval,
           errors=io.StringIO()).serve()
    return [json.loads(line) for line in pipe.out]


def create(identity):
    return {'jsonrpc': '2.0', 'id': identity, 'method': 'tools/call',
            'params': {'name': 'crm.create_contact', 'arguments': {'name': 'Ada'}}}


def answer(action, confirm=None):
    def reply(request):
        assert request['method'] == 'elicitation/create'
        assert request['params']['message'].startswith('Create contact "Ada"')
        result = {'action': action} | ({'content': {'confirm': confirm}} if confirm is not None else {})
        return {'jsonrpc': '2.0', 'id': request['id'], 'result': result}
    return reply


def contacts(setup):
    crm, space = setup
    return crm.list(ME, space, 'contact')['total']


def test_initialize_and_list(setup):
    out = run(setup, [{'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}])
    assert out[0]['result']['protocolVersion'] == '2025-06-18'
    tools = {t['name']: t for t in out[1]['result']['tools']}
    assert tools['crm.search']['annotations']['readOnlyHint'] is True
    assert tools['crm.create_contact']['annotations']['readOnlyHint'] is False
    assert 'confirm' not in ' '.join(tools)          # there is no tool a model could use to approve


def test_write_applies_only_after_the_person_accepts(setup):
    out = run(setup, [create(1), answer('accept', True)])
    assert out[-1]['result']['structuredContent']['status'] == 'applied'
    assert contacts(setup) == 1


@pytest.mark.parametrize('action,confirm', [('decline', None), ('cancel', None), ('accept', False)])
def test_write_is_dropped_otherwise(setup, action, confirm):
    out = run(setup, [create(1), answer(action, confirm)])
    assert out[-1]['result']['structuredContent']['status'] == 'declined'
    assert contacts(setup) == 0


def test_without_elicitation_writes_are_hidden_by_default(setup):
    out = run(setup, [{'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, create(2)], elicitation=False)
    assert all(t['annotations']['readOnlyHint'] for t in out[1]['result']['tools'])
    assert out[2]['result']['structuredContent']['error']['code'] == 'confirmation_unavailable'
    assert contacts(setup) == 0


def test_cli_approval_mode_waits_for_a_person(setup):
    out = run(setup, [create(1)], elicitation=False, cli_approval=True)
    content = out[-1]['result']['structuredContent']
    assert content['status'] == 'awaiting_approval' and contacts(setup) == 0
    crm, space = setup
    Gateway(crm).confirm(ME, 'agent', space, content['operationID'])
    assert contacts(setup) == 1


def test_tool_errors_are_results_not_crashes(setup):
    out = run(setup, [{'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                       'params': {'name': 'crm.get', 'arguments': {'id': 'nope'}}}])
    assert out[-1]['result']['isError'] is True
    assert out[-1]['result']['structuredContent']['error']['code'] == 'not_found'


def test_malformed_input_is_answered_not_fatal(setup):
    init = {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18',
                                                                         'capabilities': {}}}
    out = run(setup, [], raw=['{not json\n', '[1,2]\n', json.dumps({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/list'}) + '\n',
                              json.dumps(init) + '\n',
                              json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                          'params': {'name': 'crm.search', 'arguments': 'oops'}}) + '\n',
                              json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'nope'}) + '\n'])
    assert [m.get('error', {}).get('code') for m in out] == [-32700, -32600, -32602, None, None, -32601]
    assert out[4]['result']['isError'] is True


def test_oversized_line_is_refused(setup, monkeypatch):
    import piko_crm_mcp.mcp_server as server
    monkeypatch.setattr(server, 'MAX_LINE', 100)
    out = run(setup, [], raw=['x' * 500 + '\n'])
    assert out[0]['error']['code'] == -32600


def test_auto_watch_tools_appear_only_with_their_flags(setup):
    crm, space = setup
    out = run(setup, [{'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}])
    names = {t['name'] for t in out[1]['result']['tools']}
    assert 'crm.watch_lookup' not in names and 'crm.watch_capture' not in names
