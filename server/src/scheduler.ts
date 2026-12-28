// Pure spaced-repetition logic (SM-2 style). No I/O, so it is easy to test and to swap for FSRS later.

export type Grade = 'again' | 'hard' | 'good' | 'easy';
export type ConceptStatus = 'learning' | 'review' | 'lapsed';
export type PlacementLevel = 'known' | 'shaky' | 'unknown';

export interface ConceptState {
  state: ConceptStatus;
  ease: number;
  intervalDays: number;
  dueAt: number; // ms since epoch
  lastReviewedAt: number | null;
  lapses: number;
  reps: number; // consecutive successful reviews since the last lapse
}

const DAY = 86_400_000;
const MIN = 60_000;
const round1 = (n: number) => Math.round(n * 10) / 10;

export function gradeFromScore(score: number): Grade {
  if (score < 0.5) return 'again';
  if (score < 0.7) return 'hard';
  if (score < 0.9) return 'good';
  return 'easy';
}

export function initialState(now: number): ConceptState {
  return { state: 'learning', ease: 2.5, intervalDays: 0, dueAt: now, lastReviewedAt: null, lapses: 0, reps: 0 };
}

export function review(prev: ConceptState, grade: Grade, now: number): ConceptState {
  if (grade === 'again') {
    const lapses = prev.reps > 0 ? prev.lapses + 1 : prev.lapses;
    return {
      state: lapses > 0 ? 'lapsed' : 'learning',
      ease: Math.max(1.3, round1(prev.ease - 0.2)),
      intervalDays: 0,
      dueAt: now + 10 * MIN,
      lastReviewedAt: now,
      lapses,
      reps: 0,
    };
  }
  const reps = prev.reps + 1;
  let ease = prev.ease;
  let interval: number;
  if (grade === 'hard') {
    ease = Math.max(1.3, ease - 0.15);
    interval = reps === 1 ? 1 : Math.max(1, prev.intervalDays * 1.2);
  } else if (grade === 'good') {
    interval = reps === 1 ? 1 : reps === 2 ? 6 : prev.intervalDays * ease;
  } else {
    ease += 0.15;
    interval = reps === 1 ? 3 : reps === 2 ? 8 : prev.intervalDays * ease * 1.3;
  }
  interval = Math.max(1, round1(interval));
  return {
    state: reps >= 2 ? 'review' : prev.lapses > 0 ? 'lapsed' : 'learning',
    ease: Math.round(ease * 100) / 100,
    intervalDays: interval,
    dueAt: now + interval * DAY,
    lastReviewedAt: now,
    lapses: prev.lapses,
    reps,
  };
}

/** Probability the learner still remembers: 0.9 at the due date, falling afterwards. */
export function retrievability(s: ConceptState, now: number): number {
  if (s.lastReviewedAt == null) return 0;
  const elapsedDays = Math.max(0, (now - s.lastReviewedAt) / DAY);
  const interval = Math.max(s.intervalDays, 10 / (24 * 60));
  return Math.pow(0.9, elapsedDays / interval);
}

export const forgettingRisk = (s: ConceptState, now: number) => 1 - retrievability(s, now);
export const isDue = (s: ConceptState, now: number) => s.dueAt <= now;

/** Starting state for a concept credited by the entrance test. 'unknown' means: leave it unseen. */
export function fromPlacement(level: Exclude<PlacementLevel, 'unknown'>, now: number): ConceptState {
  if (level === 'known') {
    return { state: 'review', ease: 2.5, intervalDays: 3, dueAt: now + 3 * DAY, lastReviewedAt: now, lapses: 0, reps: 2 };
  }
  return { state: 'learning', ease: 2.5, intervalDays: 0, dueAt: now, lastReviewedAt: now, lapses: 0, reps: 0 };
}
