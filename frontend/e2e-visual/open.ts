import { expect, type Page } from '@playwright/test'
import { NOW, TOKEN_STORAGE_KEY, mockApi, type Screen } from './shared'

/** Opens a screen with the mocked API and a fixed clock, once its data shows. */
export async function openScreen(page: Page, screen: Screen) {
  await page.clock.setFixedTime(NOW)
  const api = await mockApi(page)
  if (screen.signedIn) {
    await page.addInitScript((key) => localStorage.setItem(key, 'visual-token'), TOKEN_STORAGE_KEY)
  }
  await page.goto(screen.path)
  await expect(page.getByText(screen.ready, { exact: false }).first()).toBeVisible()
  await page.waitForLoadState('networkidle')
  return api
}
