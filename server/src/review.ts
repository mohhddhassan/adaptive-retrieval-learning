// Helpers for the human review pass: see what is still unreviewed, read one concept's content, and mark it reviewed.
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { isScalar, parse, parseDocument } from 'yaml';
import { parseContent, type QuestionDef } from './content';

export interface ReviewRow {
  concept: string;
  file: string;
  questions: number;
  unreviewedQuestions: number;
  hasLesson: boolean;
  learnUnreviewed: boolean;
  mcqs: number;
  longestCorrect: number;
}

function readContent(file: string) {
  return parseContent(file, parse(readFileSync(file, 'utf8')));
}

// A possible clue for learners. Ties do not count, and this never changes a grade or review status.
function longestCorrect(q: QuestionDef): boolean {
  const { options, answer } = q;
  if (!options || answer === null) return false;
  return options.every((option, i) => i === answer || option.length < options[answer].length);
}

export function contentFiles(coursesDir: string): string[] {
  const out: string[] = [];
  for (const course of readdirSync(coursesDir, { withFileTypes: true })) {
    const dir = path.join(coursesDir, course.name, 'content');
    if (course.isDirectory() && existsSync(dir)) {
      for (const f of readdirSync(dir).filter((n) => n.endsWith('.yaml')).sort()) out.push(path.join(dir, f));
    }
  }
  return out;
}

export function reviewStatus(coursesDir: string): ReviewRow[] {
  return contentFiles(coursesDir).map((file) => {
    const doc = readContent(file);
    const qs = doc.questions;
    return {
      concept: doc.concept, file, questions: qs.length,
      unreviewedQuestions: qs.filter((q) => q.reviewed !== true).length,
      hasLesson: !!doc.learn,
      learnUnreviewed: !!doc.learn && !doc.learn.reviewed,
      mcqs: qs.filter((q) => q.type === 'mcq').length,
      longestCorrect: qs.filter(longestCorrect).length,
    };
  });
}

export function findFile(coursesDir: string, concept: string): string {
  const f = contentFiles(coursesDir).find((file) => parse(readFileSync(file, 'utf8')).concept === concept);
  if (!f) throw new Error(`No content file for concept "${concept}"`);
  return f;
}

/** Marks every item in ONE concept file as reviewed. Returns how many flags changed. */
export function markReviewed(file: string, today = new Date().toISOString().slice(0, 10)): number {
  const text = readFileSync(file, 'utf8');
  const yaml = parseDocument(text);
  if (yaml.errors.length) throw yaml.errors[0];
  const doc = parseContent(file, yaml.toJS());
  // Edit just the boolean tokens. A lesson or prompt may itself contain "reviewed: false".
  const ranges: [number, number][] = [];
  function collect(keys: (string | number)[]) {
    const node = yaml.getIn([...keys, 'reviewed'], true);
    if (!isScalar(node) || !node.range) throw new Error(`${file}: expected an explicit reviewed flag`);
    if (node.value === false) ranges.push([node.range[0], node.range[1]]);
  }
  if (doc.learn) collect(['learn']);
  doc.questions.forEach((_, i) => collect(['questions', i]));
  if (!ranges.length) return 0;
  let next = text;
  for (const [start, end] of ranges.sort((a, b) => b[0] - a[0])) {
    next = next.slice(0, start) + 'true' + next.slice(end);
  }
  next = next.replace(/^# DRAFT[^\r\n]*/, `# Reviewed by the author on ${today}.`);
  writeFileSync(file, next);
  return ranges.length;
}

export function formatConcept(file: string): string {
  const doc = readContent(file);
  const lines: string[] = [`Concept: ${doc.concept}`, ''];
  if (doc.learn) {
    lines.push(`LEARN STEP (${doc.learn.reviewed ? 'reviewed' : 'draft'})`, ...doc.learn.sourceUrls.map((u) => `  source: ${u}`), '', doc.learn.summary.trim(), '');
  }
  doc.questions.forEach((q, i) => {
    lines.push(`QUESTION ${i + 1} [${q.type}, difficulty ${q.difficulty}] ${q.reviewed ? '(reviewed)' : '(draft)'}`,
      `  id: ${q.id}`, `  source: ${q.sourceUrl}`, `  ${q.prompt}`);
    if (q.options) {
      q.options.forEach((o: string, k: number) => lines.push(`   ${k === q.answer ? '*' : ' '} ${o}`));
      lines.push('  (* = marked correct; display order is shuffled in the app)');
      if (longestCorrect(q)) lines.push('  Review note: the correct option is uniquely longest.');
      if (q.explanation) lines.push(`  why: ${q.explanation}`);
    } else if (q.keyPoints) {
      lines.push('  key points a good answer covers:', ...q.keyPoints.map((k) => `   - ${k}`));
    }
    lines.push('');
  });
  return lines.join('\n');
}
