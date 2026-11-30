"""`piko-crm`: set up a workspace, grant sessions, run the MCP server or the auto-watch loop, and review what agents did."""
import argparse
import json
import shlex
import sys
import time

from .crm import Crm, Store
from .errors import ToolError
from .gateway import Gateway
from .mcp_server import Server
from .watch import Watch
from .autowatch import AutoWatch, CommandResponder, CrmLink, JsonlInbox, KnowledgeResponder, Rule


def _who(args):
    return {'id': args.user}


def _common(parser, session=True):
    parser.add_argument('--db', required=True, help='SQLite file')
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--user', required=True)
    if session:
        parser.add_argument('--session', required=True, help='Name of the connected agent/device, e.g. "laptop-agent"')


def _seed(crm, space, owner):
    """A few sample records so a client has something to look at."""
    acme = crm.create(owner, space, {'kind': 'organization', 'body': {'name': 'Acme Tea Co.', 'industry': 'Retail'}})
    wang = crm.create(owner, space, {'kind': 'contact', 'body': {'name': 'Fang Wang', 'company': 'Acme Tea Co.',
                                                                 'phones': ['+86 138 0000 0000'], 'tags': ['VIP'],
                                                                 'identities': [{'channel': 'telegram', 'handle': '@fangwang'}],
                                                                 'organization': acme['id']}})
    lee = crm.create(owner, space, {'kind': 'contact', 'body': {'name': 'Sam Lee', 'emails': ['sam@example.com']}})
    deal = crm.create(owner, space, {'kind': 'deal', 'body': {'title': 'Spring gift boxes', 'value': 4800,
                                                              'contact': wang['id'], 'organization': acme['id']}})
    crm.create(owner, space, {'kind': 'deal', 'body': {'title': 'Office tea subscription', 'value': 1200,
                                                       'contact': lee['id']}})
    crm.create(owner, space, {'kind': 'note', 'parent': wang['id'], 'body': {'text': 'Prefers WeChat, not phone calls.'}})
    crm.create(owner, space, {'kind': 'task', 'parent': deal['id'],
                              'body': {'title': 'Send samples', 'due': time.time() + 3 * 86400}})


def main(argv=None):
    parser = argparse.ArgumentParser(prog='piko-crm', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    p = commands.add_parser('init', help='Create a workspace owned by --user')
    p.add_argument('--db', required=True)
    p.add_argument('--user', required=True)
    p.add_argument('--name', default=None, help="The owner's display name")
    p.add_argument('--workspace-name', default='My CRM')

    p = commands.add_parser('demo', help='Create a workspace with sample data and a write grant for session "demo"')
    p.add_argument('--db', required=True)

    p = commands.add_parser('member', help='Add or change a member')
    _common(p, session=False)
    p.add_argument('--member', required=True)
    p.add_argument('--role', required=True, choices=('admin', 'sales', 'viewer'))
    p.add_argument('--name', default=None)

    p = commands.add_parser('connect', help='Grant a session read or write access')
    _common(p)
    p.add_argument('--access', required=True, choices=('read', 'write'))
    p.add_argument('--label', default=None)
    p.add_argument('--watch', action='store_true', help='auto-watch may look people up (workspace watchAccess too)')
    p.add_argument('--capture', action='store_true', help='auto-watch may record people (workspace watchCapture too)')

    p = commands.add_parser('settings', help='Show or change workspace switches (owner/admin)')
    _common(p, session=False)
    for name in ('watch-access', 'watch-capture', 'name-matching'):
        p.add_argument('--' + name, choices=('on', 'off'))
    p.add_argument('--watch-notes', choices=('marked', 'all'))

    p = commands.add_parser('captures', help='List what auto-watch recorded (or --status pending)')
    _common(p, session=False)
    p.add_argument('--status', choices=('created', 'merged', 'pending', 'discarded', 'undone'))

    p = commands.add_parser('undo', help='Undo one auto-watch capture')
    _common(p, session=False)
    p.add_argument('capture')

    p = commands.add_parser('resolve', help='Resolve a pending capture: discard, create, or merge into --contact')
    _common(p, session=False)
    p.add_argument('capture')
    p.add_argument('action', choices=('discard', 'create', 'merge'))
    p.add_argument('--contact')

    p = commands.add_parser('watch', help='Run the reference auto-watch loop over a JSON Lines inbox')
    _common(p)
    p.add_argument('--rule', required=True, help='JSON file: {label, instructions, knowledge[], ...}')
    p.add_argument('--inbox', required=True)
    p.add_argument('--outbox', required=True)
    p.add_argument('--responder', help='Command that reads the prompt JSON on stdin and prints the draft JSON; '
                                       'without it, the knowledge-only demo responder is used')
    p.add_argument('--send', action='store_true', help='Actually send. Without it, replies are only drafted (dry run)')
    p.add_argument('--once', action='store_true')
    p.add_argument('--every', type=float, default=10.0)

    p = commands.add_parser('disconnect', help="Revoke a session's grant and drop its pending operations")
    _common(p)

    p = commands.add_parser('pending', help='List writes waiting for approval')
    _common(p)

    p = commands.add_parser('confirm', help='Approve one pending write')
    _common(p)
    p.add_argument('operation')

    p = commands.add_parser('serve', help='Run the MCP server on stdio')
    _common(p)
    p.add_argument('--lang', default='en', choices=('en', 'zh-Hans', 'zh-Hant'))
    p.add_argument('--cli-approval', action='store_true',
                   help='Offer confirmed writes to clients without elicitation; a person approves them with '
                        '`piko-crm confirm`. Only for agents that cannot run shell commands.')

    args = parser.parse_args(argv)
    crm = Crm(Store(args.db))
    gateway = Gateway(crm)
    try:
        if args.command == 'init':
            print(crm.create_space(args.user, args.workspace_name, args.name))
        elif args.command == 'demo':
            owner = {'id': 'me'}
            space = crm.create_space('me', 'Demo CRM', 'Me')
            _seed(crm, space, owner)
            crm.connect(owner, 'demo', space, 'write', 'demo')
            crm.set_settings(owner, space, {'watchAccess': True, 'watchCapture': True})
            crm.connect(owner, 'watcher', space, 'read', 'auto-watch', watch=True, capture=True)
            command = ['piko-crm', 'serve', '--db', args.db, '--workspace', space, '--user', 'me', '--session', 'demo']
            watch = ['piko-crm', 'watch', '--db', args.db, '--workspace', space, '--user', 'me', '--session', 'watcher',
                     '--rule', 'examples/rule.json', '--inbox', 'examples/inbox.jsonl', '--outbox', 'outbox.jsonl', '--once']
            print(json.dumps({'workspace': space, 'user': 'me', 'session': 'demo', 'serve': shlex.join(command),
                              'watch': shlex.join(watch)}, indent=1))
        elif args.command == 'member':
            with crm.store.db() as db:      # only a member who manages members may add one
                crm._allow(crm._member(db, args.workspace, _who(args)), 'members')
            crm.add_member(args.workspace, args.member, args.role, args.name)
        elif args.command == 'connect':
            print(crm.connect(_who(args), args.session, args.workspace, args.access, args.label, args.watch, args.capture))
        elif args.command == 'settings':
            changes = {key: getattr(args, attr) == 'on' for key, attr in (('watchAccess', 'watch_access'),
                       ('watchCapture', 'watch_capture'), ('nameMatching', 'name_matching')) if getattr(args, attr)}
            if args.watch_notes:
                changes['watchNotesDefault'] = args.watch_notes
            print(json.dumps(crm.set_settings(_who(args), args.workspace, changes), indent=1))
        elif args.command == 'captures':
            print(json.dumps(Watch(crm).list(_who(args), args.workspace, args.status), ensure_ascii=False, indent=1))
        elif args.command == 'undo':
            print(json.dumps(Watch(crm).undo(_who(args), args.workspace, args.capture)))
        elif args.command == 'resolve':
            print(json.dumps(Watch(crm).resolve(_who(args), args.workspace, args.capture, args.action, args.contact)))
        elif args.command == 'watch':
            with open(args.rule, encoding='utf-8') as handle:
                rule = Rule(**json.load(handle))
            responder = CommandResponder(shlex.split(args.responder)) if args.responder else KnowledgeResponder()
            loop = AutoWatch(crm.store, rule, JsonlInbox(args.inbox, args.outbox), responder,
                             CrmLink(gateway, _who(args), args.session, args.workspace), send=args.send,
                             log=lambda event: print(json.dumps(event, ensure_ascii=False), flush=True),
                             on_handoff=lambda incoming, reason: print(json.dumps(
                                 {'handoff': incoming.conversation, 'reason': reason}), file=sys.stderr, flush=True))
            loop.run(args.every, 1 if args.once else None)
        elif args.command == 'disconnect':
            crm.disconnect(_who(args), args.session, args.workspace)
        elif args.command == 'pending':
            print(json.dumps(gateway.pending(_who(args), args.session, args.workspace), ensure_ascii=False, indent=1))
        elif args.command == 'confirm':
            print(json.dumps(gateway.confirm(_who(args), args.session, args.workspace, args.operation),
                             ensure_ascii=False, indent=1))
        elif args.command == 'serve':
            hint = shlex.join(['piko-crm', 'confirm', '--db', args.db, '--workspace', args.workspace, '--user', args.user,
                               '--session', args.session]) + ' <operationID>'
            Server(gateway, _who(args), args.session, args.workspace, args.lang, confirm_hint=hint,
                   cli_approval=args.cli_approval).serve()
    except ToolError as error:
        print(json.dumps({'error': error.as_dict()}), file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
