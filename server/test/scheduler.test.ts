import { describe, expect, test } from 'bun:test';
import { forgettingRisk, fromPlacement, gradeFromScore, initialState, review } from '../src/scheduler';

const DAY = 86_400_000;
const T0 = 1_700_000_000_000;

describe('gradeFromScore', () => {
  test('maps score bands to grades', () => {
    expect(gradeFromScore(0)).toBe('again');
    expect(gradeFromScore(0.49)).toBe('again');
    expect(gradeFromScore(0.5)).toBe('hard');
    expect(gradeFromScore(0.7)).toBe('good');
    expect(gradeFromScore(0.9)).toBe('easy');
    expect(gradeFromScore(1)).toBe('easy');
  });
});

describe('review', () => {
  test('good answers lengthen the interval 1 -> 6 -> ease-scaled', () => {
    let s = initialState(T0);
    s = review(s, 'good', T0);
    expect(s.intervalDays).toBe(1);
    expect(s.state).toBe('learning');
    s = review(s, 'good', T0 + DAY);
    expect(s.intervalDays).toBe(6);
    expect(s.state).toBe('review');
    s = review(s, 'good', T0 + 7 * DAY);
    expect(s.intervalDays).toBe(15);
    expect(s.dueAt).toBe(T0 + 7 * DAY + 15 * DAY);
  });

  test('failing a mature concept lapses it and resets progress', () => {
    let s = initialState(T0);
    s = review(review(review(s, 'good', T0), 'good', T0 + DAY), 'good', T0 + 7 * DAY);
    const failed = review(s, 'again', T0 + 30 * DAY);
    expect(failed.state).toBe('lapsed');
    expect(failed.lapses).toBe(1);
    expect(failed.reps).toBe(0);
    expect(failed.dueAt).toBe(T0 + 30 * DAY + 10 * 60_000);
    expect(failed.ease).toBeLessThan(s.ease);
  });

  test('failing a brand-new concept does not count as a lapse', () => {
    const s = review(initialState(T0), 'again', T0);
    expect(s.lapses).toBe(0);
    expect(s.state).toBe('learning');
  });

  test('hard grows slower than good and lowers ease; easy grows faster', () => {
    const base = review(review(initialState(T0), 'good', T0), 'good', T0 + DAY);
    const hard = review(base, 'hard', T0 + 7 * DAY);
    const good = review(base, 'good', T0 + 7 * DAY);
    const easy = review(base, 'easy', T0 + 7 * DAY);
    expect(hard.intervalDays).toBeLessThan(good.intervalDays);
    expect(easy.intervalDays).toBeGreaterThan(good.intervalDays);
    expect(hard.ease).toBeLessThan(base.ease);
    expect(easy.ease).toBeGreaterThan(base.ease);
  });

  test('ease never drops below 1.3', () => {
    let s = initialState(T0);
    for (let i = 0; i < 20; i++) s = review(s, 'again', T0 + i);
    expect(s.ease).toBeGreaterThanOrEqual(1.3);
  });
});

describe('forgettingRisk', () => {
  test('is about 10% at the due date and keeps rising', () => {
    const s = review(review(initialState(T0), 'good', T0), 'good', T0 + DAY); // 6 day interval
    const atDue = forgettingRisk(s, s.dueAt);
    expect(atDue).toBeCloseTo(0.1, 2);
    expect(forgettingRisk(s, s.dueAt + 6 * DAY)).toBeGreaterThan(atDue);
    expect(forgettingRisk(s, s.lastReviewedAt!)).toBeCloseTo(0, 5);
  });
});

describe('fromPlacement', () => {
  test('known concepts get an early moderate-interval review, shaky ones are due now', () => {
    const known = fromPlacement('known', T0);
    expect(known.state).toBe('review');
    expect(known.dueAt).toBe(T0 + 3 * DAY);
    const shaky = fromPlacement('shaky', T0);
    expect(shaky.state).toBe('learning');
    expect(shaky.dueAt).toBe(T0);
  });
});
