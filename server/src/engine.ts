import type { Database } from 'bun:sqlite';
import { gradeFreeText, gradeMcq, gradeSelf, type FreeTextOutcome, type Gradable, type GradeResult, type QType } from './grader';
import type { LLM } from './llm';
import { advance, initPlacement, record, results, type Picker, type PState } from './placement';
import {
  forgettingRisk, fromPlacement, gradeFromScore, initialState, retrievability, review,
  type ConceptState, type ConceptStatus,
} from './scheduler';

export class HttpError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

interface ConceptRow {
  id: string; course_id: string; session_id: string; session_title: string; topic_title: string;
  title: string; position: number; learn_summary: string | null; learn_source_urls: string | null; learn_reviewed: number;
  gate: 'none' | 'mastery';
}
interface QuestionRow {
  id: string; concept_id: string; type: QType; difficulty: number; prompt: string; options: string | null;
  answer: number | null; key_points: string | null; explanation: string | null; source_url: string | null; reviewed: number;
}
type Introduction = 'session' | 'placement';

interface StateRow {
  concept_id: string; state: ConceptStatus; ease: number; interval_days: number; due_at: number;
  last_reviewed_at: number | null; lapses: number; reps: number; introduced_at: number;
  introduced_via: Introduction | 'legacy';
}

export interface EngineOptions {
  allowUnreviewed: boolean;
  dailyNewCap: number;
  llm: LLM | null;
  clock?: () => number;
}

export interface AnswerBody {
  conceptId?: string;
  questionId?: string;
  choice?: number | null;
  text?: string;
  selfScore?: number;
  responseMs?: number;
}

const toState = (r: StateRow): ConceptState => ({
  state: r.state, ease: r.ease, intervalDays: r.interval_days, dueAt: r.due_at,
  lastReviewedAt: r.last_reviewed_at, lapses: r.lapses, reps: r.reps,
});

const gradable = (q: QuestionRow): Gradable => ({
  type: q.type, prompt: q.prompt, options: q.options ? JSON.parse(q.options) : null, answer: q.answer,
  keyPoints: q.key_points ? JSON.parse(q.key_points) : null, explanation: q.explanation,
});

export class Engine {
  private clock: () => number;
  /** Last known problem calling the AI grader, or null. Shown on the home screen and /api/health. */
  graderError: string | null = null;

  constructor(readonly db: Database, readonly opts: EngineOptions) {
    this.clock = opts.clock ?? Date.now;
  }

  get llmName(): string {
    return this.opts.llm?.name ?? 'none';
  }

  // ---------- small helpers ----------

  private reviewedClause(alias: string): string {
    return this.opts.allowUnreviewed ? '1=1' : `${alias}.reviewed = 1`;
  }

  private questionsFor(conceptId: string): QuestionRow[] {
    return this.db
      .query(`SELECT * FROM questions q WHERE q.concept_id = ? AND ${this.reviewedClause('q')} ORDER BY q.difficulty, q.id`)
      .all(conceptId) as QuestionRow[];
  }

  private playable(courseId: string): ConceptRow[] {
    return this.db
      .query(
        `SELECT c.* FROM concepts c WHERE c.course_id = ?
         AND EXISTS (SELECT 1 FROM questions q WHERE q.concept_id = c.id AND ${this.reviewedClause('q')})
         ORDER BY c.position`,
      )
      .all(courseId) as ConceptRow[];
  }

  private statesMap(userId: string): Map<string, StateRow> {
    const rows = this.db.query('SELECT * FROM concept_state WHERE user_id = ?').all(userId) as StateRow[];
    return new Map(rows.map((r) => [r.concept_id, r]));
  }

  // Only the original insert sets the introduction time and source. Reviews and corrections preserve both.
  private saveState(userId: string, conceptId: string, s: ConceptState, now: number, source: Introduction): void {
    this.db
      .query(
        `INSERT INTO concept_state (user_id, concept_id, state, ease, interval_days, due_at, last_reviewed_at, lapses, reps, introduced_at, introduced_via)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(user_id, concept_id) DO UPDATE SET
           state = excluded.state, ease = excluded.ease, interval_days = excluded.interval_days, due_at = excluded.due_at,
           last_reviewed_at = excluded.last_reviewed_at, lapses = excluded.lapses, reps = excluded.reps`,
      )
      .run(userId, conceptId, s.state, s.ease, s.intervalDays, s.dueAt, s.lastReviewedAt, s.lapses, s.reps, now, source);
  }

  // One allowance per learner across all courses. Local calendar days can be shorter or longer than 24 hours.
  private countNewToday(states: ReadonlyMap<string, StateRow>, now: number): number {
    const day = new Date(now);
    const start = day.setHours(0, 0, 0, 0);
    const end = day.setHours(24, 0, 0, 0);
    let count = 0;
    for (const s of states.values()) {
      if (s.introduced_via === 'session' && s.introduced_at >= start && s.introduced_at < end) count++;
    }
    return count;
  }

  /**
   * A concept unlocks once the previous playable concept has been started. Concepts in a session with
   * `gate: mastery` (the scenario capstone) also need every earlier concept to have reached review.
   */
  private isUnlocked(playable: ConceptRow[], i: number, states: Map<string, StateRow>): boolean {
    const c = playable[i];
    if (c.gate === 'mastery') {
      const earlier = playable.filter((x) => x.session_id !== c.session_id && x.position < c.position);
      if (!earlier.every((x) => states.get(x.id)?.state === 'review')) return false;
      const prev = playable.slice(0, i).reverse().find((x) => x.session_id === c.session_id);
      return !prev || states.has(prev.id);
    }
    return i === 0 || states.has(playable[i - 1].id);
  }

  /** Playable, never-introduced concepts that are unlocked. */
  private unlockedUnseen(playable: ConceptRow[], states: Map<string, StateRow>): ConceptRow[] {
    return playable.filter((c, i) => !states.has(c.id) && this.isUnlocked(playable, i, states));
  }

  private conceptInfo(c: ConceptRow) {
    return { id: c.id, title: c.title, sessionTitle: c.session_title, topicTitle: c.topic_title };
  }

  private publicQuestion(q: QuestionRow) {
    return {
      id: q.id, conceptId: q.concept_id, type: q.type, difficulty: q.difficulty, prompt: q.prompt,
      options: q.options ? (JSON.parse(q.options) as string[]) : null, reviewed: q.reviewed === 1,
    };
  }

  private pickQuestion(userId: string, conceptId: string, reps: number): QuestionRow {
    const qs = this.questionsFor(conceptId);
    const pref: QType = reps < 2 ? 'mcq' : reps < 4 ? 'free_text' : 'application';
    const fallback: QType[] = pref === 'mcq' ? ['free_text', 'application'] : pref === 'free_text' ? ['application', 'mcq'] : ['free_text', 'mcq'];
    let pool = qs.filter((q) => q.type === pref);
    for (const t of fallback) if (pool.length === 0) pool = qs.filter((q) => q.type === t);
    const rows = this.db
      .query('SELECT question_id, MAX(at) AS at FROM attempts WHERE user_id = ? AND concept_id = ? GROUP BY question_id')
      .all(userId, conceptId) as { question_id: string; at: number }[];
    const last = new Map<string, number>(rows.map((r) => [r.question_id, r.at]));
    return [...pool].sort((a, b) => (last.get(a.id) ?? 0) - (last.get(b.id) ?? 0) || a.difficulty - b.difficulty)[0];
  }

  // ---------- learning preferences ----------

  private allowance(userId: string, states: ReadonlyMap<string, StateRow>, now: number) {
    const row = this.db.query('SELECT daily_limit_enabled, daily_new_cap FROM user_preferences WHERE user_id = ?')
      .get(userId) as { daily_limit_enabled: number; daily_new_cap: number } | null;
    const dailyLimitEnabled = !row || row.daily_limit_enabled === 1;
    const dailyNewCap = row?.daily_new_cap ?? this.opts.dailyNewCap;
    const newToday = this.countNewToday(states, now);
    const remainingToday = dailyLimitEnabled ? Math.max(0, dailyNewCap - newToday) : null;
    return { dailyLimitEnabled, dailyNewCap, newToday, remainingToday };
  }

  preferences(userId: string) {
    return {
      ...this.allowance(userId, this.statesMap(userId), this.clock()),
      defaultDailyNewCap: this.opts.dailyNewCap,
    };
  }

  savePreferences(userId: string, body: unknown) {
    if (!body || typeof body !== 'object' || Array.isArray(body)) throw new HttpError(400, 'Invalid preferences');
    const { reset, dailyLimitEnabled, dailyNewCap } = body as Record<string, unknown>;
    const keys = Object.keys(body);
    if (reset === true && keys.length === 1) {
      this.db.query('DELETE FROM user_preferences WHERE user_id = ?').run(userId);
    } else {
      if (keys.length !== 2 || typeof dailyLimitEnabled !== 'boolean' || typeof dailyNewCap !== 'number' ||
          !Number.isSafeInteger(dailyNewCap) || dailyNewCap < 0) {
        throw new HttpError(400, 'Provide a limit switch and a whole number of zero or more.');
      }
      this.db.query(`INSERT INTO user_preferences (user_id, daily_limit_enabled, daily_new_cap, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET daily_limit_enabled = excluded.daily_limit_enabled,
          daily_new_cap = excluded.daily_new_cap, updated_at = excluded.updated_at`)
        .run(userId, Number(dailyLimitEnabled), dailyNewCap, this.clock());
    }
    return this.preferences(userId);
  }

  // ---------- read API ----------

  listCourses() {
    return this.db.query('SELECT id, title FROM courses ORDER BY title').all();
  }

  dashboard(courseId: string, userId: string) {
    const course = this.db.query('SELECT id, title FROM courses WHERE id = ?').get(courseId) as { id: string; title: string } | null;
    if (!course) throw new HttpError(404, 'Unknown course');
    const now = this.clock();
    const all = this.db.query('SELECT * FROM concepts WHERE course_id = ? ORDER BY position').all(courseId) as ConceptRow[];
    const playable = this.playable(courseId);
    const playableIds = new Set(playable.map((c) => c.id));
    const states = this.statesMap(userId);
    const unlockedIds = new Set<string>();
    playable.forEach((c, i) => {
      if (this.isUnlocked(playable, i, states)) unlockedIds.add(c.id);
    });
    const counts = new Map(
      (this.db
        .query(
          `SELECT concept_id, COUNT(*) AS n, SUM(CASE WHEN reviewed = 0 THEN 1 ELSE 0 END) AS drafts
           FROM questions q WHERE ${this.reviewedClause('q')} GROUP BY concept_id`,
        )
        .all() as { concept_id: string; n: number; drafts: number }[]).map((r) => [r.concept_id, r]),
    );

    let dueCount = 0;
    const sessions: any[] = [];
    for (const c of all) {
      let session = sessions.find((s) => s.id === c.session_id);
      if (!session) sessions.push((session = { id: c.session_id, title: c.session_title, concepts: [] }));
      const st = states.get(c.id);
      const cs = st ? toState(st) : null;
      if (cs && playableIds.has(c.id) && cs.dueAt <= now) dueCount += 1;
      session.concepts.push({
        ...this.conceptInfo(c),
        playable: playableIds.has(c.id),
        unlocked: unlockedIds.has(c.id),
        gated: c.gate === 'mastery',
        status: cs ? cs.state : 'unseen',
        dueAt: cs?.dueAt ?? null,
        strength: cs ? Math.round(retrievability(cs, now) * 100) / 100 : 0,
        intervalDays: cs?.intervalDays ?? 0,
        questionCount: counts.get(c.id)?.n ?? 0,
        draftCount: counts.get(c.id)?.drafts ?? 0,
      });
    }
    const allowance = this.allowance(userId, states, now);
    const unlockedUnseen = this.unlockedUnseen(playable, states).length;
    const placed = this.db
      .query('SELECT 1 AS ok FROM placement_runs WHERE user_id = ? AND course_id = ? AND finished_at IS NOT NULL LIMIT 1')
      .get(userId, courseId);
    const drafts = [...counts.values()].reduce((a, r) => a + r.drafts, 0);
    return {
      course,
      summary: {
        dueCount,
        ...allowance,
        newAvailable: Math.min(unlockedUnseen, allowance.remainingToday ?? unlockedUnseen),
        playableCount: playable.length,
        totalCount: all.length,
        hasPlacement: !!placed,
        draftQuestionCount: drafts,
        llm: this.llmName,
        graderError: this.graderError,
      },
      sessions,
    };
  }

  nextItem(courseId: string, userId: string, forceConceptId?: string) {
    const now = this.clock();
    const playable = this.playable(courseId);
    const states = this.statesMap(userId);

    if (forceConceptId) {
      const c = playable.find((x) => x.id === forceConceptId);
      if (!c) throw new HttpError(404, 'That concept has no questions yet');
      const st = states.get(c.id);
      return st ? this.reviewItem(c, userId, st.reps, 0) : this.newItem(c, userId);
    }

    const due = playable
      .filter((c) => states.has(c.id) && states.get(c.id)!.due_at <= now)
      .sort((a, b) => forgettingRisk(toState(states.get(b.id)!), now) - forgettingRisk(toState(states.get(a.id)!), now));
    if (due.length) return this.reviewItem(due[0], userId, states.get(due[0].id)!.reps, due.length - 1);

    const { remainingToday } = this.allowance(userId, states, now);
    const next = this.unlockedUnseen(playable, states)[0];
    if (next && remainingToday !== 0) return this.newItem(next, userId);

    const upcoming = [...states.values()].filter((s) => playable.some((c) => c.id === s.concept_id)).map((s) => s.due_at);
    return {
      kind: 'done' as const,
      nextDueAt: upcoming.length ? Math.min(...upcoming) : null,
      capReached: !!next,
      nothingToStart: !next && playable.every((c) => states.has(c.id)),
    };
  }

  private reviewItem(c: ConceptRow, userId: string, reps: number, remainingDue: number) {
    return { kind: 'review' as const, concept: this.conceptInfo(c), question: this.publicQuestion(this.pickQuestion(userId, c.id, reps)), remainingDue };
  }

  private newItem(c: ConceptRow, userId: string) {
    return {
      kind: 'new' as const,
      concept: this.conceptInfo(c),
      learn: c.learn_summary
        ? { summary: c.learn_summary, sourceUrls: JSON.parse(c.learn_source_urls ?? '[]') as string[], reviewed: c.learn_reviewed === 1 }
        : null,
      question: this.publicQuestion(this.pickQuestion(userId, c.id, 0)),
    };
  }

  // ---------- grading + answering ----------

  private selfGradeResponse(o: { reason: 'no_grader' | 'error'; detail?: string }, keyPoints: string[], sourceUrl: string | null) {
    return { needsSelfGrade: true as const, reason: o.reason, detail: o.detail ?? null, grader: this.llmName, keyPoints, sourceUrl };
  }

  private async grade(q: QuestionRow, body: AnswerBody): Promise<FreeTextOutcome> {
    const g = gradable(q);
    if (q.type === 'mcq') {
      const choice = body.choice;
      if (choice !== null && (choice === undefined || !Number.isInteger(choice) || choice < 0 || choice >= (g.options?.length ?? 0))) {
        throw new HttpError(400, 'Invalid choice');
      }
      return gradeMcq(g, choice);
    }
    if (typeof body.text !== 'string') throw new HttpError(400, 'Written answers require text');
    if (body.selfScore !== undefined) {
      if (![0, 0.5, 1].includes(body.selfScore)) throw new HttpError(400, 'selfScore must be 0, 0.5 or 1');
      return gradeSelf(g, body.selfScore);
    }
    const out = await gradeFreeText(g, body.text, this.opts.llm);
    if ('needsSelfGrade' in out) {
      if (out.reason === 'error') this.graderError = out.detail ?? 'Unknown error';
    } else if (out.gradedBy === 'ai') this.graderError = null;
    return out;
  }

  private loadQuestion(body: AnswerBody): QuestionRow {
    if (!body.questionId) throw new HttpError(400, 'questionId is required');
    const q = this.db
      .query(`SELECT * FROM questions q WHERE q.id = ? AND ${this.reviewedClause('q')}`)
      .get(body.questionId) as QuestionRow | null;
    if (!q) throw new HttpError(404, 'Unknown question');
    if (body.conceptId && body.conceptId !== q.concept_id) throw new HttpError(400, 'Question does not belong to that concept');
    return q;
  }

  private recordAttempt(userId: string, q: QuestionRow, body: AnswerBody, g: GradeResult, now: number, context: 'session' | 'placement',
    prev: ConceptState | null, placement?: { id: number; step: 'probe' | 'confirmation' }) {
    const answer = q.type === 'mcq' ? (body.choice === null || body.choice === undefined ? null : String(body.choice)) : String(body.text ?? '');
    const res = this.db
      .query(
        `INSERT INTO attempts (user_id, question_id, concept_id, at, answer, score, graded_by, response_ms, context, prev_state,
           placement_run_id, placement_step)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(userId, q.id, q.concept_id, now, answer, g.score, g.gradedBy, body.responseMs ?? null, context, prev ? JSON.stringify(prev) : null,
        placement?.id ?? null, placement?.step ?? null);
    return Number(res.lastInsertRowid);
  }

  async answer(userId: string, body: AnswerBody) {
    const q = this.loadQuestion(body);
    const outcome = await this.grade(q, body);
    const g = gradable(q);
    if ('needsSelfGrade' in outcome) {
      return this.selfGradeResponse(outcome, g.keyPoints ?? [], q.source_url);
    }
    const now = this.clock();
    const existing = this.db.query('SELECT * FROM concept_state WHERE user_id = ? AND concept_id = ?').get(userId, q.concept_id) as StateRow | null;
    const prev = existing ? toState(existing) : null;
    const next = review(prev ?? initialState(now), gradeFromScore(outcome.score), now);
    const attemptId = this.db.transaction(() => {
      this.saveState(userId, q.concept_id, next, now, 'session');
      return this.recordAttempt(userId, q, body, outcome, now, 'session', prev);
    })();
    return {
      attemptId,
      score: outcome.score,
      grade: gradeFromScore(outcome.score),
      gradedBy: outcome.gradedBy,
      canOverride: true,
      unsure: outcome.unsure ?? false,
      covered: outcome.covered,
      missed: outcome.missed,
      feedback: outcome.feedback,
      keyPoints: g.keyPoints,
      correctIndex: q.type === 'mcq' ? q.answer : null,
      explanation: q.explanation,
      sourceUrl: q.source_url,
      next: { state: next.state, dueAt: next.dueAt, intervalDays: next.intervalDays },
    };
  }

  /** Lets the learner correct a grade (for example when the AI graded a correct answer too harshly). */
  overrideAttempt(userId: string, attemptId: number, score: number) {
    if (![0, 0.5, 1].includes(score)) throw new HttpError(400, 'score must be 0, 0.5 or 1');
    const a = this.db.query("SELECT * FROM attempts WHERE id = ? AND user_id = ? AND context = 'session'").get(attemptId, userId) as
      | { id: number; concept_id: string; at: number; prev_state: string | null }
      | null;
    if (!a) throw new HttpError(404, 'Attempt not found');
    const latest = this.db.query('SELECT MAX(id) AS id FROM attempts WHERE user_id = ? AND concept_id = ?').get(userId, a.concept_id) as { id: number };
    if (latest.id !== a.id) throw new HttpError(409, 'Only the most recent attempt on a concept can be corrected');
    const base: ConceptState = a.prev_state ? JSON.parse(a.prev_state) : initialState(a.at);
    const next = review(base, gradeFromScore(score), a.at);
    this.saveState(userId, a.concept_id, next, a.at, 'session');
    this.db.query("UPDATE attempts SET score = ?, graded_by = 'override' WHERE id = ?").run(score, a.id);
    return { attemptId: a.id, score, grade: gradeFromScore(score), next: { state: next.state, dueAt: next.dueAt, intervalDays: next.intervalDays } };
  }

  // ---------- entrance test ----------

  private picker(): Picker {
    return {
      probe: (conceptId, asked) => {
        const qs = this.questionsFor(conceptId).filter((q) => !asked.includes(q.id));
        return (qs.find((q) => q.type === 'mcq') ?? qs[0])?.id ?? null;
      },
      confirm: (conceptId, asked) => {
        const qs = this.questionsFor(conceptId).filter((q) => !asked.includes(q.id));
        return (qs.find((q) => q.type === 'free_text') ?? qs.find((q) => q.type === 'application'))?.id ?? null;
      },
    };
  }

  placementStart(userId: string, courseId: string, level: 'beginner' | 'some') {
    const now = this.clock();
    if (!this.db.query('SELECT 1 FROM courses WHERE id = ?').get(courseId)) throw new HttpError(404, 'Unknown course');
    if (level === 'beginner') {
      const r = this.db
        .query(`INSERT INTO placement_runs (user_id, course_id, started_at, finished_at, state, result, mode, status, updated_at)
                VALUES (?, ?, ?, ?, '{}', '[]', 'beginner', 'skipped', ?)`)
        .run(userId, courseId, now, now, now);
      return { runId: Number(r.lastInsertRowid), done: true as const, result: [] };
    }
    const bySession = new Map<string, { id: string; title: string; concepts: string[] }>();
    for (const c of this.playable(courseId)) {
      if (c.gate === 'mastery') continue; // scenario sessions are not part of the entrance test
      if (!bySession.has(c.session_id)) bySession.set(c.session_id, { id: c.session_id, title: c.session_title, concepts: [] });
      bySession.get(c.session_id)!.concepts.push(c.id);
    }
    const state = initPlacement([...bySession.values()]);
    const pending = advance(state, this.picker());
    const r = this.db
      .query(`INSERT INTO placement_runs (user_id, course_id, started_at, finished_at, state, result, status, updated_at)
              VALUES (?, ?, ?, ?, ?, ?, ?, ?)`)
      .run(userId, courseId, now, pending ? null : now, JSON.stringify(state), pending ? null : '[]',
        pending ? 'in_progress' : 'completed', now);
    const runId = Number(r.lastInsertRowid);
    if (!pending) return { runId, done: true as const, result: [] };
    return { runId, done: false as const, answered: 0, question: this.publicQuestion(this.questionRow(pending.questionId)) };
  }

  private questionRow(id: string): QuestionRow {
    return this.db.query('SELECT * FROM questions WHERE id = ?').get(id) as QuestionRow;
  }

  async placementAnswer(userId: string, body: AnswerBody & { runId?: number }) {
    const run = this.db
      .query(`SELECT * FROM placement_runs WHERE id = ? AND user_id = ? AND finished_at IS NULL
              AND assessment_version = 1 AND status = 'in_progress'`)
      .get(body.runId ?? -1, userId) as { id: number; course_id: string; state: string } | null;
    if (!run) throw new HttpError(404, 'No active entrance test with that id');
    const state: PState = JSON.parse(run.state);
    if (!state.pending || state.pending.questionId !== body.questionId) throw new HttpError(400, 'That is not the current question');
    const q = this.loadQuestion(body);
    const outcome = await this.grade(q, body);
    if ('needsSelfGrade' in outcome) {
      return this.selfGradeResponse(outcome, gradable(q).keyPoints ?? [], q.source_url);
    }
    const now = this.clock();
    const step = state.pending.kind === 'probe' ? 'probe' : 'confirmation';
    record(state, outcome.score);
    const pending = advance(state, this.picker());
    const res = pending ? null : results(state);

    // Grading may have awaited an external provider. Advance only if the saved
    // question is still current, and commit the answer and any credits together.
    this.db.transaction(() => {
      const changed = this.db.query(`UPDATE placement_runs
        SET state = ?, finished_at = ?, result = ?, status = ?, updated_at = ?
        WHERE id = ? AND user_id = ? AND assessment_version = 1 AND status = 'in_progress' AND state = ?`)
        .run(JSON.stringify(state), res ? now : null, res ? JSON.stringify(res) : null,
          res ? 'completed' : 'in_progress', now, run.id, userId, run.state);
      if (!changed.changes) throw new HttpError(409, 'This assessment has already advanced.');
      this.recordAttempt(userId, q, body, outcome, now, 'placement', null, { id: run.id, step });
      if (res) {
        const states = this.statesMap(userId);
        for (const r of res) {
          if (r.level !== 'unknown' && !states.has(r.conceptId)) {
            this.saveState(userId, r.conceptId, fromPlacement(r.level, now), now, 'placement');
          }
        }
      }
    }).immediate();

    if (!res) {
      return { done: false as const, answered: state.asked.length - 1, question: this.publicQuestion(this.questionRow(pending!.questionId)) };
    }
    const info = new Map((this.db.query('SELECT * FROM concepts WHERE course_id = ?').all(run.course_id) as ConceptRow[]).map((c) => [c.id, c]));
    return {
      done: true as const,
      result: res.map((r) => ({ ...r, title: info.get(r.conceptId)?.title ?? r.conceptId, sessionTitle: info.get(r.conceptId)?.session_title ?? '' })),
    };
  }
}
