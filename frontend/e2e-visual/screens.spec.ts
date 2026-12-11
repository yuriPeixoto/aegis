import { expect, test } from '@playwright/test'
import { openScreen } from './open'
import { VIEWPORT, screens } from './shared'

// Full-page screenshots against the local baselines (__screens__/).

test.use({ viewport: VIEWPORT })

for (const screen of screens) {
  test(screen.name, async ({ page }) => {
    const api = await openScreen(page, screen)
    await expect(page).toHaveScreenshot(`${screen.name}.png`, {
      fullPage: true,
      animations: 'disabled',
    })
    expect(api.unhandled).toEqual([])
  })
}

test('focus: login field', async ({ page }) => {
  await openScreen(page, screens[0])
  await page.getByLabel('E-mail').focus()
  await expect(page).toHaveScreenshot('focus-login-field.png', { animations: 'disabled' })
})

test('focus: first Tab on the inbox', async ({ page }) => {
  await openScreen(page, screens[1])
  await page.keyboard.press('Tab')
  await expect(page).toHaveScreenshot('focus-inbox-first-tab.png', { animations: 'disabled' })
})
