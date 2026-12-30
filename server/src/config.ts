import path from 'node:path';

const root = path.resolve(import.meta.dir, '..', '..');
const flag = (v: string | undefined, fallback: boolean) =>
  v === undefined ? fallback : ['1', 'true', 'yes'].includes(v.toLowerCase());

export const config = {
  root,
  port: Number(process.env.PORT ?? 3001),
  dbPath: path.resolve(root, process.env.DB_PATH ?? 'data/learning.db'),
  coursesDir: path.resolve(root, process.env.COURSES_DIR ?? 'courses'),
  webDist: path.resolve(root, 'web/dist'),
  allowUnreviewed: flag(process.env.ALLOW_UNREVIEWED, false),
  dailyNewCap: Number(process.env.DAILY_NEW_CAP ?? 3),
  llm: {
    provider: (process.env.LLM_PROVIDER ?? 'none').toLowerCase(),
    model: process.env.LLM_MODEL ?? '',
    fallbackModel: process.env.LLM_FALLBACK_MODEL ?? '',
    openaiKey: process.env.OPENAI_API_KEY ?? '',
    geminiKey: process.env.GEMINI_API_KEY ?? '',
    ollamaUrl: process.env.OLLAMA_BASE_URL ?? 'http://localhost:11434',
    openaiBaseUrl: process.env.OPENAI_BASE_URL ?? 'https://api.openai.com/v1',
    geminiBaseUrl: process.env.GEMINI_BASE_URL ?? 'https://generativelanguage.googleapis.com/v1beta',
  },
};
