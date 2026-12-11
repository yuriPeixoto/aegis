import { describe, expect, it } from 'vitest'
import { loginPathFor, nextPathFromSearch, safeNextPath } from './session'

describe('safeNextPath', () => {
  it.each([
    ['/tickets/42', '/tickets/42'],
    ['/?stalled=1', '/?stalled=1'],
    ['/dashboard/overview#top', '/dashboard/overview#top'],
  ])('keeps the in-app path %s', (raw, expected) => {
    expect(safeNextPath(raw)).toBe(expected)
  })

  it.each([
    [null],
    [undefined],
    [''],
    ['tickets/42'],
    ['https://evil.example/'],
    ['//evil.example/'],
    ['/\\evil.example/'],
    ['/tickets/42\n'],
    ['/login'],
    ['/login?next=%2F'],
  ])('falls back to the inbox for %j', (raw) => {
    expect(safeNextPath(raw)).toBe('/')
  })
})

describe('loginPathFor', () => {
  it('remembers the page to come back to', () => {
    expect(loginPathFor('/tickets/42')).toBe('/login?next=%2Ftickets%2F42')
  })

  it('needs no parameter for the inbox', () => {
    expect(loginPathFor('/')).toBe('/login')
  })

  it('round-trips through the login query string', () => {
    const search = loginPathFor('/tickets/42?tab=notes').split('?').slice(1).join('?')
    expect(nextPathFromSearch(`?${search}`)).toBe('/tickets/42?tab=notes')
  })
})
