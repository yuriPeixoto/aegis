import { defineConfig, devices } from '@playwright/test'

const PREVIEW_PORT = 4174

// Visual comparison of the production build (e2e-visual/README.md). Local only:
// the baselines depend on the OS fonts, so they are not in git or in CI.
export default defineConfig({
  testDir: './e2e-visual',
  snapshotPathTemplate: '{testDir}/__screens__/{arg}{ext}',
  fullyParallel: true,
  reporter: 'list',
  use: {
    baseURL: `http://localhost:${PREVIEW_PORT}`,
    locale: 'pt-BR',
    timezoneId: 'America/Cuiaba',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `npm run preview -- --port ${PREVIEW_PORT} --strictPort`,
    url: `http://localhost:${PREVIEW_PORT}/login`,
    reuseExistingServer: false,
  },
})
