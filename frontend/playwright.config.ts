import { defineConfig } from '@playwright/test'

const baseURL = 'http://127.0.0.1:15173'

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.pw.ts',
  outputDir: 'node_modules/.tmp/playwright',
  workers: 1,
  reporter: 'list',
  use: {
    baseURL,
    browserName: 'chromium',
    locale: 'en-GB',
    timezoneId: 'UTC',
    serviceWorkers: 'block',
    reducedMotion: 'reduce',
  },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1440, height: 960 } } },
    {
      name: 'phone',
      use: { colorScheme: 'dark', viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
    },
  ],
  webServer: [
    {
      command: 'PYTHONPATH=tests .venv/bin/python -m console_lab',
      cwd: '../backend',
      port: 18765,
      reuseExistingServer: false,
    },
    {
      command: 'npm run dev -- --host 127.0.0.1 --port 15173 --strictPort',
      env: { VITE_API_ORIGIN: 'http://127.0.0.1:18765' },
      url: baseURL,
      reuseExistingServer: false,
    },
  ],
})
