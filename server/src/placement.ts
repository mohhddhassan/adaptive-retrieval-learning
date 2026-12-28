// Entrance-test state machine. Pure: it never touches the database, so it is easy to test.
// Per session it binary-searches the ordered concepts for the learner's "knowledge boundary"
// with probe questions, then confirms the highest credited concept with a free-text question.

export type PlacementResult = 'known' | 'shaky' | 'unknown';

export interface PSession {
  id: string;
  title: string;
  concepts: string[]; // ordered concept ids that have servable questions
  lo: number;
  hi: number;
  phase: 'probe' | 'confirm' | 'done';
  boundary: number; // concepts with index < boundary are credited
  confirmed: boolean | null; // null = could not be confirmed with free text
  confirmIdx: number;
}

export interface Pending {
  questionId: string;
  conceptId: string;
  kind: 'probe' | 'confirm';
  sessionIdx: number;
}

export interface PState {
  sessions: PSession[];
  cur: number;
  pending: Pending | null;
  asked: string[];
}

export interface Picker {
  probe(conceptId: string, asked: string[]): string | null;
  confirm(conceptId: string, asked: string[]): string | null;
}

export const PASS_SCORE = 0.6;

export function initPlacement(sessions: { id: string; title: string; concepts: string[] }[]): PState {
  return {
    sessions: sessions
      .filter((s) => s.concepts.length > 0)
      .map((s) => ({ ...s, lo: 0, hi: s.concepts.length - 1, phase: 'probe', boundary: 0, confirmed: null, confirmIdx: -1 })),
    cur: 0,
    pending: null,
    asked: [],
  };
}

/** Finds the next question to ask and stores it in state.pending, or returns null when the test is finished. */
export function advance(state: PState, picker: Picker): Pending | null {
  while (state.cur < state.sessions.length) {
    const s = state.sessions[state.cur];
    if (s.phase === 'probe') {
      if (s.lo > s.hi) {
        s.boundary = s.lo;
        s.phase = s.boundary > 0 ? 'confirm' : 'done';
        s.confirmIdx = s.boundary - 1;
        continue;
      }
      const mid = Math.floor((s.lo + s.hi) / 2);
      const qid = picker.probe(s.concepts[mid], state.asked);
      if (!qid) {
        s.hi = mid - 1; // cannot probe this concept: be conservative
        continue;
      }
      state.asked.push(qid);
      state.pending = { questionId: qid, conceptId: s.concepts[mid], kind: 'probe', sessionIdx: state.cur };
      return state.pending;
    }
    if (s.phase === 'confirm') {
      let found: string | null = null;
      while (s.confirmIdx >= 0 && !found) {
        found = picker.confirm(s.concepts[s.confirmIdx], state.asked);
        if (!found) s.confirmIdx -= 1;
      }
      if (!found) {
        s.phase = 'done'; // nothing to confirm with: credited concepts end up "shaky"
        continue;
      }
      state.asked.push(found);
      state.pending = { questionId: found, conceptId: s.concepts[s.confirmIdx], kind: 'confirm', sessionIdx: state.cur };
      return state.pending;
    }
    state.cur += 1;
  }
  state.pending = null;
  return null;
}

export function record(state: PState, score: number): void {
  const p = state.pending;
  if (!p) throw new Error('No pending placement question');
  const s = state.sessions[p.sessionIdx];
  const pass = score >= PASS_SCORE;
  if (p.kind === 'probe') {
    const idx = s.concepts.indexOf(p.conceptId);
    if (pass) s.lo = idx + 1;
    else s.hi = idx - 1;
  } else {
    s.confirmed = pass;
    s.phase = 'done';
  }
  state.pending = null;
}

export function results(state: PState): { conceptId: string; level: PlacementResult }[] {
  const out: { conceptId: string; level: PlacementResult }[] = [];
  for (const s of state.sessions) {
    s.concepts.forEach((conceptId, i) => {
      out.push({ conceptId, level: i < s.boundary ? (s.confirmed === true ? 'known' : 'shaky') : 'unknown' });
    });
  }
  return out;
}
