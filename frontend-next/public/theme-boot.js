// The account's look (#462) before the first paint. src/theme.ts stores the
// signed-in account's choice under this key; reading it here, in a classic
// script that runs before the app's modules, keeps a reload from flashing the
// classic look until /users/me arrives. An inline script would do the same,
// but the Content-Security-Policy refuses those (#155).
try {
  if (localStorage.getItem('tinycrm.theme') === 'new') {
    const root = document.documentElement
    root.dataset.theme = 'new'
    // The phone's browser bar follows the sidebar colour, as applyTheme does
    // in the signed-in app; signed-out pages never run that. The app's
    // stylesheet loads after this script, so read the token once it is in,
    // and again when the system switches between light and dark.
    const syncThemeColor = () => {
      const sidebar = getComputedStyle(root).getPropertyValue('--color-sidebar').trim()
      if (sidebar) document.querySelector('meta[name="theme-color"]')?.setAttribute('content', sidebar)
    }
    window.addEventListener('load', syncThemeColor)
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', syncThemeColor)
  }
} catch {
  // Storage blocked: start classic; the app applies the account's theme.
}
