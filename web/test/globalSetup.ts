import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

export async function setup() {
  const dir = mkdtempSync(path.join(tmpdir(), 'arl-ui-'));
  const server = spawn('bun', ['src/index.ts'], {
    cwd: path.resolve(__dirname, '../../server'),
    env: {
      ...process.env, NODE_ENV: 'test', PORT: '0', DB_PATH: path.join(dir, 'ui.db'),
      ALLOW_UNREVIEWED: 'false', LLM_PROVIDER: 'none', DAILY_NEW_CAP: '3',
    },
    stdio: ['ignore', 'ignore', 'inherit', 'ipc'],
  });

  async function teardown() {
    if (server.pid && server.exitCode === null && server.signalCode === null) {
      const exited = once(server, 'exit');
      server.kill();
      await exited;
    }
    rmSync(dir, { recursive: true, force: true });
  }

  try {
    const port = await new Promise<number>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Timed out starting the UI test server')), 15000);
      server.once('message', (port) => {
        clearTimeout(timer);
        if (typeof port === 'number') resolve(port);
        else reject(new Error('Invalid UI test server port'));
      });
      server.once('error', (err) => { clearTimeout(timer); reject(err); });
      server.once('exit', (code) => { clearTimeout(timer); reject(new Error(`UI test server exited (${code})`)); });
    });
    const origin = `http://127.0.0.1:${port}`;
    const health = await fetch(`${origin}/api/health`, { signal: AbortSignal.timeout(5000) });
    if (!health.ok) throw new Error('UI test server failed its health check');
    process.env.ARL_ORIGIN = origin;
    return teardown;
  } catch (error) {
    await teardown();
    throw error;
  }
}
