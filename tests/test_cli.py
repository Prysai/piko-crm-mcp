"""The command line, end to end, the way the README uses it."""
import json
import shutil
from pathlib import Path

import pytest

from piko_crm_mcp.cli import main

ROOT = Path(__file__).resolve().parents[1]


def cli(capsys, *argv):
    capsys.readouterr()
    main([str(a) for a in argv])
    return capsys.readouterr().out


@pytest.fixture
def demo(tmp_path, capsys, monkeypatch):
    shutil.copytree(ROOT / 'examples', tmp_path / 'examples')
    monkeypatch.chdir(tmp_path)
    info = json.loads(cli(capsys, 'demo', '--db', tmp_path / 'demo.db'))
    return {'db': tmp_path / 'demo.db', 'ws': info['workspace'], 'info': info, 'dir': tmp_path}


def base(demo):
    return ['--db', demo['db'], '--workspace', demo['ws'], '--user', 'me']


def test_demo_prints_runnable_commands(demo):
    assert demo['info']['serve'].startswith('piko-crm serve ') and '--session demo' in demo['info']['serve']
    assert '--rule examples/rule.json' in demo['info']['watch']


def test_watch_dry_run_drafts_and_hands_off(demo, capsys):
    out = cli(capsys, 'watch', *base(demo), '--session', 'watcher', '--rule', 'examples/rule.json',
              '--inbox', 'examples/inbox.jsonl', '--outbox', 'outbox.jsonl', '--once')
    outcomes = [json.loads(line).get('outcome') for line in out.splitlines()]
    assert outcomes.count('drafted') == 2 and 'handoff' in outcomes
    assert not (demo['dir'] / 'outbox.jsonl').exists()                 # a dry run sends nothing


def test_delegated_connection_digest_and_undo(demo, capsys):
    cli(capsys, 'connect', *base(demo), '--session', 'assistant', '--access', 'write', '--mode', 'delegated')
    from piko_crm_mcp import Crm, Gateway, Store
    from piko_crm_mcp.delegation import Delegation
    done = Delegation(Gateway(Crm(Store(demo['db'])))).execute({'id': 'me'}, 'assistant', demo['ws'],
                                                               'crm.create_contact', {'name': 'From CLI test'})
    digest = json.loads(cli(capsys, 'digest', *base(demo), '--format', 'json'))
    assert digest['applied'][0]['opID'] == done['opID']
    assert json.loads(cli(capsys, 'undo-op', *base(demo), done['opID']))['status'] == 'undone'
    assert 'Undone (1)' in cli(capsys, 'digest', *base(demo))


def test_settings_and_captures(demo, capsys):
    assert json.loads(cli(capsys, 'settings', *base(demo), '--name-matching', 'on'))['nameMatching'] is True
    assert json.loads(cli(capsys, 'captures', *base(demo))) == []


def test_missing_files_give_a_message_not_a_traceback(demo, capsys):
    with pytest.raises(SystemExit) as caught:
        main([str(a) for a in ('watch', *base(demo), '--session', 'watcher', '--rule', 'nope.json',
                               '--inbox', 'x', '--outbox', 'y', '--once')])
    assert caught.value.code == 2 and 'file not found: nope.json' in capsys.readouterr().err


def test_refusals_exit_non_zero(demo, capsys):
    with pytest.raises(SystemExit) as caught:
        main([str(a) for a in ('connect', *base(demo), '--session', 'x', '--access', 'read', '--mode', 'delegated')])
    assert caught.value.code == 1 and 'invalid_request' in capsys.readouterr().err
