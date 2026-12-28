import { beforeEach, describe, expect, test } from 'bun:test';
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

  test('flattenCurriculum keeps subtopic ids nested under their topic', () => {
    const doc = { sessions: [{ id: 's', title: 'S', topics: [{ id: 't', title: 'T', subtopics: [{ id: 'x', title: 'X' }] }, { id: 'u', title: 'U' }] }] };
    expect(flattenCurriculum(doc).map((c) => c.id)).toEqual(['s.t.x', 's.u']);
  });

  test('unreviewed content is hidden unless allowed', () => {
    const strict = make(false);
    expect(strict.dashboard('clickhouse', 'u').summary.playableCount).toBe(0);
    expect(engine.dashboard('clickhouse', 'u').summary.playableCount).toBe(31);
  });
});

describe('session flow', () => {
  test('a new learner starts with the first concept, learn step first', () => {
    const item: any = engine.nextItem('clickhouse', 'u');
    expect(item.kind).toBe('new');
    expect(item.concept.id).toBe('s1.what-is-clickhouse');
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
    expect(second.concept.id).toBe('s1.getting-to-know');
    now += 4 * DAY; // an easy first answer is scheduled 3 days out
    const due: any = engine.nextItem('clickhouse', 'u');
    expect(due.kind).toBe('review');
    expect(due.concept.id).toBe('s1.what-is-clickhouse');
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
    const item: any = engine.nextItem('clickhouse', 'u', 's1.what-is-clickhouse');
    const free = db.query("SELECT id FROM questions WHERE concept_id = ? AND type = 'free_text' LIMIT 1").get('s1.what-is-clickhouse') as { id: string };
    const first: any = await engine.answer('u', { questionId: free.id, text: 'columns are stored together' });
    expect(first.needsSelfGrade).toBe(true);
    expect(first.reason).toBe('no_grader');
    expect(first.keyPoints.length).toBeGreaterThan(0);
    const second: any = await engine.answer('u', { questionId: free.id, text: 'columns are stored together', selfScore: 0.5 });
    expect(second.score).toBe(0.5);
    expect(second.gradedBy).toBe('self');
    expect(item.kind).toBe('new');
  });

  test('a grade can be overridden, which recomputes the schedule', async () => {
    const item: any = engine.nextItem('clickhouse', 'u');
    const wrong = (correctChoice(item.question.id) + 1) % 4;
    const res: any = await engine.answer('u', { questionId: item.question.id, choice: wrong });
    expect(res.score).toBe(0);
    const fixed: any = engine.overrideAttempt('u', res.attemptId, 1);
    expect(fixed.next.intervalDays).toBeGreaterThanOrEqual(1);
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

  test('a learner who answers everything correctly is credited with the concepts', async () => {
    let step: any = engine.placementStart('u', 'clickhouse', 'some');
    const runId = step.runId;
    let guard = 0;
    while (!step.done && guard++ < 30) {
      const q = step.question;
      step =
        q.type === 'mcq'
          ? await engine.placementAnswer('u', { runId, questionId: q.id, choice: correctChoice(q.id) })
          : await engine.placementAnswer('u', { runId, questionId: q.id, text: 'x', selfScore: 1 });
      if (step.needsSelfGrade) step = await engine.placementAnswer('u', { runId, questionId: q.id, text: 'x', selfScore: 1 });
    }
    expect(step.done).toBe(true);
    expect(step.result.filter((r: any) => r.level === 'known').length).toBe(21); // scenario session is not part of the test
    const dash = engine.dashboard('clickhouse', 'u');
    expect(dash.sessions[0].concepts.find((c: any) => c.id === 's1.what-is-clickhouse').status).toBe('review');
    expect(dash.summary.hasPlacement).toBe(true);
  });
});

describe('mastery gate for the scenario capstone', () => {
  test('scenarios stay locked until every earlier concept is in review, then unlock in order', async () => {
    const dash0 = engine.dashboard('clickhouse', 'u');
    const scenarios = () => engine.dashboard('clickhouse', 'u').sessions[4].concepts;
    expect(scenarios()[0].unlocked).toBe(false);
    expect(engine.dashboard('clickhouse', 'u').summary.newAvailable).toBe(1);

    const core = dash0.sessions.slice(0, 4).flatMap((s: any) => s.concepts) as { id: string }[];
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
    const states = engine.dashboard('clickhouse', 'u').sessions.slice(0, 4).flatMap((s: any) => s.concepts).map((c: any) => c.status);
    expect(states.every((s: string) => s === 'review')).toBe(true);
  });

  test('"Study anyway" opens a locked scenario, which has no learn step', () => {
    const item: any = engine.nextItem('clickhouse', 'u', 's5.too-many-parts');
    expect(item.kind).toBe('new');
    expect(item.learn).toBeNull();
    expect(['mcq', 'application']).toContain(item.question.type);
  });

  test('mature reviews switch to scenario (application) questions', async () => {
    const id = 's1.mergetree.how-data-is-stored';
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
