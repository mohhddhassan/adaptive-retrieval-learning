import { describe, expect, test } from 'bun:test';
import { copyFileSync, mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { loadCourses } from '../src/content';
import { formatConcept, markReviewed, reviewStatus } from '../src/review';

const coursesDir = path.resolve(import.meta.dir, '../../courses');
const sample = path.join(coursesDir, 'clickhouse/content/clickhouse.introduction.yaml');

describe('review helpers', () => {
  test('status counts every unreviewed question in the bundled course', () => {
    const rows = reviewStatus(coursesDir);
    expect(rows.length).toBe(31);
    expect(rows.reduce((n, r) => n + r.unreviewedQuestions, 0)).toBe(135);
    expect(rows.filter((r) => r.learnUnreviewed).length).toBe(21);
  });

  test('show prints the learn step, sources, options with the marked answer, and key points', () => {
    const text = formatConcept(sample);
    expect(text).toContain('LEARN STEP');
    expect(text).toContain('source: https://clickhouse.com/docs/');
    expect(text).toContain('* A column-oriented SQL system');
    expect(text).toContain('key points a good answer covers:');
  });

  test('mark flips only the file it is given, and the result still loads', () => {
    const dir = mkdtempSync(path.join(tmpdir(), 'arl-review-'));
    const copy = path.join(dir, 'clickhouse.introduction.yaml');
    copyFileSync(sample, copy);
    const changed = markReviewed(copy, '2026-12-22');
    expect(changed).toBe(6); // learn step + 5 questions
    const text = readFileSync(copy, 'utf8');
    expect(text).not.toContain('reviewed: false');
    expect(text).toContain('# Reviewed by the author on 2026-12-22.');
    // the original is untouched
    expect(readFileSync(sample, 'utf8')).toContain('reviewed: false');
    expect(loadCourses(coursesDir).length).toBe(1);
  });
});
