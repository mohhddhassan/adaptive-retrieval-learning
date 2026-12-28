import { describe, expect, test } from 'bun:test';
import { advance, initPlacement, record, results, type Picker } from '../src/placement';

const picker: Picker = {
  probe: (c, asked) => (asked.includes(`${c}.probe`) ? null : `${c}.probe`),
  confirm: (c, asked) => (asked.includes(`${c}.confirm`) ? null : `${c}.confirm`),
};

/** Runs a full test for a learner who knows the first `knows` concepts of one session. */
function run(n: number, knows: number, confirmPasses = true) {
  const concepts = Array.from({ length: n }, (_, i) => `c${i}`);
  const state = initPlacement([{ id: 's', title: 'S', concepts }]);
  const asked: string[] = [];
  let p = advance(state, picker);
  while (p) {
    asked.push(p.questionId);
    const idx = concepts.indexOf(p.conceptId);
    record(state, p.kind === 'confirm' ? (confirmPasses ? 1 : 0) : idx < knows ? 1 : 0);
    p = advance(state, picker);
  }
  return { levels: results(state).map((r) => r.level), asked };
}

describe('placement', () => {
  test('finds the boundary with a binary search and confirms it', () => {
    const { levels, asked } = run(5, 3);
    expect(levels).toEqual(['known', 'known', 'known', 'unknown', 'unknown']);
    expect(asked.length).toBeLessThan(5 + 1);
    expect(asked[asked.length - 1]).toBe('c2.confirm');
  });

  test('a learner who knows nothing gets no confirmation question and everything unknown', () => {
    const { levels, asked } = run(4, 0);
    expect(levels.every((l) => l === 'unknown')).toBe(true);
    expect(asked.some((q) => q.endsWith('.confirm'))).toBe(false);
  });

  test('a failed confirmation downgrades credited concepts to shaky', () => {
    const { levels } = run(4, 4, false);
    expect(levels).toEqual(['shaky', 'shaky', 'shaky', 'shaky']);
  });

  test('without any free-text question to confirm with, credited concepts stay shaky', () => {
    const noConfirm: Picker = { probe: picker.probe, confirm: () => null };
    const state = initPlacement([{ id: 's', title: 'S', concepts: ['a', 'b'] }]);
    let p = advance(state, noConfirm);
    while (p) {
      record(state, 1);
      p = advance(state, noConfirm);
    }
    expect(results(state).map((r) => r.level)).toEqual(['shaky', 'shaky']);
  });

  test('sessions without concepts are skipped', () => {
    const state = initPlacement([{ id: 'empty', title: 'E', concepts: [] }]);
    expect(advance(state, picker)).toBeNull();
  });
});
