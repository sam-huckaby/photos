import { defineConfig } from '@playwright/test'
import { fileURLToPath } from 'node:url'
export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 180000,
  use: { baseURL: 'http://127.0.0.1:8089', channel: 'chrome', headless: true, trace: 'retain-on-failure' },
  webServer: {
    command: 'python3 scripts/e2e-server.py',
    cwd: fileURLToPath(new URL('..', import.meta.url)),
    url: 'http://127.0.0.1:8089/api/v1/health',
    reuseExistingServer: false,
  },
})
