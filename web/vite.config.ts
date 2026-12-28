import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// In development the API runs on :3001; in production Express serves web/dist itself.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { '/api': 'http://localhost:3001' } },
});
