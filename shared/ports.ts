// Used by the API and the Vite dev server. Only Vite needs the second port.
const defaults = { PORT: 39781, DEV_WEB_PORT: 39780 };

export function readPort(name: keyof typeof defaults, value?: string) {
  if (value === undefined) return defaults[name];
  const port = Number(value);
  if (!/^\d+$/.test(value) || port < 1 || port > 65535) {
    throw new Error(`${name} must be a whole number between 1 and 65535.`);
  }
  return port;
}

export function devPorts(env: { PORT?: string; DEV_WEB_PORT?: string }) {
  const api = readPort('PORT', env.PORT);
  const web = readPort('DEV_WEB_PORT', env.DEV_WEB_PORT);
  if (api === web) throw new Error('Set DEV_WEB_PORT and PORT to different ports for development.');
  return { api, web };
}
