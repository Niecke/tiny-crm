import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import { fakeJwt } from './test/jwt'
import { clearTokens, expiresSoon, getLegacyRefreshToken, getToken, setToken } from './token'

describe('token storage', () => {
  afterEach(() => vi.restoreAllMocks())

  test('stores, reads and clears the access token', () => {
    expect(getToken()).toBeNull()
    setToken({ access_token: 'access' })
    expect(getToken()).toBe('access')
    clearTokens()
    expect(getToken()).toBeNull()
  })

  test('a refresh token from before the cookie is read until a new login replaces it', () => {
    localStorage.setItem('tinycrm.refresh', 'refresh')
    expect(getLegacyRefreshToken()).toBe('refresh')
    setToken({ access_token: 'access' })
    expect(localStorage.getItem('tinycrm.refresh')).toBeNull()

    localStorage.setItem('tinycrm.refresh', 'refresh')
    clearTokens()
    expect(localStorage.getItem('tinycrm.refresh')).toBeNull()
  })

  test('the "undefined" an old tab stores counts as no refresh token', () => {
    localStorage.setItem('tinycrm.refresh', 'undefined')
    expect(getLegacyRefreshToken()).toBeNull()
  })

  test('blocked storage reads as signed out and does not throw', () => {
    for (const method of ['getItem', 'setItem', 'removeItem'] as const) {
      vi.spyOn(Storage.prototype, method).mockImplementation(() => {
        throw new DOMException('blocked', 'SecurityError')
      })
    }
    expect(() => setToken({ access_token: 'access' })).not.toThrow()
    expect(getToken()).toBeNull()
    expect(() => clearTokens()).not.toThrow()
  })
})

describe('expiresSoon', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-10-01T12:00:00Z'))
  })
  afterEach(() => vi.useRealTimers())

  test('a fresh token is fine', () => {
    expect(expiresSoon(fakeJwt(15 * 60))).toBe(false)
  })

  test('renews within the last 30 seconds', () => {
    expect(expiresSoon(fakeJwt(31))).toBe(false)
    expect(expiresSoon(fakeJwt(30))).toBe(true)
  })

  test('an expired token expires soon', () => {
    expect(expiresSoon(fakeJwt(-60))).toBe(true)
  })

  test('reads base64url payloads', () => {
    // Claims chosen so the encoded payload contains "-" and "_", which plain
    // atob rejects.
    const token = fakeJwt(15 * 60, { n: '>>>???~~~' })
    expect(token.split('.')[1]).toMatch(/[-_]/)
    expect(expiresSoon(token)).toBe(false)
  })

  test.each([
    ['not a JWT', 'garbage'],
    ['a payload that is not JSON', 'eyJhbGciOiJIUzI1NiJ9.bm90IGpzb24.sig'],
    ['no exp', `x.${btoa(JSON.stringify({ sub: 'user' }))}.sig`],
    ['a non-numeric exp', `x.${btoa(JSON.stringify({ exp: 'tomorrow' }))}.sig`],
  ])('%s counts as expiring', (_, token) => {
    expect(expiresSoon(token)).toBe(true)
  })
})
