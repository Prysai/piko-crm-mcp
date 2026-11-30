"""A Model Context Protocol server (stdio) over the gateway. Standard library only.

Reads map to plain MCP tool calls. Writes never run on the model's say-so:

* If the client supports **elicitation**, the server prepares the write (dry run included) and
  asks the *person* through the client with the plain-words review. Only an explicit "accept"
  with `confirm: true` applies it.
* Otherwise the tool result carries the review and an operation id, and nothing is written. A
  person approves it outside the agent with `piko-crm confirm` (same session) within ten minutes.

There is deliberately no `confirm` tool: a model can propose, it can never approve.
"""
import json
import sys

from . import __version__
from .errors import ToolError
from .i18n import say

VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26')
CONFIRM_WORDS = {
    'title': ('确认这次修改', '確認這次修改', 'Apply this change'),
    'applied': ('已写入。', '已寫入。', 'Applied.'),
    'declined': ('用户没有批准，未写入任何内容。', '使用者沒有批准，未寫入任何內容。',
                 'The user did not approve it; nothing was written.'),
    'waiting': ('尚未写入。需要用户在智能体之外批准这次操作：', '尚未寫入。需要使用者在智能體之外批准這次操作：',
                'Nothing has been written yet. A person must approve this operation outside the agent:'),
}


class Server:
    def __init__(self, gateway, who, session, space, lang='en', reader=None, writer=None, confirm_hint=None):
        self.gateway, self.who, self.session, self.space, self.lang = gateway, who, session, space, lang
        self.reader, self.writer = reader or sys.stdin, writer or sys.stdout
        self.client_capabilities, self.backlog, self.counter = {}, [], 0
        self.confirm_hint = confirm_hint or 'piko-crm confirm <operationID>'

    # ---- transport -------------------------------------------------------------------------

    def send(self, message):
        self.writer.write(json.dumps(message, ensure_ascii=False) + '\n')
        self.writer.flush()

    def receive(self):
        if self.backlog:
            return self.backlog.pop(0)
        while True:
            line = self.reader.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line)
            except ValueError:
                self.send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})

    def request(self, method, params):
        """A request from server to client (elicitation), answered before the tool call returns."""
        self.counter += 1
        identity = f'piko-{self.counter}'
        self.send({'jsonrpc': '2.0', 'id': identity, 'method': method, 'params': params})
        while True:
            message = self.receive()
            if message is None:
                raise EOFError()
            if message.get('id') == identity and 'method' not in message:
                return message
            self.backlog.append(message)        # anything else waits its turn

    def serve(self):
        while True:
            message = self.receive()
            if message is None:
                return
            if not isinstance(message, dict) or 'method' not in message:
                continue                    # a stray response
            reply = self.handle(message)
            if reply is not None and 'id' in message:
                self.send(reply)

    # ---- protocol --------------------------------------------------------------------------

    def handle(self, message):
        identity, method, params = message.get('id'), message['method'], message.get('params') or {}
        try:
            if method == 'initialize':
                result = self.initialize(params)
            elif method == 'ping':
                result = {}
            elif method == 'tools/list':
                result = {'tools': self.list_tools()}
            elif method == 'tools/call':
                result = self.call_tool(params)
            elif method.startswith('notifications/'):
                return None
            else:
                return {'jsonrpc': '2.0', 'id': identity, 'error': {'code': -32601, 'message': 'Method not found'}}
        except ToolError as error:
            return {'jsonrpc': '2.0', 'id': identity, 'error': {'code': -32000, 'message': error.code,
                                                                'data': error.as_dict()}}
        return {'jsonrpc': '2.0', 'id': identity, 'result': result}

    def initialize(self, params):
        self.client_capabilities = params.get('capabilities') or {}
        asked = params.get('protocolVersion')
        return {'protocolVersion': asked if asked in VERSIONS else VERSIONS[0],
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': 'piko-crm-mcp', 'version': __version__},
                'instructions': 'CRM tools. Write tools only propose a change; a person approves every write.'}

    def list_tools(self):
        return [{'name': tool['name'], 'title': tool['title'], 'description': tool['description'],
                 'inputSchema': tool['parameters'],
                 'annotations': {'readOnlyHint': not tool['write'], 'destructiveHint': False,
                                 'openWorldHint': False}}
                for tool in self.gateway.tools(self.who, self.session, self.space, self.lang)]

    @staticmethod
    def _result(value, error=False):
        return {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False, indent=1)}],
                'structuredContent': value, 'isError': error}

    def call_tool(self, params):
        name, arguments = params.get('name'), params.get('arguments') or {}
        tool = self.gateway_tool(name)
        try:
            if not tool['write']:
                return self._result(self.gateway.call(self.who, self.session, self.space, name, arguments, self.lang))
            prepared = self.gateway.prepare(self.who, self.session, self.space, name, arguments, self.lang)
        except ToolError as error:
            return self._result({'error': error.as_dict()}, error=True)
        card = prepared['review'] + '\n' + '\n'.join(
            f"• {c['label']}: {c['from'] + ' → ' if c['from'] else ''}{c['to']}" for c in prepared['changes'])
        if 'elicitation' not in self.client_capabilities:
            return self._result({'status': 'awaiting_approval', 'operationID': prepared['operationID'],
                                 'review': prepared['review'], 'changes': prepared['changes'],
                                 'expiresAt': prepared['expiresAt'],
                                 'message': say(CONFIRM_WORDS['waiting'], self.lang) + ' ' +
                                 self.confirm_hint.replace('<operationID>', prepared['operationID'])})
        answer = self.request('elicitation/create', {
            'message': card,
            'requestedSchema': {'type': 'object', 'required': ['confirm'], 'properties': {
                'confirm': {'type': 'boolean', 'title': say(CONFIRM_WORDS['title'], self.lang), 'default': False}}}})
        result = answer.get('result') or {}
        if result.get('action') != 'accept' or (result.get('content') or {}).get('confirm') is not True:
            return self._result({'status': 'declined', 'operationID': prepared['operationID'],
                                 'message': say(CONFIRM_WORDS['declined'], self.lang)})
        try:
            applied = self.gateway.confirm(self.who, self.session, self.space, prepared['operationID'])
        except ToolError as error:
            return self._result({'error': error.as_dict()}, error=True)
        return self._result({'status': 'applied', 'message': say(CONFIRM_WORDS['applied'], self.lang)} | applied)

    def gateway_tool(self, name):
        from .gateway import TOOLS
        if name not in TOOLS:
            raise ToolError('unknown_tool', 404)
        return TOOLS[name]
