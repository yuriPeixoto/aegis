import { expect, test, type Page } from '@playwright/test'
import { TOKEN_STORAGE_KEY, mockApi } from './mockApi'

function collectPageErrors(page: Page): string[] {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  return errors
}

async function signInOnForm(page: Page) {
  await page.getByLabel('E-mail').fill('agent@example.test')
  await page.getByLabel('Senha').fill('secret-password')
  await page.getByRole('button', { name: 'Entrar' }).click()
}

test('login, inbox and ticket detail', async ({ page }) => {
  const errors = collectPageErrors(page)
  const api = await mockApi(page, { sessionExpired: true })

  await page.goto('/')
  await expect(page).toHaveURL(/\/login$/)
  await signInOnForm(page)

  await expect(page).toHaveURL(/\/$/)
  const row = page.getByRole('button', { name: /Report export fails/ })
  await expect(row).toBeVisible()
  await expect(page.getByText('Driver app login')).toBeVisible()

  await row.click()
  await expect(page).toHaveURL(/\/tickets\/42$/)
  await expect(page.getByText('The export button does nothing.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Iniciar Atendimento' })).toBeVisible()

  await page.goBack()
  await expect(page.getByText('Driver app login')).toBeVisible()

  expect(errors).toEqual([])
  expect(api.unhandled).toEqual([])
})

test('back and forward of the browser move between the inbox and the tickets', async ({ page }) => {
  const errors = collectPageErrors(page)
  const api = await mockApi(page)
  await page.addInitScript((key) => localStorage.setItem(key, 'smoke-token'), TOKEN_STORAGE_KEY)
  const inboxRow = page.getByRole('button', { name: /Driver app login/ })

  await page.goto('/')
  await page.getByRole('button', { name: /Report export fails/ }).click()
  await expect(page).toHaveURL(/\/tickets\/42$/)
  await expect(page.getByText('The export button does nothing.')).toBeVisible()

  await page.goBack()
  await expect(page).toHaveURL(/\/$/)
  await expect(inboxRow).toBeVisible()

  await page.goForward()
  await expect(page).toHaveURL(/\/tickets\/42$/)
  await expect(page.getByText('The export button does nothing.')).toBeVisible()

  await page.goBack()
  await inboxRow.click()
  await expect(page).toHaveURL(/\/tickets\/43$/)
  await page.goBack()
  await expect(inboxRow).toBeVisible()
  await page.goForward()
  await expect(page).toHaveURL(/\/tickets\/43$/)
  await expect(page.getByText('SUP-2026-0043')).toBeVisible()

  expect(errors).toEqual([])
  expect(api.unhandled).toEqual([])
})

test('a tab left open on a ticket with an expired session goes to login and back to the ticket', async ({ page }) => {
  const errors = collectPageErrors(page)
  const api = await mockApi(page, { sessionExpired: true })
  await page.addInitScript((key) => {
    if (!sessionStorage.getItem('smoke-seeded')) {
      localStorage.setItem(key, 'expired-token')
      sessionStorage.setItem('smoke-seeded', '1')
    }
  }, TOKEN_STORAGE_KEY)

  await page.goto('/tickets/42')

  await expect(page).toHaveURL(/\/login\?next=%2Ftickets%2F42$/)
  await signInOnForm(page)
  await expect(page).toHaveURL(/\/tickets\/42$/)
  await expect(page.getByText('The export button does nothing.')).toBeVisible()

  expect(errors).toEqual([])
  expect(api.unhandled).toEqual([])
})

test('an index.html from before a deploy reloads instead of staying blank', async ({ page }) => {
  await mockApi(page)
  await page.addInitScript((key) => localStorage.setItem(key, 'smoke-token'), TOKEN_STORAGE_KEY)

  // The first load gets an index.html whose bundle the deploy deleted.
  let documentLoads = 0
  // Only the page itself: /v1/tickets/42 stays with the API mock
  await page.route((url) => url.pathname === '/tickets/42', async (route) => {
    documentLoads += 1
    if (documentLoads > 1) return route.continue()
    const response = await route.fetch()
    const html = (await response.text()).replace(/\/assets\/index-[\w-]+\.js/, '/assets/index-gone.js')
    return route.fulfill({ response, body: html })
  })

  await page.goto('/tickets/42')

  await expect(page.getByText('The export button does nothing.')).toBeVisible()
  expect(documentLoads).toBe(2)
})
