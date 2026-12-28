import { Database } from 'bun:sqlite';
import { mkdirSync } from 'node:fs';
import path from 'node:path';

const SCHEMA = `
CREATE TABLE IF NOT EXISTS courses (id TEXT PRIMARY KEY, title TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS concepts (
  id TEXT PRIMARY KEY,
  course_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  session_title TEXT NOT NULL,
  topic_title TEXT NOT NULL,
  title TEXT NOT NULL,
  position INTEGER NOT NULL,
  learn_summary TEXT,
  learn_source_urls TEXT,
  learn_reviewed INTEGER NOT NULL DEFAULT 0,
  gate TEXT NOT NULL DEFAULT 'none'
);

CREATE TABLE IF NOT EXISTS questions (
  id TEXT PRIMARY KEY,
  concept_id TEXT NOT NULL,
  type TEXT NOT NULL,
  difficulty INTEGER NOT NULL,
  prompt TEXT NOT NULL,
  options TEXT,
  answer INTEGER,
  key_points TEXT,
  explanation TEXT,
  source_url TEXT,
  reviewed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_questions_concept ON questions(concept_id);

-- Append-only event log.
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  concept_id TEXT NOT NULL,
  at INTEGER NOT NULL,
  answer TEXT,
  score REAL NOT NULL,
  graded_by TEXT NOT NULL,
  response_ms INTEGER,
  context TEXT NOT NULL DEFAULT 'session',
  prev_state TEXT
);
CREATE INDEX IF NOT EXISTS idx_attempts_user_concept ON attempts(user_id, concept_id, at);

-- A row exists only once a concept has been introduced; no row means "unseen".
CREATE TABLE IF NOT EXISTS concept_state (
  user_id TEXT NOT NULL,
  concept_id TEXT NOT NULL,
  state TEXT NOT NULL,
  ease REAL NOT NULL,
  interval_days REAL NOT NULL,
  due_at INTEGER NOT NULL,
  last_reviewed_at INTEGER,
  lapses INTEGER NOT NULL,
  reps INTEGER NOT NULL,
  introduced_at INTEGER NOT NULL,
  PRIMARY KEY (user_id, concept_id)
);

CREATE TABLE IF NOT EXISTS placement_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  course_id TEXT NOT NULL,
  started_at INTEGER NOT NULL,
  finished_at INTEGER,
  state TEXT NOT NULL,
  result TEXT
);
`;

export function openDb(file: string): Database {
  if (file !== ':memory:') mkdirSync(path.dirname(file), { recursive: true });
  const db = new Database(file, { create: true });
  db.exec('PRAGMA journal_mode = WAL;');
  db.exec(SCHEMA);
  migrate(db);
  return db;
}

/** Brings databases created by older versions up to date. Content tables are rebuilt on start, so only columns matter. */
function migrate(db: Database): void {
  const cols = db.query('PRAGMA table_info(concepts)').all() as { name: string }[];
  if (!cols.some((c) => c.name === 'gate')) db.exec("ALTER TABLE concepts ADD COLUMN gate TEXT NOT NULL DEFAULT 'none'");
}
