import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'runtimes' / 'herdr-app' / 'bin' / 'agy-app-herdr'


def load_module():
    loader = importlib.machinery.SourceFileLoader('agy_app_herdr', str(SCRIPT))
    spec = importlib.util.spec_from_loader('agy_app_herdr', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


HC_STUB = """#!/usr/bin/env python3
import json, os, sys
state_dir = os.environ['AGY_TEST_STATE']
calls_path = os.path.join(state_dir, 'hc_calls.jsonl')
ls_path = os.path.join(state_dir, 'hc_ls.json')
with open(calls_path, 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
args = sys.argv[1:]
if args[:2] == ['ls', '--json']:
    with open(ls_path) as f:
        print(f.read())
elif args and args[0] == 'rm' and len(args) > 1:
    with open(ls_path) as f:
        rows = json.load(f)
    rows = [r for r in rows if r.get('address') != args[1]]
    with open(ls_path, 'w') as f:
        json.dump(rows, f)
elif args and args[0] == 'run':
    app_state = os.path.expanduser('~/.local/state/agy-app-herdr')
    os.makedirs(app_state, exist_ok=True)
    with open(os.path.join(app_state, 'pid'), 'w') as f:
        f.write(str(os.getppid()))
    with open(ls_path) as f:
        rows = json.load(f)
    rows.append({'address': 't99', 'name': 'agy-app', 'state': 'live'})
    with open(ls_path, 'w') as f:
        json.dump(rows, f)
    print(json.dumps({'address': 't99'}))
"""

HERDR_APP_STUB = """#!/usr/bin/env python3
import sys
sys.exit(2)
"""


class AgyAppHerdrTests(unittest.TestCase):
    def test_is_local(self):
        mod = load_module()
        self.assertTrue(mod.is_local('t7b'))
        self.assertTrue(mod.is_local('t13w'))
        self.assertFalse(mod.is_local('lcdd-local/t13f'))
        self.assertFalse(mod.is_local('a/b/c'))
        self.assertFalse(mod.is_local(''))
        self.assertFalse(mod.is_local(None))

    def test_find_skips_remote_addresses(self):
        mod = load_module()
        orig_j = mod.j
        try:
            mod.j = lambda *_: [
                {'address': 'lcdd-local/t13f', 'name': 'agy-app', 'state': 'live'},
            ]
            self.assertIsNone(mod.find())

            mod.j = lambda *_: {
                'terminals': [
                    {'address': 'lcdd-local/t13f', 'name': 'agy-app', 'state': 'live'},
                    {'address': 't7b', 'name': 'agy-app', 'state': 'live'},
                ]
            }
            self.assertEqual(mod.find(), 't7b')
        finally:
            mod.j = orig_j

    def _run_up(self, ls_rows):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / 'home'
            bindir = tmp_path / 'bin'
            state = tmp_path / 'state'
            (home / '.local' / 'state' / 'agy-app-herdr' / 'conv').mkdir(parents=True)
            bindir.mkdir()
            state.mkdir()
            (state / 'hc_ls.json').write_text(json.dumps(ls_rows))
            for name, body in (('hc', HC_STUB), ('herdr-app', HERDR_APP_STUB)):
                p = bindir / name
                p.write_text(body)
                p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            env = {
                'HOME': str(home),
                'PATH': f'{bindir}:{os.environ.get("PATH", "")}',
                'AGY_TEST_STATE': str(state),
            }
            res = subprocess.run([sys.executable, str(SCRIPT), 'up'], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = [json.loads(line) for line in (state / 'hc_calls.jsonl').read_text().splitlines() if line]
            log_text = (home / '.local' / 'state' / 'agy-app-herdr' / 'log').read_text()
            return calls, log_text

    def test_up_never_kills_or_removes_remote_live_or_nonlive(self):
        calls, log_text = self._run_up([
            {'address': 'lcdd-local/t13f', 'name': 'agy-app', 'state': 'live'},
            {'address': 'lcdd-local/t12z', 'name': 'agy-app', 'state': 'exited'},
            {'address': 't5q', 'name': 'agy-app', 'state': 'exited'},
        ])
        self.assertIn('up: started t99', log_text)
        kills = [c for c in calls if c and c[0] == 'kill']
        rms = [c for c in calls if c and c[0] == 'rm']
        runs = [c for c in calls if c and c[0] == 'run']
        self.assertEqual(kills, [])
        self.assertEqual(rms, [['rm', 't5q']])
        self.assertEqual(len(runs), 1)
        for c in kills + rms:
            self.assertNotIn('/', c[1])

    def test_up_replaces_dead_local_serve_and_spares_remote(self):
        calls, log_text = self._run_up([
            {'address': 'lcdd-local/t13f', 'name': 'agy-app', 'state': 'live'},
            {'address': 't5v', 'name': 'agy-app', 'state': 'live'},
        ])
        self.assertIn('up: started t99', log_text)
        self.assertIn('up: t5v has no serve; replacing', log_text)
        kills = [c for c in calls if c and c[0] == 'kill']
        rms = [c for c in calls if c and c[0] == 'rm']
        runs = [c for c in calls if c and c[0] == 'run']
        self.assertEqual(kills, [['kill', 't5v']])
        self.assertEqual(rms, [['rm', 't5v']])
        self.assertEqual(len(runs), 1)


if __name__ == '__main__':
    unittest.main()
