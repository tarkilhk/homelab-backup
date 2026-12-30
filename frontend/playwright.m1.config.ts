import { defineConfig } from '@playwright/test'

const baseURL = 'http://127.0.0.1:15174'

export default defineConfig({
  testDir: './e2e',
  testMatch: 'services.pw.ts',
  outputDir: 'node_modules/.tmp/playwright-m1',
  workers: 1,
  reporter: 'list',
  timeout: 45_000,
  use: {
    baseURL,
    browserName: 'chromium',
    locale: 'en-GB',
    timezoneId: 'Asia/Singapore',
    serviceWorkers: 'block',
    reducedMotion: 'reduce',
  },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1440, height: 960 } } },
    {
      name: 'phone',
      use: {
        colorScheme: 'dark',
        viewport: { width: 390, height: 844 },
        isMobile: true,
        hasTouch: true,
      },
    },
  ],
  webServer: [
    {
      command: 'PYTHONPATH=tests .venv/bin/python -m milestone1_lab',
      cwd: '../backend',
      port: 18766,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: 'npm run dev -- --host 127.0.0.1 --port 15174 --strictPort',
      env: { VITE_API_ORIGIN: 'http://127.0.0.1:18766' },
      url: baseURL,
      reuseExistingServer: false,
      timeout: 30_000,
    },
  ],
})
