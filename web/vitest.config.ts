import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

// UI tests render the real React app in jsdom and talk to a real server started by test/globalSetup.ts.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,
    globalSetup: ['./test/globalSetup.ts'],
    setupFiles: ['./test/setup.ts'],
    testTimeout: 15000,
    hookTimeout: 30000,
  },
});
