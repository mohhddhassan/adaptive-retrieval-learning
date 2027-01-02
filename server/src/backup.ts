import { Database } from 'bun:sqlite';
import { randomUUID } from 'node:crypto';
import {
  closeSync, fsyncSync, linkSync, lstatSync, mkdirSync, openSync, readdirSync, unlinkSync,
} from 'node:fs';
import path from 'node:path';

export function checkIntegrity(db: Database) {
  const rows = db.query('PRAGMA integrity_check').all() as { integrity_check: string }[];
  if (rows.length !== 1 || rows[0].integrity_check !== 'ok' || db.query('PRAGMA foreign_key_check').get()) {
    throw new Error('SQLite integrity check failed.');
  }
}

/** The caller holds BEGIN IMMEDIATE. A second connection can read the last committed
 * snapshot, including the WAL, without racing another writer or copying sidecars. */
export function backupBeforeUpgrade(file: string, target: number): string {
  const dir = path.join(path.dirname(file), 'backups');
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  if (!lstatSync(dir).isDirectory()) throw new Error('The backups path must be a real directory.');

  const stamp = new Date().toISOString().replace(/[-:.]/g, '');
  const name = `${path.basename(file)}-pre-v${target}-${stamp}-${randomUUID()}.db`;
  const dest = path.join(dir, name);
  const temp = path.join(dir, '.' + name + '.partial.db');
  const fd = openSync(temp, 'wx', 0o600);
  try {
    const reader = new Database(file, { readonly: true });
    try {
      reader.query('VACUUM INTO ?').run(temp);
    } finally {
      reader.close();
    }
    fsyncSync(fd);
    const copy = new Database(temp, { readonly: true });
    try {
      checkIntegrity(copy);
    } finally {
      copy.close();
    }
    // Publish only a verified file. A collision must never replace an existing backup.
    linkSync(temp, dest);
    return dest;
  } finally {
    closeSync(fd);
    unlinkSync(temp);
  }
}

/** Only rotate snapshots for this exact database after the migration commits. */
export function rotateBackups(file: string, newest: string) {
  const dir = path.dirname(newest);
  const prefix = path.basename(file) + '-pre-v';
  const suffix = /^\d+-\d{8}T\d{9}Z-[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}\.db$/;
  const previous = readdirSync(dir, { withFileTypes: true })
    .filter(e => e.isFile() && e.name !== path.basename(newest) &&
      e.name.startsWith(prefix) && suffix.test(e.name.slice(prefix.length)))
    .map(e => path.join(dir, e.name))
    .map(file => ({ file, time: lstatSync(file).mtimeMs }))
    .sort((a, b) => b.time - a.time || b.file.localeCompare(a.file));
  for (const old of previous.slice(2)) unlinkSync(old.file);
}
