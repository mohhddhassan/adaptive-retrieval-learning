// One interface, one implementation per provider, chosen by env. AI is only used for grading free-text answers.

export interface LLM {
  name: string;
  /** Returns the model's reply, expected to be a JSON string. */
  completeJson(system: string, user: string): Promise<string>;
}

export interface LLMConfig {
  provider: string;
  model: string;
  openaiKey: string;
  geminiKey: string;
  ollamaUrl: string;
  openaiBaseUrl?: string; // any OpenAI-compatible endpoint works
  geminiBaseUrl?: string;
  fallbackModel?: string; // tried when the main model stays overloaded or rate-limited
  retryDelaysMs?: number[]; // backoff between retries of temporary errors
  timeoutMs?: number;
}

const DEFAULT_TIMEOUT_MS = 45_000;
const DEFAULT_RETRY_DELAYS_MS = [700, 2000];

export type LLMErrorKind = 'auth' | 'model' | 'rate_limit' | 'overloaded' | 'server' | 'timeout' | 'network' | 'other';

/** An error with a message that is safe and clear enough to show to a learner. The provider's raw reply is kept for the log. */
export class LLMError extends Error {
  constructor(message: string, readonly kind: LLMErrorKind, readonly transient: boolean, readonly status?: number, readonly raw?: string) {
    super(message);
  }
}

function classify(label: string, model: string, status: number, raw: string): LLMError {
  const lower = raw.toLowerCase();
  if (status === 401 || status === 403) {
    return new LLMError(`${label} rejected the API key. Check the key in .env, and that this key type is allowed for the API.`, 'auth', false, status, raw);
  }
  if (status === 404 || (status === 400 && lower.includes('model'))) {
    return new LLMError(`${label} does not accept the model "${model}". Check LLM_MODEL in .env.`, 'model', false, status, raw);
  }
  if (status === 429) {
    return new LLMError(`${label} says the rate limit or quota was reached. Wait a little, or check your plan's quota.`, 'rate_limit', true, status, raw);
  }
  if (status === 503) {
    return new LLMError(`${label} says the model is overloaded right now. This is usually temporary; try again in a moment.`, 'overloaded', true, status, raw);
  }
  if (status >= 500) {
    return new LLMError(`${label} had a temporary server error (${status}).`, 'server', true, status, raw);
  }
  return new LLMError(`${label} request failed (${status}).`, 'other', false, status, raw);
}

async function post(url: string, headers: Record<string, string>, body: unknown, label: string, model: string, timeoutMs: number): Promise<any> {
  let res: Response;
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: { 'content-type': 'application/json', ...headers },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (e) {
    const name = (e as Error)?.name;
    if (name === 'TimeoutError' || name === 'AbortError') {
      return Promise.reject(new LLMError(`${label} did not answer within ${Math.round(timeoutMs / 1000)} seconds.`, 'timeout', true));
    }
    return Promise.reject(new LLMError(`Could not reach ${label}. Check your connection and the base URL.`, 'network', true, undefined, (e as Error)?.message));
  }
  if (!res.ok) throw classify(label, model, res.status, (await res.text()).slice(0, 600));
  return res.json();
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Retries temporary failures (overload, rate limits, timeouts) with a short backoff. Permanent errors fail immediately. */
async function withRetries(llm: LLM, system: string, user: string, delays: number[]): Promise<string> {
  for (let i = 0; ; i++) {
    try {
      return await llm.completeJson(system, user);
    } catch (e) {
      if (!(e instanceof LLMError && e.transient) || i >= delays.length) throw e;
      await sleep(delays[i]);
    }
  }
}

/** Primary model with retries, then an optional fallback model when the primary stays unavailable. */
function resilient(primary: LLM, fallback: LLM | null, delays: number[]): LLM {
  return {
    name: fallback ? `${primary.name} (fallback ${fallback.name})` : primary.name,
    async completeJson(system, user) {
      try {
        return await withRetries(primary, system, user, delays);
      } catch (e) {
        if (!fallback || !(e instanceof LLMError && e.transient)) throw e;
        console.warn(`[llm] ${primary.name} unavailable (${e.message}); trying fallback ${fallback.name}`);
        try {
          return await withRetries(fallback, system, user, []);
        } catch (fe) {
          console.warn(`[llm] fallback ${fallback.name} also failed: ${(fe as Error).message}`);
          throw e; // report the primary problem, it is the one the learner can act on
        }
      }
    },
  };
}

/** Provider error bodies can echo request details, so make sure a key never reaches logs or the UI. */
function redacted(llm: LLM, secrets: string[]): LLM {
  const clean = (m: string | undefined) => secrets.filter(Boolean).reduce((s, k) => s.split(k).join('[redacted]'), m ?? '');
  return {
    name: llm.name,
    async completeJson(system, user) {
      try {
        return await llm.completeJson(system, user);
      } catch (e) {
        if (e instanceof LLMError) throw new LLMError(clean(e.message), e.kind, e.transient, e.status, clean(e.raw));
        throw new Error(clean(e instanceof Error ? e.message : String(e)));
      }
    },
  };
}

export function createLLM(cfg: LLMConfig): LLM | null {
  const primary = createRawLLM(cfg, cfg.model);
  if (!primary) return null;
  const fallback = cfg.fallbackModel && cfg.fallbackModel !== cfg.model ? createRawLLM(cfg, cfg.fallbackModel) : null;
  return redacted(resilient(primary, fallback, cfg.retryDelaysMs ?? DEFAULT_RETRY_DELAYS_MS), [cfg.openaiKey, cfg.geminiKey]);
}

function createRawLLM(cfg: LLMConfig, model: string): LLM | null {
  const provider = cfg.provider;
  const timeoutMs = cfg.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  if (provider === 'none' || provider === '') return null;
  if (!model) throw new Error(`LLM_PROVIDER=${provider} needs LLM_MODEL to be set in .env`);

  if (provider === 'openai') {
    if (!cfg.openaiKey) throw new Error('LLM_PROVIDER=openai needs OPENAI_API_KEY');
    return {
      name: `openai:${model}`,
      async completeJson(system, user) {
        const j = await post(
          `${(cfg.openaiBaseUrl ?? 'https://api.openai.com/v1').replace(/\/$/, '')}/chat/completions`,
          { authorization: `Bearer ${cfg.openaiKey}` },
          {
            model,
            messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
            response_format: { type: 'json_object' },
          },
          'OpenAI', model, timeoutMs,
        );
        return String(j.choices?.[0]?.message?.content ?? '');
      },
    };
  }

  if (provider === 'gemini') {
    if (!cfg.geminiKey) throw new Error('LLM_PROVIDER=gemini needs GEMINI_API_KEY');
    return {
      name: `gemini:${model}`,
      async completeJson(system, user) {
        const j = await post(
          `${(cfg.geminiBaseUrl ?? 'https://generativelanguage.googleapis.com/v1beta').replace(/\/$/, '')}/models/${encodeURIComponent(model)}:generateContent`,
          { 'x-goog-api-key': cfg.geminiKey },
          {
            systemInstruction: { parts: [{ text: system }] },
            contents: [{ role: 'user', parts: [{ text: user }] }],
            generationConfig: { responseMimeType: 'application/json' },
          },
          'Gemini', model, timeoutMs,
        );
        return String(j.candidates?.[0]?.content?.parts?.[0]?.text ?? '');
      },
    };
  }

  if (provider === 'ollama') {
    return {
      name: `ollama:${model}`,
      async completeJson(system, user) {
        const j = await post(
          `${cfg.ollamaUrl.replace(/\/$/, '')}/api/chat`,
          {},
          {
            model,
            stream: false,
            format: 'json',
            messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
          },
          'Ollama', model, timeoutMs,
        );
        return String(j.message?.content ?? '');
      },
    };
  }

  throw new Error(`Unknown LLM_PROVIDER "${provider}". Use openai, gemini, ollama or none.`);
}
