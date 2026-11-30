#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const standPath = path.join(root, 'runtimes/herdr-app/mods/my-agents/stand.js');
const standSrc = fs.readFileSync(standPath, 'utf8');
const { resolveStandLabel, collectStandWarnings } = await import(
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

  // 5. Deduplicated warnings: ambiguous and invalid warn immediately once, dedupe, and reset on resolve; missing stays silent in H3.
  {
    const state = { warned: new Map() };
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
    const wInv = collectStandWarnings([inv], 6000, state);
    assert.equal(wInv.length, 1);
    assert.equal(wInv[0].title, 'Invalid herdr.stand');
    assert.equal(collectStandWarnings([inv], 7000, state).length, 0);
    assert.equal(collectStandWarnings([], 8000, state).length, 0);
    assert.equal(collectStandWarnings([inv], 9000, state).length, 1);

    // `missing` does not notify in H3 scope.
    const miss = { parent: 'lcdd-local/t135', label: 'name:agy-app', reason: 'missing', candidates: [] };
    assert.equal(collectStandWarnings([miss], 10000, state).length, 0);
    assert.equal(collectStandWarnings([miss], 100000, state).length, 0);
  }
}

runTests();
console.log('my-agents stand tests: PASS');
