import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './browser',
  outputDir: '../state/benchmark-v4/ui-browser/results',
  reporter: 'list',
  // Browser scenarios share one isolated backend and its capture state.
  workers: 1,
  use: { baseURL: 'http://127.0.0.1:18747', browserName: 'chromium' },
  webServer: {
    command: 'python3 browser/server.py',
    url: 'http://127.0.0.1:18747/ui/',
    reuseExistingServer: false,
  },
})
