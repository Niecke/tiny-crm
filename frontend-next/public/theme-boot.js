// The account's look (#462) before the first paint. src/theme.ts stores the
// signed-in account's choice under this key; reading it here, in a classic
// script that runs before the app's modules, keeps a reload from flashing the
// classic look until /users/me arrives. An inline script would do the same,
// but the Content-Security-Policy refuses those (#155).
try {
  if (localStorage.getItem('tinycrm.theme') === 'new') document.documentElement.dataset.theme = 'new'
} catch {
  // Storage blocked: start classic; the app applies the account's theme.
}
