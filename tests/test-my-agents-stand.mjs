#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const standPath = path.join(root, 'runtimes/herdr-app/mods/my-agents/stand.js');
const standSrc = fs.readFileSync(standPath, 'utf8');
const {
  resolveStandLabel,
  collectStandWarnings,
  MISSING_STAND_GRACE_MS,
  resolveStands,
  resolveStandSpace,
  agentClickAction,
  buildAgentOrder,
  groupAgents,
} = await import(
  `data:text/javascript;base64,${Buffer.from(standSrc).toString('base64')}`
);

function runTests() {
  const liveAgent = (address, extra = {}) => ({
    address,
    name: extra.name ?? null,
    parent: extra.parent ?? null,
    state: extra.state ?? 'live',
    program: extra.program ?? { shell: false, agent: true },
  });

  // 1. Legacy unprefixed address keeps exact-address semantics (and does NOT match by name).
  {
    const all = [
      liveAgent('lcdd-local/t135', { program: { shell: true, agent: false } }),
      liveAgent('lcdd-local/t13w', { name: 'agy-app' }),
      liveAgent('lcdd-local/t14a', { name: 't13w-named' }),
    ];
    const byAddr = new Map(all.map((t) => [t.address, t]));
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 't13w', all, byAddr), {
      target: 'lcdd-local/t13w',
      diagnostic: null,
    });
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 'lcdd-local/t13w', all, byAddr), {
      target: 'lcdd-local/t13w',
      diagnostic: null,
    });
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 't13w-named', all, byAddr), {
      target: null,
      diagnostic: null,
    });
  }

  // 2. name:agy-app tracks address churn on the labelled parent's machine and ignores other machines.
  {
    const beforeChurn = [
      liveAgent('lcdd-local/t135', { program: { shell: true, agent: false } }),
      liveAgent('t7b', { name: 'agy-app' }),
      liveAgent('lcdd-local/t13w', { name: 'agy-app' }),
    ];
    let byAddr = new Map(beforeChurn.map((t) => [t.address, t]));
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 'name:agy-app', beforeChurn, byAddr), {
      target: 'lcdd-local/t13w',
      diagnostic: null,
    });
    // Local parent with name:agy-app matches local t7b, ignoring lcdd-local/t13w.
    assert.deepEqual(resolveStandLabel('t5', 'name:agy-app', beforeChurn, byAddr), {
      target: 't7b',
      diagnostic: null,
    });

    const afterChurn = [
      liveAgent('lcdd-local/t135', { program: { shell: true, agent: false } }),
      liveAgent('t7b', { name: 'agy-app' }),
      liveAgent('lcdd-local/t14a', { name: 'agy-app' }),
    ];
    byAddr = new Map(afterChurn.map((t) => [t.address, t]));
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 'name:agy-app', afterChurn, byAddr), {
      target: 'lcdd-local/t14a',
      diagnostic: null,
    });
  }

  // 3. Ignores ended shells, non-live records, and non-root (parent != null) terminals.
  {
    const all = [
      liveAgent('lcdd-local/t135', { program: { shell: true, agent: false } }),
      liveAgent('lcdd-local/t10', { name: 'agy-app', state: 'exited' }),
      liveAgent('lcdd-local/t11', { name: 'agy-app', program: { shell: true, agent: false } }),
      liveAgent('lcdd-local/t12', { name: 'agy-app', program: { shell: false, agent: false } }),
      liveAgent('lcdd-local/t13', { name: 'agy-app', parent: 'lcdd-local/t99' }),
    ];
    const byAddr = new Map(all.map((t) => [t.address, t]));
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 'name:agy-app', all, byAddr), {
      target: null,
      diagnostic: {
        parent: 'lcdd-local/t135',
        label: 'name:agy-app',
        reason: 'missing',
        candidates: [],
      },
    });
  }

  // 4. Fail-closed on >1 matches (ambiguous) and empty name: (invalid).
  {
    const all = [
      liveAgent('lcdd-local/t135', { program: { shell: true, agent: false } }),
      liveAgent('lcdd-local/t14b', { name: 'agy-app' }),
      liveAgent('lcdd-local/t14a', { name: 'agy-app' }),
    ];
    const byAddr = new Map(all.map((t) => [t.address, t]));
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 'name:agy-app', all, byAddr), {
      target: null,
      diagnostic: {
        parent: 'lcdd-local/t135',
        label: 'name:agy-app',
        reason: 'ambiguous',
        candidates: ['lcdd-local/t14a', 'lcdd-local/t14b'],
      },
    });
    assert.deepEqual(resolveStandLabel('lcdd-local/t135', 'name:', all, byAddr), {
      target: null,
      diagnostic: {
        parent: 'lcdd-local/t135',
        label: 'name:',
        reason: 'invalid',
        candidates: [],
      },
    });
  }

  // 5. Deduplicated warnings: ambiguous fires immediately once; missing waits >= graceMs; both reset on resolve.
  {
    const state = { warned: new Map(), missingSince: new Map() };
    const amb = {
      parent: 'lcdd-local/t135',
      label: 'name:agy-app',
      reason: 'ambiguous',
      candidates: ['lcdd-local/t14a', 'lcdd-local/t14b'],
    };
    const w1 = collectStandWarnings([amb], 1000, state);
    assert.equal(w1.length, 1);
    assert.equal(w1[0].title, 'Ambiguous herdr.stand');
    assert.equal(collectStandWarnings([amb], 2000, state).length, 0);

    // Different candidate set re-warns once.
    const amb2 = { ...amb, candidates: ['lcdd-local/t14a', 'lcdd-local/t14c'] };
    assert.equal(collectStandWarnings([amb2], 3000, state).length, 1);

    // Resolving clears warned state so a later recurrence warns again.
    assert.equal(collectStandWarnings([], 4000, state).length, 0);
    assert.equal(collectStandWarnings([amb], 5000, state).length, 1);

    // Malformed empty `name:` warns immediately once, deduplicates, clears on resolution, and re-warns on recurrence.
    const inv = { parent: 'lcdd-local/t135', label: 'name:', reason: 'invalid', candidates: [] };
    const wInv = collectStandWarnings([inv], 5200, state);
    assert.equal(wInv.length, 1);
    assert.equal(wInv[0].title, 'Invalid herdr.stand');
    assert.equal(collectStandWarnings([inv], 5400, state).length, 0);
    assert.equal(collectStandWarnings([], 5600, state).length, 0);
    assert.equal(collectStandWarnings([inv], 5800, state).length, 1);

    // Missing stand-in respects grace period.
    const miss = { parent: 'lcdd-local/t135', label: 'name:agy-app', reason: 'missing', candidates: [] };
    assert.equal(collectStandWarnings([], 6000, state).length, 0);
    assert.equal(collectStandWarnings([miss], 10000, state).length, 0);
    assert.equal(collectStandWarnings([miss], 10000 + MISSING_STAND_GRACE_MS - 1, state).length, 0);
    const wMiss = collectStandWarnings([miss], 10000 + MISSING_STAND_GRACE_MS, state);
    assert.equal(wMiss.length, 1);
    assert.equal(wMiss[0].title, 'Missing herdr.stand');
    assert.equal(collectStandWarnings([miss], 10000 + MISSING_STAND_GRACE_MS + 5000, state).length, 0);
    // Resolution clears missing timer + dedupe key.
    assert.equal(collectStandWarnings([], 50000, state).length, 0);
    assert.equal(collectStandWarnings([miss], 51000, state).length, 0);
  }

  // 6. H4: pane-less remote stand-in synthesizes 1 virtual root, nests children, peeks on click, skips setAgentOrder.
  {
    const mkTerm = (address, extra = {}) => ({
      address,
      name: extra.name ?? null,
      parent: extra.parent ?? null,
      state: extra.state ?? 'live',
      status: extra.status ?? 'idle',
      program: extra.program ?? { shell: false, agent: true, name: 'Codex' },
      labels: extra.labels ?? {},
      turn: extra.turn ?? 1,
      title: extra.title ?? '',
      report: extra.report ?? null,
    });
    const mkAgent = (address, space, space_name, pane, tab, extra = {}) => ({
      address,
      pane,
      space,
      space_name,
      tab,
      tab_index: 1,
      tab_name: extra.tab_name ?? address,
      status: extra.status ?? 'idle',
      app: extra.app ?? 'codex',
      program: extra.program ?? { shell: false, agent: true, name: 'Codex' },
      title: '',
      pane_name: null,
      seq: extra.seq ?? 1,
      pinned: Boolean(extra.pinned),
      focused: false,
    });
    const all = [
      mkTerm('t1', { name: 'mac-main' }),
      mkTerm('lcdd-local/t135', {
        name: 'mrr-main-ide',
        program: { shell: true, agent: false, name: 'bash' },
        labels: { 'herdr.stand': 'name:agy-app' },
      }),
      mkTerm('lcdd-local/t14a', {
        name: 'agy-app',
        status: 'working',
        turn: 7,
        program: { shell: false, agent: true, name: 'Antigravity' },
        report: { app: 'antigravity' },
      }),
      mkTerm('lcdd-local/t13g', { name: 'mrr-sub-1', parent: 'lcdd-local/t135', status: 'working' }),
      mkTerm('lcdd-local/t13h', { name: 'mrr-sub-2', parent: 'lcdd-local/t135', status: 'idle' }),
      mkTerm('lcdd-local/t13x', { name: 'mrr-peer-other', status: 'idle' }),
    ];
    const byAddr = new Map(all.map((t) => [t.address, t]));
    const spaces = [
      { id: 'sp-mac', name: 'Mac_Vault', tabs: [{ id: 'tb-mac' }] },
      { id: 'lcdd-local/sp-mrr', name: 'Boltz-MRR', tabs: [{ id: 'tb-old' }, { id: 'tb-g' }, { id: 'tb-h' }, { id: 'tb-x' }] },
    ];
    const panes = [
      { pane: 'pn-1', terminal: 't1', tab: 'tb-mac' },
      { pane: 'pn-old', terminal: 'lcdd-local/t135', tab: 'tb-old' },
      { pane: 'pn-g', terminal: 'lcdd-local/t13g', tab: 'tb-g' },
      { pane: 'pn-h', terminal: 'lcdd-local/t13h', tab: 'tb-h' },
      { pane: 'pn-x', terminal: 'lcdd-local/t13x', tab: 'tb-x' },
    ];
    const baseList = [
      mkAgent('t1', 'sp-mac', 'Mac_Vault', 'pn-1', 'tb-mac'),
      mkAgent('lcdd-local/t13g', 'lcdd-local/sp-mrr', 'Boltz-MRR', 'pn-g', 'tb-g', { status: 'working' }),
      mkAgent('lcdd-local/t13h', 'lcdd-local/sp-mrr', 'Boltz-MRR', 'pn-h', 'tb-h'),
      mkAgent('lcdd-local/t13x', 'lcdd-local/sp-mrr', 'Boltz-MRR', 'pn-x', 'tb-x'),
    ];
    const res = resolveStands({ list: baseList, all, byAddr, panes, spaces, focusedTerminal: 'lcdd-local/t14a' });
    assert.equal(res.stand.get('lcdd-local/t135'), 'lcdd-local/t14a');
    assert.equal(res.listed.get('lcdd-local/t14a'), 'working');
    assert.equal(res.paneBacked.has('lcdd-local/t14a'), false);
    assert.equal(res.paneBacked.has('lcdd-local/t13g'), true);
    const vRows = res.list.filter((a) => a.address === 'lcdd-local/t14a');
    assert.equal(vRows.length, 1);
    assert.deepEqual(
      {
        pane: vRows[0].pane,
        tab: vRows[0].tab,
        space: vRows[0].space,
        space_name: vRows[0].space_name,
        title: vRows[0].title,
        status: vRows[0].status,
        focused: vRows[0].focused,
        virtual: vRows[0].virtual,
      },
      {
        pane: null,
        tab: null,
        space: 'lcdd-local/sp-mrr',
        space_name: 'Boltz-MRR',
        title: 'agy-app',
        status: 'working',
        focused: true,
        virtual: true,
      },
    );
    // Nesting filter keeps virtual root + un-nested peers; excludes children from top-level.
    const top = res.list.filter((a) => {
      const pAddr = res.stand.get(byAddr.get(a.address)?.parent) ?? byAddr.get(a.address)?.parent;
      const pTerm = byAddr.get(pAddr);
      const isNested = pTerm?.state === 'live' && res.listed.has(pTerm.address);
      return !isNested && !res.stand.has(a.address);
    });
    assert.deepEqual(top.map((a) => a.address), ['t1', 'lcdd-local/t14a', 'lcdd-local/t13x']);
    // Click action: virtual root -> terminal.peek; pane-backed -> pane.focus.
    assert.deepEqual(agentClickAction(vRows[0], res.paneBacked), {
      command: 'terminal.peek',
      args: { terminal: 'lcdd-local/t14a' },
    });
    assert.deepEqual(agentClickAction(baseList[1], res.paneBacked), {
      command: 'pane.focus',
      args: { pane: 'pn-g' },
    });
    // Agent navigation order skips pane-less virtual root while keeping pane-backed descendants.
    const treeOf = (addr) =>
      all.filter((k) => (res.stand.get(k.parent) ?? k.parent) === addr).map((t) => ({ t }));
    assert.deepEqual(buildAgentOrder(top, res.paneBacked, treeOf), [
      't1',
      'lcdd-local/t13g',
      'lcdd-local/t13h',
      'lcdd-local/t13x',
    ]);
    // Grouped mode never splits Boltz-MRR into duplicate headers even if list order wasn't contiguous.
    const nonContiguous = [top[1], top[0], top[2]];
    const grouped = groupAgents(nonContiguous, {
      byPriority: false,
      rankOf: () => 1,
      sectionLabels: {},
      sectionStatus: {},
      idleRank: 1,
    });
    assert.deepEqual(
      grouped.map((g) => ({ id: g.id, members: g.members.map((m) => m.address) })),
      [
        { id: 'sp-lcdd-local/sp-mrr', members: ['lcdd-local/t14a', 'lcdd-local/t13x'] },
        { id: 'sp-sp-mac', members: ['t1'] },
      ],
    );

    // Explicit child-pane fallback when parent lcdd-local/t135 has no pane, and dedup across two parents.
    const allTwoParents = [
      ...all,
      mkTerm('lcdd-local/t136', {
        name: 'mrr-main-2',
        program: { shell: true, agent: false, name: 'bash' },
        labels: { 'herdr.stand': 'name:agy-app' },
      }),
      mkTerm('lcdd-local/t13k', { parent: 'lcdd-local/t136', status: 'idle' }),
    ];
    const byAddr2 = new Map(allTwoParents.map((t) => [t.address, t]));
    const panesNoParent = panes.filter((p) => p.terminal !== 'lcdd-local/t135');
    const resFallback = resolveStands({ list: baseList, all: allTwoParents, byAddr: byAddr2, panes: panesNoParent, spaces });
    assert.equal(resFallback.list.filter((a) => a.address === 'lcdd-local/t14a').length, 1);
    assert.equal(resFallback.list.find((a) => a.address === 'lcdd-local/t14a').space, 'lcdd-local/sp-mrr');

    // Pane-backed stand-in (already in agents()) does NOT synthesize a virtual row and uses pane.focus.
    const keptList = [
      ...baseList,
      mkAgent('lcdd-local/t14a', 'lcdd-local/sp-mrr', 'Boltz-MRR', 'pn-stand', 'tb-stand', { status: 'working' }),
    ];
    const resKept = resolveStands({ list: keptList, all, byAddr, panes, spaces });
    assert.equal(resKept.list.filter((a) => a.address === 'lcdd-local/t14a').length, 1);
    assert.equal(resKept.paneBacked.has('lcdd-local/t14a'), true);
    assert.deepEqual(
      agentClickAction(resKept.list.find((a) => a.address === 'lcdd-local/t14a'), resKept.paneBacked),
      { command: 'pane.focus', args: { pane: 'pn-stand' } },
    );

    // Ambiguous >1 matches fail closed with zero virtual row synthesized.
    const allAmb = [...all, mkTerm('lcdd-local/t14b', { name: 'agy-app', status: 'working' })];
    const byAddrAmb = new Map(allAmb.map((t) => [t.address, t]));
    const resAmb = resolveStands({ list: baseList, all: allAmb, byAddr: byAddrAmb, panes, spaces });
    assert.equal(resAmb.stand.has('lcdd-local/t135'), false);
    assert.equal(resAmb.list.some((a) => a.address === 'lcdd-local/t14a' || a.address === 'lcdd-local/t14b'), false);
    assert.equal(resAmb.diagnostics[0]?.reason, 'ambiguous');

    // Cross-parent dedupe isolation: Parent A's pane-less virtual root never disturbs Parent B's missing timer/warned state.
    const diagState = { warned: new Map(), missingSince: new Map() };
    const allCross = [
      ...all,
      mkTerm('lcdd-local/t136', {
        name: 'mrr-main-2',
        program: { shell: true, agent: false, name: 'bash' },
        labels: { 'herdr.stand': 'name:other-stand' },
      }),
      mkTerm('lcdd-local/t13k', { parent: 'lcdd-local/t136', status: 'idle' }),
    ];
    const crossPanes = [...panes, { pane: 'pn-old-2', terminal: 'lcdd-local/t136', tab: 'tb-old' }];
    const byCross = new Map(allCross.map((t) => [t.address, t]));
    const r0 = resolveStands({ list: baseList, all: allCross, byAddr: byCross, panes: crossPanes, spaces });
    assert.equal(r0.stand.get('lcdd-local/t135'), 'lcdd-local/t14a');
    assert.equal(r0.list.some((a) => a.address === 'lcdd-local/t14a' && a.virtual), true);
    assert.equal(collectStandWarnings(r0.diagnostics, 1000, diagState).length, 0);
    const wCross = collectStandWarnings(r0.diagnostics, 1000 + MISSING_STAND_GRACE_MS, diagState);
    assert.equal(wCross.length, 1);
    assert.equal(wCross[0].diagnostic.parent, 'lcdd-local/t136');
    assert.equal(collectStandWarnings(r0.diagnostics, 1000 + MISSING_STAND_GRACE_MS * 2, diagState).length, 0);
    // Resolving Parent B to its own pane-less stand-in clears Parent B's timer/warned state without touching Parent A.
    const allCrossFixed = [
      ...allCross,
      mkTerm('lcdd-local/t14b', { name: 'other-stand', status: 'working' }),
    ];
    const r1 = resolveStands({
      list: baseList,
      all: allCrossFixed,
      byAddr: new Map(allCrossFixed.map((t) => [t.address, t])),
      panes: crossPanes,
      spaces,
    });
    assert.equal(r1.stand.get('lcdd-local/t135'), 'lcdd-local/t14a');
    assert.equal(r1.stand.get('lcdd-local/t136'), 'lcdd-local/t14b');
    assert.equal(collectStandWarnings(r1.diagnostics, 70000, diagState).length, 0);
    assert.equal(diagState.warned.size, 0);
    assert.equal(diagState.missingSince.size, 0);

    // 7. Explicit herdr.stand fails closed and never falls through to same-tab fallback.
    const sameTabPanes = [...panes, { pane: 'pn-tab-root', terminal: 'lcdd-local/t199', tab: 'tb-old' }];
    const sameTabList = [
      ...baseList,
      mkAgent('lcdd-local/t199', 'lcdd-local/sp-mrr', 'Boltz-MRR', 'pn-tab-root', 'tb-old'),
    ];
    for (const [label, extraTerms, expectedReason] of [
      ['name:agy-app', [], 'missing'],
      ['name:agy-app', [mkTerm('lcdd-local/t14a', { name: 'agy-app' }), mkTerm('lcdd-local/t14b', { name: 'agy-app' })], 'ambiguous'],
      ['name:', [mkTerm('lcdd-local/t14a', { name: 'agy-app' })], 'invalid'],
      ['t999', [mkTerm('lcdd-local/t14a', { name: 'agy-app' })], null],
    ]) {
      const terms = [
        mkTerm('lcdd-local/t135', {
          name: 'mrr-main-ide',
          program: { shell: true, agent: false, name: 'bash' },
          labels: { 'herdr.stand': label },
        }),
        mkTerm('lcdd-local/t199', { name: 'same-tab-root' }),
        mkTerm('lcdd-local/t13g', { parent: 'lcdd-local/t135', status: 'working' }),
        mkTerm('lcdd-local/t13h', { parent: 'lcdd-local/t135', status: 'idle' }),
        ...extraTerms,
      ];
      const resExplicit = resolveStands({
        list: sameTabList,
        all: terms,
        byAddr: new Map(terms.map((t) => [t.address, t])),
        panes: sameTabPanes,
        spaces,
      });
      assert.equal(resExplicit.stand.has('lcdd-local/t135'), false);
      assert.equal(resExplicit.diagnostics.length, expectedReason ? 1 : 0);
      if (expectedReason) assert.equal(resExplicit.diagnostics[0].reason, expectedReason);
    }
    // Without an explicit herdr.stand label, same-tab fallback still selects the eligible root.
    const unlabelledTerms = [
      mkTerm('lcdd-local/t135', {
        name: 'mrr-main-ide',
        program: { shell: true, agent: false, name: 'bash' },
        labels: {},
      }),
      mkTerm('lcdd-local/t199', { name: 'same-tab-root' }),
      mkTerm('lcdd-local/t13g', { parent: 'lcdd-local/t135', status: 'working' }),
    ];
    const resSameTab = resolveStands({
      list: sameTabList,
      all: unlabelledTerms,
      byAddr: new Map(unlabelledTerms.map((t) => [t.address, t])),
      panes: sameTabPanes,
      spaces,
    });
    assert.equal(resSameTab.stand.get('lcdd-local/t135'), 'lcdd-local/t199');

    // 8. No parent pane AND no live child pane fails closed with no_space diagnostic (no fabricated space).
    assert.equal(resolveStandSpace('lcdd-local/t135', all, new Map(), new Map()), null);
    const noPaneTerms = [
      mkTerm('lcdd-local/t135', {
        name: 'mrr-main-ide',
        program: { shell: true, agent: false, name: 'bash' },
        labels: { 'herdr.stand': 'name:agy-app' },
      }),
      mkTerm('lcdd-local/t14a', { name: 'agy-app', status: 'working' }),
      mkTerm('lcdd-local/t13g', { parent: 'lcdd-local/t135', status: 'working' }),
      mkTerm('lcdd-local/t13h', { parent: 'lcdd-local/t135', status: 'idle' }),
    ];
    const resNoSpace = resolveStands({
      list: [baseList[0]],
      all: noPaneTerms,
      byAddr: new Map(noPaneTerms.map((t) => [t.address, t])),
      panes: [panes[0]],
      spaces,
    });
    assert.equal(resNoSpace.stand.has('lcdd-local/t135'), false);
    assert.equal(resNoSpace.list.some((a) => a.address === 'lcdd-local/t14a'), false);
    assert.deepEqual(resNoSpace.diagnostics, [
      {
        parent: 'lcdd-local/t135',
        label: 'name:agy-app',
        reason: 'no_space',
        candidates: ['lcdd-local/t14a'],
      },
    ]);
    const noSpaceWarnState = { warned: new Map(), missingSince: new Map() };
    const wNoSpace = collectStandWarnings(resNoSpace.diagnostics, 1000, noSpaceWarnState);
    assert.equal(wNoSpace.length, 1);
    assert.equal(wNoSpace[0].title, 'Unplaced herdr.stand');
    assert.equal(collectStandWarnings(resNoSpace.diagnostics, 2000, noSpaceWarnState).length, 0);
    assert.equal(collectStandWarnings([], 3000, noSpaceWarnState).length, 0);
    assert.equal(collectStandWarnings(resNoSpace.diagnostics, 4000, noSpaceWarnState).length, 1);
  }
}

runTests();
console.log('my-agents stand tests: PASS');
