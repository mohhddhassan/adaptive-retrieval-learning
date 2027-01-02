import { afterAll, beforeAll, beforeEach, describe, expect, test } from 'bun:test';
import type { Server } from 'node:http';
import path from 'node:path';
import type { Database } from 'bun:sqlite';
import { createApp } from '../src/app';
import { loadCourses, syncContent } from '../src/content';
import { openDb } from '../src/db';
import { Engine } from '../src/engine';
import type { LLM } from '../src/llm';

const coursesDir = path.resolve(import.meta.dir, '../../courses');
let db: Database;
let server: Server;
let origin = '';
let llmReply = '{"covered":[1,2],"feedback":"ok"}';
const fakeLlm: LLM = { name: 'fake', completeJson: async () => llmReply };

beforeAll(async () => {
  db = openDb(':memory:');
  syncContent(db, loadCourses(coursesDir));
  const engine = new Engine(db, { allowUnreviewed: true, dailyNewCap: 3, llm: fakeLlm });
  const app = createApp(engine);
  await new Promise<void>((resolve) => { server = app.listen(0, '127.0.0.1', () => resolve()); });
  origin = `http://127.0.0.1:${(server.address() as any).port}`;
});
afterAll(() => server.close());
beforeEach(() => { db.exec('DELETE FROM user_preferences; DELETE FROM attempts; DELETE FROM concept_state; DELETE FROM placement_runs;'); llmReply = '{"covered":[1,2],"feedback":"ok"}'; });

const call = async (p: string, init?: RequestInit & { user?: string }) => {
  const res = await fetch(origin + p, { ...init, headers: { 'content-type': 'application/json', 'x-user-id': init?.user ?? 'tester' } });
  return { status: res.status, body: (await res.json()) as any };
};
const post = (p: string, body: unknown, user?: string) => call(p, { method: 'POST', body: JSON.stringify(body), user });
const correct = (qid: string) => (db.query('SELECT answer FROM questions WHERE id = ?').get(qid) as { answer: number }).answer;

describe('read routes', () => {
  test('health reports the grader and content mode', async () => {
    const r = await call('/api/health');
    expect(r.body).toEqual({ ok: true, llm: 'fake', graderError: null, allowUnreviewed: true });
  });
  test('lists the course and builds a dashboard with six sessions', async () => {
    expect((await call('/api/courses')).body).toEqual([{ id: 'clickhouse', title: 'ClickHouse' }]);
    const d = (await call('/api/courses/clickhouse/dashboard')).body;
    expect(d.sessions.map((s: any) => s.concepts.length)).toEqual([2, 5, 6, 5, 3, 10]);
    expect(d.summary.playableCount).toBe(31);
    expect(d.summary.newAvailable).toBe(1);
    expect(d.sessions.at(-1).concepts[0].gated).toBe(true);
    expect(d.sessions.at(-1).concepts[0].unlocked).toBe(false);
  });
  test('unknown course and unknown routes return JSON errors', async () => {
    expect((await call('/api/courses/nope/dashboard')).status).toBe(404);
    expect((await call('/api/does-not-exist')).status).toBe(404);
  });
});

describe('validation', () => {
  test('invalid inputs cannot silently become choices, self-grades or corrections', async () => {
    const questionId = 'clickhouse.introduction.q1';
    const written = { questionId: 'clickhouse.scenario.memory-limit.q2', text: 'Inspect the logs' };
    for (const choice of [undefined, '1', true, []]) {
      expect((await post('/api/session/answer', { questionId, choice })).status).toBe(400);
    }
    for (const selfScore of [null, '1', false, -1, 0.9, 2]) {
      expect((await post('/api/session/answer', { ...written, selfScore })).status).toBe(400);
    }
    expect((await post('/api/session/answer', { ...written, text: {} })).status).toBe(400);
    expect(db.query('SELECT id FROM attempts').all()).toHaveLength(0);
    const { body } = await post('/api/session/answer', { ...written, selfScore: 0.5 });
    for (const score of ['1', null, false]) {
      expect((await post(`/api/attempts/${body.attemptId}/override`, { score })).status).toBe(400);
    }
    expect(db.query('SELECT score FROM attempts').all()).toEqual([{ score: 0.5 }]);
  });

  test('rejects malformed requests with 400s, not 500s', async () => {
    expect((await call('/api/session/next')).status).toBe(400);
    expect((await post('/api/session/answer', {})).status).toBe(400);
    expect((await post('/api/session/answer', { questionId: 'nope' })).status).toBe(404);
    expect((await post('/api/placement/start', { courseId: 'clickhouse', level: 'expert' })).status).toBe(400);
    const next = (await call('/api/session/next?course=clickhouse')).body;
    expect((await post('/api/session/answer', { questionId: next.question.id, choice: 99 })).status).toBe(400);
    expect((await post('/api/session/answer', { questionId: next.question.id, conceptId: 'other', choice: 0 })).status).toBe(400);
  });
  test('malformed JSON is a client error', async () => {
    const res = await fetch(origin + '/api/session/answer', { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{oops' });
    expect(res.status).toBe(400);
    expect(((await res.json()) as any).error).toBe('Invalid request body');
  });
});

describe('a learning session over HTTP', () => {
  test('unusable AI assessments leave both scenarios available for self-grading without consuming quota', async () => {
    llmReply = '{"feedback":"missing the covered list"}';
    const answer = (name: string) => ({ questionId: `clickhouse.scenario.${name}.q2`, text: 'My plan' });
    for (const name of ['memory-limit', 'upgrade']) {
      const { body } = await post('/api/session/answer', answer(name));
      expect(body).toMatchObject({ needsSelfGrade: true, reason: 'error' });
      expect(body.keyPoints).toHaveLength(4);
      expect(body.keyPoints).not.toContain('[object Object]');
    }
    expect(db.query('SELECT id FROM attempts').all()).toHaveLength(0);
    expect(db.query('SELECT * FROM concept_state').all()).toHaveLength(0);
    const dashboard = async () => (await call('/api/courses/clickhouse/dashboard')).body.summary;
    expect((await dashboard()).newToday).toBe(0);
    const result = await post('/api/session/answer', { ...answer('upgrade'), selfScore: 1 });
    expect(result.body).toMatchObject({ gradedBy: 'self', score: 1 });
    expect((await dashboard()).newToday).toBe(1);
    const before = db.query('SELECT * FROM concept_state').all();
    llmReply = '{"covered":[1,5]}';
    expect((await post('/api/session/answer', answer('upgrade'))).body.needsSelfGrade).toBe(true);
    expect(db.query('SELECT * FROM concept_state').all()).toEqual(before);
    expect(db.query('SELECT id FROM attempts').all()).toHaveLength(1);
  });

  test('answer, schedule, override, and per-user isolation', async () => {
    const next = (await call('/api/session/next?course=clickhouse')).body;
    expect(next.kind).toBe('new');
    expect(next.learn.summary).toBeTruthy();
    const wrong = (correct(next.question.id) + 1) % next.question.options.length;
    const a = (await post('/api/session/answer', { questionId: next.question.id, choice: wrong })).body;
    expect(a.score).toBe(0);
    expect(a.next.intervalDays).toBe(0);
    const fixed = (await post(`/api/attempts/${a.attemptId}/override`, { score: 1 })).body;
    expect(fixed.next.intervalDays).toBeGreaterThanOrEqual(1);
    expect((await post(`/api/attempts/${a.attemptId}/override`, { score: 7 })).status).toBe(400);
    expect((await post('/api/attempts/99999/override', { score: 1 })).status).toBe(404);
    const other = (await call('/api/courses/clickhouse/dashboard', { user: 'someone-else' })).body;
    expect(other.sessions[0].concepts[0].status).toBe('unseen');
    const mine = (await call('/api/courses/clickhouse/dashboard')).body;
    expect(mine.sessions[0].concepts[0].status).not.toBe('unseen');
  });

  test('an override is refused once a newer attempt exists', async () => {
    const q1 = (await call('/api/session/next?course=clickhouse&concept=clickhouse.introduction')).body.question;
    const first = (await post('/api/session/answer', { questionId: q1.id, choice: 0 })).body;
    const q2 = (await call('/api/session/next?course=clickhouse&concept=clickhouse.introduction')).body.question;
    await post('/api/session/answer', { questionId: q2.id, choice: 0 });
    expect((await post(`/api/attempts/${first.attemptId}/override`, { score: 1 })).status).toBe(409);
  });

  test('written answers are graded by the AI against the key points, and can be corrected', async () => {
    const free = db.query("SELECT id FROM questions WHERE concept_id = 'clickhouse.introduction' AND type = 'free_text' LIMIT 1").get() as { id: string };
    const r = (await post('/api/session/answer', { questionId: free.id, text: 'columns are stored together so only needed columns are read' })).body;
    expect(r.gradedBy).toBe('ai');
    expect(r.score).toBe(0.5);
    expect(r.covered).toEqual([0, 1]);
    expect(r.missed).toEqual([2, 3]);
    expect(r.keyPoints.length).toBe(4);
    const fixed = (await post(`/api/attempts/${r.attemptId}/override`, { score: 1 })).body;
    expect(fixed.score).toBe(1);
    expect(fixed.grade).toBe('easy');
  });

  test('a broken AI reply asks the learner to self-grade instead of erroring', async () => {
    llmReply = 'not json at all';
    const free = db.query("SELECT id FROM questions WHERE concept_id = 'clickhouse.introduction' AND type = 'free_text' LIMIT 1").get() as { id: string };
    const r = (await post('/api/session/answer', { questionId: free.id, text: 'something' })).body;
    expect(r.needsSelfGrade).toBe(true);
    expect(r.reason).toBe('error');
    expect(r.detail).toContain('not valid JSON');
    expect(r.grader).toBe('fake');
    // the problem is surfaced on the health endpoint and the dashboard so the learner is never left guessing
    expect((await call('/api/health')).body.graderError).toContain('not valid JSON');
    expect((await call('/api/courses/clickhouse/dashboard')).body.summary.graderError).toContain('not valid JSON');
    const done = (await post('/api/session/answer', { questionId: free.id, text: 'something', selfScore: 1 })).body;
    expect(done.gradedBy).toBe('self');
    expect(done.score).toBe(1);
    // and recovers once the grader works again
    llmReply = '{"covered":[1],"feedback":"ok"}';
    await post('/api/session/answer', { questionId: free.id, text: 'something else' });
    expect((await call('/api/health')).body.graderError).toBeNull();
  });
});

describe('entrance test over HTTP', () => {
  test('an invalid AI reply leaves the same written placement question pending', async () => {
    let step = (await post('/api/placement/start', { courseId: 'clickhouse', level: 'some' })).body;
    const runId = step.runId;
    while (!step.done && step.question.type === 'mcq') {
      const questionId = step.question.id;
      step = (await post('/api/placement/answer', { runId, questionId, choice: correct(questionId) })).body;
    }
    expect(step.done).toBe(false);
    const answer = { runId, questionId: step.question.id, text: 'My explanation' };
    const run = () => db.query('SELECT * FROM placement_runs WHERE id = ?').get(runId);
    const before = run();
    const attempts = db.query('SELECT id FROM attempts').all();
    llmReply = '{"covered":[false]}';
    const result = await post('/api/placement/answer', answer);
    expect(result.body).toMatchObject({ needsSelfGrade: true, reason: 'error' });
    expect(run()).toEqual(before);
    expect(db.query('SELECT id FROM attempts').all()).toEqual(attempts);
    const retry = await post('/api/placement/answer', { ...answer, selfScore: 0.5 });
    expect(retry.status).toBe(200);
    expect(run()).not.toEqual(before);
    expect(db.query('SELECT id FROM attempts').all()).toHaveLength(attempts.length + 1);
  });

  test('passing the introductory section makes the first storage lesson available', async () => {
    let step = (await post('/api/placement/start', { courseId: 'clickhouse', level: 'some' })).body;
    const runId = step.runId;
    let n = 0;
    while (!step.done && n++ < 60) {
      const q = step.question;
      // Only the two introductory lessons are familiar.
      const inFoundations = ['clickhouse.introduction', 'clickhouse.first-queries'].includes(q.conceptId);
      step = q.type === 'mcq'
        ? (await post('/api/placement/answer', { runId, questionId: q.id, choice: inFoundations ? correct(q.id) : null })).body
        : (await post('/api/placement/answer', { runId, questionId: q.id, text: 'x', selfScore: inFoundations ? 1 : 0 })).body;
      if (step.needsSelfGrade) step = (await post('/api/placement/answer', { runId, questionId: q.id, text: 'x', selfScore: inFoundations ? 1 : 0 })).body;
    }
    expect(step.done).toBe(true);
    const level = (id: string) => step.result.find((r: any) => r.conceptId === id)?.level;
    expect(level('clickhouse.introduction')).toBe('known');
    expect(level('clickhouse.replication')).toBe('unknown');
    expect(level('clickhouse.scenario.too-many-parts')).toBeUndefined(); // scenarios are never placed
    expect(n).toBeLessThan(25);
    const d = (await call('/api/courses/clickhouse/dashboard')).body;
    expect(d.sessions[0].concepts[0].status).toBe('review');
    expect(d.sessions[1].concepts[0].status).toBe('unseen');
    expect(d.sessions[1].concepts[0].unlocked).toBe(true); // the frontier moved to session 2
    expect(d.summary).toMatchObject({ newToday: 0, newAvailable: 1, dailyNewCap: 3 });
    const next = (await call('/api/session/next?course=clickhouse')).body;
    expect(next.kind).toBe('new');
    expect(next.concept.id).toBe('clickhouse.mergetree.storage');
  });

  test('an answer for the wrong question or a finished run is rejected', async () => {
    const start = (await post('/api/placement/start', { courseId: 'clickhouse', level: 'some' })).body;
    expect((await post('/api/placement/answer', { runId: start.runId, questionId: 'wrong', choice: 0 })).status).toBe(400);
    expect((await post('/api/placement/answer', { runId: 9999, questionId: 'x', choice: 0 })).status).toBe(404);
  });
});

describe('learning preferences', () => {
  const get = (user?: string) => call('/api/preferences', { user });
  const put = (body: unknown, user?: string) => call('/api/preferences', { method: 'PUT', body: JSON.stringify(body), user });
  const defaults = { dailyLimitEnabled: true, dailyNewCap: 3, defaultDailyNewCap: 3, newToday: 0, remainingToday: 3 };

  test('preferences apply immediately and only to the requesting learner', async () => {
    expect((await get()).body).toEqual(defaults);
    const paused = { dailyLimitEnabled: true, dailyNewCap: 0 };
    expect((await put(paused)).body.remainingToday).toBe(0);
    expect((await call('/api/session/next?course=clickhouse')).body.capReached).toBe(true);
    expect((await get('other')).body).toEqual(defaults);
    const unlimited = { dailyLimitEnabled: false, dailyNewCap: 5 };
    expect((await put(unlimited)).body).toMatchObject({ ...unlimited, remainingToday: null });
    expect((await get()).body).toMatchObject(unlimited);
    const dash = (await call('/api/courses/clickhouse/dashboard')).body;
    expect(dash.summary).toMatchObject({ ...unlimited, remainingToday: null, newAvailable: 1 });
    expect((await call('/api/session/next?course=clickhouse')).body.kind).toBe('new');
    expect((await put({ reset: true })).body).toEqual(defaults);
  });

  test('invalid settings and mixed reset requests cannot overwrite a saved limit', async () => {
    const valid = { dailyLimitEnabled: true, dailyNewCap: 7 };
    await put(valid);
    for (const invalid of [
      {}, [], null, { reset: false }, { ...valid, reset: true }, { ...valid, userId: 'other' },
      { dailyNewCap: 3 }, { dailyLimitEnabled: false }, { ...valid, dailyLimitEnabled: 'false' },
      ...[-1, 1.5, '3', null, true, Number.MAX_SAFE_INTEGER + 1].map((dailyNewCap) => ({ ...valid, dailyNewCap })),
    ]) {
      expect((await put(invalid)).status).toBe(400);
    }
    expect((await get()).body).toMatchObject(valid);
  });
});
