import path from 'node:path';
import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';
import { devPorts } from '../shared/ports';

export default defineConfig(({ command, mode, isPreview }) => {
  const plugins = [react()];
  if (command !== 'serve' || isPreview) return { plugins };

  const env = loadEnv(mode, path.resolve(__dirname, '..'), ['PORT', 'DEV_WEB_PORT']);
  const { api, web } = devPorts(env);
  return {
    plugins,
    server: { port: web, strictPort: true, proxy: { '/api': `http://127.0.0.1:${api}` } },
  };
});
