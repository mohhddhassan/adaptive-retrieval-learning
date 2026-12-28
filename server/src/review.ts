// Helpers for the human review pass: see what is still unreviewed, read one concept's content, and mark it reviewed.
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { parse } from 'yaml';

export interface ReviewRow { concept: string; file: string; questions: number; unreviewedQuestions: number; learnUnreviewed: boolean }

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
    const doc = parse(readFileSync(file, 'utf8'));
    const qs: any[] = doc.questions ?? [];
    return {
      concept: doc.concept, file, questions: qs.length,
      unreviewedQuestions: qs.filter((q) => q.reviewed !== true).length,
      learnUnreviewed: !!doc.learn && doc.learn.reviewed !== true,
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
  const n = (text.match(/reviewed:\s*false/g) ?? []).length;
  const next = text
    .replace(/reviewed:\s*false/g, 'reviewed: true')
    .replace(/^# DRAFT.*$/m, `# Reviewed by the author on ${today}.`);
  writeFileSync(file, next);
  return n;
}

export function formatConcept(file: string): string {
  const doc = parse(readFileSync(file, 'utf8'));
  const lines: string[] = [`Concept: ${doc.concept}`, ''];
  if (doc.learn) {
    lines.push('LEARN STEP', ...(doc.learn.source_urls ?? []).map((u: string) => `  source: ${u}`), '', doc.learn.summary.trim(), '');
  }
  (doc.questions ?? []).forEach((q: any, i: number) => {
    lines.push(`QUESTION ${i + 1} [${q.type}, difficulty ${q.difficulty}] ${q.reviewed === true ? '(reviewed)' : '(draft)'}`, `  source: ${q.source_url}`, `  ${String(q.prompt).trim()}`);
    if (q.type === 'mcq') {
      q.options.forEach((o: string, k: number) => lines.push(`   ${k === q.answer ? '*' : ' '} ${o}`));
      lines.push('  (* = marked correct; display order is shuffled in the app)');
      if (q.explanation) lines.push(`  why: ${q.explanation}`);
    } else {
      lines.push('  key points a good answer covers:', ...q.key_points.map((k: string) => `   - ${k}`));
    }
    lines.push('');
  });
  return lines.join('\n');
}
