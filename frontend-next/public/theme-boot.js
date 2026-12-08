// The account's look (#462) before the first paint. src/theme.ts stores the
// signed-in account's choice under this key; reading it here, in a classic
// script that runs before the app's modules, keeps a reload from flashing the
// classic look until /users/me arrives. An inline script would do the same,
// but the Content-Security-Policy refuses those (#155).
try {
  const root = document.documentElement
  const dark = window.matchMedia('(prefers-color-scheme: dark)')
  if (localStorage.getItem('tinycrm.theme') === 'new') root.dataset.theme = 'new'
  // The phone's browser bar follows the sidebar colour, as applyTheme does in
  // the signed-in app; signed-out pages never run that. Until the stylesheet
  // is in, the New look's sidebar colours are used (keep in step with
  // --color-sidebar in styles.css); on load the token itself is read, and the
  // bar follows the system switching between light and dark whatever look the
  // page started in, since the account can change it without a reload.
  const meta = () => document.querySelector('meta[name="theme-color"]')
  const early = () => {
    if (root.dataset.theme === 'new') meta()?.setAttribute('content', dark.matches ? '#12151b' : '#eef0f4')
  }
  const syncThemeColor = () => {
    if (root.dataset.theme !== 'new') return
    const sidebar = getComputedStyle(root).getPropertyValue('--color-sidebar').trim()
    if (sidebar) meta()?.setAttribute('content', sidebar)
  }
  early()
  window.addEventListener('load', syncThemeColor)
  dark.addEventListener('change', syncThemeColor)
} catch {
  // Storage blocked: start classic; the app applies the account's theme.
}
