import { afterEach, beforeEach, expect, test } from 'bun:test';
import { Database } from 'bun:sqlite';
import {
  existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { loadCourses, syncContent } from '../src/content';
import { openDb } from '../src/db';
import { Engine } from '../src/engine';

const schema = readFileSync(path.join(import.meta.dir, 'fixtures/alpha.sql'), 'utf8');
const courses = loadCourses(path.resolve(import.meta.dir, '../../courses'));
const now = new Date(2027, 0, 2, 12).getTime();
let dir: string, file: string, backups: string;
const handles = new Set<Database>();

function track(db: Database) {
  handles.add(db);
  return db;
}

function alpha(name = file) {
  const db = track(new Database(name, { create: true }));
  db.exec(schema);
  return db;
}

const version = (db: Database) => (db.query('PRAGMA user_version').get() as { user_version: number }).user_version;
const snapshots = () => readdirSync(backups).filter(n => n.startsWith(path.basename(file) + '-pre-'));
const learner = (db: Database) => new Engine(db, { allowUnreviewed: false, dailyNewCap: 3, llm: null, clock: () => now });

beforeEach(() => {
  dir = mkdtempSync(path.join(tmpdir(), 'arl-storage-'));
  file = path.join(dir, "learner's progress.db");
  backups = path.join(dir, 'backups');
});

afterEach(() => {
  for (const db of handles) db.close();
  handles.clear();
  rmSync(dir, { recursive: true, force: true });
});

test('initial setup and normal restarts use schema 2 without a backup', () => {
  for (const name of [':memory:', file, file]) {
    const db = openDb(name);
    expect(version(db)).toBe(2);
    expect(db.query("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").all()).toHaveLength(8);
    expect(db.query('PRAGMA foreign_keys').get()).toEqual({ foreign_keys: 1 });
    db.close();
  }
  expect(existsSync(backups)).toBe(false);
});

test('WAL upgrade preserves progress, learner isolation, quota, original JSON and a restorable snapshot', () => {
  const old = alpha();
  old.exec('PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0');
  syncContent(old, courses);
  old.exec(`
    INSERT INTO user_preferences VALUES ('a',1,4,${now}),('b',0,2,${now});
    INSERT INTO concept_state VALUES
      ('a','clickhouse.introduction','review',2.95,30.7,${now + 100},${now},1,3,${now},'session'),
      ('b','clickhouse.introduction','review',2.5,3,${now + 200},${now},0,2,${now},'placement');
    INSERT INTO attempts (user_id,question_id,concept_id,at,score,graded_by,context)
      VALUES ('a','clickhouse.introduction.q1','clickhouse.introduction',${now},1,'auto','placement');
    INSERT INTO placement_runs (user_id,course_id,started_at,finished_at,state,result) VALUES
      ('a','clickhouse',1,2,'{"asked":["q1"]}','[{"conceptId":"clickhouse.keeper","level":"known"}]'),
      ('a','clickhouse',3,NULL,'{"pending":{"questionId":"q2"}}',NULL),
      ('b','clickhouse',4,4,'{}','[]');
  `);
  expect(statSync(file + '-wal').size).toBeGreaterThan(0);
  const progress = (db: Database) => ['concept_state', 'user_preferences', 'attempts', 'placement_runs']
    .map(table => db.query(`SELECT * FROM ${table} ORDER BY rowid`).all());
  const before = progress(old);
  const db = track(openDb(file));
  old.close();
  handles.delete(old);
  expect(snapshots()).toHaveLength(1);
  const snapshot = path.join(backups, snapshots()[0]);
  if (process.platform !== 'win32') expect(statSync(snapshot).mode & 0o077).toBe(0);
  const copy = track(new Database(snapshot, { readonly: true }));
  expect(version(copy)).toBe(0);
  expect(progress(copy)).toEqual(before);
  expect(copy.query('PRAGMA integrity_check').get()).toEqual({ integrity_check: 'ok' });
  syncContent(db, courses);
  expect(progress(db)).toMatchObject(before);
  expect(db.query('SELECT placement_run_id, placement_step FROM attempts').get()).toEqual({
    placement_run_id: null, placement_step: null,
  });
  expect(db.query('SELECT assessment_version, mode, status, updated_at FROM placement_runs ORDER BY id').all()).toEqual([
    { assessment_version: 1, mode: 'legacy', status: 'completed', updated_at: 2 },
    { assessment_version: 1, mode: 'legacy', status: 'in_progress', updated_at: 3 },
    { assessment_version: 1, mode: 'legacy', status: 'skipped', updated_at: 4 },
  ]);
  expect(db.query('SELECT * FROM placement_results').all()).toEqual([]);
  expect(learner(db).preferences('a')).toMatchObject({ newToday: 1, remainingToday: 3 });
  expect(learner(db).preferences('b')).toMatchObject({ newToday: 0, remainingToday: null, dailyLimitEnabled: false });
  const again = track(openDb(file));
  expect(progress(again)).toEqual(progress(db));
  expect(snapshots()).toHaveLength(1);
});

test('version 1 runs only the assessment migration', () => {
  alpha().exec('PRAGMA user_version=1');
  const db = track(openDb(file));
  expect(version(db)).toBe(2);
  expect(version(track(new Database(path.join(backups, snapshots()[0]), { readonly: true })))).toBe(1);
});

test('newer database is rejected without modifying the schema', () => {
  const db = alpha();
  db.exec('PRAGMA user_version=3');
  expect(() => openDb(file)).toThrow('Unsupported database version');
  expect(version(db)).toBe(3);
  expect(existsSync(backups)).toBe(false);
});

test('a custom path to an unrelated database is left alone', () => {
  const db = track(new Database(file, { create: true }));
  db.exec('CREATE TABLE other_data (id INTEGER)');
  expect(() => openDb(file)).toThrow('Check DB_PATH');
  expect(version(db)).toBe(0);
  expect(db.query('SELECT name FROM sqlite_master').all()).toEqual([{ name: 'other_data' }]);
  expect(existsSync(backups)).toBe(false);
});

test('backup failure blocks migration before any schema edits', () => {
  const db = alpha();
  writeFileSync(backups, 'unrelated');
  expect(() => openDb(file)).toThrow('Upgrade cancelled');
  expect(version(db)).toBe(0);
  expect(db.query('PRAGMA table_info(attempts)').all()).toHaveLength(11);
  expect(readFileSync(backups, 'utf8')).toBe('unrelated');
});

test('a failed migration rolls back DDL and row changes together', () => {
  const db = alpha();
  db.exec("INSERT INTO user_preferences VALUES ('a',0,2,10); CREATE TABLE placement_results (collision TEXT)");
  const schemaBefore = db.query('SELECT sql FROM sqlite_master ORDER BY rowid').all();
  expect(() => openDb(file)).toThrow('already exists');
  expect(version(db)).toBe(0);
  expect(db.query('SELECT sql FROM sqlite_master ORDER BY rowid').all()).toEqual(schemaBefore);
  expect(db.query('SELECT daily_new_cap FROM user_preferences').get()).toEqual({ daily_new_cap: 2 });
  expect(snapshots()).toHaveLength(1);
});

test('retain three verified snapshots per database and leave unrelated files alone', () => {
  const other = path.join(dir, 'other.db');
  alpha(other).close();
  openDb(other).close();
  const otherFiles = readdirSync(backups);
  const note = path.join(backups, 'manual.db');
  writeFileSync(note, 'manual copy');
  for (let i = 0; i < 5; i++) {
    if (i) rmSync(file);
    const old = alpha();
    old.exec(`INSERT INTO user_preferences VALUES ('u',1,${i},1)`);
    old.close();
    openDb(file).close();
    expect(snapshots()).toHaveLength(Math.min(i + 1, 3));
    const names = snapshots();
    expect(names.some(name => {
      const copy = new Database(path.join(backups, name), { readonly: true });
      const row = copy.query('SELECT daily_new_cap FROM user_preferences').get() as { daily_new_cap: number };
      copy.close();
      return row.daily_new_cap === i;
    })).toBe(true);
  }
  expect(readdirSync(backups)).toContain(otherFiles[0]);
  expect(readFileSync(note, 'utf8')).toBe('manual copy');
});

test.skipIf(process.platform === 'win32')('reject a symlinked backup directory', () => {
  alpha().close();
  symlinkSync(dir, backups);
  expect(() => openDb(file)).toThrow('Upgrade cancelled');
});

test('concurrent answers advance a legacy run once and keep one linked attempt', async () => {
  const db = track(openDb(':memory:'));
  syncContent(db, courses);
  const engine = learner(db);
  const start = engine.placementStart('a', 'clickhouse', 'some');
  if (start.done) throw new Error('Expected a question');
  const body = { runId: start.runId, questionId: start.question.id, choice: null };
  const replies = await Promise.allSettled([engine.placementAnswer('a', body), engine.placementAnswer('a', body)]);
  expect(replies.filter(r => r.status === 'fulfilled')).toHaveLength(1);
  expect(db.query('SELECT placement_run_id, placement_step FROM attempts').all()).toEqual([
    { placement_run_id: start.runId, placement_step: 'probe' },
  ]);
  expect(learner(db).preferences('a').newToday).toBe(0);
});

test('failed attempt insert leaves placement at the original question', async () => {
  const db = track(openDb(':memory:'));
  syncContent(db, courses);
  const engine = learner(db);
  const start = engine.placementStart('a', 'clickhouse', 'some');
  if (start.done) throw new Error('Expected a question');
  const before = db.query('SELECT * FROM placement_runs').get();
  db.exec("CREATE TRIGGER reject_attempt BEFORE INSERT ON attempts BEGIN SELECT RAISE(ABORT, 'rejected'); END");
  await expect(engine.placementAnswer('a', { runId: start.runId, questionId: start.question.id, choice: null })).rejects.toThrow('rejected');
  expect(db.query('SELECT * FROM placement_runs').get()).toEqual(before);
});

test('concept evidence belongs to one run, learner, course and step and survives content reload', () => {
  const db = track(openDb(':memory:'));
  syncContent(db, courses);
  db.exec(`INSERT INTO placement_runs (user_id,course_id,started_at,state,assessment_version,mode,current_round)
    VALUES ('a','clickhouse',1,'{}',2,'quick',1),('a','other',1,'{}',2,'quick',1),('b','clickhouse',1,'{}',1,'legacy',NULL)`);
  const add = (user: string, run: number, step: string | null) => db.query(`INSERT INTO attempts
    (user_id,question_id,concept_id,at,score,graded_by,context,placement_run_id,placement_step)
    VALUES (?,'clickhouse.introduction.q1','clickhouse.introduction',1,1,'auto','placement',?,?)`).run(user, run, step);
  const result = (run: number, level: string) =>
    db.query("INSERT INTO placement_results VALUES (?,'clickhouse.introduction',1,?,2,NULL)").run(run, level);
  expect(() => result(1, 'known')).toThrow();
  expect(() => add('b', 1, 'probe')).toThrow();
  expect(() => add('a', 2, 'probe')).toThrow();
  expect(() => add('a', 99, 'probe')).toThrow();
  expect(() => add('a', 1, null)).toThrow();
  expect(() => add('a', 1, 'other')).toThrow();
  add('b', 3, 'probe');
  expect(() => result(3, 'known')).toThrow();
  add('a', 1, 'probe');
  expect(() => db.exec("UPDATE placement_runs SET user_id='b' WHERE id=1")).toThrow();
  expect(() => add('a', 1, 'probe')).toThrow();
  expect(() => add('a', 1, 'follow_up')).toThrow();
  expect(() => result(1, 'unassessed')).toThrow();
  result(1, 'familiar');
  expect(() => result(1, 'known')).toThrow();
  add('a', 1, 'follow_up');
  db.exec('UPDATE placement_results SET follow_up_at=3');
  expect(() => db.exec("UPDATE placement_results SET level='known'")).toThrow();
  syncContent(db, courses);
  expect(db.query('SELECT level,follow_up_at FROM placement_results').get()).toEqual({ level: 'familiar', follow_up_at: 3 });
  expect(db.query('PRAGMA foreign_key_check').all()).toHaveLength(0);
});
