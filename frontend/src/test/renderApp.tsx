import { render } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import type { ReactElement } from 'react'
import { routerFuture, routerProviderFuture, routes } from '../router'
import { LanguageProvider } from '../contexts/LanguageContext'
import { TOKEN_STORAGE_KEY } from '../lib/session'

export const TEST_TOKEN = 'test-token'

export function signIn(): void {
  localStorage.setItem(TOKEN_STORAGE_KEY, TEST_TOKEN)
}

function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
  })
}

/** The whole app (real routes, real hooks) at `path`, with the API answered by MSW. */
export function renderApp(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path], future: routerFuture })
  const user = userEvent.setup()
  const view = render(
    <QueryClientProvider client={makeQueryClient()}>
      <LanguageProvider>
        <RouterProvider router={router} future={routerProviderFuture} />
      </LanguageProvider>
    </QueryClientProvider>,
  )
  return { ...view, router, user }
}

/** One component with the providers it needs (query client, router, i18n). */
export function renderWithProviders(ui: ReactElement, path = '/') {
  const router = createMemoryRouter([{ path: '*', element: ui }], { initialEntries: [path], future: routerFuture })
  const user = userEvent.setup()
  const view = render(
    <QueryClientProvider client={makeQueryClient()}>
      <LanguageProvider>
        <RouterProvider router={router} future={routerProviderFuture} />
      </LanguageProvider>
    </QueryClientProvider>,
  )
  return { ...view, router, user }
}
