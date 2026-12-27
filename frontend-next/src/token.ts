// A login (backend/app/auth/sessions.py) is an access token that lives 15
// minutes and a refresh token that renews it. Only the access token is kept
// here, in localStorage, so a login survives a closed tab and every tab shares
// one session. The refresh token lives for months and is in an HttpOnly cookie
// that no script can read — see FRONTEND.md, "Token storage". All access to
// the access token goes through this file.
const ACCESS_KEY = 'tinycrm.token'
// Where the refresh token was kept before the cookie. A session from then is
// traded for the cookie at its next renewal.
const LEGACY_REFRESH_KEY = 'tinycrm.refresh'

function read(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export function getToken(): string | null {
  return read(ACCESS_KEY)
}

export function getLegacyRefreshToken(): string | null {
  const token = read(LEGACY_REFRESH_KEY)
  // The old frontend, renewing against the new backend, stores the field that
  // is no longer there as this string.
  return token === 'undefined' ? null : token
}

export function setToken({ access_token }: { access_token: string }) {
  try {
    localStorage.setItem(ACCESS_KEY, access_token)
    localStorage.removeItem(LEGACY_REFRESH_KEY)
  } catch {
    // Storage blocked (private mode, site data disabled): the login still
    // works for this page load, it just is not remembered.
  }
}

export function clearTokens() {
  try {
    localStorage.removeItem(ACCESS_KEY)
    localStorage.removeItem(LEGACY_REFRESH_KEY)
  } catch {
    // Nothing stored, nothing to clear.
  }
}

// Renew this long before the access token actually expires, so a request
// never leaves with a token that dies on the way.
const EXPIRY_MARGIN_SECONDS = 30

// Reads the JWT's own `exp` rather than keeping a separate timestamp that
// could drift from the token it describes. Unreadable counts as expiring: the
// refresh will sort it out, or fail and send the user to sign in.
export function expiresSoon(token: string): boolean {
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')
    const { exp } = JSON.parse(atob(payload)) as { exp?: unknown }
    return typeof exp !== 'number' || exp - EXPIRY_MARGIN_SECONDS <= Date.now() / 1000
  } catch {
    return true
  }
}
