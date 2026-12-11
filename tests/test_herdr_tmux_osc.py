import fcntl
import importlib.machinery
import importlib.util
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

    def bridge_marker(self, sid):
        return self.must('show-options', '-qv', '-t', sid, '@oms_panel_mouse_bridge').strip()

    def local_prefix(self, sid):
        return self.must('show-options', '-v', '-t', sid, 'prefix').strip()

    def prefix_marker(self, sid):
        return self.must('show-options', '-qv', '-t', sid, '@oms_panel_prefix_bridge').strip()

    def extkeys_count(self):
        return self.must('show-options', '-sv', 'terminal-features').count('extkeys')

    def hook_val(self, slot):
        return self.must('show-options', '-gv', slot).strip()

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

    def _mk_session(self, srv, name, repo=None, env_session=None, mouse=None):
        srv.must('new-session', '-d', '-s', name, 'sleep 60')
        sid = srv.session_id(name)
        if repo is not None:
            srv.must('set-option', '-t', sid, '@oms_panel_repo', repo)
        if env_session is not None:
            srv.must('set-environment', '-t', sid, 'OMS_PANEL_SESSION', env_session)
        if mouse is not None:
            srv.must('set-option', '-t', sid, 'mouse', mouse)
        return sid

    def test_selftest_passes(self):
        r = subprocess.run([sys.executable, str(SCRIPT), 'selftest'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), 'ok')

    def _load_module(self):
        loader = importlib.machinery.SourceFileLoader('herdr_tmux_osc_mod', str(SCRIPT))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    def test_scan_classifier_matrix(self):
        mod = self._load_module()
        # Positive: managed --launch / oms harness pi (even without window tags at hook time),
        # and bare agy/claude/codex/pi ONLY when pane_id == @oms_panel_native_pane (+ matching owner/harness).
        positives = [
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions"',
             {'pane_id': '%9', 'native_pane': '%9', 'panel_owner': 'antigravity', 'panel_harness': 'agy'}),
            ('oms-proj', 'agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions',
             {'pane_id': '%9', 'native_pane': '%9'}),
            ('oms-proj', 'exec env OMS_PANEL_OWNER=antigravity /opt/homebrew/bin/agy --conversation 11111111-2222-3333-4444-555555555555',
             {'pane_id': '%9', 'native_pane': '%9', 'panel_owner': 'antigravity', 'panel_harness': 'antigravity'}),
            ('oms-ws', '"exec \'env\' \'-u\' \'OMS_STATE_REPO\' \'OMS_PANEL_SESSION=oms-ws\' \'/bin/oms\' \'--oms-dispatch\' \'/src\' \'0123456789abcdef0123456789abcdef01234567\' \'--\' \'panel\' \'--repo\' \'/r\' \'--host\' \'inline\' \'--launch\' \'agy\'"', {}),
            ('oms-ws', '"exec \'env\' \'OMS_PANEL_SESSION=oms-ws\' \'oms\' \'panel\' \'--repo\' \'/r\' \'--host\' \'inline\' \'--launch\' \'claude\' \'--resume\' \'sess-1\'"', {}),
            ('oms-ws', '"exec \'env\' \'OMS_PANEL_SESSION=oms-ws\' \'oms\' \'panel\' \'--repo\' \'/r\' \'--host\' \'inline\' \'--launch\' \'codex\' \'--resume\' \'sess-2\'"', {}),
            ('oms-ws', '"exec \'env\' \'OMS_PANEL_SESSION=oms-ws\' \'oms\' \'panel\' \'--repo\' \'/r\' \'--host\' \'inline\' \'--launch\' \'pi\'"', {}),
            ('oms-ws', '"exec \'env\' \'OMS_PANEL_SESSION=oms-ws\' \'oms\' \'panel\' \'--repo\' \'/r\' \'--launch=claude\' \'--task\' \'--watch\'"', {}),
            ('oms-ws', '"exec \'env\' \'OMS_PANEL_SESSION=oms-ws\' \'oms\' \'panel\' \'--repo\' \'/r\' \'--launch\' \'claude\' \'--task\' \'fix OMS_HARNESS_CHILD=1 bug\'"', {}),
            ('oms-ws', '"oms harness pi --model gpt --effort high -- --append-system-prompt hello"', {}),
            ('oms-ws', '"claude --resume sess-1 --dangerously-skip-permissions"',
             {'pane_id': '%2', 'native_pane': '%2', 'panel_owner': 'claude', 'panel_harness': 'claude'}),
            ('oms-ws', '"codex resume sess-2 --dangerously-bypass-approvals-and-sandbox"',
             {'pane_id': '%3', 'native_pane': '%3', 'panel_owner': 'codex', 'panel_harness': 'codex'}),
            ('oms-ws', '"pi --append-system-prompt hello"',
             {'pane_id': '%4', 'native_pane': '%4', 'panel_owner': 'codex', 'panel_harness': 'pi'}),
        ]
        for session, start, kwargs in positives:
            with self.subTest(kind='positive', session=session, start=start, kwargs=kwargs):
                self.assertTrue(mod.is_main_pane(session, start, **kwargs))

        # Negative: unmarked bare agents, stale native_pane, docked unmarked agent split, owner/harness
        # mismatch, workers, Board (with or without @oms_panel_main_watch), readers, dead, shells, non-oms-.
        negatives = [
            ('oms-demo', 'agy --model gemini-pro-orchestrator', {}),
            ('oms-demo', 'agy --model gemini-pro-orchestrator', {'pane_id': '%4'}),
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions"',
             {'pane_id': '%9', 'panel_owner': 'antigravity', 'panel_harness': 'agy'}),
            # Stale @oms_panel_native_pane pointing to another pane (%7 vs %9):
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions"',
             {'pane_id': '%9', 'native_pane': '%7', 'panel_owner': 'antigravity', 'panel_harness': 'agy'}),
            # Docked unmarked agent split in Main window (native_pane names %1, not %4):
            ('oms-proj', '"agy --model gemini-pro-orchestrator"',
             {'pane_id': '%4', 'native_pane': '%1', 'panel_owner': 'antigravity', 'panel_harness': 'agy'}),
            # Mismatched window owner / harness even when native_pane matches:
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555"',
             {'pane_id': '%9', 'native_pane': '%9', 'panel_owner': 'claude', 'panel_harness': 'claude'}),
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555"',
             {'pane_id': '%9', 'native_pane': '%9', 'panel_owner': 'antigravity', 'panel_harness': 'codex'}),
            ('oms-proj', '"codex resume sess-2"',
             {'pane_id': '%3', 'native_pane': '%3', 'panel_owner': 'codex', 'panel_harness': 'pi'}),
            # Child / provider / Board / reader / dead exclusions win even when native_pane matches:
            ('oms-proj', 'env -u TMUX -u TMUX_PANE OMS_HARNESS_CHILD=1 OMS_HARNESS_DELEGATE_DEPTH=1 agy --model gemini-pro-orchestrator --dangerously-skip-permissions',
             {'pane_id': '%9', 'native_pane': '%9', 'panel_owner': 'antigravity', 'panel_harness': 'agy'}),
            ('oms-proj', '"agy --model gemini-pro-orchestrator"',
             {'pane_id': '%9', 'native_pane': '%9', 'provider_session': 'antigravity'}),
            ('oms-proj', '"agy --model gemini-pro-orchestrator"',
             {'pane_id': '%9', 'native_pane': '%9', 'provider_parent': 'att_123'}),
            ('oms-proj', '"exec \'env\' \'/bin/oms\' \'--oms-dispatch\' \'/src\' \'0123456789abcdef0123456789abcdef01234567\' \'--\' \'panel\' \'--repo\' \'/r\' \'--watch\' \'--owner\' \'antigravity\'"',
             {'pane_id': '%8', 'watch': '1'}),
            # Board during after-split-window race before @oms_panel_main_watch=1 is set:
            ('oms-proj', '"exec \'env\' \'/bin/oms\' \'panel\' \'--repo\' \'/r\' \'--watch\' \'--owner\' \'antigravity\'"',
             {'pane_id': '%8'}),
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555"',
             {'pane_id': '%9', 'native_pane': '%9', 'watch': '1'}),
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555"',
             {'pane_id': '%9', 'native_pane': '%9', 'reader': '1'}),
            ('oms-proj', '"agy --conversation 11111111-2222-3333-4444-555555555555"',
             {'pane_id': '%9', 'native_pane': '%9', 'dead': '1'}),
            # Non-agent shells rejected even if native_pane matches:
            ('oms-proj', '"exec \'/bin/zsh\' -l"',
             {'pane_id': '%9', 'native_pane': '%9', 'panel_owner': 'antigravity', 'panel_harness': 'agy'}),
            ('oms-proj', '', {'pane_id': '%9', 'native_pane': '%9'}),
            ('oms-workspace-abc', '', {}),
            ('oms-proj', '"oms panel --repo /r"', {'pane_id': '%9', 'native_pane': '%9'}),
            ('plain-work', '"agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions"',
             {'pane_id': '%9', 'native_pane': '%9', 'panel_owner': 'antigravity', 'panel_harness': 'agy'}),
            ('plain-work', '"oms panel --repo /r --host inline --launch agy"', {}),
        ]
        for session, start, kwargs in negatives:
            with self.subTest(kind='negative', session=session, start=start, kwargs=kwargs):
                self.assertFalse(mod.is_main_pane(session, start, **kwargs))

        # Multi-line pane_start_command (e.g. embedded newline in --task) is grouped cleanly.
        raw_rows = (
            "%1\t0\t0\toms-ml\t\t\t\t\t\t\t\t\"oms panel --repo /r --launch claude --task 'line1\n"
            "line2'\"\n"
            "%2\t0\t0\toms-ml\t1\t\t\t\t\t\t\t\"oms panel --repo /r --watch\"\n"
        )
        rows = list(mod._iter_pane_rows(raw_rows))
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0].startswith('%1\t'))
        self.assertIn("line1\nline2", rows[0])
        self.assertTrue(mod.is_main_pane('oms-ml', rows[0].split('\t', 11)[11], pane_id='%1'))

    def test_scan_pipes_main_panes_and_skips_workers_board_and_non_oms(self):
        self._require_tmux()
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-scan-') as td:
            root = Path(td)
            fake_bin = root / 'bin'
            fake_bin.mkdir()
            for name in ('agy', 'claude', 'codex', 'oms'):
                stub = fake_bin / name
                stub.write_text('#!/bin/sh\nexec sleep 60\n')
                stub.chmod(0o755)
            env = self._clean_env(root)
            env['PATH'] = f'{fake_bin}:{env.get("PATH", "")}'
            srv = TmuxServer(f'herdr-m1-scan-{os.getpid()}', '/dev/null', env)
            try:
                # 1. Direct agy custody/conversation main + Board + plain split + docked tagged worker
                # + docked unmarked bare-agent split in the same Main window.
                p_agy_main = srv.must(
                    'new-session', '-d', '-P', '-F', '#{pane_id}', '-s', 'oms-proj-test', '-n', 'agy',
                    'agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions',
                ).strip()
                srv.must('set-option', '-w', '-t', p_agy_main, '@oms_panel_owner', 'antigravity')
                srv.must('set-option', '-w', '-t', p_agy_main, '@oms_panel_harness', 'agy')
                # Start with a stale @oms_panel_native_pane naming another pane (%999): must NOT pipe.
                srv.must('set-option', '-w', '-t', p_agy_main, '@oms_panel_native_pane', '%999')

                p_board_tagged = srv.must(
                    'split-window', '-d', '-P', '-F', '#{pane_id}', '-t', p_agy_main,
                    f"exec 'env' '{fake_bin / 'oms'}' 'panel' '--repo' '{root}' '--watch' '--owner' 'antigravity'",
                ).strip()
                srv.must('set-option', '-p', '-t', p_board_tagged, '@oms_panel_main_watch', '1')

                p_plain_split = srv.must(
                    'split-window', '-d', '-P', '-F', '#{pane_id}', '-t', p_agy_main,
                    'sleep 60',
                ).strip()

                p_docked_worker = srv.must(
                    'split-window', '-d', '-P', '-F', '#{pane_id}', '-t', p_agy_main,
                    'agy --model gemini-pro-orchestrator --dangerously-skip-permissions',
                ).strip()
                srv.must('set-option', '-p', '-t', p_docked_worker, '@oms_provider_session', 'antigravity')

                p_docked_unmarked = srv.must(
                    'split-window', '-d', '-P', '-F', '#{pane_id}', '-t', p_agy_main,
                    'agy --model gemini-pro-orchestrator --dangerously-skip-permissions',
                ).strip()

                # Separate window in oms-proj-test: unmarked bare agent (no @oms_panel_native_pane) must NOT pipe.
                p_unmarked_bare = srv.must(
                    'new-window', '-d', '-P', '-F', '#{pane_id}', '-t', '=oms-proj-test:', '-n', 'bare',
                    'agy --model gemini-pro-orchestrator',
                ).strip()

                # Separate window with mismatched owner/harness even though native_pane names it: must NOT pipe.
                p_mismatch = srv.must(
                    'new-window', '-d', '-P', '-F', '#{pane_id}', '-t', '=oms-proj-test:', '-n', 'mismatch',
                    'agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions',
                ).strip()
                srv.must('set-option', '-w', '-t', p_mismatch, '@oms_panel_native_pane', p_mismatch)
                srv.must('set-option', '-w', '-t', p_mismatch, '@oms_panel_owner', 'claude')
                srv.must('set-option', '-w', '-t', p_mismatch, '@oms_panel_harness', 'claude')

                # 2. Managed --launch main (no window options yet) + untagged Board (split race) + OMS_HARNESS_CHILD=1 worker.
                p_launch_main = srv.must(
                    'new-session', '-d', '-P', '-F', '#{pane_id}', '-s', 'oms-launch-test', '-n', 'agy',
                    f"exec 'env' 'OMS_PANEL_SESSION=oms-launch-test' '{fake_bin / 'oms'}' '--oms-dispatch' '{root}' '0123456789abcdef0123456789abcdef01234567' '--' 'panel' '--repo' '{root}' '--host' 'inline' '--launch' 'agy'",
                ).strip()
                p_board_race = srv.must(
                    'split-window', '-d', '-P', '-F', '#{pane_id}', '-t', p_launch_main,
                    f"exec 'env' '{fake_bin / 'oms'}' 'panel' '--repo' '{root}' '--watch' '--owner' 'antigravity'",
                ).strip()
                p_worker = srv.must(
                    'new-window', '-d', '-P', '-F', '#{pane_id}', '-t', '=oms-launch-test:', '-n', 'AGY Orchestrator',
                    'env', '-u', 'TMUX', 'OMS_HARNESS_CHILD=1', 'OMS_HARNESS_DELEGATE_DEPTH=1',
                    'agy', '--model', 'gemini-pro-orchestrator', '--dangerously-skip-permissions',
                ).strip()

                # 3. Non-oms- session with both designated agy custody and --launch start commands must not be piped.
                p_non_oms_agy = srv.must(
                    'new-session', '-d', '-P', '-F', '#{pane_id}', '-s', 'plain-work',
                    'agy --conversation 11111111-2222-3333-4444-555555555555 --dangerously-skip-permissions',
                ).strip()
                srv.must('set-option', '-w', '-t', p_non_oms_agy, '@oms_panel_native_pane', p_non_oms_agy)
                srv.must('set-option', '-w', '-t', p_non_oms_agy, '@oms_panel_owner', 'antigravity')
                srv.must('set-option', '-w', '-t', p_non_oms_agy, '@oms_panel_harness', 'agy')
                p_non_oms_launch = srv.must(
                    'new-window', '-d', '-P', '-F', '#{pane_id}', '-t', '=plain-work:',
                    f"exec 'env' '{fake_bin / 'oms'}' 'panel' '--repo' '{root}' '--host' 'inline' '--launch' 'agy'",
                ).strip()

                sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()

                def pipe_state(pane_id):
                    return srv.must('display-message', '-p', '-t', pane_id, '#{pane_pipe}').strip()

                # Scan 1 (stale @oms_panel_native_pane=%999): only --launch main is piped; stale bare agy is NOT.
                r1 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'scan'], capture_output=True, text=True, env=env)
                self.assertEqual(r1.returncode, 0, r1.stderr)
                self.assertEqual(pipe_state(p_agy_main), '0')
                self.assertEqual(pipe_state(p_launch_main), '1')
                for excluded in (
                    p_board_tagged, p_plain_split, p_docked_worker, p_docked_unmarked,
                    p_unmarked_bare, p_mismatch, p_board_race, p_worker, p_non_oms_agy, p_non_oms_launch,
                ):
                    self.assertEqual(pipe_state(excluded), '0', f'expected {excluded} unpiped on stale scan')

                # Reconcile @oms_panel_native_pane to p_agy_main: now p_agy_main is piped, all siblings stay unpiped.
                srv.must('set-option', '-w', '-t', p_agy_main, '@oms_panel_native_pane', p_agy_main)
                r2 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'scan'], capture_output=True, text=True, env=env)
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertEqual(pipe_state(p_agy_main), '1')
                self.assertEqual(pipe_state(p_launch_main), '1')
                for excluded in (
                    p_board_tagged, p_plain_split, p_docked_worker, p_docked_unmarked,
                    p_unmarked_bare, p_mismatch, p_board_race, p_worker, p_non_oms_agy, p_non_oms_launch,
                ):
                    self.assertEqual(pipe_state(excluded), '0', f'expected {excluded} unpiped after designation')

                # Idempotent re-scan leaves pipe state intact.
                r3 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'scan'], capture_output=True, text=True, env=env)
                self.assertEqual(r3.returncode, 0, r3.stderr)
                self.assertEqual(pipe_state(p_agy_main), '1')
                self.assertEqual(pipe_state(p_launch_main), '1')
                self.assertEqual(pipe_state(p_docked_unmarked), '0')
                self.assertEqual(pipe_state(p_unmarked_bare), '0')
            finally:
                srv.run('kill-server', use_conf=False)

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

            try:
                s_attach = self._mk_session(srv, 'oms-owned-attach', repo='/repo/a', env_session='oms-owned-attach')
                s_switch = self._mk_session(srv, 'oms-owned-switch', repo='/repo/b', env_session='oms-owned-switch')
                s_off = self._mk_session(srv, 'oms-explicit-off', repo='/repo/off', env_session='oms-explicit-off', mouse='off')
                # Global lookalikes must never spoof per-session ownership.
                srv.must('set-option', '-g', '@oms_panel_repo', '/global-fake')
                srv.must('set-environment', '-g', 'OMS_PANEL_SESSION', 'oms-foreign-none')
                s_foreign_none = self._mk_session(srv, 'oms-foreign-none')
                s_foreign_repo_only = self._mk_session(srv, 'oms-foreign-repo-only', repo='/repo/only')
                s_foreign_mismatch = self._mk_session(srv, 'oms-foreign-mismatch', repo='/repo/bad', env_session='oms-other')
                s_foreign_empty = self._mk_session(srv, 'oms-foreign-empty', repo='', env_session='oms-foreign-empty')
                s_plain = self._mk_session(srv, 'plain-work')

                all_sids = (
                    s_attach, s_switch, s_off, s_foreign_none,
                    s_foreign_repo_only, s_foreign_mismatch, s_foreign_empty, s_plain,
                )
                # No session-created[78]: creating sessions must not set mouse before attach/switch.
                for sid in (s_attach, s_switch, s_foreign_none, s_foreign_repo_only, s_foreign_mismatch, s_foreign_empty, s_plain):
                    self.assertEqual(srv.local_mouse(sid), '')
                    self.assertEqual(srv.bridge_marker(sid), '')
                self.assertEqual(srv.local_mouse(s_off), 'off')
                self.assertEqual(srv.bridge_marker(s_off), '')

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
                self.assertEqual(srv.bridge_marker(s_attach), 'was-unset')
                self.assertEqual(srv.local_mouse(s_switch), 'on')
                self.assertEqual(srv.bridge_marker(s_switch), 'was-unset')
                self.assertEqual(srv.local_mouse(s_off), 'off')
                self.assertEqual(srv.bridge_marker(s_off), '')
                for sid in (s_foreign_none, s_foreign_repo_only, s_foreign_mismatch, s_foreign_empty, s_plain):
                    self.assertEqual(srv.local_mouse(sid), '')
                    self.assertEqual(srv.bridge_marker(sid), '')
                self.assertEqual(srv.must('show-options', '-gv', 'mouse').strip(), 'off')
                self.assertEqual(srv.must('list-keys', '-T', 'root'), root_keys_before)

                # R2-A: the attach/switch hook also moves owned OMS sessions to prefix C-].
                self.assertEqual(srv.local_prefix(s_attach), 'C-]')
                self.assertEqual(srv.local_prefix(s_switch), 'C-]')
                for sid in (s_foreign_none, s_foreign_repo_only, s_foreign_mismatch, s_foreign_empty, s_plain):
                    self.assertEqual(srv.local_prefix(sid), '')
                self.assertEqual(srv.must('show-options', '-gv', 'prefix').strip(), 'C-b')
                # R1 from tmux.conf.
                self.assertEqual(srv.must('show-options', '-sv', 'extended-keys').strip(), 'on')
                self.assertEqual(srv.extkeys_count(), 1)

                # Re-sourcing tmux.conf when owned hooks already exist must succeed idempotently.
                r_reload = srv.run('source-file', str(TMUX_CONF), use_conf=False)
                self.assertEqual(r_reload.returncode, 0, r_reload.stderr)
                self.assertEqual(srv.extkeys_count(), 1)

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
            s_live = self._mk_session(srv, 'oms-live', repo='/repo/live', env_session='oms-live')
            s_c1 = self._mk_session(srv, 'oms-c1', repo='/repo/c1', env_session='oms-c1', mouse='on')
            s_later_off = self._mk_session(srv, 'oms-later-off', repo='/repo/later', env_session='oms-later-off')
            s_off = self._mk_session(srv, 'oms-off', repo='/repo/off', env_session='oms-off', mouse='off')
            s_foreign = self._mk_session(srv, 'oms-foreign')
            s_plain = self._mk_session(srv, 'plain-live')

            srv.must('set-hook', '-g', 'client-attached[99]', 'display-message user-hook')
            sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()

            r1 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            hooks_1 = srv.must('show-hooks', '-g')
            for marker in ('session-created[77]', 'after-new-window[77]', 'after-split-window[77]', 'client-attached[78]', 'client-session-changed[78]', 'client-attached[99]'):
                self.assertIn(marker, hooks_1)
            self.assertNotIn('session-created[78]', hooks_1)

            self.assertEqual(srv.local_mouse(s_live), 'on')
            self.assertEqual(srv.bridge_marker(s_live), 'was-unset')
            self.assertEqual(srv.local_mouse(s_c1), 'on')
            self.assertEqual(srv.bridge_marker(s_c1), '')
            self.assertEqual(srv.local_mouse(s_later_off), 'on')
            self.assertEqual(srv.bridge_marker(s_later_off), 'was-unset')
            self.assertEqual(srv.local_mouse(s_off), 'off')
            self.assertEqual(srv.bridge_marker(s_off), '')
            self.assertEqual(srv.local_mouse(s_foreign), '')
            self.assertEqual(srv.local_mouse(s_plain), '')
            self.assertEqual(srv.must('show-options', '-gv', 'mouse').strip(), 'off')

            # Re-install must be idempotent.
            r2 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(srv.must('show-hooks', '-g'), hooks_1)
            self.assertEqual(srv.local_mouse(s_live), 'on')
            self.assertEqual(srv.local_mouse(s_c1), 'on')
            self.assertEqual(srv.bridge_marker(s_c1), '')
            self.assertEqual(srv.local_mouse(s_off), 'off')

            # User explicitly overrides a bridge-enabled session to off before rollback.
            srv.must('set-option', '-t', s_later_off, 'mouse', 'off')

            # Rollback removes only owned [78] hooks and restores only bridge-changed sessions still on.
            ru1 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=env)
            self.assertEqual(ru1.returncode, 0, ru1.stderr)
            hooks_u = srv.must('show-hooks', '-g')
            self.assertNotIn('client-attached[78]', hooks_u)
            self.assertNotIn('client-session-changed[78]', hooks_u)
            for marker in ('session-created[77]', 'after-new-window[77]', 'after-split-window[77]', 'client-attached[99]'):
                self.assertIn(marker, hooks_u)

            self.assertEqual(srv.local_mouse(s_live), '')
            self.assertEqual(srv.bridge_marker(s_live), '')
            self.assertEqual(srv.local_mouse(s_c1), 'on')
            self.assertEqual(srv.bridge_marker(s_c1), '')
            self.assertEqual(srv.local_mouse(s_off), 'off')
            self.assertEqual(srv.local_mouse(s_later_off), 'off')
            self.assertEqual(srv.bridge_marker(s_later_off), '')

            ru2 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=env)
            self.assertEqual(ru2.returncode, 0, ru2.stderr)

            s_after = self._mk_session(srv, 'oms-after-uninstall', repo='/repo/after', env_session='oms-after-uninstall')
            srv.attach_and_run('oms-after-uninstall', lambda _c: time.sleep(0.2))
            self.assertEqual(srv.local_mouse(s_after), '')
        finally:
            srv.run('kill-server', use_conf=False)

    def test_install_extended_keys_idempotent_and_tolerates_tmux34(self):
        self._require_tmux()
        real_tmux = shutil.which('tmux')
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-extkeys-') as td:
            root = Path(td)
            # tmux 3.4 has no extended-keys-format: a wrapper rejects it like 3.4 does.
            wrap_dir = root / 'bin'
            wrap_dir.mkdir()
            wrapper = wrap_dir / 'tmux'
            wrapper.write_text(
                f'#!{sys.executable}\n'
                'import os, sys\n'
                'if "extended-keys-format" in sys.argv:\n'
                '    print("invalid option: extended-keys-format", file=sys.stderr); sys.exit(1)\n'
                f'os.execv({real_tmux!r}, ["tmux", *sys.argv[1:]])\n'
            )
            wrapper.chmod(0o755)
            for label, path_prefix in (('real', None), ('tmux34', wrap_dir)):
                env = self._clean_env(root)
                if path_prefix is not None:
                    env['PATH'] = f'{path_prefix}:{env.get("PATH", "")}'
                srv = TmuxServer(f'herdr-r1-{label}-{os.getpid()}', '/dev/null', env)
                try:
                    srv.must('new-session', '-d', '-s', 'plain', 'sleep 60')
                    sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()
                    for _ in range(2):
                        r = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
                        self.assertEqual(r.returncode, 0, f'{label}: {r.stderr}')
                    self.assertEqual(srv.must('show-options', '-sv', 'extended-keys').strip(), 'on')
                    self.assertEqual(srv.extkeys_count(), 1, label)
                    if label == 'real':
                        fmt = srv.run('show-options', '-sv', 'extended-keys-format')
                        if fmt.returncode == 0:
                            self.assertEqual(fmt.stdout.strip(), 'csi-u')
                finally:
                    srv.run('kill-server', use_conf=False)

    def test_prefix_bridge_owned_only_custom_preserved_and_uninstall_restore(self):
        self._require_tmux()
        env = self._clean_env()
        srv = TmuxServer(f'herdr-r2-{os.getpid()}', '/dev/null', env)

        def run(*args):
            r = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, *args], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, f'{args}: {r.stderr}')

        try:
            s_own = self._mk_session(srv, 'oms-own', repo='/repo/own', env_session='oms-own')
            s_custom = self._mk_session(srv, 'oms-custom', repo='/repo/custom', env_session='oms-custom')
            srv.must('set-option', '-t', s_custom, 'prefix', 'C-a')
            s_foreign = self._mk_session(srv, 'oms-foreign', repo='/repo/foreign')
            s_plain = self._mk_session(srv, 'plain')
            sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()

            run('install')
            self.assertEqual(srv.local_prefix(s_own), 'C-]')
            self.assertEqual(srv.prefix_marker(s_own), 'was-unset')
            self.assertEqual(srv.local_prefix(s_custom), 'C-a')
            self.assertEqual(srv.prefix_marker(s_custom), '')
            for sid in (s_foreign, s_plain):
                self.assertEqual(srv.local_prefix(sid), '')
                self.assertEqual(srv.prefix_marker(sid), '')
            self.assertEqual(srv.must('show-options', '-gv', 'prefix').strip(), 'C-b')

            # Sessions created later get it from the [77] scan and the [78] attach hook paths.
            s_scan = self._mk_session(srv, 'oms-scan', repo='/repo/scan', env_session='oms-scan')
            run('scan')
            self.assertEqual(srv.local_prefix(s_scan), 'C-]')
            s_hook = self._mk_session(srv, 'oms-hook', repo='/repo/hook', env_session='oms-hook')
            run('mouse', '--managed-hook=oh-my-env-oms-mouse-78', s_hook, sock_path)
            self.assertEqual(srv.local_prefix(s_hook), 'C-]')
            self.assertEqual(srv.local_mouse(s_hook), 'on')

            # User changes a bridged session before rollback: kept.
            srv.must('set-option', '-t', s_scan, 'prefix', 'C-x')

            run('uninstall-prefix')
            self.assertEqual(srv.local_prefix(s_own), '')
            self.assertEqual(srv.prefix_marker(s_own), '')
            self.assertEqual(srv.local_prefix(s_hook), '')
            self.assertEqual(srv.local_mouse(s_hook), 'on')
            self.assertEqual(srv.local_prefix(s_scan), 'C-x')
            self.assertEqual(srv.prefix_marker(s_scan), '')
            self.assertEqual(srv.local_prefix(s_custom), 'C-a')
            run('uninstall-prefix')

            # After rollback neither scan, the hook path nor re-install sets C-] again; mouse still does.
            s_after = self._mk_session(srv, 'oms-after', repo='/repo/after', env_session='oms-after')
            run('scan')
            run('mouse', '--managed-hook=oh-my-env-oms-mouse-78', s_after, sock_path)
            run('install')
            self.assertEqual(srv.local_prefix(s_after), '')
            self.assertEqual(srv.local_mouse(s_after), 'on')
        finally:
            srv.run('kill-server', use_conf=False)

    def test_same_index_foreign_hook_refused_in_conf_install_and_preserved_by_uninstall(self):
        self._require_tmux()
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-foreign-') as td:
            root = Path(td)
            home = root / 'home'
            bindir = home / '.local' / 'bin'
            bindir.mkdir(parents=True)
            (bindir / 'herdr-tmux-osc').symlink_to(SCRIPT)
            foreign_dir = root / 'foreign'
            foreign_dir.mkdir()
            foreign_helper = foreign_dir / 'herdr-tmux-osc'
            foreign_helper.write_text('#!/bin/sh\nexit 0\n')
            foreign_helper.chmod(0o755)
            spoof_backup = 'run-shell -b "/foreign/herdr-tmux-osc-backup mouse --managed-hook=oh-my-env-oms-mouse-78 ignored"'
            spoof_basename = f'run-shell -b "\\"{foreign_helper}\\" mouse --managed-hook=oh-my-env-oms-mouse-78 #{{q:session_id}} #{{q:socket_path}}"'
            env = self._clean_env(home)

            # 1. Config loading & source-file refuse both spoofed foreign [78] shapes and reload cleanly after install
            conf = root / 'combined.conf'
            conf.write_text(
                f"set-hook -g 'client-attached[78]' '{spoof_backup}'\n"
                + TMUX_CONF.read_text()
            )
            srv_conf = TmuxServer(f'herdr-m1-fconf-{os.getpid()}', conf, env)
            try:
                srv_conf.must('new-session', '-d', '-s', 's1', 'sleep 60')
                self.assertEqual(srv_conf.hook_val('client-attached[78]'), spoof_backup)
                self.assertIn('--managed-hook=oh-my-env-oms-mouse-78', srv_conf.hook_val('client-session-changed[78]'))

                r_src1 = srv_conf.run('source-file', str(TMUX_CONF), use_conf=False)
                self.assertNotEqual(r_src1.returncode, 0)
                self.assertIn('already set: client-attached[78]', r_src1.stdout + r_src1.stderr)
                self.assertEqual(srv_conf.hook_val('client-attached[78]'), spoof_backup)

                srv_conf.must('set-hook', '-g', 'client-attached[78]', spoof_basename)
                r_src2 = srv_conf.run('source-file', str(TMUX_CONF), use_conf=False)
                self.assertNotEqual(r_src2.returncode, 0)
                self.assertIn('already set: client-attached[78]', r_src2.stdout + r_src2.stderr)
                self.assertEqual(srv_conf.hook_val('client-attached[78]'), spoof_basename)

                srv_conf.must('set-hook', '-gu', 'client-attached[78]')
                sock_conf = srv_conf.must('display-message', '-p', '#{socket_path}').strip()
                r_inst_conf = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_conf, 'install'], capture_output=True, text=True, env=env)
                self.assertEqual(r_inst_conf.returncode, 0, r_inst_conf.stderr)
                r_src_ok = srv_conf.run('source-file', str(TMUX_CONF), use_conf=False)
                self.assertEqual(r_src_ok.returncode, 0, r_src_ok.stdout + r_src_ok.stderr)
            finally:
                srv_conf.run('kill-server', use_conf=False)

            # 2. Live install refuses foreign [78] (including backup-exec and foreign same-basename spoofs)
            srv_live = TmuxServer(f'herdr-m1-flive-{os.getpid()}', '/dev/null', env)
            try:
                s_live = self._mk_session(srv_live, 'oms-live', repo='/repo/live', env_session='oms-live')
                srv_live.must('set-hook', '-g', 'client-attached[78]', spoof_backup)
                srv_live.must('set-hook', '-g', 'client-session-changed[78]', spoof_basename)
                sock_path = srv_live.must('display-message', '-p', '#{socket_path}').strip()

                ri = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
                self.assertNotEqual(ri.returncode, 0)
                self.assertIn('refusing to overwrite foreign hook', ri.stderr)
                self.assertEqual(srv_live.hook_val('client-attached[78]'), spoof_backup)
                self.assertEqual(srv_live.hook_val('client-session-changed[78]'), spoof_basename)
                self.assertEqual(srv_live.local_mouse(s_live), '')
                self.assertIn('session-created[77]', srv_live.must('show-hooks', '-g'))

                # 3. Uninstall removes only positively owned [78] and preserves both spoofed foreign [78] slots
                srv_live.must('set-hook', '-gu', 'client-attached[78]')
                srv_live.must('set-hook', '-gu', 'client-session-changed[78]')
                ri_ok = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
                self.assertEqual(ri_ok.returncode, 0, ri_ok.stderr)
                self.assertEqual(srv_live.local_mouse(s_live), 'on')
                self.assertEqual(srv_live.bridge_marker(s_live), 'was-unset')

                srv_live.must('set-hook', '-g', 'client-attached[78]', spoof_basename)
                ru = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=env)
                self.assertEqual(ru.returncode, 0, ru.stderr)
                self.assertIn('preserving foreign hook client-attached[78]', ru.stderr)
                self.assertEqual(srv_live.hook_val('client-attached[78]'), spoof_basename)
                self.assertEqual(srv_live.hook_val('client-session-changed[78]'), '')
                self.assertEqual(srv_live.local_mouse(s_live), '')
                self.assertEqual(srv_live.bridge_marker(s_live), '')

                srv_live.must('set-hook', '-g', 'client-session-changed[78]', spoof_backup)
                ru_spoof = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=env)
                self.assertEqual(ru_spoof.returncode, 0, ru_spoof.stderr)
                self.assertIn('preserving foreign hook client-session-changed[78]', ru_spoof.stderr)
                self.assertEqual(srv_live.hook_val('client-attached[78]'), spoof_basename)
                self.assertEqual(srv_live.hook_val('client-session-changed[78]'), spoof_backup)
            finally:
                srv_live.run('kill-server', use_conf=False)

    def test_rollback_interleaving_explicit_off_preserved(self):
        self._require_tmux()
        real_tmux = shutil.which('tmux')
        self.assertIsNotNone(real_tmux)
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-rb-race-') as td:
            root = Path(td)
            env = self._clean_env(root)
            srv = TmuxServer(f'herdr-m1-rb-race-{os.getpid()}', '/dev/null', env)
            try:
                s_rb = self._mk_session(srv, 'oms-rb-race', repo='/repo/rb', env_session='oms-rb-race')
                s_c1 = self._mk_session(srv, 'oms-c1-keep', repo='/repo/c1', env_session='oms-c1-keep', mouse='on')
                sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()

                ri = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
                self.assertEqual(ri.returncode, 0, ri.stderr)
                self.assertEqual(srv.local_mouse(s_rb), 'on')
                self.assertEqual(srv.bridge_marker(s_rb), 'was-unset')
                self.assertEqual(srv.local_mouse(s_c1), 'on')
                self.assertEqual(srv.bridge_marker(s_c1), '')
                # Global lookalike bridge option must not cause C1 session rollback.
                srv.must('set-option', '-g', '@oms_panel_mouse_bridge', 'was-unset')

                wrap_dir = root / 'wrap-bin'
                wrap_dir.mkdir()
                marker = root / 'rb-raced.flag'
                wrapper = wrap_dir / 'tmux'
                wrapper.write_text(
                    f'#!{sys.executable}\n'
                    'import os, subprocess, sys\n'
                    f'real_tmux = {real_tmux!r}\n'
                    f'sock_path = {sock_path!r}\n'
                    f'sid = {s_rb!r}\n'
                    f'marker = {str(marker)!r}\n'
                    'args = sys.argv[1:]\n'
                    "if 'if-shell' in args and sid in args and not os.path.exists(marker):\n"
                    "    open(marker, 'w').close()\n"
                    "    subprocess.run([real_tmux, '-S', sock_path, 'set-option', '-t', sid, 'mouse', 'off'], check=True)\n"
                    'os.execv(real_tmux, [real_tmux, *args])\n'
                )
                wrapper.chmod(0o755)

                race_env = dict(env)
                race_env['PATH'] = f'{wrap_dir}:{env.get("PATH", "")}'
                ru = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=race_env)
                self.assertEqual(ru.returncode, 0, ru.stderr)
                self.assertTrue(marker.exists())
                self.assertEqual(srv.local_mouse(s_rb), 'off')
                self.assertEqual(srv.bridge_marker(s_rb), '')
                self.assertEqual(srv.local_mouse(s_c1), 'on')
            finally:
                srv.run('kill-server', use_conf=False)

    def test_install_and_uninstall_concurrent_foreign_hook_preserved(self):
        self._require_tmux()
        real_tmux = shutil.which('tmux')
        self.assertIsNotNone(real_tmux)
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-hook-race-') as td:
            root = Path(td)
            home = root / 'home'
            bindir = home / '.local' / 'bin'
            bindir.mkdir(parents=True)
            (bindir / 'herdr-tmux-osc').symlink_to(SCRIPT)
            env = self._clean_env(home)
            srv = TmuxServer(f'herdr-m1-hrace-{os.getpid()}', '/dev/null', env)
            try:
                srv.must('new-session', '-d', '-s', 's1', 'sleep 60')
                sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()

                # Fixture A: install skips mutation entirely when existing [78] equals desired hook_val.
                ri0 = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
                self.assertEqual(ri0.returncode, 0, ri0.stderr)

                wrap_a = root / 'wrap-a'
                wrap_a.mkdir()
                flag_a = root / 'norefresh-injected.flag'
                cmds_log = root / 'tmux-cmds-a.log'
                (wrap_a / 'tmux').write_text(
                    f'#!{sys.executable}\n'
                    'import os, subprocess, sys\n'
                    f'real_tmux = {real_tmux!r}\n'
                    f'sock_path = {sock_path!r}\n'
                    f'flag = {str(flag_a)!r}\n'
                    f'log = {str(cmds_log)!r}\n'
                    'args = sys.argv[1:]\n'
                    "with open(log, 'a') as f:\n"
                    "    f.write(repr(args) + '\\n')\n"
                    'res = subprocess.run([real_tmux, *args])\n'
                    "if 'show-options' in args and 'client-attached[78]' in args and not os.path.exists(flag):\n"
                    "    open(flag, 'w').close()\n"
                    "    subprocess.run([real_tmux, '-S', sock_path, 'set-hook', '-g', 'client-attached[78]', 'display-message concurrent-foreign-norefresh'], check=True)\n"
                    'sys.exit(res.returncode)\n'
                )
                (wrap_a / 'tmux').chmod(0o755)
                env_a = dict(env)
                env_a['PATH'] = f'{wrap_a}:{env.get("PATH", "")}'
                ri_a = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env_a)
                self.assertEqual(ri_a.returncode, 0, ri_a.stderr)
                self.assertTrue(flag_a.exists())
                self.assertEqual(srv.hook_val('client-attached[78]'), 'display-message concurrent-foreign-norefresh')
                for line in cmds_log.read_text().splitlines():
                    if any(op in line for op in ("'set-hook'", "'set-option'", "'if-shell'")):
                        self.assertNotIn('client-attached[78]', line)

                # Fixture B: install CAS update refuses concurrent foreign replacement and succeeds when unraced.
                escaped_script = str(SCRIPT).replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`')
                canon_cmd = f'"{escaped_script}" mouse --managed-hook=oh-my-env-oms-mouse-78 #{{q:session_id}} #{{q:socket_path}}'
                canon_hook = 'run-shell -b "' + canon_cmd.replace('\\', '\\\\').replace('"', '\\"') + '"'
                srv.must('set-hook', '-g', 'client-attached[78]', canon_hook)

                wrap_b = root / 'wrap-b'
                wrap_b.mkdir()
                flag_b = root / 'cas-raced.flag'
                (wrap_b / 'tmux').write_text(
                    f'#!{sys.executable}\n'
                    'import os, subprocess, sys\n'
                    f'real_tmux = {real_tmux!r}\n'
                    f'sock_path = {sock_path!r}\n'
                    f'flag = {str(flag_b)!r}\n'
                    'args = sys.argv[1:]\n'
                    "if 'if-shell' in args and any('client-attached[78]' in a for a in args) and not os.path.exists(flag):\n"
                    "    open(flag, 'w').close()\n"
                    "    subprocess.run([real_tmux, '-S', sock_path, 'set-hook', '-g', 'client-attached[78]', 'display-message concurrent-foreign-install'], check=True)\n"
                    'os.execv(real_tmux, [real_tmux, *args])\n'
                )
                (wrap_b / 'tmux').chmod(0o755)
                env_b = dict(env)
                env_b['PATH'] = f'{wrap_b}:{env.get("PATH", "")}'
                ri_b = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env_b)
                self.assertNotEqual(ri_b.returncode, 0)
                self.assertTrue(flag_b.exists())
                self.assertIn('concurrently modified hook client-attached[78]', ri_b.stderr)
                self.assertEqual(srv.hook_val('client-attached[78]'), 'display-message concurrent-foreign-install')

                # Un-raced CAS upgrade cleanly updates canonical SCRIPT hook -> ~/.local/bin hook.
                srv.must('set-hook', '-g', 'client-attached[78]', canon_hook)
                ri_ok = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'install'], capture_output=True, text=True, env=env)
                self.assertEqual(ri_ok.returncode, 0, ri_ok.stderr)
                self.assertIn(str(bindir / 'herdr-tmux-osc'), srv.hook_val('client-attached[78]'))

                # Fixture C: uninstall-mouse CAD delete preserves concurrent foreign replacement while removing owned slot.
                wrap_c = root / 'wrap-c'
                wrap_c.mkdir()
                flag_c = root / 'cad-raced.flag'
                (wrap_c / 'tmux').write_text(
                    f'#!{sys.executable}\n'
                    'import os, subprocess, sys\n'
                    f'real_tmux = {real_tmux!r}\n'
                    f'sock_path = {sock_path!r}\n'
                    f'flag = {str(flag_c)!r}\n'
                    'args = sys.argv[1:]\n'
                    "if 'if-shell' in args and any('client-attached[78]' in a for a in args) and not os.path.exists(flag):\n"
                    "    open(flag, 'w').close()\n"
                    "    subprocess.run([real_tmux, '-S', sock_path, 'set-hook', '-g', 'client-attached[78]', 'display-message concurrent-foreign-uninstall'], check=True)\n"
                    'os.execv(real_tmux, [real_tmux, *args])\n'
                )
                (wrap_c / 'tmux').chmod(0o755)
                env_c = dict(env)
                env_c['PATH'] = f'{wrap_c}:{env.get("PATH", "")}'
                ru_c = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'uninstall-mouse'], capture_output=True, text=True, env=env_c)
                self.assertEqual(ru_c.returncode, 0, ru_c.stderr)
                self.assertTrue(flag_c.exists())
                self.assertIn('preserving concurrently replaced foreign hook client-attached[78]', ru_c.stderr)
                self.assertEqual(srv.hook_val('client-attached[78]'), 'display-message concurrent-foreign-uninstall')
                self.assertEqual(srv.hook_val('client-session-changed[78]'), '')

                # Fixture D: real command failure on guarded uninstall if-shell surfaces non-zero.
                stub_dir = root / 'stub-cad-err'
                stub_dir.mkdir()
                (stub_dir / 'tmux').write_text(
                    f'#!{sys.executable}\n'
                    'import sys\n'
                    'args = sys.argv[1:]\n'
                    'if args[:2] == ["-S", "fake"]: args = args[2:]\n'
                    'cmd = args[0] if args else ""\n'
                    'if cmd == "list-sessions": sys.exit(0)\n'
                    'if cmd == "show-options" and "-gv" in args:\n'
                    f'    print({canon_hook!r})\n'
                    '    sys.exit(0)\n'
                    'if cmd == "if-shell":\n'
                    '    print("mock guarded cad failure", file=sys.stderr)\n'
                    '    sys.exit(1)\n'
                    'sys.exit(0)\n'
                )
                (stub_dir / 'tmux').chmod(0o755)
                env_d = self._clean_env(home)
                env_d['PATH'] = str(stub_dir)
                ru_err = subprocess.run([sys.executable, str(SCRIPT), '-S', 'fake', 'uninstall-mouse'], capture_output=True, text=True, env=env_d)
                self.assertNotEqual(ru_err.returncode, 0)
                self.assertIn('mock guarded cad failure', ru_err.stderr)
            finally:
                srv.run('kill-server', use_conf=False)

    def test_explicit_off_interleaving_race_preserved(self):
        self._require_tmux()
        real_tmux = shutil.which('tmux')
        self.assertIsNotNone(real_tmux)
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-race-') as td:
            root = Path(td)
            env = self._clean_env(root)
            srv = TmuxServer(f'herdr-m1-race-{os.getpid()}', '/dev/null', env)
            try:
                s_race = self._mk_session(srv, 'oms-race', repo='/repo/race', env_session='oms-race')
                sock_path = srv.must('display-message', '-p', '#{socket_path}').strip()

                wrap_dir = root / 'wrap-bin'
                wrap_dir.mkdir()
                marker = root / 'raced.flag'
                wrapper = wrap_dir / 'tmux'
                wrapper.write_text(
                    f'#!{sys.executable}\n'
                    'import os, subprocess, sys\n'
                    f'real_tmux = {real_tmux!r}\n'
                    f'sock_path = {sock_path!r}\n'
                    f'sid = {s_race!r}\n'
                    f'marker = {str(marker)!r}\n'
                    'args = sys.argv[1:]\n'
                    "if 'set-option' in args and '-o' in args and 'mouse' in args and 'on' in args and not os.path.exists(marker):\n"
                    "    open(marker, 'w').close()\n"
                    "    subprocess.run([real_tmux, '-S', sock_path, 'set-option', '-t', sid, 'mouse', 'off'], check=True)\n"
                    'os.execv(real_tmux, [real_tmux, *args])\n'
                )
                wrapper.chmod(0o755)

                race_env = dict(env)
                race_env['PATH'] = f'{wrap_dir}:{env.get("PATH", "")}'
                r = subprocess.run([sys.executable, str(SCRIPT), '-S', sock_path, 'mouse', s_race], capture_output=True, text=True, env=race_env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(marker.exists())
                self.assertEqual(srv.local_mouse(s_race), 'off')
                self.assertEqual(srv.bridge_marker(s_race), '')
            finally:
                srv.run('kill-server', use_conf=False)

    def test_failure_reporting_install_mouse_missing_tmux_inaccessible_and_sync(self):
        with tempfile.TemporaryDirectory(prefix='herdr-tmux-fail-') as td:
            root = Path(td)
            repo_root = Path(__file__).resolve().parent.parent

            # 1. Failing hook / set-option commands via stub tmux
            stub_dir = root / 'stub-bin'
            stub_dir.mkdir()
            stub_tmux = stub_dir / 'tmux'
            stub_tmux.write_text(
                f'#!{sys.executable}\n'
                'import sys\n'
                'args = sys.argv[1:]\n'
                'if args[:2] == ["-S", "fake"]: args = args[2:]\n'
                'cmd = args[0] if args else ""\n'
                'if cmd == "list-sessions": print("$0"); sys.exit(0)\n'
                'if cmd == "list-panes": sys.exit(0)\n'
                'if cmd == "display-message": print("$0\\toms-stub"); sys.exit(0)\n'
                'if cmd == "show-environment": print("OMS_PANEL_SESSION=oms-stub"); sys.exit(0)\n'
                'if cmd == "show-options":\n'
                '    if "@oms_panel_repo" in args: print("/repo/stub")\n'
                '    sys.exit(0)\n'
                'if cmd in ("set-hook", "set-option"):\n'
                '    print(f"mock {cmd} failure", file=sys.stderr)\n'
                '    sys.exit(1)\n'
                'sys.exit(0)\n'
            )
            stub_tmux.chmod(0o755)
            stub_env = self._clean_env(root)
            stub_env['PATH'] = str(stub_dir)

            r_inst = subprocess.run([sys.executable, str(SCRIPT), '-S', 'fake', 'install'], capture_output=True, text=True, env=stub_env)
            self.assertNotEqual(r_inst.returncode, 0)
            self.assertIn('mock', r_inst.stderr)

            r_mouse = subprocess.run([sys.executable, str(SCRIPT), '-S', 'fake', 'mouse', '$0'], capture_output=True, text=True, env=stub_env)
            self.assertNotEqual(r_mouse.returncode, 0)
            self.assertIn('mock set-option failure', r_mouse.stderr)

            r_bad_sid = subprocess.run([sys.executable, str(SCRIPT), '-S', 'fake', 'mouse', 'bad-id'], capture_output=True, text=True, env=stub_env)
            self.assertNotEqual(r_bad_sid.returncode, 0)
            self.assertIn('invalid session id', r_bad_sid.stderr)

            # 2. Missing tmux on PATH returns non-zero without traceback
            empty_bin = root / 'empty-bin'
            empty_bin.mkdir()
            no_tmux_env = self._clean_env(root)
            no_tmux_env['PATH'] = str(empty_bin)
            for args in (('install',), ('mouse', '$0')):
                r_missing = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=no_tmux_env)
                self.assertNotEqual(r_missing.returncode, 0)
                self.assertTrue(r_missing.stderr.strip())
                self.assertNotIn('Traceback', r_missing.stderr)

            # 3. sync_herdr_app surfaces install failures and treats no-server as no-op
            sync_home_fail = root / 'sync-fail'
            sync_home_fail.mkdir()
            r_sync_fail = subprocess.run(
                [
                    'bash', '-c',
                    f'SCRIPT_DIR={str(repo_root)!r}; LOG_FILE={str(root / "sync-fail.log")!r}; WARNINGS=0; ERRORS=0; '
                    'source "$SCRIPT_DIR/lib/common.sh"; source "$SCRIPT_DIR/lib/sync/agent-clis.sh"; '
                    'sync_herdr_app; printf "ERRORS=%d\\n" "$ERRORS"',
                ],
                capture_output=True, text=True, env=self._clean_env(sync_home_fail) | {'PATH': f'{stub_dir}:/usr/bin:/bin'},
            )
            self.assertEqual(r_sync_fail.returncode, 0, r_sync_fail.stderr)
            self.assertIn('ERRORS=1', r_sync_fail.stdout)
            sync_log = (root / 'sync-fail.log').read_text()
            self.assertIn('[FAIL] herdr-tmux-osc install', sync_log)
            self.assertIn('mock', sync_log)

            nosrv_dir = root / 'nosrv-bin'
            nosrv_dir.mkdir()
            nosrv_tmux = nosrv_dir / 'tmux'
            nosrv_tmux.write_text(
                '#!/bin/sh\n'
                'echo "no server running on /tmp/tmux-test/default" >&2\n'
                'exit 1\n'
            )
            nosrv_tmux.chmod(0o755)
            sync_home_ok = root / 'sync-ok'
            sync_home_ok.mkdir()
            r_sync_ok = subprocess.run(
                [
                    'bash', '-c',
                    f'SCRIPT_DIR={str(repo_root)!r}; LOG_FILE={str(root / "sync-ok.log")!r}; WARNINGS=0; ERRORS=0; '
                    'source "$SCRIPT_DIR/lib/common.sh"; source "$SCRIPT_DIR/lib/sync/agent-clis.sh"; '
                    'sync_herdr_app; printf "ERRORS=%d\\n" "$ERRORS"',
                ],
                capture_output=True, text=True, env=self._clean_env(sync_home_ok) | {'PATH': f'{nosrv_dir}:/usr/bin:/bin'},
            )
            self.assertEqual(r_sync_ok.returncode, 0, r_sync_ok.stderr)
            self.assertIn('ERRORS=0', r_sync_ok.stdout)

            # 4. Real tmux: missing socket is no-op across install/uninstall/targeted mouse; inaccessible socket fails visibly
            if shutil.which('tmux') is not None:
                env = self._clean_env(root)
                missing_sock = str(root / 'no-such-sock')
                self.assertEqual(subprocess.run([sys.executable, str(SCRIPT), '-S', missing_sock, 'install'], capture_output=True, text=True, env=env).returncode, 0)
                self.assertEqual(subprocess.run([sys.executable, str(SCRIPT), '-S', missing_sock, 'uninstall-mouse'], capture_output=True, text=True, env=env).returncode, 0)
                r_miss_targeted = subprocess.run([sys.executable, str(SCRIPT), '-S', missing_sock, 'mouse', '$0'], capture_output=True, text=True, env=env)
                self.assertEqual(r_miss_targeted.returncode, 0, r_miss_targeted.stderr)
                r_miss_hook = subprocess.run([sys.executable, str(SCRIPT), 'mouse', '--managed-hook=oh-my-env-oms-mouse-78', '$0', missing_sock], capture_output=True, text=True, env=env)
                self.assertEqual(r_miss_hook.returncode, 0, r_miss_hook.stderr)

                if os.geteuid() != 0:
                    perm_sock = str(root / 'perm-sock')
                    subprocess.run(['tmux', '-S', perm_sock, '-f', '/dev/null', 'new-session', '-d', '-s', 's1', 'sleep 60'], check=True, env=env)
                    try:
                        os.chmod(perm_sock, 0)
                        for args in (('install',), ('mouse', '$0')):
                            r_perm = subprocess.run([sys.executable, str(SCRIPT), '-S', perm_sock, *args], capture_output=True, text=True, env=env)
                            self.assertNotEqual(r_perm.returncode, 0)
                            self.assertIn('Permission denied', r_perm.stderr)
                    finally:
                        os.chmod(perm_sock, 0o600)
                        subprocess.run(['tmux', '-S', perm_sock, 'kill-server'], capture_output=True, env=env)


if __name__ == '__main__':
    unittest.main()
