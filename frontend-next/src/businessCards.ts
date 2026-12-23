import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { BusinessCardImport } from './api/types'

// Longest edge a card photo is sent at. Plenty for the small print on a card,
// and a phone's 12-megapixel photo shrinks from several MB to a few hundred KB —
// well under the backend's 5 MB a side.
export const MAX_EDGE = 1600

// The photo as a JPEG no larger than MAX_EDGE on its longest side. Drawing it
// through a canvas also turns what a phone camera produces (HEIC on an iPhone)
// into something the backend accepts. A file the browser cannot decode is
// sent as it is, and the backend says what is wrong with it.
export async function shrinkPhoto(file: File): Promise<Blob> {
  const url = URL.createObjectURL(file)
  try {
    const image = new Image()
    image.src = url
    await image.decode()
    const scale = Math.min(1, MAX_EDGE / Math.max(image.naturalWidth, image.naturalHeight))
    const canvas = document.createElement('canvas')
    canvas.width = Math.round(image.naturalWidth * scale)
    canvas.height = Math.round(image.naturalHeight * scale)
    canvas.getContext('2d')?.drawImage(image, 0, 0, canvas.width, canvas.height)
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.85))
    return blob ?? file
  } catch {
    return file
  } finally {
    URL.revokeObjectURL(url)
  }
}

export async function scanCard(api: Api, front: File, back: File | null) {
  const form = new FormData()
  form.append('front', await shrinkPhoto(front), 'front.jpg')
  if (back) form.append('back', await shrinkPhoto(back), 'back.jpg')
  return unwrap(
    api.POST('/business-cards/scan', {
      // The schema types the files as strings; the real body is the FormData.
      body: {} as never,
      bodySerializer: () => form,
    }),
  )
}

// How often the list asks while the worker still has a card to read.
export const SCAN_POLL_MS = 2_000

export const cardScansQuery = (api: Api) =>
  queryOptions({
    queryKey: ['card-scans'],
    queryFn: () => unwrap(api.GET('/business-cards/scans')),
    refetchInterval: (query) =>
      query.state.data?.some((s) => s.status === 'pending' || s.status === 'reading') ? SCAN_POLL_MS : false,
  })

// One scan with its draft. Not kept once closed: the company match is made when
// the scan is fetched, and the form takes its values only once.
export const cardScanQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['card-scan', id],
    queryFn: () => unwrap(api.GET('/business-cards/scans/{scan_id}', { params: { path: { scan_id: id } } })),
    gcTime: 0,
    refetchOnWindowFocus: false,
  })

export const discardScan = (api: Api, id: string) =>
  unwrap(api.DELETE('/business-cards/scans/{scan_id}', { params: { path: { scan_id: id } } }))

export const importCard = (api: Api, body: BusinessCardImport) => unwrap(api.POST('/business-cards/import', { body }))
