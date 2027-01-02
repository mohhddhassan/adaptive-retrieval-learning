import { localOrigin } from '../../shared/host';
import { createApp } from './app';
import { config } from './config';
import { loadCourses, syncContent } from './content';
import { openDb, studyDbPath } from './db';
import { Engine } from './engine';
import { createLLM } from './llm';

const courses = loadCourses(config.coursesDir);
const db = openDb(studyDbPath(config.root, config.dbPath));
syncContent(db, courses);

const llm = createLLM(config.llm);
const engine = new Engine(db, { allowUnreviewed: config.allowUnreviewed, dailyNewCap: config.dailyNewCap, llm });
const app = createApp(engine, config.webDist);

for (const c of courses) {
  const withQuestions = c.concepts.filter((x) => x.questions.length > 0).length;
  const drafts = c.concepts.reduce((n, x) => n + x.questions.filter((q) => !q.reviewed).length, 0);
  console.log(`[arl] course "${c.title}": ${c.concepts.length} concepts, ${withQuestions} with questions, ${drafts} unreviewed questions`);
}
if (config.allowUnreviewed) console.warn('[arl] ALLOW_UNREVIEWED is on: draft content will be served and flagged in the UI.');
else console.log('[arl] Only reviewed questions are served. Set "reviewed: true" in the content files after you check them.');
console.log(`[arl] grader: ${llm ? llm.name : 'none (free-text answers are self-graded)'}`);

const server = app.listen(config.port, config.host, () => {
  const address = server.address();
  if (!address || typeof address === 'string') return;
  const { address: host, port } = address;
  console.log(`[arl] listening on ${host} at port ${port}. Open ${localOrigin(host, port)}`);
  if (!host.startsWith('127.') && host !== '::1') {
    console.warn('[arl] Network access enabled. ARL has no authentication. Use a trusted network only.');
  }
  // The UI test runner verifies the actual interface and OS-assigned port.
  if (config.port === 0) process.send?.({ host, port });
});
server.on('error', (err: NodeJS.ErrnoException) => {
  if (err.code === 'EADDRINUSE') {
    console.error(`[arl] Port ${config.port} is in use. Stop the other server or change PORT in .env.`);
  } else {
    console.error('[arl] Server failed to start:', err.message);
  }
  process.exit(1);
});

// Check the grader once at startup so a bad key or model name shows up immediately, not mid-session.
if (llm) {
  llm
    .completeJson('Reply with JSON only: {"ok": true}', 'ping')
    .then(() => console.log(`[arl] grader check passed (${llm.name})`))
    .catch((e: Error) => {
      engine.graderError = e.message;
      console.warn(`[arl] GRADER CHECK FAILED (${llm.name}): ${e.message}`);
      console.warn('[arl] Written answers will be self-graded until this is fixed. Check LLM_PROVIDER, LLM_MODEL and the API key in .env, then restart.');
    });
}
