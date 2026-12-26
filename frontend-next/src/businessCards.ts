import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { BusinessCardImport } from './api/types'

// Longest edge a card photo is sent at. Plenty for the small print on a card,
// and a phone's 12-megapixel photo shrinks from several MB to a few hundred KB —
// well under the backend's 5 MB a side.
export const MAX_EDGE = 1600

const toJpeg = (canvas: HTMLCanvasElement) =>
  new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.85))

// The photo as a JPEG no larger than MAX_EDGE on its longest side. Drawing it
// through a canvas also turns what a phone camera produces (HEIC on an iPhone)
// into something the backend accepts. A file the browser cannot decode is
// sent to be read as it is, and the backend says what is wrong with it.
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
    return (await toJpeg(canvas)) ?? file
  } catch {
    return file
  } finally {
    URL.revokeObjectURL(url)
  }
}

// The scan's boxes are pixels of the photos as sent, not of the original
// files, so those come back with it.
export async function scanCard(api: Api, front: File, back: File | null) {
  const sent = { front: await shrinkPhoto(front), back: back ? await shrinkPhoto(back) : null }
  const form = new FormData()
  form.append('front', sent.front, 'front.jpg')
  if (sent.back) form.append('back', sent.back, 'back.jpg')
  const scan = await unwrap(
    api.POST('/business-cards/scan', {
      // The schema types the files as strings; the real body is the FormData.
      body: {} as never,
      bodySerializer: () => form,
    }),
  )
  return { scan, sent }
}

// The model's coordinates are approximate, so the box is widened a little.
const CROP_MARGIN = 0.02
// A crop narrower or lower than this share of the photo is a misread box (say,
// coordinates from 0 to 1), not a card.
const MIN_CROP_SHARE = 0.1

export type Rect = { x: number; y: number; width: number; height: number }

// The part of a width × height photo that `box` ([left, top, right, bottom])
// describes, or null when nothing sensible remains of it.
export function cropRect(box: number[] | null | undefined, width: number, height: number): Rect | null {
  if (box?.length !== 4) return null
  const [left, top, right, bottom] = box as [number, number, number, number]
  if (!(right > left && bottom > top)) return null
  const marginX = (right - left) * CROP_MARGIN
  const marginY = (bottom - top) * CROP_MARGIN
  const x = Math.max(0, Math.floor(left - marginX))
  const y = Math.max(0, Math.floor(top - marginY))
  const w = Math.min(width, Math.ceil(right + marginX)) - x
  const h = Math.min(height, Math.ceil(bottom + marginY)) - y
  return w >= width * MIN_CROP_SHARE && h >= height * MIN_CROP_SHARE ? { x, y, width: w, height: h } : null
}

// Whether a side can be stored. shrinkPhoto hands back the original file when it
// cannot redraw it: that one is full size and still carries its metadata, such
// as where it was taken.
export const canStore = (photo: Blob, original: File) => photo !== original && photo.type === 'image/jpeg'

// The card cut out of its photo, or null — then the whole photo is used.
export async function cropPhoto(blob: Blob, box: number[] | null | undefined): Promise<Blob | null> {
  if (!box) return null
  const url = URL.createObjectURL(blob)
  try {
    const image = new Image()
    image.src = url
    await image.decode()
    const rect = cropRect(box, image.naturalWidth, image.naturalHeight)
    if (!rect) return null
    const canvas = document.createElement('canvas')
    canvas.width = rect.width
    canvas.height = rect.height
    const context = canvas.getContext('2d')
    if (!context) return null
    context.drawImage(image, rect.x, rect.y, rect.width, rect.height, 0, 0, rect.width, rect.height)
    return await toJpeg(canvas)
  } catch {
    return null
  } finally {
    URL.revokeObjectURL(url)
  }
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

// The checked card as one JSON field, its photos beside it as files.
export function importCard(api: Api, card: BusinessCardImport, photos: { front: Blob | null; back: Blob | null }) {
  const form = new FormData()
  form.append('card', JSON.stringify(card))
  if (photos.front) form.append('front', photos.front, 'front.jpg')
  if (photos.back) form.append('back', photos.back, 'back.jpg')
  return unwrap(
    api.POST('/business-cards/import', {
      // As for the scan: the body is the FormData, not what the schema types.
      body: {} as never,
      bodySerializer: () => form,
    }),
  )
}
