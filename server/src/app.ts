import express, { type NextFunction, type Request, type RequestHandler, type Response } from 'express';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { Engine, HttpError } from './engine';

export function createApp(engine: Engine, webDist?: string) {
  const app = express();
  app.use(express.json({ limit: '100kb' }));

  const uid = (req: Request) => String(req.header('x-user-id') ?? 'local').replace(/[^\w.-]/g, '').slice(0, 64) || 'local';
  const h = (fn: (req: Request) => unknown | Promise<unknown>): RequestHandler => (req, res, next) => {
    Promise.resolve(fn(req)).then((out) => res.json(out)).catch(next);
  };

  app.get('/api/health', h(() => ({ ok: true, llm: engine.llmName, graderError: engine.graderError, allowUnreviewed: engine.opts.allowUnreviewed })));
  app.get('/api/preferences', h((req) => engine.preferences(uid(req))));
  app.put('/api/preferences', h((req) => engine.savePreferences(uid(req), req.body)));
  app.get('/api/courses', h(() => engine.listCourses()));
  app.get('/api/courses/:id/dashboard', h((req) => engine.dashboard(String(req.params.id), uid(req))));

  app.post('/api/placement/start', h((req) => {
    const { courseId, level } = req.body ?? {};
    if (typeof courseId !== 'string' || !['beginner', 'some'].includes(level)) throw new HttpError(400, 'courseId and level (beginner|some) are required');
    return engine.placementStart(uid(req), courseId, level);
  }));
  app.post('/api/placement/answer', h((req) => engine.placementAnswer(uid(req), req.body ?? {})));

  app.get('/api/session/next', h((req) => {
    const course = String(req.query.course ?? '');
    if (!course) throw new HttpError(400, 'course is required');
    return engine.nextItem(course, uid(req), req.query.concept ? String(req.query.concept) : undefined);
  }));
  app.post('/api/session/answer', h((req) => engine.answer(uid(req), req.body ?? {})));
  app.post('/api/attempts/:id/override', h((req) => engine.overrideAttempt(uid(req), Number(req.params.id), req.body?.score)));

  if (webDist && existsSync(path.join(webDist, 'index.html'))) {
    app.use(express.static(webDist));
    app.get('*', (req, res, next) => (req.path.startsWith('/api') ? next() : res.sendFile(path.join(webDist, 'index.html'))));
  }

  app.use('/api', (_req, res) => res.status(404).json({ error: 'Not found' }));
  app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
    if (err instanceof HttpError) return res.status(err.status).json({ error: err.message });
    const status = (err as { status?: number })?.status; // body-parser errors, such as malformed JSON or an oversized body
    if (typeof status === 'number' && status >= 400 && status < 500) return res.status(status).json({ error: 'Invalid request body' });
    console.error(err);
    res.status(500).json({ error: 'Something went wrong on the server' });
  });
  return app;
}
