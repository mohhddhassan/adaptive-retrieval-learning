import { afterEach, beforeEach, expect, test } from 'bun:test';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { flattenCurriculum, loadCourses, syncContent } from '../src/content';
import { openDb, studyDbPath } from '../src/db';
import { Engine } from '../src/engine';

let root: string;
beforeEach(() => {
  root = mkdtempSync(path.join(tmpdir(), 'arl-identity-'));
});
afterEach(() => rmSync(root, { recursive: true, force: true }));

const lesson = { id: 'replication', title: 'Replication' };
const section = { id: 'original', title: 'Original section', topics: [lesson] };
const course = { id: 'demo', title: 'Demo' };
const mcq = { id: 'q1', type: 'mcq', prompt: 'Pick A', reviewed: false, source_url: 'https://example.org/quiz', options: ['A', 'B', 'C'], answer: 0 };
const other = { ...mcq, id: 'q2', prompt: 'Pick B', answer: 1 };

function fixture(folder = 'demo', subject = course) {
  const dir = path.join(root, folder);
  mkdirSync(path.join(dir, 'content'), { recursive: true });
  const curriculum = path.join(dir, 'curriculum.yaml');
  const content = path.join(dir, 'content', 'lesson.yaml');
  writeFileSync(curriculum, JSON.stringify({ course: subject, sessions: [section] }));
  writeFileSync(content, JSON.stringify({ concept: subject.id + '.replication', questions: [mcq, other] }));
  return { curriculum, content };
}

test('moving and renaming a concept preserves its questions, attempt, schedule and daily count on restart', async () => {
  const { curriculum, content } = fixture();
  const file = path.join(root, 'learning.db');
  const opts = { allowUnreviewed: true, dailyNewCap: 3, llm: null, clock: () => Date.UTC(2026, 0, 15, 12) };
  const initial = loadCourses(root);
  const [question, second] = initial[0].concepts[0].questions;
  expect(question.id).toBe('demo.replication.q1');
  let db = openDb(file);
  try {
    syncContent(db, initial);
    await new Engine(db, opts).answer('u', { questionId: question.id, choice: question.answer });
    const state = () => db.query('SELECT * FROM concept_state').all();
    const attempts = () => db.query('SELECT * FROM attempts').all();
    const savedState = state();
    const savedAttempts = attempts();
    expect(savedState).toHaveLength(1);
    expect(savedAttempts).toHaveLength(1);
    db.close();

    const before = { ...section, topics: [{ id: 'basics', title: 'Basics' }] };
    const moved = { id: 'new', title: 'New section', topics: [
      { id: 'group', title: 'Grouping', subtopics: [{ ...lesson, title: 'New title' }] },
    ] };
    writeFileSync(curriculum, JSON.stringify({ course, sessions: [before, moved] }));
    writeFileSync(content, JSON.stringify({ concept: 'demo.replication', questions: [other, mcq] }));
    const updated = loadCourses(root);
    expect(updated[0].concepts[1]).toMatchObject({
      id: 'demo.replication', title: 'New title', sessionId: 'new', position: 2,
    });
    expect(updated[0].concepts[1].questions).toEqual([second, question]);
    db = openDb(studyDbPath(root, file));
    syncContent(db, updated);
    expect(state()).toEqual(savedState);
    expect(attempts()).toEqual(savedAttempts);
    expect(new Engine(db, opts).dashboard('demo', 'u').summary.newToday).toBe(1);
  } finally {
    db.close();
  }
});

test('courses can reuse a leaf and its local question keys without sharing IDs', () => {
  fixture();
  fixture('second', { id: 'sql', title: 'SQL' });
  const questions = loadCourses(root).map((c) => c.concepts[0].questions[0].id);
  expect(questions.sort()).toEqual(['demo.replication.q1', 'sql.replication.q1']);
});

test('a duplicate leaf in different sections and malformed keys fail before sync', () => {
  expect(() => flattenCurriculum({ course, sessions: [section, { ...section, id: 'second' }] })).toThrow('duplicate concept id');
  expect(() => flattenCurriculum({ course, sessions: [section, section] })).toThrow('duplicate session id');
  expect(() => flattenCurriculum({ course: { id: 'a.b' }, sessions: [section] })).toThrow('invalid course id');
  for (const id of [undefined, 'a..b', ' ', 'a/b']) {
    const sessions = [{ ...section, topics: [{ ...lesson, id }] }];
    expect(() => flattenCurriculum({ course, sessions })).toThrow('invalid concept id');
  }
  const { content } = fixture();
  writeFileSync(content, JSON.stringify({ concept: 'demo.replication', questions: [{ ...mcq, id: 'x.q1' }] }));
  expect(() => loadCourses(root)).toThrow('invalid question id');
});

test('two definitions of the same course or concept file are rejected', () => {
  const { content } = fixture();
  const copy = path.join(path.dirname(content), 'copy.yaml');
  copyFileSync(content, copy);
  expect(() => loadCourses(root)).toThrow('duplicate content');
  rmSync(copy);
  fixture('another');
  expect(() => loadCourses(root)).toThrow('duplicate course id');
});

test('a previous default starts separately and a custom legacy database is protected', () => {
  const old = path.join(root, 'data/arl.db');
  const legacy = openDb(old);
  legacy.exec(`INSERT INTO concepts(id, course_id, session_id, session_title, topic_title, title, position)
    VALUES ('s1.what-is-clickhouse', 'clickhouse', 's1', 'One', 'Intro', 'Intro', 1)`);
  legacy.close();
  const original = readFileSync(old);
  const fresh = studyDbPath(root, old);
  expect(fresh).toBe(path.join(root, 'data/learning.db'));
  const db = openDb(fresh);
  try {
    expect(db.query('SELECT * FROM concepts').all()).toEqual([]);
    expect(db.query('SELECT * FROM concept_state').all()).toEqual([]);
  } finally {
    db.close();
  }
  expect(readFileSync(old)).toEqual(original);
  const custom = path.join(root, 'custom.db');
  copyFileSync(old, custom);
  expect(() => studyDbPath(root, custom)).toThrow('Set DB_PATH to a new file');
  expect(readFileSync(custom)).toEqual(original);
});
