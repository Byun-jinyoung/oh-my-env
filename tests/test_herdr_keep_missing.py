import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = Path(os.environ.get('HKM_BIN') or ROOT / 'runtimes' / 'herdr-app' / 'bin' / 'herdr-keep-missing')

# One program plays both `hc` and `herdr-app`: a JSON world file holds terminals, spaces, tabs and panes,
# every `do` call is logged, and the world can inject failures (`fail`: call prefix -> times) and
# side effects (`hooks`: after a call prefix, set a terminal field).
STUB = r"""#!/usr/bin/env python3
import json, os, sys
W = os.environ['HKM_WORLD']
w = json.load(open(W))
who, a = os.path.basename(sys.argv[0]), sys.argv[1:]


def save():
    json.dump(w, open(W, 'w'))


def spaces():
    return w['spaces']


def where(pane=None, term=None):
    for s in spaces():
        for tb in s['tabs']:
            for i, e in enumerate(tb['terminals']):
                if (pane and e['pane'] == pane) or (term and e['terminal'] == term):
                    return s, tb, i
    return None


def active():
    return next(s for s in spaces() if s.get('active'))


if who == 'hc':
    if a[:2] == ['ls', '--json']:
        n = w.get('hc_ls_n', 0)
        w['hc_ls_n'] = n + 1
        save()
        if w.get('hc_ls_fail_after') is not None and n >= w['hc_ls_fail_after']:
            sys.exit(1)
        print(json.dumps(list(w['terminals'].values())))
    elif a[0] == 'get':
        print(json.dumps({'labels': w['terminals'][a[1]].get('labels', {})}))
    elif a[0] == 'label':
        w['calls'].append('hc label ' + ' '.join(a[1:]))
        k, v = a[2].split('=', 1)
        w['terminals'][a[1]].setdefault('labels', {})[k] = v
        save()
    sys.exit(0)

if a[0] == 'status':
    print(json.dumps({'layout': w['layout'], 'errors': [], 'focused_pane': w.get('focused_pane')}))
elif a[0] == 'ls':
    print(json.dumps({'spaces': spaces()}))
elif a[0] == 'do':
    cmd, rest = a[1], a[2:]
    arg = json.loads(rest[0]) if rest and rest[0].startswith('{') else {}
    if rest[:1] == ['--terminal']:
        arg = {'terminal': rest[1]}
    key = {'space.select': arg.get('id'), 'terminal.park': arg.get('terminal'), 'terminal.keep': arg.get('terminal'),
           'pane.focus': arg.get('pane'), 'layout.switch': arg.get('name'), 'layout.show': arg.get('id'),
           'pane.swap': f"{arg.get('pane')} {arg.get('target')}"}[cmd]
    call = f'{cmd} {key}'
    w['calls'].append(call)
    for k, n in w.get('fail', {}).items():
        if call.startswith(k) and n:
            w['fail'][k] = n - 1
            save()
            print('injected failure')
            sys.exit(1)
    if w.get('noop', {}).get(call):
        w['noop'][call] -= 1
        save()
        sys.exit(0)
    if cmd == 'space.select':
        for s in spaces():
            s['active'] = s['id'] == arg['id']
    elif cmd == 'terminal.park':
        s, tb, i = where(term=arg['terminal'])
        del tb['terminals'][i]
    elif cmd == 'terminal.keep':
        t = arg['terminal']
        entry = {'terminal': t, 'pane': 'p-' + t}
        if arg.get('place') == 'right':
            s, tb, i = where(pane=w['focused_pane'])
            tb['terminals'].insert(i + 1, entry)
        else:
            active()['tabs'].append({'id': 'tb-' + t, 'name': w['terminals'][t].get('name') or t, 'terminals': [entry]})
    elif cmd == 'pane.focus':
        w['focused_pane'] = arg['pane']
    elif cmd == 'pane.swap':
        s1, t1, i1 = where(pane=arg['pane'])
        s2, t2, i2 = where(pane=arg['target'])
        t1['terminals'][i1], t2['terminals'][i2] = t2['terminals'][i2], t1['terminals'][i1]
    elif cmd == 'layout.switch':
        w['layout'] = arg['name']
    for h in w.get('hooks', []):
        if call.startswith(h['after']) and 'active' in h:
            for s in spaces():
                s['active'] = s['id'] == h['active']
        elif call.startswith(h['after']):
            w['terminals'][h['addr']][h['field']] = h['value']
    save()
"""


def term(addr, name=None, parent=None, agent='claude', **kw):
    return {'address': addr, 'name': name or addr, 'parent': parent, 'state': 'live', 'agent': agent, **kw}


def tab(tid, name, *panes):
    return {'id': tid, 'name': name, 'terminals': [{'terminal': t, 'pane': 'p-' + t} for t in panes]}


def space(sid, name, tabs, active=False):
    return {'id': sid, 'name': name, 'active': active, 'tabs': tabs}


class KeepMissing(unittest.TestCase):
    def run_tool(self, world, *args, fail=None, hooks=None, **extra):
        world = {'layout': 'my-layout', 'focused_pane': None, 'calls': [], 'fail': fail or {}, 'hooks': hooks or [], **extra, **world}
        world['terminals'] = {t['address']: t for t in world['terminals']}
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'bin').mkdir()
            for name in ('hc', 'herdr-app'):
                p = d / 'bin' / name
                p.write_text(STUB)
                p.chmod(p.stat().st_mode | stat.S_IXUSR)
            (d / 'world.json').write_text(json.dumps(world))
            env = {'PATH': f'{d / "bin"}:{os.environ.get("PATH", "")}', 'HKM_WORLD': str(d / 'world.json'), 'HKM_SLEEP': '0', 'HOME': str(d)}
            res = subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)
            after = json.loads((d / 'world.json').read_text())
        self.assertNotIn('Traceback', res.stderr + res.stdout)
        return res, after

    @staticmethod
    def panes(world):
        return {e['terminal']: (s['id'], tb['name']) for s in world['spaces'] for tb in s['tabs'] for e in tb['terminals']}

    @staticmethod
    def do_calls(world):
        return [c for c in world['calls'] if not c.startswith('hc ')]

    @staticmethod
    def selects(world):
        return [c.split()[1] for c in world['calls'] if c.startswith('space.select')]

    def two_mains(self, same_space=False):
        s2 = 's1' if same_space else 's2'
        t = [term('m1', 'main-1'), term('c1', 'kid-1', 'm1'), term('m2', 'main-2'), term('c2', 'kid-2', 'm2')]
        sp = [space('s1', 'S1', [tab('tb1', 'main-1', 'm1')] + ([tab('tb2', 'main-2', 'm2')] if same_space else []), active=True)]
        if not same_space:
            sp.append(space('s2', 'S2', [tab('tb2', 'main-2', 'm2')]))
        return {'terminals': t, 'spaces': sp}, s2

    def test_every_main_group_is_handled_in_its_own_space(self):
        world, _ = self.two_mains()
        res, after = self.run_tool(world, '--apply')
        self.assertEqual(res.returncode, 0, res.stdout)
        p = self.panes(after)
        self.assertEqual(p['c1'][0], 's1')
        self.assertEqual(p['c2'][0], 's2')
        self.assertIn('[main m1]', res.stdout)
        self.assertIn('[main m2]', res.stdout)
        self.assertEqual(set(self.selects(after)), {'s1', 's2'}, 'only group spaces and the start space are selected')
        self.assertTrue(next(s for s in after['spaces'] if s['active'])['id'] == 's1', 'start space restored')

    def test_two_mains_in_one_space(self):
        world, _ = self.two_mains(same_space=True)
        res, after = self.run_tool(world, '--apply')
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual({self.panes(after)[c][0] for c in ('c1', 'c2')}, {'s1'})
        self.assertEqual(set(self.selects(after)), {'s1'})

    def test_main_filter_selects_groups_and_rejects_a_non_main(self):
        world, _ = self.two_mains()
        res, after = self.run_tool(world, '--apply', '--main', 'm2')
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertIn('c2', self.panes(after))
        self.assertNotIn('c1', self.panes(after), 'the other Main group is untouched')
        world, _ = self.two_mains()
        res, after = self.run_tool(world, '--apply', '--main', 'c1')
        self.assertEqual(res.returncode, 2)
        self.assertEqual(self.do_calls(after), [], 'nothing changes on a usage error')

    def test_unknown_flag_and_ambiguous_names_exit_2_before_any_change(self):
        res, after = self.run_tool(self.two_mains()[0], '--apply', '--bogus')
        self.assertEqual(res.returncode, 2)
        world = {'terminals': [term('lcdd-master/t1', 'main'), term('lcdd-local/t1', 'main'),
                               term('lcdd-master/t5', 'worker', 't1'), term('lcdd-local/t5', 'worker', 't1')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'a', 'lcdd-master/t1')], True),
                            space('lcdd-local/s1', 'L', [tab('tb2', 'b', 'lcdd-local/t1')])]}
        res, after = self.run_tool(world, '--apply', '--only', 'worker')
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertEqual(self.do_calls(after), [])
        res, after = self.run_tool(world, '--apply', '--only', 'lcdd-master/t5')
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertIn('lcdd-master/t5', self.panes(after))
        self.assertNotIn('lcdd-local/t5', self.panes(after), 'short parent t1 resolves on the child machine only')

    def test_a_failing_group_does_not_touch_the_other(self):
        world, _ = self.two_mains()
        res, after = self.run_tool(world, '--apply', fail={'terminal.keep c1': 99})
        self.assertEqual(res.returncode, 1)
        self.assertIn('c2', self.panes(after))
        self.assertNotIn('c1', self.panes(after))
        self.assertIn('FAIL c1', res.stdout)

    def test_park_then_keep_failure_prints_recover_and_a_rerun_repairs(self):
        world = {'terminals': [term('m1'), term('c1', 'kid', 'm1')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1', 'c1')], True)]}
        res, after = self.run_tool(world, '--apply', fail={'terminal.keep c1': 99})
        self.assertEqual(res.returncode, 1)
        self.assertIn('RECOVER: herdr-keep-missing --main m1 --only c1 --apply', res.stdout)
        self.assertNotIn('c1', self.panes(after))
        after['fail'] = {}
        after['terminals'] = list(after['terminals'].values())
        res2, after2 = self.run_tool({k: after[k] for k in ('terminals', 'spaces')}, '--apply')
        self.assertEqual(res2.returncode, 0, res2.stdout)
        self.assertEqual(self.panes(after2)['c1'], ('s1', 'kid'))

    def test_other_space_pane_is_protected_before_park_for_move_and_panel(self):
        for name, agent in (('kid', 'claude'), ('oms-panel-x', 'oms')):
            world = {'terminals': [term('m1'), term('c1', name, 'm1', agent)],
                     'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1')], True), space('s2', 'S2', [tab('tb2', 'other', 'c1')])]}
            res, after = self.run_tool(world, '--apply')
            self.assertEqual(res.returncode, 0, res.stdout)
            self.assertIn('XSKIP', res.stdout)
            self.assertEqual([c for c in after['calls'] if c.startswith(('terminal.park', 'terminal.keep'))], [])
            self.assertEqual(self.panes(after)['c1'][0], 's2', 'the pane stays where it was')
            res, after = self.run_tool(world, '--apply', '--move-across-spaces')
            self.assertEqual(res.returncode, 0, res.stdout)
            self.assertIn('terminal.park c1', after['calls'])
            self.assertEqual(self.panes(after)['c1'][0], 's1')

    def test_panel_goes_left_of_its_parent_and_a_failed_swap_claims_nothing(self):
        world = {'terminals': [term('m1'), term('c1', 'oms-panel-1', 'm1', 'oms')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1')], True)], 'focused_pane': 'p-m1'}
        res, after = self.run_tool(world, '--apply')
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual([e['terminal'] for e in after['spaces'][0]['tabs'][0]['terminals']], ['c1', 'm1'])
        res, after = self.run_tool(world, '--apply', fail={'pane.swap': 99})
        self.assertEqual(res.returncode, 1)
        self.assertIn('UNKNOWN', res.stdout)
        self.assertNotIn('left of', res.stdout.lower())

    def test_a_failed_focus_stops_that_terminal_before_keep(self):
        world = {'terminals': [term('m1'), term('c1', 'oms-panel-1', 'm1', 'oms')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1')], True)], 'focused_pane': 'p-m1'}
        res, after = self.run_tool(world, '--apply', fail={'pane.focus p-m1': 99})
        self.assertEqual(res.returncode, 1)
        self.assertEqual([c for c in after['calls'] if c.startswith('terminal.keep')], [])

    def test_adopt_is_off_by_default_and_refused_when_the_space_has_several_mains(self):
        one = {'terminals': [term('m1'), term('c1', 'kid', 'm1'), term('peer', 'hand-made')],
               'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1'), tab('tb2', 'kid', 'c1'), tab('tb3', 'peer', 'peer')], True)]}
        res, after = self.run_tool(one, '--apply')
        self.assertEqual([c for c in after['calls'] if c.startswith('hc label')], [])
        res, after = self.run_tool(one, '--apply', '--adopt')
        self.assertEqual([c for c in after['calls'] if c.startswith('hc label')], [], '--adopt alone names no target')
        res, after = self.run_tool(one, '--apply', '--adopt', '--only', 'peer')
        self.assertIn('hc label peer herdr.parent=m1', after['calls'])
        other_root = {'terminals': one['terminals'] + [term('m2', 'idle-root')],
                      'spaces': [space('s1', 'S1', one['spaces'][0]['tabs'] + [tab('tb9', 'idle-root', 'm2')], True)]}
        res, after = self.run_tool(other_root, '--apply', '--adopt', '--only', 'peer')
        self.assertEqual([c for c in after['calls'] if c.startswith('hc label')], ['hc label peer herdr.parent=m1'], 'another root is never labelled')
        two = {'terminals': [term('m1'), term('c1', 'kid', 'm1'), term('m2'), term('c2', 'kid2', 'm2'), term('peer', 'hand-made')],
               'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1'), tab('tb4', 'main2', 'm2'), tab('tb2', 'kid', 'c1'),
                                              tab('tb5', 'kid2', 'c2'), tab('tb3', 'peer', 'peer')], True)]}
        for extra in ((), ('--main', 'm1')):
            res, after = self.run_tool(two, '--apply', '--adopt', '--only', 'peer', *extra)
            self.assertEqual([c for c in after['calls'] if c.startswith('hc label')], [], extra)
            self.assertIn('REFUSE adopt', res.stdout)

    def test_layout_is_never_switched_unless_asked(self):
        world, _ = self.two_mains()
        res, after = self.run_tool(world, '--apply', layout='main')
        self.assertEqual([c for c in after['calls'] if c.startswith('layout.')], [])
        res, after = self.run_tool(world, '--apply', '--switch-layout', layout='main')
        self.assertIn('layout.switch my-layout', after['calls'])
        self.assertIn('layout.show sidebar', after['calls'])

    def test_second_run_changes_nothing(self):
        world, _ = self.two_mains()
        res, after = self.run_tool(world, '--apply')
        res2, after2 = self.run_tool({k: after[k] for k in ('terminals', 'spaces')} | {'terminals': list(after['terminals'].values())}, '--apply')
        self.assertEqual(self.do_calls(after2), [])
        self.assertIn('nothing to do', res2.stdout)

    def test_a_parent_changed_after_planning_is_skipped_without_park(self):
        world = {'terminals': [term('m1'), term('m9'), term('c1', 'kid', 'm1')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1', 'c1')], True)]}
        hooks = [{'after': 'space.select s1', 'addr': 'c1', 'field': 'parent', 'value': 'm9'}]
        res, after = self.run_tool(world, '--apply', hooks=hooks)
        self.assertEqual([c for c in after['calls'] if c.startswith(('terminal.park', 'terminal.keep'))], [])
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_restore_failure_and_hc_failure_end_with_exit_1_and_no_stack_trace(self):
        world = {'terminals': [term('m1'), term('c1', 'kid', 'm1')],
                 'spaces': [space('s0', 'S0', [tab('tb0', 'idle', 'x')], True), space('s1', 'S1', [tab('tb1', 'main', 'm1')])]}
        world['terminals'].append(term('x', 'idle-term'))
        res, after = self.run_tool(world, '--apply', fail={'space.select s0': 99})
        self.assertEqual(res.returncode, 1)
        self.assertIn('FAIL restore', res.stdout)
        res, after = self.run_tool(world, '--apply', hc_ls_fail_after=1)
        self.assertEqual(res.returncode, 1)
        self.assertEqual([c for c in after['calls'] if c.startswith(('terminal.park', 'terminal.keep'))], [])

    def test_post_park_failures_stay_inside_the_recovery_boundary(self):
        world = {'terminals': [term('m1'), term('m2'), term('c1', 'kid', 'm1')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1', 'c1')], True), space('s2', 'S2', [tab('tb2', 'main2', 'm2')])]}
        res, after = self.run_tool(world, '--apply', hc_ls_fail_after=4)
        self.assertEqual(res.returncode, 1)
        self.assertIn('terminal.park c1', after['calls'])
        self.assertIn('RECOVER: herdr-keep-missing --main m1 --only c1 --apply', res.stdout)
        hooks = [{'after': 'terminal.park c1', 'addr': 'c1', 'field': 'parent', 'value': 'm2'}]
        res, after = self.run_tool(world, '--apply', hooks=hooks)
        self.assertEqual(res.returncode, 1)
        self.assertEqual([c for c in after['calls'] if c.startswith('terminal.keep')], [], 'no keep once the parent changed')
        self.assertIn('RECOVER', res.stdout)

    def test_a_single_failed_keep_is_retried_once_without_duplicates(self):
        world = {'terminals': [term('m1'), term('c1', 'kid', 'm1')], 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1')], True)]}
        res, after = self.run_tool(world, '--apply', fail={'terminal.keep c1': 1})
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(len([c for c in after['calls'] if c.startswith('terminal.keep')]), 2)
        self.assertEqual(list(self.panes(after)).count('c1'), 1)

    def test_abbreviated_and_conflicting_flags_are_usage_errors(self):
        world, _ = self.two_mains()
        for args in (('--ap',), ('--apply', '--adopt', '--no-adopt')):
            res, after = self.run_tool(world, *args)
            self.assertEqual(res.returncode, 2, args)
            self.assertEqual(self.do_calls(after), [], args)

    def test_nothing_is_kept_after_focus_or_active_space_changes_and_unconfirmed_park_gets_recover(self):
        world = {'terminals': [term('m1'), term('m2'), term('c1', 'oms-panel-1', 'm1', 'oms')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1'), tab('tb2', 'panel', 'c1')], True), space('s2', 'S2', [tab('tb3', 'other', 'm2')])],
                 'focused_pane': 'p-m1'}
        hooks = [{'after': 'pane.focus p-m1', 'addr': 'c1', 'field': 'parent', 'value': 'm2'}]
        res, after = self.run_tool(world, '--apply', hooks=hooks)
        self.assertEqual(res.returncode, 1)
        self.assertEqual([c for c in after['calls'] if c.startswith('terminal.keep')], [], 'parent changed during the focus pause')
        self.assertIn('RECOVER', res.stdout)
        plain = {'terminals': [term('m1'), term('c1', 'kid', 'm1')],
                 'spaces': [space('s1', 'S1', [tab('tb1', 'main', 'm1', 'c1')], True), space('s2', 'S2', [tab('tb2', 'other', 'm1x')])]}
        plain['terminals'].append(term('m1x'))
        res, after = self.run_tool(plain, '--apply', hooks=[{'after': 'terminal.park c1', 'active': 's2'}])
        self.assertEqual(res.returncode, 1)
        self.assertEqual([c for c in after['calls'] if c.startswith('terminal.keep')], [], 'active space changed after park')
        self.assertIn('RECOVER', res.stdout)
        res, after = self.run_tool(plain, '--apply', noop={'terminal.park c1': 99})
        self.assertEqual(res.returncode, 1)
        self.assertIn('RECOVER: herdr-keep-missing --main m1 --only c1 --apply', res.stdout, 'park position unconfirmed')


if __name__ == '__main__':
    unittest.main()
