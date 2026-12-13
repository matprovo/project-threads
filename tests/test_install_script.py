"""scripts/install-and-restart.sh : un seul geste, redémarrages limités et confirmés.

On remplace update.sh, systemctl et curl par des faux (PATH + variables) pour vérifier, sans rien
toucher à la machine : quels services sont redémarrés, que la confirmation est demandée, que
settings.json est gardé, et que la version servie par /status est vérifiée.
"""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'install-and-restart.sh'


def _exe(path: Path, body: str):
    path.write_text('#!/usr/bin/env bash\n' + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class InstallAndRestartTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / 'bin'; self.bin.mkdir()
        self.home = self.tmp / 'home'
        self.plugin = self.home / '.hermes' / 'plugins' / 'hermes-projects'; self.plugin.mkdir(parents=True)
        self.data = self.home / 'hermes-projects'; self.data.mkdir()
        (self.plugin / 'plugin.yaml').write_text('name: hermes-projects\nversion: 0.6.11\n')
        self.settings = self.data / 'settings.json'
        self.settings.write_text('{"coordinator_label": "Coordinator"}\n')
        self.served = self.tmp / 'served'; self.served.write_text('0.6.11')
        self.calls = self.tmp / 'calls'; self.calls.write_text('')
        # faux update.sh : pose la nouvelle version et (méchamment) écrase settings.json
        _exe(self.tmp / 'update.sh',
             f'echo "Installée : 0.6.11 — Dernière Release : 0.6.13"\n'
             f'printf "name: hermes-projects\\nversion: 0.6.13\\n" > "{self.plugin}/plugin.yaml"\n'
             f'echo "{{}}" > "{self.settings}"\n')
        # faux systemctl : journalise ; le redémarrage du backend Desktop fait servir la nouvelle version
        _exe(self.bin / 'systemctl',
             f'echo "$*" >> "{self.calls}"\n'
             f'case "$*" in *"restart hermes-desktop-backend.service"*) cp "{self.plugin}/plugin.yaml" "{self.tmp}/y"; '
             f'sed -n "s/^version: //p" "{self.tmp}/y" > "{self.served}";; esac\nexit 0\n')
        # faux curl : /status renvoie la version « servie » (dernier argument -w respecté grossièrement)
        _exe(self.bin / 'curl', f'printf \'{{"ok":true,"version":"%s"}}\\n200\' "$(cat "{self.served}")"\n')

    def run_script(self, *args, stdin=''):
        env = dict(os.environ, HOME=str(self.home), PATH=f'{self.bin}:{os.environ["PATH"]}',
                   UPDATE_SH=str(self.tmp / 'update.sh'), STATUS_TIMEOUT='3')
        return subprocess.run(['bash', str(SCRIPT), *args], input=stdin, env=env,
                              capture_output=True, text=True, timeout=30)

    def restarts(self):
        return [l for l in self.calls.read_text().splitlines() if ' restart ' in f' {l} ']

    def test_confirmed_restart_only_two_services_and_verifies_status(self):
        r = self.run_script(stdin='o\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.restarts(), ['--user restart hermes-desktop-backend.service',
                                           '--user restart hermes-remote-access.service'])
        self.assertNotIn('gateway', self.calls.read_text())
        self.assertNotIn('vllm', self.calls.read_text().lower())
        self.assertIn('OK : /status sert la version 0.6.13', r.stdout)
        # settings.json gardé malgré l'écrasement par update.sh
        self.assertEqual(self.settings.read_text(), '{"coordinator_label": "Coordinator"}\n')

    def test_declined_confirmation_restarts_nothing(self):
        r = self.run_script(stdin='n\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.restarts(), [])
        self.assertIn('rien redémarré', r.stdout)

    def test_already_active_skips_restart(self):
        self.served.write_text('0.6.13')
        r = self.run_script(stdin='o\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.restarts(), [])
        self.assertIn('Déjà active', r.stdout)

    def test_status_mismatch_after_restart_fails(self):
        # le backend ne recharge pas : /status reste sur l'ancienne version
        _exe(self.bin / 'systemctl', f'echo "$*" >> "{self.calls}"\nexit 0\n')
        r = self.run_script('--yes')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('ÉCHEC', r.stderr)


    def test_no_user_unit_never_takes_privileges(self):
        # pas d'unité utilisateur : aucune élévation, la commande est donnée à la personne
        _exe(self.bin / 'systemctl', f'echo "$*" >> "{self.calls}"\ncase "$*" in *cat*) exit 1;; esac\nexit 0\n')
        _exe(self.bin / 'sudo', f'echo "sudo $*" >> "{self.calls}"\nexit 0\n')
        r = self.run_script('--yes')
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self.restarts(), [])
        self.assertNotIn('sudo', self.calls.read_text() if self.calls.exists() else '')
        self.assertIn("n'est pas une unité utilisateur", r.stdout)
        self.assertNotIn('sudo', (Path(__file__).resolve().parent.parent / 'scripts' / 'install-and-restart.sh').read_text())

if __name__ == '__main__':
    unittest.main()
