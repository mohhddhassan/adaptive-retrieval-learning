import type { Database } from 'bun:sqlite';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { parse } from 'yaml';
import type { QType } from './grader';

export interface QuestionDef {
  id: string; // globally unique: <conceptId>.<local id>
  conceptId: string;
  type: QType;
  difficulty: number;
  prompt: string;
  options: string[] | null;
  answer: number | null;
  keyPoints: string[] | null;
  explanation: string | null;
  sourceUrl: string | null;
  reviewed: boolean;
}

export interface ConceptDef {
  id: string;
  sessionId: string;
  sessionTitle: string;
  topicTitle: string;
  title: string;
  position: number;
  gate: 'none' | 'mastery';
  learn: { summary: string; sourceUrls: string[]; reviewed: boolean } | null;
  questions: QuestionDef[];
}

export interface CourseDef {
  id: string;
  title: string;
  concepts: ConceptDef[];
}

const QTYPES: QType[] = ['mcq', 'free_text', 'application'];

// Authors tend to write the right option first. Shuffle once, deterministically per question id, so the
// position is stable between runs but does not give the answer away. Set `shuffle: false` to keep the order.
function hashString(s: string): number {
  let h = 2166136261;
  for (const ch of s) {
    h ^= ch.charCodeAt(0);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}
function mulberry32(seed: number): () => number {
  let a = seed;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export function shuffleOptions(id: string, options: string[], answer: number): { options: string[]; answer: number } {
  const order = options.map((_, i) => i);
  const rand = mulberry32(hashString(id));
  for (let i = order.length - 1; i > 0; i--) {
    const j = Math.floor(rand() * (i + 1));
    [order[i], order[j]] = [order[j], order[i]];
  }
  return { options: order.map((i) => options[i]), answer: order.indexOf(answer) };
}

// Dots separate the course, concept and question. Only a concept key can contain dots.
const KEY = /^[a-zA-Z0-9_-]+$/;

/** Position and grouping can change without changing a learner's progress keys. */
export function flattenCurriculum(doc: any, file = 'curriculum.yaml'): Omit<ConceptDef, 'learn' | 'questions'>[] {
  const courseId = doc?.course?.id;
  if (typeof courseId !== 'string' || !KEY.test(courseId)) fail(file, 'invalid course id');
  const seen = new Set<string>();
  const sections = new Set<string>();
  const out: Omit<ConceptDef, 'learn' | 'questions'>[] = [];
  let position = 0;
  for (const s of doc.sessions ?? []) {
    if (typeof s.id !== 'string' || !s.id.trim()) fail(file, 'missing session id');
    if (sections.has(s.id)) fail(file, `duplicate session id "${s.id}"`);
    sections.add(s.id);
    for (const t of s.topics ?? []) {
      const subs: any[] | undefined = t.subtopics?.length ? t.subtopics : undefined;
      for (const leaf of subs ?? [t]) {
        if (typeof leaf.id !== 'string' || !leaf.id.split('.').every((part: string) => KEY.test(part))) {
          fail(file, `invalid concept id in session "${s.id}"`);
        }
        const id = `${courseId}.${leaf.id}`;
        if (seen.has(id)) fail(file, `duplicate concept id "${id}"`);
        seen.add(id);
        position += 1;
        out.push({
          id,
          sessionId: s.id,
          sessionTitle: s.title,
          topicTitle: t.title,
          title: leaf.title,
          position,
          gate: s.gate === 'mastery' ? 'mastery' : 'none',
        });
      }
    }
  }
  return out;
}

function fail(file: string, msg: string): never {
  throw new Error(`${file}: ${msg}`);
}

function textField(file: string, field: string, value: unknown): string {
  if (typeof value !== 'string' || !value.trim() || value.trim() === '[object Object]') {
    const hint = value && typeof value === 'object' ? ' Quote YAML text containing a colon followed by a space.' : '';
    fail(file, `${field} must be a non-empty string.${hint}`);
  }
  return value.trim();
}

function textList(file: string, field: string, values: unknown, minimum: number): string[] {
  if (!Array.isArray(values) || values.length < minimum) {
    fail(file, `${field} needs at least ${minimum} ${minimum === 1 ? 'entry' : 'entries'}`);
  }
  const seen = new Set<string>();
  return values.map((value, i) => {
    const label = `${field}[${i}]`;
    const text = textField(file, label, value);
    const key = text.replace(/\s+/g, ' ').toLowerCase();
    if (seen.has(key)) fail(file, `${label} duplicates an earlier entry`);
    seen.add(key);
    return text;
  });
}

function reviewFlag(file: string, field: string, value: unknown): boolean {
  if (typeof value !== 'boolean') fail(file, `${field}.reviewed must be true or false`);
  return value;
}

function sourceLink(file: string, field: string, value: unknown): string {
  const url = textField(file, field, value);
  if (!/^https?:\/\/[^/\s]+/i.test(url) || /[\s\\]/.test(url) || !URL.canParse(url)) {
    fail(file, `${field} must be an absolute HTTP or HTTPS URL`);
  }
  return url;
}

function parseQuestions(file: string, conceptId: string, raw: any[], shuffle: boolean): QuestionDef[] {
  if (!Array.isArray(raw)) fail(file, 'questions must be a list');
  const seen = new Set<string>();
  return raw.map((q, i) => {
    const where = `question #${i + 1}`;
    const localId = q?.id;
    if (!localId) fail(file, `${where} is missing "id"`);
    if (typeof localId !== 'string' || !KEY.test(localId)) fail(file, `${where}: invalid question id`);
    if (seen.has(localId)) fail(file, `${where}: duplicate id "${localId}"`);
    seen.add(localId);
    if (!QTYPES.includes(q.type)) fail(file, `${where} (${localId}): type must be one of ${QTYPES.join(', ')}`);
    const prompt = textField(file, `${localId}.prompt`, q.prompt);
    const difficulty = q.difficulty === undefined ? 1 : q.difficulty;
    if (!Number.isInteger(difficulty) || difficulty < 1 || difficulty > 5) fail(file, `${localId}: difficulty must be 1-5`);
    let options: string[] | null = null;
    let answer: number | null = null;
    let keyPoints: string[] | null = null;
    if (q.type === 'mcq') {
      const opts = textList(file, `${localId}.options`, q.options, 2);
      const idx = q.answer;
      if (!Number.isInteger(idx) || idx < 0 || idx >= opts.length) fail(file, `${localId}: "answer" must be a valid option index`);
      options = opts;
      answer = idx;
      if (shuffle && q.shuffle !== false) ({ options, answer } = shuffleOptions(`${conceptId}.${localId}`, opts, idx));
    } else {
      keyPoints = textList(file, `${localId}.key_points`, q.key_points, 1);
    }
    return {
      id: `${conceptId}.${localId}`,
      conceptId,
      type: q.type as QType,
      difficulty,
      prompt,
      options,
      answer,
      keyPoints,
      explanation: q.explanation === undefined ? null : textField(file, `${localId}.explanation`, q.explanation),
      sourceUrl: sourceLink(file, `${localId}.source_url`, q.source_url),
      reviewed: reviewFlag(file, localId, q.reviewed),
    };
  });
}

/** Use the same checks when studying and reviewing. Reviewers see the original option order. */
export function parseContent(file: string, doc: any, shuffle = false) {
  const concept = textField(file, 'concept', doc?.concept);
  let learn: ConceptDef['learn'] = null;
  if (doc.learn !== undefined) {
    const lesson = doc.learn;
    const summary = textField(file, 'learn.summary', lesson?.summary);
    const urls = lesson.source_urls === undefined ? [lesson.source_url] : lesson.source_urls;
    if (!Array.isArray(urls) || !urls.length) fail(file, 'learn.source_urls must contain at least one URL');
    learn = {
      summary,
      sourceUrls: urls.map((url, i) => sourceLink(file, `learn.source_urls[${i}]`, url)),
      reviewed: reviewFlag(file, 'learn', lesson.reviewed),
    };
  }
  const questions = parseQuestions(file, concept, doc.questions === undefined ? [] : doc.questions, shuffle);
  return { concept, learn, questions };
}

export function loadCourses(dir: string): CourseDef[] {
  if (!existsSync(dir)) throw new Error(`Courses directory not found: ${dir}`);
  const courses: CourseDef[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const courseDir = path.join(dir, entry.name);
    const curFile = path.join(courseDir, 'curriculum.yaml');
    if (!existsSync(curFile)) continue;
    const doc = parse(readFileSync(curFile, 'utf8'));
    if (!doc?.course?.id || !doc?.course?.title) fail(curFile, 'needs a "course: {id, title}" header');
    if (courses.some((course) => course.id === doc.course.id)) fail(curFile, `duplicate course id "${doc.course.id}"`);
    const concepts: ConceptDef[] = flattenCurriculum(doc, curFile).map((c) => ({ ...c, learn: null, questions: [] }));
    const byId = new Map(concepts.map((c) => [c.id, c]));
    const loaded = new Set<string>();

    const contentDir = path.join(courseDir, 'content');
    if (existsSync(contentDir)) {
      for (const f of readdirSync(contentDir).filter((n) => n.endsWith('.yaml')).sort()) {
        const file = path.join(contentDir, f);
        const c = parse(readFileSync(file, 'utf8'));
        const content = parseContent(file, c, true);
        const concept = byId.get(content.concept);
        if (!concept) fail(file, `concept "${content.concept}" is not in curriculum.yaml`);
        if (loaded.has(concept.id)) fail(file, `duplicate content for "${concept.id}"`);
        loaded.add(concept.id);
        concept.learn = content.learn;
        concept.questions = content.questions;
      }
    }
    courses.push({ id: doc.course.id, title: doc.course.title, concepts });
  }
  return courses;
}

export function syncContent(db: Database, courses: CourseDef[]): void {
  const tx = db.transaction(() => {
    for (const course of courses) {
      db.query('INSERT OR REPLACE INTO courses (id, title) VALUES (?, ?)').run(course.id, course.title);
      db.query('DELETE FROM questions WHERE concept_id IN (SELECT id FROM concepts WHERE course_id = ?)').run(course.id);
      db.query('DELETE FROM concepts WHERE course_id = ?').run(course.id);
      for (const c of course.concepts) {
        db.query(
          `INSERT INTO concepts (id, course_id, session_id, session_title, topic_title, title, position, learn_summary, learn_source_urls, learn_reviewed, gate)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        ).run(
          c.id, course.id, c.sessionId, c.sessionTitle, c.topicTitle, c.title, c.position,
          c.learn?.summary ?? null, c.learn ? JSON.stringify(c.learn.sourceUrls) : null, c.learn?.reviewed ? 1 : 0, c.gate,
        );
        for (const q of c.questions) {
          db.query(
            `INSERT INTO questions (id, concept_id, type, difficulty, prompt, options, answer, key_points, explanation, source_url, reviewed)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
          ).run(
            q.id, q.conceptId, q.type, q.difficulty, q.prompt,
            q.options ? JSON.stringify(q.options) : null, q.answer,
            q.keyPoints ? JSON.stringify(q.keyPoints) : null, q.explanation, q.sourceUrl, q.reviewed ? 1 : 0,
          );
        }
      }
    }
  });
  tx();
}
