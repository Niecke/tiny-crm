import { useSyncExternalStore } from 'react'

// The photos of cards already uploaded, by scan id, for the review and for
// "Try again" (#287). Only in this tab's memory. They outlive the scan page,
// which saving a contact leaves, and are released when their scan is imported
// or discarded, or at sign-out.

export type CardFiles = { front: File; back: File | null }

// A photo and the object URL that shows it.
export type CardPhoto = { file: File; url: string }

// The same photos as they were sent to be read: the draft's boxes are pixels of
// these, and they are what a saved card keeps.
export type SentPhotos = { front: Blob; back: Blob | null }

export type HeldUpload = { files: CardFiles; sent: SentPhotos; front: CardPhoto; back: CardPhoto | null }

let uploads: ReadonlyMap<string, HeldUpload> = new Map()
const listeners = new Set<() => void>()

const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

const set = (next: ReadonlyMap<string, HeldUpload>) => {
  uploads = next
  listeners.forEach((listener) => listener())
}

const photo = (file: File): CardPhoto => ({ file, url: URL.createObjectURL(file) })

const revoke = ({ front, back }: HeldUpload) => {
  URL.revokeObjectURL(front.url)
  if (back) URL.revokeObjectURL(back.url)
}

export const keepUpload = (id: string, files: CardFiles, sent: SentPhotos) =>
  set(new Map(uploads).set(id, { files, sent, front: photo(files.front), back: files.back && photo(files.back) }))

// The same photos, now under a new scan: `sent` is what that scan was given,
// and so what its boxes are pixels of.
export const moveUpload = (from: string, to: string, sent: SentPhotos) => {
  const upload = uploads.get(from)
  if (!upload) return
  const next = new Map(uploads)
  next.delete(from)
  set(next.set(to, { ...upload, sent }))
}

export const dropUpload = (id: string) => {
  const upload = uploads.get(id)
  if (!upload) return
  revoke(upload)
  const next = new Map(uploads)
  next.delete(id)
  set(next)
}

export const clearCardUploads = () => {
  uploads.forEach(revoke)
  set(new Map())
}

export function useCardUploads() {
  const held = useSyncExternalStore(subscribe, () => uploads)
  return { get: (id: string) => held.get(id), keep: keepUpload, move: moveUpload, drop: dropUpload }
}
