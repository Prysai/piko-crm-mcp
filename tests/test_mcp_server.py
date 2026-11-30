import io
import json

import pytest

from piko_crm_mcp import Crm, Gateway, Store
from piko_crm_mcp.mcp_server import Server

ME = {'id': 'me'}


class Pipe(io.StringIO):
    """Feeds one client message per readline; a callable answers a server request."""

    def __init__(self, messages):
        super().__init__()
        self.messages, self.out = list(messages), []

    def readline(self):
        if not self.messages:
            return ''
        message = self.messages.pop(0)
        if callable(message):
            message = message(json.loads(self.out[-1]))
        return json.dumps(message) + '\n'

    def write(self, text):
        self.out.append(text)
        return len(text)


@pytest.fixture
def setup(tmp_path):
    crm = Crm(Store(tmp_path / 'crm.db'))
    space = crm.create_space('me', 'Demo', 'Me')
    crm.connect(ME, 'agent', space, 'write')
    return crm, space


def run(setup, messages, elicitation=True):
    crm, space = setup
    init = {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize',
            'params': {'protocolVersion': '2025-06-18', 'capabilities': {'elicitation': {}} if elicitation else {},
                       'clientInfo': {'name': 'test', 'version': '0'}}}
    pipe = Pipe([init, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}] + messages)
    Server(Gateway(crm), ME, 'agent', space, reader=pipe, writer=pipe).serve()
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


def test_without_elicitation_the_write_waits_for_the_cli(setup):
    out = run(setup, [create(1)], elicitation=False)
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
