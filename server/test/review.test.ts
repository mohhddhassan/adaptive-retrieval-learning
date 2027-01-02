import { afterEach, describe, expect, test } from 'bun:test';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { loadCourses } from '../src/content';
import { formatConcept, markReviewed, reviewStatus } from '../src/review';

const coursesDir = path.resolve(import.meta.dir, '../../courses');
const sample = path.join(coursesDir, 'clickhouse/content/clickhouse.introduction.yaml');

describe('review helpers', () => {
  const temporary: string[] = [];
  function example() {
    const dir = mkdtempSync(path.join(tmpdir(), 'arl-review-'));
    temporary.push(dir);
    return path.join(dir, 'lesson.yaml');
  }
  afterEach(() => {
    for (const dir of temporary.splice(0)) rmSync(dir, { recursive: true, force: true });
  });

  test('only flags a uniquely longest correct answer and leaves the answer key untouched', () => {
    const file = example();
    const question = { id: 'q1', type: 'mcq', prompt: 'Pick', reviewed: false, source_url: 'https://example.org', answer: 0 };
    for (const options of [['Long', 'A'], ['Long', 'Same'], ['Long', 'Longer']]) {
      writeFileSync(file, JSON.stringify({ concept: 'c.t', questions: [{ ...question, options }] }));
      const text = formatConcept(file);
      expect(text.includes('uniquely longest')).toBe(options[1] === 'A');
      expect(text).toContain('* Long');
    }
  });

  test('review rejects malformed points before displaying or marking a file', () => {
    const file = example();
    const bad = readFileSync(sample, 'utf8').replace(/key_points:\n +-.*/, 'key_points:\n      - Before: check');
    writeFileSync(file, bad);
    expect(() => formatConcept(file)).toThrow('key_points[0]');
    expect(() => markReviewed(file)).toThrow('key_points[0]');
    expect(readFileSync(file, 'utf8')).toBe(bad);
  });

  test('marking a file preserves quoted examples and comments, and is idempotent', () => {
    const file = example();
    const text = [
      'concept: c.t', '# reviewed: false', 'questions:', '  - id: q1', '    type: application',
      '    prompt: "What does reviewed: false mean?"', '    source_url: https://example.org',
      '    reviewed: false # pending', '    key_points: ["Example: draft"]',
    ].join('\n');
    writeFileSync(file, text);
    expect(markReviewed(file)).toBe(1);
    expect(markReviewed(file)).toBe(0);
    expect(readFileSync(file, 'utf8')).toBe(text.replace('false # pending', 'true # pending'));
  });

  test('status shows no remaining ClickHouse drafts', () => {
    const rows = reviewStatus(coursesDir).filter((r) => r.concept.startsWith('clickhouse.'));
    expect(rows.length).toBe(31);
    expect(rows.reduce((n, r) => n + r.questions, 0)).toBe(135);
    expect(rows.filter((r) => r.hasLesson)).toHaveLength(21);
    expect(rows.filter((r) => r.learnUnreviewed || r.unreviewedQuestions)).toEqual([]);
  });

  test('show prints the learn step, sources, options with the marked answer, and key points', () => {
    const text = formatConcept(sample);
    expect(text).toContain('LEARN STEP (reviewed)');
    expect(text).toContain('source: https://clickhouse.com/docs/');
    expect(text).toContain('* Column-oriented storage for analytical workloads');
    expect(text).toContain('key points a good answer covers:');
  });

  test('status counts draft questions and lessons independently on a temporary course', () => {
    const root = path.dirname(example());
    const dir = path.join(root, 'demo', 'content');
    mkdirSync(dir, { recursive: true });
    const copy = path.join(dir, 'sample.yaml');
    const original = readFileSync(sample, 'utf8');
    const draft = original.replace(/^  reviewed: true$/m, '  reviewed: false')
      .replace(/^    reviewed: true$/m, '    reviewed: false');
    writeFileSync(copy, '# DRAFT fixture\n' + draft);
    expect(reviewStatus(root)[0]).toMatchObject({ questions: 5, unreviewedQuestions: 1, learnUnreviewed: true });
    expect(formatConcept(copy)).toContain('LEARN STEP (draft)');
    expect(markReviewed(copy, '2026-12-22')).toBe(2);
    expect(markReviewed(copy)).toBe(0);
    expect(reviewStatus(root)[0]).toMatchObject({ unreviewedQuestions: 0, learnUnreviewed: false });
    expect(readFileSync(copy, 'utf8')).toBe('# Reviewed by the author on 2026-12-22.\n' + original);
    expect(readFileSync(sample, 'utf8')).toBe(original);
  });
});
