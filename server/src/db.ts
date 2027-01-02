import { Database } from 'bun:sqlite';
import { existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { addAssessmentStorage } from './assessmentSchema';
import { backupBeforeUpgrade, checkIntegrity, rotateBackups } from './backup';

const INTRODUCTION_COLUMN = `introduced_via TEXT NOT NULL DEFAULT 'legacy'
  CHECK (introduced_via IN ('session', 'placement', 'legacy'))`;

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
  ${INTRODUCTION_COLUMN},
  PRIMARY KEY (user_id, concept_id)
);

-- An absent row means the learner follows the installation default.
CREATE TABLE IF NOT EXISTS user_preferences (
  user_id TEXT PRIMARY KEY NOT NULL,
  daily_limit_enabled INTEGER NOT NULL CHECK (daily_limit_enabled IN (0, 1)),
  daily_new_cap INTEGER NOT NULL CHECK (typeof(daily_new_cap) = 'integer' AND daily_new_cap >= 0),
  updated_at INTEGER NOT NULL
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

/** Keep pre-alpha progress in its original file, including when an old .env is still in use. */
export function studyDbPath(root: string, configured: string): string {
  const previousDefault = path.resolve(root, 'data/arl.db');
  const file = configured === previousDefault ? path.resolve(root, 'data/learning.db') : configured;
  if (configured === previousDefault) {
    console.warn('[arl] The old data/arl.db path is reserved for earlier progress. Using data/learning.db. Update DB_PATH in .env.');
  }
  // A custom DB_PATH can also point to the old curriculum. Check before migrations or content sync.
  if (existsSync(file)) {
    const existing = new Database(file, { readonly: true });
    try {
      const hasConcepts = existing.query("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'concepts'").get();
      if (hasConcepts && existing.query("SELECT 1 FROM concepts WHERE course_id = 'clickhouse' AND id GLOB 's[1-5].*' LIMIT 1").get()) {
        throw new Error('This database uses section-based ClickHouse IDs. Set DB_PATH to a new file to start fresh. Your previous database is unchanged.');
      }
    } finally {
      existing.close();
    }
  }
  return file;
}

export function openDb(file: string): Database {
  if (file !== ':memory:') mkdirSync(path.dirname(file), { recursive: true });
  const db = new Database(file, { create: true });
  try {
    db.exec('PRAGMA foreign_keys = ON');
    migrate(db, file);
    db.exec('PRAGMA journal_mode = WAL');
    return db;
  } catch (error) {
    db.close();
    throw error;
  }
}

const SCHEMA_VERSION = 2;

function migrate(db: Database, file: string) {
  const backup = db.transaction(() => {
    const { user_version: version } = db.query('PRAGMA user_version').get() as { user_version: number };
    if (version < 0 || version > SCHEMA_VERSION) {
      throw new Error(`Unsupported database version ${version}. Expected 0 to ${SCHEMA_VERSION}.`);
    }
    if (version === SCHEMA_VERSION) return;

    const existing = db.query("SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").get();
    if (existing && !db.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='concepts'").get()) {
      throw new Error('Unrecognised database. Check DB_PATH before starting ARL.');
    }
    let snapshot: string | undefined;
    if (existing && file !== ':memory:') {
      try {
        snapshot = backupBeforeUpgrade(file, SCHEMA_VERSION);
      } catch (error) {
        throw new Error(`Could not back up ${file}. Upgrade cancelled.`, { cause: error });
      }
      console.log(`[arl] Pre-upgrade backup: ${snapshot}`);
    }
    if (version === 0) {
      db.exec(SCHEMA);
      const concepts = db.query('PRAGMA table_info(concepts)').all() as { name: string }[];
      if (!concepts.some(c => c.name === 'gate')) {
        db.exec("ALTER TABLE concepts ADD COLUMN gate TEXT NOT NULL DEFAULT 'none'");
      }
      const columns = db.query('PRAGMA table_info(concept_state)').all() as { name: string }[];
      if (!columns.some(c => c.name === 'introduced_via')) {
        db.exec(`ALTER TABLE concept_state ADD COLUMN ${INTRODUCTION_COLUMN}`);
        backfillIntroductions(db);
      }
      db.exec('PRAGMA user_version = 1');
    }
    if (version < 2) {
      addAssessmentStorage(db);
      db.exec('PRAGMA user_version = 2');
    }
    checkIntegrity(db);
    return snapshot;
  }).immediate();

  if (backup) {
    try {
      rotateBackups(file, backup);
    } catch (error) {
      console.warn('[arl] Upgrade succeeded but older backups could not be rotated.', error);
    }
  }
}

/**
 * Old session introductions have no previous state. Placement credits are recorded
 * when a run finishes, including concepts that were never directly questioned.
 * Require the exact introduction time so later reviews and retakes cannot reclassify a row.
 * Missing or conflicting evidence leaves the default 'legacy' value.
 */
function backfillIntroductions(db: Database): void {
  db.exec(`
    WITH evidence(user_id, concept_id, at, source) AS (
      SELECT user_id, concept_id, at, 'session'
      FROM attempts
      WHERE context = 'session' AND prev_state IS NULL

      UNION ALL

      SELECT r.user_id, json_extract(item.value, '$.conceptId'), r.finished_at, 'placement'
      FROM placement_runs AS r,
           json_each(CASE WHEN json_valid(r.result) THEN r.result ELSE '[]' END) AS item
      WHERE r.finished_at IS NOT NULL AND item.type = 'object'
        AND json_extract(item.value, '$.level') IN ('known', 'shaky')
    ),
    origins AS (
      SELECT user_id, concept_id, at, min(source) AS source
      FROM evidence
      GROUP BY user_id, concept_id, at
      HAVING count(DISTINCT source) = 1
    )
    UPDATE concept_state AS cs SET introduced_via = o.source
    FROM origins AS o
    WHERE cs.user_id = o.user_id AND cs.concept_id = o.concept_id AND cs.introduced_at = o.at
  `);
}
