"""Return to the source Bot Chat through the gateway door of Hermes >= v0.23.6 (lot 2c, transport fix).

`tests/fake_core/bots/live_delivery.py` stands in for hermes-agent's `bots/live_delivery.py` with the
contract read at tag v0.23.6 (bot_relay.deliver: delivery id = 32..64 hex, same-id replay returns the
receipt, PreDialError = nothing admitted, held refusal admitted=False). What these tests cannot prove:
that the real authority of a real profile accepts this script's ticket and that the Bot Chat turn then
relays to the asking bot; that is checked on a real Hermes Desktop install only."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unittest

import test_mandate_return as TMR
from test_retour import Base, mkdb, SCRIPT

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import pt_mandates as M  # noqa: E402

FAKE_CORE = Path(__file__).resolve().parent / 'fake_core'


class GatewayReturn(Base):
    def setUp(self):
        super().setUp()
        self.pdir = self.root / 'projects' / 'demo'
        self.carol = mkdb(self.home / 'profiles' / 'carol' / 'state.db')
        self.gwlog = self.tmp / 'gateway.jsonl'
        self.env.update(HERMES_AGENT_ROOT=str(FAKE_CORE), FAKE_GW='up', FAKE_GW_LOG=str(self.gwlog))
        self.mid = TMR.MandateReturn.drop(self, 'Prépare l’export du mois.', age=3600)
        TMR.MandateReturn.threads(self)
        self.turn(self.alice, 'th-1', text='Export prêt.')

    record = TMR.MandateReturn.record
    results = TMR.MandateReturn.results
    threads = TMR.MandateReturn.threads

    def conf(self, **mandates):
        (self.root / 'settings.json').write_text(json.dumps({'language': 'fr', 'mandates': mandates}))

    def admissions(self):
        return [json.loads(l) for l in self.gwlog.read_text().splitlines()] if self.gwlog.exists() else []

    def receipts(self):
        d = self.home / 'profiles' / 'carol' / 'runtime' / 'bot_live_delivery'
        return sorted(p.name for p in d.glob('*.json')) if d.is_dir() else []

    def bot_chat_turns(self):
        return [r[0] for r in self.carol.execute("SELECT content FROM messages WHERE role='user'")]

    def age_return(self, seconds=3600, **extra):
        """Move the return's clock back (as if passes had run long ago)."""
        p = self.pdir / 'mandates' / (self.mid + '.json')
        rec = json.loads(p.read_text())
        ago = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - seconds))
        rec['return']['at'] = ago
        if 'waiting_since' in rec['return']:
            rec['return']['waiting_since'] = ago
        rec['return'].update(extra)
        p.write_text(json.dumps(rec))

    def test_result_goes_through_the_gateway_door_once_with_an_id_derived_from_the_mandate(self):
        self.assertEqual(self.run_script(), 0)
        (adm,) = self.admissions()
        self.assertRegex(adm['id'], r'^[0-9a-f]{64}$')
        self.assertEqual(adm['profile'], 'carol')
        self.assertIsNone(adm['author'], 'trusted producer like cron: no bot author, B relays at hop 1')
        self.assertEqual(adm['category'], 'result')
        self.assertTrue(adm['message'].startswith('[MANDATE RESULT id=%s project=demo status=done source=bob]' % self.mid))
        self.assertEqual(self.results(), [], 'no CLI turn when the gateway door exists')
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['transport'], ret['delivery_id'], ret['receipt']), ('sent', 'gateway', adm['id'], 'queued'))
        self.assertEqual(self.record()['status'], 'done')
        # deterministic: the same mandate and target always give the same id
        raw = json.dumps(['project-threads/mandate-result/v1', str(self.home), 'demo', self.mid, 'carol', 0], separators=(',', ':'))
        self.assertEqual(adm['id'], hashlib.sha256(raw.encode()).hexdigest())
        self.run_script()
        self.age_return()
        self.run_script()
        self.assertEqual(len(self.admissions()), 1, 'never delivered twice')
        self.assertEqual(len(self.bot_chat_turns()), 1)

    def test_lost_answer_is_uncertain_then_resolved_by_the_same_id_never_a_second_admission(self):
        self.env['FAKE_GW'] = 'lost'
        self.assertEqual(self.run_script(), 4)
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['transport']), ('uncertain', 'gateway'))
        key = ret['delivery_id']
        self.env['FAKE_GW'] = 'up'
        self.run_script()
        self.assertEqual(self.record()['return']['state'], 'uncertain', 're-inspected only after the delay')
        self.age_return()
        self.run_script()
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['delivery_id']), ('sent', key))
        self.assertEqual(self.receipts(), [key + '.json'])
        self.assertEqual(len(self.bot_chat_turns()), 1, 'admitted exactly once')
        self.assertEqual(self.results(), [], 'a return in doubt never goes through the CLI')

    def test_gateway_down_waits_visibly_then_delivers_under_the_same_id(self):
        self.env['FAKE_GW'] = 'down'
        self.assertEqual(self.run_script(), 0)
        self.run_script()
        rec = self.record()
        ret = rec['return']
        self.assertEqual((ret['state'], ret['transport'], ret['pending']), ('waiting', 'gateway', 'down'))
        self.assertIn('authority is not ready', ret['error'])
        self.assertIn('waiting_since', ret)
        self.assertEqual(rec['status'], 'delivered')
        self.assertEqual(self.admissions(), [])
        self.assertEqual(self.results(), [], 'no CLI fallback unless configured')
        key = ret['delivery_id']
        self.env['FAKE_GW'] = 'up'
        self.run_script()
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['delivery_id']), ('sent', key))
        self.assertNotIn('waiting_since', ret)
        self.assertEqual(len(self.admissions()), 1)

    def test_a_waiting_bot_chat_does_not_block_other_mandates(self):
        dave = mkdb(self.home / 'profiles' / 'dave' / 'state.db')
        first = self.mid
        second = TMR.MandateReturn.drop(self, 'Autre tâche.', age=3600, via='dave')
        self.threads(mandates=[first, second])
        self.env['FAKE_GW'] = 'up'
        # make carol unreachable only: a 'down' carol and a healthy dave
        self.env['FAKE_GW_DOWN_PROFILES'] = 'carol'
        for _ in range(2):
            self.run_script()
        self.assertEqual(self.record(first)['return']['state'], 'waiting')
        self.assertEqual(self.record(second)['return']['state'], 'sent')
        self.assertEqual([a['profile'] for a in self.admissions()], ['dave'])
        dave.close()

    def test_predial_failure_is_a_definite_no_send(self):
        self.env['FAKE_GW'] = 'predial'
        self.run_script()
        self.assertEqual(self.record()['return']['state'], 'waiting')
        self.assertFalse(self.record()['return'].get('dialed'))
        self.assertEqual(self.bot_chat_turns(), [])

    def test_explicit_cli_fallback_after_a_long_outage_runs_once_and_never_doubles(self):
        self.conf(cli_fallback_after=600)
        self.env['FAKE_GW'] = 'down'
        self.run_script()
        self.assertEqual(self.results(), [], 'not before the configured delay')
        self.age_return(3600)
        self.run_script()
        (r,) = self.results()
        self.assertEqual(r['argv'][:3], ['-p', 'carol', 'chat'])
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['transport']), ('sent', 'cli'))
        self.assertIn('unreachable', ret['fallback'])
        self.env['FAKE_GW'] = 'up'
        self.age_return()
        self.run_script()
        self.assertEqual(self.admissions(), [], 'the gateway never sends what the CLI fallback sent')
        self.assertEqual(len(self.results()), 1)

    def test_held_bot_chat_waits_and_never_falls_back_to_the_cli(self):
        self.conf(cli_fallback_after=1)
        self.env['FAKE_GW'] = 'held'
        self.run_script()
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['pending'], ret['dialed']), ('waiting', 'held', True))
        self.age_return(3600)
        self.run_script()
        self.assertEqual(self.results(), [], 'a dialed id is decided by the owner only')
        self.env['FAKE_GW'] = 'up'
        self.run_script()
        self.assertEqual(self.record()['return']['state'], 'sent')
        self.assertEqual(len(self.bot_chat_turns()), 1)

    def test_admitted_turn_that_failed_is_shown_and_never_resent(self):
        self.env['FAKE_GW_STATUS'] = 'failed'
        self.assertEqual(self.run_script(), 4)
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['receipt']), ('uncertain', 'failed'))
        self.assertIn('turn ended failed', ret['error'])
        self.age_return()
        self.run_script()
        self.assertEqual(len(self.admissions()), 1)

    def test_no_bot_chat_never_opens_a_new_conversation(self):
        self.env['FAKE_GW_NO_CHAT'] = '1'
        self.assertEqual(self.run_script(), 4)
        ret = self.record()['return']
        self.assertEqual(ret['state'], 'failed')
        self.assertIn('no Bot Chat', ret['error'])
        self.assertEqual(self.admissions(), [])

    def test_forced_cli_transport(self):
        self.conf(return_transport='cli')
        self.run_script()
        self.assertEqual(len(self.results()), 1)
        self.assertEqual(self.admissions(), [])
        self.assertEqual(self.record()['return']['transport'], 'cli')

    def test_gateway_required_but_core_missing_waits_visibly(self):
        self.conf(return_transport='gateway')
        self.env['HERMES_AGENT_ROOT'] = str(self.tmp / 'nowhere')
        self.run_script()
        ret = self.record()['return']
        self.assertEqual((ret['state'], ret['pending']), ('waiting', 'no_core'))
        self.assertEqual(self.results(), [])

    def test_cron_copy_hands_the_core_path_to_the_plugin_script(self):
        """The cron bootstrap puts the core on sys.path in-process only; the copy in ~/.hermes/scripts
        execs the plugin's script, which must still reach the gateway door."""
        del self.env['HERMES_AGENT_ROOT']
        plug = self.home / 'plugins' / 'hermes-projects' / 'scripts'
        shutil.copytree(SCRIPT.parent, plug)
        copy = self.home / 'scripts' / 'project-retour.py'
        copy.parent.mkdir(parents=True)
        shutil.copy(SCRIPT, copy)
        boot = ('import sys; sys.argv=[sys.argv[2]]; sys.path[0:1]=[__import__("os").path.dirname(sys.argv[0]), %r];'
                'exec(compile(open(sys.argv[0]).read(), sys.argv[0], "exec"), {"__name__": "__main__", "__file__": sys.argv[0]})') % str(FAKE_CORE)
        r = subprocess.run([sys.executable, '-c', boot, str(FAKE_CORE), str(copy)], env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.admissions()), 1)
        self.assertEqual(self.record()['return']['transport'], 'gateway')


if __name__ == '__main__':
    unittest.main()
