import { isIP } from 'node:net';

export const loopback = '127.0.0.1';

export function readHost(value?: string): string {
  const host = value?.trim();
  if (!host || host.toLowerCase() === 'localhost') return loopback;

  const family = isIP(host);
  if (!family || host.includes('%')) {
    throw new Error('HOST must be localhost or a plain IPv4 or IPv6 address. Set the port separately in PORT.');
  }
  // Canonicalise IPv6 so expanded forms of :: and ::1 behave identically.
  return family === 6 ? new URL(`http://[${host}]`).hostname.slice(1, -1) : host;
}

// Wildcard addresses are for listening. Local clients need a concrete destination.
export function localOrigin(host: string, port: number): string {
  if (host === '0.0.0.0') host = loopback;
  if (host === '::') host = '::1';
  return `http://${host.includes(':') ? `[${host}]` : host}:${port}`;
}
