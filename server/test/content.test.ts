import { describe, expect, test } from 'bun:test';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { loadCourses, shuffleOptions } from '../src/content';

const coursesDir = path.resolve(import.meta.dir, '../../courses');
const [course] = loadCourses(coursesDir);
const scenario = course.concepts.filter((c) => c.gate === 'mastery');
const core = course.concepts.filter((c) => c.gate !== 'mastery');

describe('the bundled ClickHouse course', () => {
  test('every one of the 31 concepts has content', () => {
    expect(course.concepts.filter((c) => c.questions.length === 0).map((c) => c.id)).toEqual([]);
  });

  test('every core concept has a learn step with a source, and at least 3 questions', () => {
    for (const c of core) {
      expect(c.learn, c.id).not.toBeNull();
      expect(c.learn!.sourceUrls.length, c.id).toBeGreaterThan(0);
      expect(c.learn!.sourceUrls.every((u) => u.startsWith('https://clickhouse.com/docs/')), c.id).toBe(true);
      expect(c.questions.length, c.id).toBeGreaterThanOrEqual(4);
    }
  });

  test('every core concept ends with a scenario (application) question for mature reviews', () => {
    for (const c of core) expect(c.questions.some((q) => q.type === 'application'), c.id).toBe(true);
  });

  test('every concept mixes question types so the difficulty ladder has rungs', () => {
    for (const c of core) {
      expect(c.questions.some((q) => q.type === 'mcq'), `${c.id} mcq`).toBe(true);
      expect(c.questions.some((q) => q.type === 'free_text' || q.type === 'application'), `${c.id} written`).toBe(true);
    }
  });

  test('scenario concepts have no learn step and are all scenario-style', () => {
    expect(scenario.length).toBe(10);
    for (const c of scenario) {
      expect(c.learn, c.id).toBeNull();
      expect(c.questions.filter((q) => q.type === 'application').length, c.id).toBeGreaterThanOrEqual(2);
      expect(c.questions.some((q) => q.type === 'mcq'), c.id).toBe(true);
    }
  });

  test('every question cites a docs page, and rubrics are not empty', () => {
    for (const c of course.concepts) {
      for (const q of c.questions) {
        expect(q.sourceUrl?.startsWith('https://clickhouse.com/docs/'), q.id).toBe(true);
        if (q.type !== 'mcq') expect(q.keyPoints!.length, q.id).toBeGreaterThanOrEqual(2);
        else {
          expect(new Set(q.options).size, `${q.id} duplicate options`).toBe(q.options!.length);
          expect(q.explanation, q.id).toBeTruthy();
        }
      }
    }
  });

  test('question ids and prompts are unique', () => {
    const all = course.concepts.flatMap((c) => c.questions);
    expect(all).toHaveLength(135);
    expect(new Set(all.map((q) => q.id)).size).toBe(all.length);
    expect(new Set(all.map((q) => q.prompt)).size).toBe(all.length);
  });

  test('correct answers are spread across positions rather than always first', () => {
    const mcqs = course.concepts.flatMap((c) => c.questions).filter((q) => q.type === 'mcq');
    const counts = [0, 1, 2, 3].map((i) => mcqs.filter((q) => q.answer === i).length);
    for (const n of counts) expect(n / mcqs.length).toBeLessThan(0.45);
    for (const n of counts) expect(n).toBeGreaterThan(0);
  });

  test('all content is still flagged as draft until a human reviews it', () => {
    const reviewed = course.concepts.flatMap((c) => c.questions).filter((q) => q.reviewed);
    expect(reviewed.length).toBe(0);
  });
});

describe('shuffleOptions', () => {
  test('is deterministic and keeps track of the right answer', () => {
    const opts = ['right', 'b', 'c', 'd'];
    const a = shuffleOptions('x.q1', opts, 0);
    const b = shuffleOptions('x.q1', opts, 0);
    expect(a).toEqual(b);
    expect(a.options[a.answer]).toBe('right');
    expect([...a.options].sort()).toEqual([...opts].sort());
  });
});

describe('content validation reports the file and field', () => {
  function tmpCourse(content: string) {
    const dir = mkdtempSync(path.join(tmpdir(), 'arl-'));
    mkdirSync(path.join(dir, 'c', 'content'), { recursive: true });
    writeFileSync(path.join(dir, 'c', 'curriculum.yaml'), 'course: {id: c, title: C}\nsessions:\n  - id: s\n    title: S\n    topics: [{id: t, title: T}]\n');
    writeFileSync(path.join(dir, 'c', 'content', 'c.t.yaml'), content);
    return dir;
  }
  test('rejects an mcq whose answer index is out of range', () => {
    const dir = tmpCourse('concept: c.t\nquestions:\n  - {id: q, type: mcq, prompt: p, options: [a, b], answer: 5}\n');
    expect(() => loadCourses(dir)).toThrow(/valid option index/);
  });
  test('rejects a written question without key points', () => {
    const dir = tmpCourse('concept: c.t\nquestions:\n  - {id: q, type: free_text, prompt: p}\n');
    expect(() => loadCourses(dir)).toThrow(/key_points/);
  });
  test('rejects content for a concept that is not in the curriculum', () => {
    const dir = tmpCourse('concept: c.unknown\nquestions: []\n');
    expect(() => loadCourses(dir)).toThrow(/not in curriculum/);
  });
  test('rejects duplicate question ids', () => {
    const dir = tmpCourse('concept: c.t\nquestions:\n  - {id: q, type: free_text, prompt: p, key_points: [a]}\n  - {id: q, type: free_text, prompt: p2, key_points: [a]}\n');
    expect(() => loadCourses(dir)).toThrow(/duplicate id/);
  });
});
