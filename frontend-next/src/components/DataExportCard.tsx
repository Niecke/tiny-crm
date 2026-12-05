import { useState } from 'react'
import { type Api, unwrap } from '../api/client'
import { saveBlob } from '../download'
import { Button } from './ui/Button'

// The archive is behind the login, so it is fetched with the token as a blob
// and saved from there, like the vCard export.
export async function exportAllData(api: Api, today = new Date()) {
  const blob = (await unwrap(api.GET('/users/me/export', { parseAs: 'blob' }))) as unknown as Blob
  saveBlob(blob, `tinycrm-export-${today.toISOString().slice(0, 10)}.zip`)
}

// The account page's "Your data" panel: one download of everything stored
// (backend/app/export.py, FEATURES.md "Personal data (GDPR)").
export function DataExportCard({ api }: { api: Api }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleExport = async () => {
    setError(null)
    setBusy(true)
    try {
      await exportAllData(api)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Export failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Your data</h2>
      </div>
      <div className="panel-body">
        <p className="muted">Everything you have stored, archived records and documents included, as a ZIP.</p>
        {error && <p className="form-error">{error}</p>}
        <Button onPress={() => void handleExport()} isDisabled={busy}>
          {busy ? 'Preparing export…' : 'Export all data'}
        </Button>
      </div>
    </section>
  )
}
