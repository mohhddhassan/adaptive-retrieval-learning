import { beforeEach, describe, expect, test } from 'bun:test';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import type { Database } from 'bun:sqlite';
import { flattenCurriculum, loadCourses, syncContent } from '../src/content';
import { openDb } from '../src/db';
import { Engine, HttpError } from '../src/engine';

const coursesDir = path.resolve(import.meta.dir, '../../courses');
const DAY = 86_400_000;
let db: Database;
let now: number;
let engine: Engine;
const make = (allowUnreviewed = true) => new Engine(db, { allowUnreviewed, dailyNewCap: 3, llm: null, clock: () => now });
const correctChoice = (qid: string) => (db.query('SELECT answer FROM questions WHERE id = ?').get(qid) as { answer: number }).answer;

beforeEach(() => {
  db = openDb(':memory:');
  syncContent(db, loadCourses(coursesDir));
  now = new Date(2026, 11, 19, 9, 0, 0).getTime();
  engine = make();
});

describe('content', () => {
  test('the ClickHouse curriculum flattens to 31 concepts with unique ids', () => {
    const [course] = loadCourses(coursesDir);
    expect(course.id).toBe('clickhouse');
    expect(course.concepts.length).toBe(31);
    expect(new Set(course.concepts.map((c) => c.id)).size).toBe(31);
  });

  test('flattenCurriculum uses the course and leaf keys for nested and flat concepts', () => {
    const doc = { course: { id: 'demo' }, sessions: [{ id: 's', title: 'S', topics: [{ id: 't', title: 'T', subtopics: [{ id: 'x', title: 'X' }] }, { id: 'u', title: 'U' }] }] };
    expect(flattenCurriculum(doc).map((c) => c.id)).toEqual(['demo.x', 'demo.u']);
  });

  test('reviewed-only mode serves the course and preserves progress after a content reload', async () => {
    const strict = make(false);
    const dash = strict.dashboard('clickhouse', 'u');
    expect(dash.summary.playableCount).toBe(31);
    expect(dash.summary.draftQuestionCount).toBe(0);
    const item: any = strict.nextItem('clickhouse', 'u');
    expect(item.learn.reviewed).toBe(true);
    expect(item.question.reviewed).toBe(true);
    await strict.answer('u', { questionId: item.question.id, choice: correctChoice(item.question.id) });
    const prior = strict.dashboard('clickhouse', 'u');
    const state = db.query('SELECT * FROM concept_state').all();
    const attempts = db.query('SELECT * FROM attempts').all();
    expect(state).toHaveLength(1);
    expect(attempts).toHaveLength(1);
    syncContent(db, loadCourses(coursesDir));
    expect(db.query('SELECT * FROM concept_state').all()).toEqual(state);
    expect(db.query('SELECT * FROM attempts').all()).toEqual(attempts);
    expect(make(false).dashboard('clickhouse', 'u')).toEqual(prior);
  });

  test('draft filtering still applies to individual questions and entire draft concepts', async () => {
    const strict = make(false);
    const item: any = strict.nextItem('clickhouse', 'u');
    db.query('UPDATE questions SET reviewed = 0 WHERE id = ?').run(item.question.id);
    expect(engine.dashboard('clickhouse', 'u').summary.draftQuestionCount).toBe(1);
    expect(strict.dashboard('clickhouse', 'u').sessions[0].concepts[0].questionCount).toBe(4);
    await expect(strict.answer('u', { questionId: item.question.id, choice: 0 })).rejects.toThrow('Unknown question');
    db.run('UPDATE questions SET reviewed = 0');
    expect(strict.dashboard('clickhouse', 'u').summary.playableCount).toBe(0);
    expect(engine.dashboard('clickhouse', 'u').summary.playableCount).toBe(31);
  });
});

describe('session flow', () => {
  test('a new learner starts with the first concept, learn step first', () => {
    const item: any = engine.nextItem('clickhouse', 'u');
    expect(item.kind).toBe('new');
    expect(item.concept.id).toBe('clickhouse.introduction');
    expect(item.learn.summary.length).toBeGreaterThan(20);
    expect(item.question.type).toBe('mcq');
    expect(item.question.answer).toBeUndefined(); // answers are never sent to the client
  });

  test('answering schedules the concept, unlocks the next one and later brings it back for review', async () => {
    const item: any = engine.nextItem('clickhouse', 'u');
    const res: any = await engine.answer('u', { questionId: item.question.id, choice: correctChoice(item.question.id) });
    expect(res.score).toBe(1);
    expect(res.next.dueAt).toBeGreaterThan(now);
    const dash = engine.dashboard('clickhouse', 'u');
    expect(dash.sessions[0].concepts[0].status).toBe('learning');
    const second: any = engine.nextItem('clickhouse', 'u');
    expect(second.concept.id).toBe('clickhouse.first-queries');
    now += 4 * DAY; // an easy first answer is scheduled 3 days out
    const due: any = engine.nextItem('clickhouse', 'u');
    expect(due.kind).toBe('review');
    expect(due.concept.id).toBe('clickhouse.introduction');
  });

  test('the daily cap on new concepts is enforced', async () => {
    for (let i = 0; i < 3; i++) {
      const item: any = engine.nextItem('clickhouse', 'u');
      await engine.answer('u', { questionId: item.question.id, choice: correctChoice(item.question.id) });
    }
    const item: any = engine.nextItem('clickhouse', 'u');
    expect(item.kind).toBe('done');
    expect(item.capReached).toBe(true);
    expect(engine.dashboard('clickhouse', 'u').summary.newAvailable).toBe(0);
  });

  test('free-text without an LLM asks for self-grading, then records it', async () => {
    const item: any = engine.nextItem('clickhouse', 'u', 'clickhouse.introduction');
    const free = db.query("SELECT id FROM questions WHERE concept_id = ? AND type = 'free_text' LIMIT 1").get('clickhouse.introduction') as { id: string };
    const first: any = await engine.answer('u', { questionId: free.id, text: 'columns are stored together' });
    expect(first.needsSelfGrade).toBe(true);
    expect(first.reason).toBe('no_grader');
    expect(first.keyPoints.length).toBeGreaterThan(0);
    expect(engine.dashboard('clickhouse', 'u').summary.newToday).toBe(0);
    const second: any = await engine.answer('u', { questionId: free.id, text: 'columns are stored together', selfScore: 0.5 });
    expect(second.score).toBe(0.5);
    expect(second.gradedBy).toBe('self');
    expect(engine.dashboard('clickhouse', 'u').summary.newToday).toBe(1);
    expect(item.kind).toBe('new');
  });

  test('a grade can be overridden, which recomputes the schedule', async () => {
    const item: any = engine.nextItem('clickhouse', 'u');
    const wrong = (correctChoice(item.question.id) + 1) % 4;
    const res: any = await engine.answer('u', { questionId: item.question.id, choice: wrong });
    expect(res.score).toBe(0);
    const fixed: any = engine.overrideAttempt('u', res.attemptId, 1);
    expect(fixed.next.intervalDays).toBeGreaterThanOrEqual(1);
    expect(engine.dashboard('clickhouse', 'u').summary.newToday).toBe(1);
    expect(() => engine.overrideAttempt('u', res.attemptId, 0.3)).toThrow(HttpError);
  });

  test('users do not see each other\'s progress', async () => {
    const item: any = engine.nextItem('clickhouse', 'a');
    await engine.answer('a', { questionId: item.question.id, choice: 0 });
    expect(engine.dashboard('clickhouse', 'b').sessions[0].concepts[0].status).toBe('unseen');
  });
});

describe('entrance test', () => {
  test('"brand new" skips the test and marks it done', () => {
    const r = engine.placementStart('u', 'clickhouse', 'beginner');
    expect(r.done).toBe(true);
    expect(engine.dashboard('clickhouse', 'u').summary.hasPlacement).toBe(true);
  });

  async function takePlacement(confirmation: 0 | 1) {
    let step: any = engine.placementStart('u', 'clickhouse', 'some');
    const runId = step.runId;
    let guard = 0;
    while (!step.done && guard++ < 30) {
      const q = step.question;
      step =
        q.type === 'mcq'
          ? await engine.placementAnswer('u', { runId, questionId: q.id, choice: correctChoice(q.id) })
          : await engine.placementAnswer('u', { runId, questionId: q.id, text: 'test answer', selfScore: confirmation });
    }
    expect(step.done).toBe(true);
    return step;
  }

  test('a learner who answers everything correctly is credited with the concepts', async () => {
    const step = await takePlacement(1);
    expect(step.result.filter((r: any) => r.level === 'known').length).toBe(21); // scenario session is not part of the test
    const dash = engine.dashboard('clickhouse', 'u');
    expect(dash.sessions[0].concepts.find((c: any) => c.id === 'clickhouse.introduction').status).toBe('review');
    expect(dash.summary.hasPlacement).toBe(true);
    expect(dash.summary.newToday).toBe(0);
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('new');
  });

  test('shaky credits, subsequent reviews and grade corrections consume no allowance', async () => {
    await takePlacement(0);
    expect(engine.dashboard('clickhouse', 'u').summary).toMatchObject({ dueCount: 21, newToday: 0 });
    const item = engine.nextItem('clickhouse', 'u');
    if (item.kind !== 'review') throw new Error('Expected an immediate review');
    now += 60_000;
    const answer = await engine.answer('u', { questionId: item.question.id, choice: null });
    if ('needsSelfGrade' in answer) throw new Error('Expected a graded MCQ');
    engine.overrideAttempt('u', answer.attemptId, 1);
    expect(engine.dashboard('clickhouse', 'u').summary.newToday).toBe(0);
    const row = db.query('SELECT introduced_at, introduced_via FROM concept_state WHERE concept_id = ?').get(item.concept.id);
    expect(row).toEqual({ introduced_at: now - 60_000, introduced_via: 'placement' });
  });

  test('a placement retake preserves an existing session introduction', async () => {
    await engine.answer('u', { questionId: 'clickhouse.introduction.q1', choice: null });
    now += 60_000;
    await takePlacement(1);
    await takePlacement(1);
    expect(engine.dashboard('clickhouse', 'u').summary.newToday).toBe(1);
  });
});

describe('daily allowance', () => {
  const summary = () => engine.dashboard('clickhouse', 'u').summary;

  test('switching limits preserves introductions, due reviews and unlock rules', async () => {
    engine.savePreferences('u', { dailyLimitEnabled: false, dailyNewCap: 2 });
    for (let i = 0; i < 4; i++) {
      const item = engine.nextItem('clickhouse', 'u');
      if (item.kind !== 'new') throw new Error('Unexpected limit');
      await engine.answer('u', { questionId: item.question.id, choice: null });
    }
    expect(summary()).toMatchObject({ newToday: 4, remainingToday: null, newAvailable: 1, dailyNewCap: 2 });
    expect(engine.dashboard('clickhouse', 'u').sessions.at(-1).concepts[0].unlocked).toBe(false);
    engine.savePreferences('u', { dailyLimitEnabled: true, dailyNewCap: 2 });
    expect(summary()).toMatchObject({ newToday: 4, remainingToday: 0, newAvailable: 0 });
    expect(engine.nextItem('clickhouse', 'u')).toMatchObject({ kind: 'done', capReached: true });
    expect(engine.nextItem('clickhouse', 'u', 'clickhouse.scenario.too-many-parts').kind).toBe('new');
    engine.savePreferences('u', { dailyLimitEnabled: true, dailyNewCap: 5 });
    expect(summary()).toMatchObject({ newToday: 4, remainingToday: 1, newAvailable: 1 });
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('new');
    now += 10 * 60_000;
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('review');
    engine.savePreferences('u', { dailyLimitEnabled: false, dailyNewCap: 5 });
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('review');
    engine.savePreferences('u', { reset: true });
    expect(summary()).toMatchObject({ newToday: 4, dailyNewCap: 3, remainingToday: 0 });
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('review');
  });

  test('stored overrides survive reopening a database and resetting follows future installation defaults', () => {
    const dir = mkdtempSync(path.join(tmpdir(), 'arl-prefs-'));
    const file = path.join(dir, 'study.db');
    let connection = openDb(file);
    try {
      new Engine(connection, engine.opts).savePreferences('u', { dailyLimitEnabled: false, dailyNewCap: 8 });
      connection.close();
      connection = openDb(file);
      const changed = new Engine(connection, { ...engine.opts, dailyNewCap: 6 });
      expect(changed.preferences('u')).toMatchObject({ dailyLimitEnabled: false, dailyNewCap: 8, defaultDailyNewCap: 6 });
      expect(changed.savePreferences('u', { reset: true })).toMatchObject({ dailyLimitEnabled: true, dailyNewCap: 6 });
      expect(new Engine(connection, engine.opts).preferences('u').dailyNewCap).toBe(3);
    } finally {
      connection.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test('manual introductions count once and remain available beyond the automatic cap', async () => {
    const concepts = loadCourses(coursesDir)[0].concepts.slice(0, 4);
    for (const [i, c] of concepts.entries()) {
      const item = engine.nextItem('clickhouse', 'u', c.id);
      if (item.kind !== 'new') throw new Error('Manual study was blocked');
      expect(summary().newToday).toBe(i);
      const questionId = item.question.id;
      await engine.answer('u', { questionId, choice: correctChoice(questionId) });
      expect(summary().newToday).toBe(i + 1);
      if (i === 2) expect(engine.nextItem('clickhouse', 'u').kind).toBe('done');
    }
    const practice = engine.nextItem('clickhouse', 'u', concepts[0].id);
    if (practice.kind !== 'review') throw new Error('Manual practice was blocked');
    await engine.answer('u', { questionId: practice.question.id, choice: null });
    expect(summary()).toMatchObject({ newToday: 4, newAvailable: 0 });
    expect(engine.nextItem('clickhouse', 'u')).toMatchObject({ kind: 'done', capReached: true });
    now += 10 * 60_000;
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('review');
  });

  test('the limit spans courses for one learner and is independent for another', async () => {
    const c = loadCourses(coursesDir)[0].concepts[0];
    const id = 'other.topic';
    const q = { ...c.questions[0], id: id + '.q1', conceptId: id };
    syncContent(db, [{ id: 'other', title: 'Other', concepts: [{ ...c, id, questions: [q] }] }]);
    engine.savePreferences('u', { dailyLimitEnabled: true, dailyNewCap: 1 });
    await engine.answer('u', { questionId: q.id, choice: q.answer });
    expect(summary()).toMatchObject({ newToday: 1, newAvailable: 0 });
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('done');
    expect(engine.dashboard('clickhouse', 'other-user').summary).toMatchObject({ newToday: 0, dailyNewCap: 3 });
    engine.savePreferences('u', { dailyLimitEnabled: false, dailyNewCap: 1 });
    expect(engine.dashboard('other', 'u').summary).toMatchObject({ remainingToday: null, newToday: 1 });
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('new');
    expect(engine.nextItem('clickhouse', 'other-user').kind).toBe('new');
  });

  test('local midnight resets the allowance and practising an older concept does not spend it', async () => {
    now = new Date(2026, 11, 19, 23, 59, 59, 999).getTime();
    const questionId = 'clickhouse.introduction.q1';
    await engine.answer('u', { questionId, choice: correctChoice(questionId) });
    expect(summary().newToday).toBe(1);
    now += 1;
    expect(summary().newToday).toBe(0);
    await engine.answer('u', { questionId, choice: null });
    expect(summary().newToday).toBe(0);
    await engine.answer('u', { questionId: 'clickhouse.first-queries.q1', choice: null });
    expect(summary().newToday).toBe(1);
    now -= 1;
    expect(summary().newToday).toBe(1); // exclude the introduction at tomorrow's midnight
  });

  test('a failed attempt insert rolls back the introduction', async () => {
    db.exec("CREATE TRIGGER reject_attempt BEFORE INSERT ON attempts BEGIN SELECT RAISE(ABORT, 'rejected'); END");
    await expect(engine.answer('u', { questionId: 'clickhouse.introduction.q1', choice: null })).rejects.toThrow('rejected');
    expect(summary().newToday).toBe(0);
    expect(engine.nextItem('clickhouse', 'u').kind).toBe('new');
  });
});

describe('mastery gate for the scenario capstone', () => {
  test('scenarios stay locked until every earlier concept is in review, then unlock in order', async () => {
    const dash0 = engine.dashboard('clickhouse', 'u');
    const scenarios = () => engine.dashboard('clickhouse', 'u').sessions.at(-1).concepts;
    expect(scenarios()[0].unlocked).toBe(false);
    expect(engine.dashboard('clickhouse', 'u').summary.newAvailable).toBe(1);

    const core = dash0.sessions.slice(0, -1).flatMap((s: any) => s.concepts) as { id: string }[];
    for (const c of core) {
      // two correct answers on separate days take a concept to "review"
      for (let round = 0; round < 2; round++) {
        const item: any = engine.nextItem('clickhouse', 'u', c.id);
        await engine.answer('u', { questionId: item.question.id, choice: item.question.type === 'mcq' ? correctChoice(item.question.id) : undefined, text: 'x', selfScore: 1 });
        now += 2 * DAY;
      }
    }
    const sc = scenarios();
    expect(sc[0].unlocked).toBe(true);
    expect(sc[1].unlocked).toBe(false); // chained: finish the first scenario before the next
    const states = engine.dashboard('clickhouse', 'u').sessions.slice(0, -1).flatMap((s: any) => s.concepts).map((c: any) => c.status);
    expect(states.every((s: string) => s === 'review')).toBe(true);
  });

  test('"Study anyway" opens a locked scenario, which has no learn step', () => {
    const item: any = engine.nextItem('clickhouse', 'u', 'clickhouse.scenario.too-many-parts');
    expect(item.kind).toBe('new');
    expect(item.learn).toBeNull();
    expect(['mcq', 'application']).toContain(item.question.type);
  });

  test('mature reviews switch to scenario (application) questions', async () => {
    const id = 'clickhouse.mergetree.storage';
    for (let i = 0; i < 5; i++) {
      const item: any = engine.nextItem('clickhouse', 'u', id);
      await engine.answer('u', { questionId: item.question.id, choice: item.question.type === 'mcq' ? correctChoice(item.question.id) : undefined, text: 'x', selfScore: 1 });
      now += 30 * DAY;
    }
    const item: any = engine.nextItem('clickhouse', 'u', id);
    expect(item.question.type).toBe('application');
  });
});

describe('database migration', () => {
  test('backfills only unambiguous introductions and preserves history across restarts', () => {
    const dir = mkdtempSync(path.join(tmpdir(), 'arl-quota-'));
    const file = path.join(dir, 'progress.db');
    let disk = openDb(file);
    try {
      // Recreate the previous schema and seed records from the same millisecond.
      disk.exec('ALTER TABLE concept_state DROP COLUMN introduced_via');
      const insert = disk.query(`INSERT INTO concept_state
        (user_id, concept_id, state, ease, interval_days, due_at, last_reviewed_at, lapses, reps, introduced_at)
        VALUES ('u', ?, 'review', 2.5, 3, ?, ?, 1, 2, ?)`);
      for (const id of ['a', 'b', 'c', 'd', 'e']) insert.run(id, now + 3 * DAY, now, now);
      const attempt = disk.query(`INSERT INTO attempts (user_id, question_id, concept_id, at, score, graded_by, context, prev_state)
        VALUES (?, 'q1', ?, ?, 1, 'auto', 'session', ?)`);
      attempt.run('u', 'a', now, null);
      attempt.run('u', 'b', now, '{}'); // a review, not a new introduction
      attempt.run('u', 'c', now + 1, null); // different time
      attempt.run('other', 'c', now, null);
      attempt.run('u', 'd', now, null); // conflicting evidence
      const run = disk.query(`INSERT INTO placement_runs (user_id, course_id, started_at, finished_at, state, result)
        VALUES ('u', 'clickhouse', ?, ?, '{}', ?)`);
      run.run(now - 1, now, JSON.stringify([
        { conceptId: 'b', level: 'known' }, { conceptId: 'c', level: 'unknown' },
        { conceptId: 'd', level: 'known' }, { conceptId: 'e', level: 'shaky' },
      ]));
      run.run(now, null, null);
      run.run(now, now, 'invalid json');
      const states = () => disk.query('SELECT * FROM concept_state ORDER BY concept_id').all();
      const original = states();
      const attempts = disk.query('SELECT * FROM attempts ORDER BY id').all();
      const runs = disk.query('SELECT * FROM placement_runs ORDER BY id').all();
      const sources = ['session', 'placement', 'legacy', 'legacy', 'placement'];
      const expected = original.map((row, i) => ({ ...(row as object), introduced_via: sources[i] }));
      for (let i = 0; i < 2; i++) {
        disk.close();
        disk = openDb(file);
        expect(states()).toEqual(expected);
        expect(disk.query('SELECT * FROM attempts ORDER BY id').all()).toEqual(attempts);
        expect(disk.query('SELECT * FROM placement_runs ORDER BY id').all()).toEqual(runs);
        expect(() => disk.exec("UPDATE concept_state SET introduced_via = 'other'")).toThrow();
      }
    } finally {
      disk.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test('a database created before the gate column existed is upgraded in place', () => {
    const old = new (require('bun:sqlite').Database)(':memory:');
    old.exec("CREATE TABLE concepts (id TEXT PRIMARY KEY, course_id TEXT NOT NULL, session_id TEXT NOT NULL, session_title TEXT NOT NULL, topic_title TEXT NOT NULL, title TEXT NOT NULL, position INTEGER NOT NULL, learn_summary TEXT, learn_source_urls TEXT, learn_reviewed INTEGER NOT NULL DEFAULT 0)");
    const path = require('node:path').join(require('node:os').tmpdir(), `arl-mig-${Date.now()}.db`);
    const legacy = new (require('bun:sqlite').Database)(path, { create: true });
    legacy.exec("CREATE TABLE concepts (id TEXT PRIMARY KEY, course_id TEXT NOT NULL, session_id TEXT NOT NULL, session_title TEXT NOT NULL, topic_title TEXT NOT NULL, title TEXT NOT NULL, position INTEGER NOT NULL, learn_summary TEXT, learn_source_urls TEXT, learn_reviewed INTEGER NOT NULL DEFAULT 0)");
    legacy.close();
    const migrated = openDb(path);
    const cols = (migrated.query('PRAGMA table_info(concepts)').all() as { name: string }[]).map((c) => c.name);
    expect(cols).toContain('gate');
    syncContent(migrated, loadCourses(coursesDir)); // and content syncs into it without errors
    expect((migrated.query('SELECT COUNT(*) AS n FROM concepts').get() as { n: number }).n).toBe(31);
  });
});
