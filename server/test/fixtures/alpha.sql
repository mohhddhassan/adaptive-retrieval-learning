-- Schema exported from the published ARL v0.1.0-alpha database.
CREATE TABLE courses (id TEXT PRIMARY KEY, title TEXT NOT NULL);

CREATE TABLE concepts (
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

CREATE TABLE questions (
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

CREATE INDEX idx_questions_concept ON questions(concept_id);

CREATE TABLE attempts (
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

CREATE INDEX idx_attempts_user_concept ON attempts(user_id, concept_id, at);

CREATE TABLE concept_state (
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
  introduced_via TEXT NOT NULL DEFAULT 'legacy'
  CHECK (introduced_via IN ('session', 'placement', 'legacy')),
  PRIMARY KEY (user_id, concept_id)
);

CREATE TABLE user_preferences (
  user_id TEXT PRIMARY KEY NOT NULL,
  daily_limit_enabled INTEGER NOT NULL CHECK (daily_limit_enabled IN (0, 1)),
  daily_new_cap INTEGER NOT NULL CHECK (typeof(daily_new_cap) = 'integer' AND daily_new_cap >= 0),
  updated_at INTEGER NOT NULL
);

CREATE TABLE placement_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  course_id TEXT NOT NULL,
  started_at INTEGER NOT NULL,
  finished_at INTEGER,
  state TEXT NOT NULL,
  result TEXT
);
