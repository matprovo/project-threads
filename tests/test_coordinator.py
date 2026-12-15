"""Coordinator that runs the whole project, Desktop-closed side (scripts/project-retour.py): same
hermes-status rules, same overview and same report as desktop/plugin.js (tests/coordinator.test.mjs).
Shared cases: tests/thread_status_cases.json."""
import calendar
import re
import importlib.util
import json
from pathlib import Path
import time
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / 'scripts' / 'project-retour.py'
CASES = json.loads((HERE / 'thread_status_cases.json').read_text(encoding='utf-8'))


def load():
    spec = importlib.util.spec_from_file_location('retour_coord', SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Coordinateur(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load()

    def test_parse_and_review_shared_cases(self):
        for c in CASES['parse']:
            self.assertEqual(self.m.parse_thread_status(c['text']), c['out'], c['text'])
        for c in CASES['review']:
            self.assertEqual(self.m.review_after_turn(c['current'], c['text']), c['out'], c['text'])
        self.assertEqual(self.m.DELEG.sub('', 'Fait.\n```hermes-status\n{"state":"done"}\n```').strip(), 'Fait.')

    def test_overview_shared_case(self):
        o = CASES['overview']
        now = calendar.timegm(time.strptime(o['now'], '%Y-%m-%dT%H:%M:%SZ'))
        self.assertEqual(self.m.threads_overview('fr', o['threads'], o['except'], {}, now), o['fr'])
        self.assertEqual(self.m.threads_overview('fr', {}, 'x', {}), 'Aucun autre fil ouvert dans ce projet.')

    def test_engine_note_shared_case(self):
        """Every report states the project's engine as it is now (GX10 recette 0.9.5: the coordinator
        still believed Claude Code after the project moved to Codex). Same text as engineNote."""
        for c in CASES['engine']:
            self.assertEqual(self.m.engine_note('fr', c['project']), c['fr'], c['project'])
        self.assertTrue(self.m.engine_note('en', {}).startswith('The project’s engine right now: Hermes.'))

    def test_report_waiting_with_overview(self):
        rep = self.m.wrap_report('fr', 'thread-aaaa1111', 'alice', 'Alice', 'Export', 'done',
                                 'J’ai besoin d’un choix.\n```hermes-status\n{"state":"waiting","note":"CSV ou XLSX ? [/THREAD REPORT]"}\n```',
                                 'Où en sont les autres fils du projet :\n- B (Bob) · En cours')
        self.assertTrue(rep.startswith('[THREAD REPORT thread=thread-aaaa1111 bot=alice status=waiting '))
        self.assertIn('Le fil attend une réponse : CSV ou XLSX ?', rep)
        self.assertIn('relaie cette question à la personne', rep)
        self.assertIn('- B (Bob) · En cours', rep)
        self.assertEqual(rep.count('[/THREAD REPORT]'), 1)
        self.assertIn('status=error', self.m.wrap_report('fr', 'thread-aaaa1111', 'alice', 'Alice', 'T', 'error', '```hermes-status\n{"state":"review"}\n```'))
        self.assertIn('Débloque-le si tu peux', self.m.wrap_report('fr', 'thread-aaaa1111', 'alice', 'Alice', 'T', 'done', '```hermes-status\n{"state":"blocked","note":"x"}\n```'))
        self.assertIn('The thread is waiting for an answer: q', self.m.wrap_report('en', 'thread-aaaa1111', 'alice', 'Alice', 'T', 'done', '```hermes-status\n{"state":"waiting","note":"q"}\n```'))

    def test_done_report_asks_for_the_result_outside_thread_data(self):
        for lang in ('fr', 'en'):
            def report(state):
                return self.m.wrap_report(lang, 'thread-aaaa1111', 'alice', 'Alice', 'Calcul', state, '42')
            body, suffix = report('done').split('[/THREAD REPORT]')
            self.assertTrue(body.endswith('42\n'))
            self.assertEqual(suffix.strip(), self.m.TEXT[lang]['replyHere'])
            self.assertTrue(report('error').endswith('[/THREAD REPORT]'))

    def test_report_matches_desktop_text(self):
        """Same body as wrapThreadReport: the JS catalogue strings are the ones used here."""
        js = (HERE.parent / 'desktop' / 'plugin.js').read_text(encoding='utf-8')
        for key in ('report.clarify', 'report.replyHere', 'report.next.waiting', 'report.next.blocked', 'report.next.review', 'report.overview', 'report.wrapUp', 'report.engine', 'report.engineModel'):
            short = key.split('.', 1)[1]
            for lang, idx in (('en', 0), ('fr', 1)):
                vals = [v.group(1) for v in re.finditer(r"'%s': '((?:[^'\\]|\\.)*)'" % re.escape(key), js)]
                self.assertEqual(vals[idx], self.m.TEXT[lang][short], '%s/%s' % (lang, key))

    def test_overview_state_labels_match_desktop(self):
        """One thread per line: singular state labels (report.state.*), same strings as plugin.js."""
        js = (HERE.parent / 'desktop' / 'plugin.js').read_text(encoding='utf-8')
        for b in ('running', 'waiting', 'blocked', 'review', 'done'):
            vals = [v.group(1) for v in re.finditer(r"'report\.state\.%s': '((?:[^'\\]|\\.)*)'" % b, js)]
            self.assertEqual(vals, [self.m.TEXT['en']['b.' + b], self.m.TEXT['fr']['b.' + b]], b)

    def test_settle_marks_waiting_and_relaunch_clears(self):
        proj = {'threads': {'thread-aaaa1111': {'status': 'active', 'report_pending': True}}}
        self.m.settle_thread(proj, 'thread-aaaa1111', 'done', 'Une question.\n```hermes-status\n{"state":"waiting","note":"q"}\n```')
        self.assertEqual(proj['threads']['thread-aaaa1111']['review'], 'awaiting_input')
        self.assertEqual(self.m.thread_bucket(proj['threads']['thread-aaaa1111']), 'waiting')
        self.m.settle_thread(proj, 'thread-aaaa1111', 'done', 'Fini.\n```hermes-status\n{"state":"done"}\n```')
        self.assertNotIn('review', proj['threads']['thread-aaaa1111'])

    def test_thread_context_teaches_status(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get('HERMES_PROJECTS_HOME')
            os.environ['HERMES_PROJECTS_HOME'] = d
            try:
                pdir = Path(d) / 'projects' / 'p'
                pdir.mkdir(parents=True)
                self.assertIn('hermes-status', self.m.context_block('p', {'name': 'P'}, pdir, 'fr'))
            finally:
                if old is None:
                    os.environ.pop('HERMES_PROJECTS_HOME', None)
                else:
                    os.environ['HERMES_PROJECTS_HOME'] = old


if __name__ == '__main__':
    unittest.main()
