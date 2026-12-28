import { ChildProcess, spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

let server: ChildProcess | undefined;
let dir = '';
const PORT = 3917;

export async function setup() {
  dir = mkdtempSync(path.join(tmpdir(), 'arl-ui-'));
  server = spawn('bun', ['src/index.ts'], {
    cwd: path.resolve(__dirname, '../../server'),
    env: { ...process.env, PORT: String(PORT), DB_PATH: path.join(dir, 'ui.db'), ALLOW_UNREVIEWED: 'true', LLM_PROVIDER: 'none', DAILY_NEW_CAP: '3' },
    stdio: 'ignore',
  });
  const origin = `http://localhost:${PORT}`;
  for (let i = 0; i < 100; i++) {
    try {
      if ((await fetch(`${origin}/api/health`)).ok) {
        process.env.ARL_ORIGIN = origin;
        return;
      }
    } catch { /* not up yet */ }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error('The test server did not start. Is Bun installed and on PATH?');
}

export async function teardown() {
  server?.kill();
  if (dir) rmSync(dir, { recursive: true, force: true });
}
