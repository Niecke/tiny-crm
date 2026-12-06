import { type Api, unwrap } from './api/client'
import { saveBlob } from './download'

// Everything the account has stored (backend/app/export.py). The archive is
// behind the login, so it is fetched with the token as a blob and saved from
// there, like the vCard export.
export async function exportAllData(api: Api, today = new Date()) {
  const blob = (await unwrap(api.GET('/users/me/export', { parseAs: 'blob' }))) as unknown as Blob
  saveBlob(blob, `tinycrm-export-${today.toISOString().slice(0, 10)}.zip`)
}
