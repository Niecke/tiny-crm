// Runtime configuration, read the same way the Flutter app reads it: one image
// runs in staging and production, so the API URL cannot be baked in at build
// time. The chart mounts config.json into this image at /config.json.
export type AppConfig = {
  apiUrl: string
}

export async function loadConfig(): Promise<AppConfig> {
  // Same origin, as in production; `npm run dev` proxies it (vite.config.ts).
  const fallback: AppConfig = { apiUrl: `${window.location.origin}/api` }
  try {
    const res = await fetch(`${import.meta.env.BASE_URL}config.json`, { cache: 'no-cache' })
    if (!res.ok) return fallback
    const data = (await res.json()) as Partial<AppConfig>
    return typeof data.apiUrl === 'string' ? { apiUrl: data.apiUrl } : fallback
  } catch {
    return fallback
  }
}
