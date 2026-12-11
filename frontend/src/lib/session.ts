import { hardNavigate } from './browser'

export const TOKEN_STORAGE_KEY = 'aegis_token'
export const LOGIN_PATH = '/login'
const NEXT_PARAM = 'next'
const DEFAULT_AFTER_LOGIN = '/'

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_STORAGE_KEY)
}

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_STORAGE_KEY, token)
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_STORAGE_KEY)
}

/**
 * Only same-origin, absolute paths are accepted as a place to return to after
 * login: anything else ("//host", "/\host", a full URL, control characters)
 * would turn the login page into an open redirect.
 */
export function safeNextPath(raw: string | null | undefined): string {
  if (!raw || !raw.startsWith('/')) return DEFAULT_AFTER_LOGIN
  if (raw.startsWith('//')) return DEFAULT_AFTER_LOGIN
  // Browsers read "\" as "/", so "/\host" is "//host"
  // eslint-disable-next-line no-control-regex -- rejecting control characters is the point
  if (/[\u0000-\u001f\u007f\\]/.test(raw)) return DEFAULT_AFTER_LOGIN
  if (raw === LOGIN_PATH || raw.startsWith(`${LOGIN_PATH}?`)) return DEFAULT_AFTER_LOGIN
  return raw
}

/** The login URL that brings the user back to `path` once they sign in again. */
export function loginPathFor(path: string): string {
  const next = safeNextPath(path)
  if (next === DEFAULT_AFTER_LOGIN) return LOGIN_PATH
  return `${LOGIN_PATH}?${NEXT_PARAM}=${encodeURIComponent(next)}`
}

export function nextPathFromSearch(search: string): string {
  return safeNextPath(new URLSearchParams(search).get(NEXT_PARAM))
}

function currentPath(): string {
  const { pathname, search, hash } = window.location
  return `${pathname}${search}${hash}`
}

/**
 * The session is gone (expired or revoked token): drop it and reload on the
 * login page, remembering where the user was. A full page load also throws
 * away every cached query of the old session.
 */
export function endSessionAndGoToLogin(): void {
  clearToken()
  if (window.location.pathname === LOGIN_PATH) return
  hardNavigate(loginPathFor(currentPath()))
}
