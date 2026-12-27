import { useState } from 'react'
import type { Api } from '../api/client'
import { exportAllData } from '../dataExport'
import { Button } from './ui/Button'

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
        <div className="form-actions">
          <Button onPress={() => void handleExport()} isDisabled={busy}>
            {busy ? 'Preparing export…' : 'Export all data'}
          </Button>
        </div>
      </div>
    </section>
  )
}
