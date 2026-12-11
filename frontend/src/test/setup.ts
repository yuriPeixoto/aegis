import '@testing-library/jest-dom/vitest'
import { cleanup, configure } from '@testing-library/react'
import { afterAll, afterEach, beforeAll, vi } from 'vitest'
import i18n from '../lib/i18n'
import { server } from './server'

// Slower CI runners: findBy*/waitFor wait up to 3 s instead of 1 s
configure({ asyncUtilTimeout: 3000 })

// jsdom has no layout: the ticket detail scrolls to the last message on open
Element.prototype.scrollIntoView = vi.fn()

// The team works in Portuguese: tests read the screens as they do.
await i18n.changeLanguage('pt-BR')

beforeAll(() => server.listen({ onUnhandledFrame: 'error' }))
afterEach(() => {
  cleanup()
  server.resetHandlers()
  localStorage.clear()
  sessionStorage.clear()
  window.history.replaceState(null, '', '/')
})
afterAll(() => server.close())
