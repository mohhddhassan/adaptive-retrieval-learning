import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

afterEach(() => cleanup());

// The app uses relative URLs. Point them at the real test server, with a fresh user per test so tests stay independent.
const realFetch = globalThis.fetch.bind(globalThis);
let counter = 0;
(globalThis as any).__testUser = 'u0';
export function newUser() {
  (globalThis as any).__testUser = `ui-${Date.now()}-${counter++}`;
}
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' && input.startsWith('/') ? new URL(input, process.env.ARL_ORIGIN) : input;
  const headers = { ...(init?.headers as Record<string, string>), 'x-user-id': (globalThis as any).__testUser };
  return realFetch(url, { ...init, headers });
}) as typeof fetch;
