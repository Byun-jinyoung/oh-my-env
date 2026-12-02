import fcntl
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'runtimes' / 'herdr-app' / 'bin' / 'herdr-tmux-osc'
TMUX_CONF = ROOT / 'runtimes' / 'herdr-app' / 'tmux.conf'


def wait_for(predicate, timeout=2.5, step=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(step)
    return predicate()


class TmuxServer:
    def __init__(self, socket_name, conf_path, env):
        self.socket_name = socket_name
        self.conf_path = str(conf_path)
        self.env = env

    def run(self, *args, use_conf=True):
        cmd = ['tmux', '-L', self.socket_name]
        if use_conf:
            cmd.extend(['-f', self.conf_path])
        cmd.extend(args)
        return subprocess.run(cmd, capture_output=True, text=True, env=self.env)

    def must(self, *args, use_conf=True):
        r = self.run(*args, use_conf=use_conf)
        if r.returncode != 0:
            raise AssertionError(f'tmux {args} failed ({r.returncode}): {r.stderr}')
        return r.stdout

    def session_id(self, name):
        return self.must('display-message', '-p', '-t', f'={name}:', '#{session_id}').strip()

    def local_mouse(self, sid):
        return self.must('show-options', '-v', '-t', sid, 'mouse').strip()

    def attach_and_run(self, target_session, callback):
        master, slave = pty.openpty()

        def preexec():
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

        proc = subprocess.Popen(
            ['tmux', '-L', self.socket_name, '-f', self.conf_path, 'attach-session', '-t', f'={target_session}:'],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
            env=self.env,
            preexec_fn=preexec,
        )
        os.close(slave)
        try:
            def first_client():
                lines = self.must('list-clients', '-F', '#{client_name}').strip().splitlines()
                return lines[0] if lines else None

            client = wait_for(first_client)
            if not client:
                raise AssertionError('tmux attach client did not appear')
            callback(client)
        finally:
            self.run('detach-client', '-a', use_conf=False)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=2)
            os.close(master)


class HerdrTmuxOscTests(unittest.TestCase):
    def _clean_env(self, home=None):
        env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_PANE')}
        env['TERM'] = 'xterm-256color'
        if home is not None:
            env['HOME'] = str(home)
        return env

    def _require_tmux(self):
        if shutil.which('tmux') is None:
            self.skipTest('tmux not installed')

    def test_selftest_passes(self):
        r = subprocess.run([sys.executable, str(SCRIPT), 'selftest'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), 'ok')

    def test_tmux_conf_attach_and_switch_client_owned_vs_unowned(self):
        self._require_tmux()
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-home ') as td:
            home = Path(td)
            bindir = home / '.local' / 'bin'
            bindir.mkdir(parents=True)
            (bindir / 'herdr-tmux-osc').symlink_to(SCRIPT)
            env = self._clean_env(home)
            sock = f'herdr-m1-conf-{os.getpid()}'
            srv = TmuxServer(sock, TMUX_CONF, env)

            def mk_session(name, repo=None, env_session=None, mouse=None):
                srv.must('new-session', '-d', '-s', name, 'sleep 60')
                sid = srv.session_id(name)
                if repo is not None:
                    srv.must('set-option', '-t', sid, '@oms_panel_repo', repo)
                if env_session is not None:
                    srv.must('set-environment', '-t', sid, 'OMS_PANEL_SESSION', env_session)
                if mouse is not None:
                    srv.must('set-option', '-t', sid, 'mouse', mouse)
                return sid

            try:
                s_attach = mk_session('oms-owned-attach', repo='/repo/a', env_session='oms-owned-attach')
                s_switch = mk_session('oms-owned-switch', repo='/repo/b', env_session='oms-owned-switch')
                s_off = mk_session('oms-explicit-off', repo='/repo/off', env_session='oms-explicit-off', mouse='off')
                # Global lookalikes must never spoof per-session ownership.
                srv.must('set-option', '-g', '@oms_panel_repo', '/global-fake')
                srv.must('set-environment', '-g', 'OMS_PANEL_SESSION', 'oms-foreign-none')
                s_foreign_none = mk_session('oms-foreign-none')
                s_foreign_repo_only = mk_session('oms-foreign-repo-only', repo='/repo/only')
                s_foreign_mismatch = mk_session('oms-foreign-mismatch', repo='/repo/bad', env_session='oms-other')
                s_foreign_empty = mk_session('oms-foreign-empty', repo='', env_session='oms-foreign-empty')
                s_plain = mk_session('plain-work')

                all_sids = (
                    s_attach, s_switch, s_off, s_foreign_none,
                    s_foreign_repo_only, s_foreign_mismatch, s_foreign_empty, s_plain,
                )
                # No session-created[78]: creating sessions must not set mouse before attach/switch.
                for sid in (s_attach, s_switch, s_foreign_none, s_foreign_repo_only, s_foreign_mismatch, s_foreign_empty, s_plain):
                    self.assertEqual(srv.local_mouse(sid), '')
                self.assertEqual(srv.local_mouse(s_off), 'off')

                root_keys_before = srv.must('list-keys', '-T', 'root')

                def drive(client):
                    self.assertTrue(wait_for(lambda: srv.local_mouse(s_attach) == 'on'))
                    for target in (
                        'oms-foreign-none',
                        'oms-foreign-repo-only',
                        'oms-foreign-mismatch',
                        'oms-foreign-empty',
                        'plain-work',
                        'oms-explicit-off',
                        'oms-owned-switch',
                    ):
                        srv.must('switch-client', '-c', client, '-t', f'={target}:')
                    self.assertTrue(wait_for(lambda: srv.local_mouse(s_switch) == 'on'))

                srv.attach_and_run('oms-owned-attach', drive)

                self.assertEqual(srv.local_mouse(s_attach), 'on')
                self.assertEqual(srv.local_mouse(s_switch), 'on')
                self.assertEqual(srv.local_mouse(s_off), 'off')
                for sid in (s_foreign_none, s_foreign_repo_only, s_foreign_mismatch, s_foreign_empty, s_plain):
                    self.assertEqual(srv.local_mouse(sid), '')
                self.assertEqual(srv.must('show-options', '-gv', 'mouse').strip(), 'off')
                self.assertEqual(srv.must('list-keys', '-T', 'root'), root_keys_before)

                hooks = srv.must('show-hooks', '-g')
                self.assertIn('session-created[77]', hooks)
                self.assertIn('after-new-window[77]', hooks)
                self.assertIn('after-split-window[77]', hooks)
                self.assertIn('client-attached[78]', hooks)
                self.assertIn('client-session-changed[78]', hooks)
                self.assertNotIn('session-created[78]', hooks)
                self.assertEqual(len(all_sids), 8)
            finally:
                srv.run('kill-server', use_conf=False)

    def test_install_live_scan_idempotent_and_uninstall_rollback(self):
        self._require_tmux()
        env = self._clean_env()
        sock = f'herdr-m1-live-{os.getpid()}'
        srv = TmuxServer(sock, '/dev/null', env)

        try:
            srv.must('new-session', '-d', '-s', 'oms-live', 'sleep 60')
            s_live = srv.session_id('oms-live')
            srv.must('set-option', '-t', s_live, '@oms_panel_repo', '/repo/live')
            srv.must('set-environment', '-t', s_live, 'OMS_PANEL_SESSION', 'oms-live')

            srv.must('new-session', '-d', '-s', 'oms-off', 'sleep 60')
            s_off = srv.session_id('oms-off')
            srv.must('set-option', '-t', s_off, '@oms_panel_repo', '/repo/off')
            srv.must('set-environment', '-t', s_off, 'OMS_PANEL_SESSION', 'oms-off')
            srv.must('set-option', '-t', s_off, 'mouse', 'off')

            srv.must('new-session', '-d', '-s', 'oms-foreign', 'sleep 60')
            s_foreign = srv.session_id('oms-foreign')
            srv.must('new-session', '-d', '-s', 'plain-live', 'sleep 60')
            s_plain = srv.session_id('plain-live')

            srv.must('set-hook', '-g', 'client-attached[99]', 'display-message user-hook')
            sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()

            r1 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            hooks_1 = srv.must('show-hooks', '-g')
            for marker in ('session-created[77]', 'after-new-window[77]', 'after-split-window[77]', 'client-attached[78]', 'client-session-changed[78]', 'client-attached[99]'):
                self.assertIn(marker, hooks_1)
            self.assertNotIn('session-created[78]', hooks_1)

            self.assertEqual(srv.local_mouse(s_live), 'on')
            self.assertEqual(srv.local_mouse(s_off), 'off')
            self.assertEqual(srv.local_mouse(s_foreign), '')
            self.assertEqual(srv.local_mouse(s_plain), '')
            self.assertEqual(srv.must('show-options', '-gv', 'mouse').strip(), 'off')

            # Re-install must be idempotent.
            r2 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(srv.must('show-hooks', '-g'), hooks_1)
            self.assertEqual(srv.local_mouse(s_live), 'on')
            self.assertEqual(srv.local_mouse(s_off), 'off')

            # Rollback removes only index [78], preserving [77] and user [99].
            ru1 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=env)
            self.assertEqual(ru1.returncode, 0, ru1.stderr)
            hooks_u = srv.must('show-hooks', '-g')
            self.assertNotIn('client-attached[78]', hooks_u)
            self.assertNotIn('client-session-changed[78]', hooks_u)
            for marker in ('session-created[77]', 'after-new-window[77]', 'after-split-window[77]', 'client-attached[99]'):
                self.assertIn(marker, hooks_u)

            ru2 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=env)
            self.assertEqual(ru2.returncode, 0, ru2.stderr)

            srv.must('new-session', '-d', '-s', 'oms-after-uninstall', 'sleep 60')
            s_after = srv.session_id('oms-after-uninstall')
            srv.must('set-option', '-t', s_after, '@oms_panel_repo', '/repo/after')
            srv.must('set-environment', '-t', s_after, 'OMS_PANEL_SESSION', 'oms-after-uninstall')
            srv.attach_and_run('oms-after-uninstall', lambda _c: time.sleep(0.2))
            self.assertEqual(srv.local_mouse(s_after), '')

            # Per-session rollback restores unset mouse on previously updated owned session.
            srv.must('set-option', '-u', '-t', s_live, 'mouse')
            self.assertEqual(srv.local_mouse(s_live), '')
        finally:
            srv.run('kill-server', use_conf=False)


if __name__ == '__main__':
    unittest.main()
