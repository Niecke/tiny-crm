import { describe, expect, test } from 'vitest'
import { canStore, cropRect, importCard } from './businessCards'
import { NO_CHANNEL_BASIS } from './contacts'
import { contact } from './test/fixtures'
import { http, server, testApi, useNodeFiles } from './test/server'

describe('cropRect', () => {
  test('widens the box by 2% of its size on each side', () => {
    expect(cropRect([100, 200, 600, 500], 1600, 1200)).toEqual({ x: 90, y: 194, width: 520, height: 312 })
  })

  test('stays inside the photo', () => {
    expect(cropRect([0, 0, 1700, 1300], 1600, 1200)).toEqual({ x: 0, y: 0, width: 1600, height: 1200 })
  })

  test.each([
    ['no box', null],
    ['an empty one', []],
    ['too few values', [1, 2, 3]],
    ['left and right swapped', [500, 10, 100, 200]],
    ['no height', [10, 100, 200, 100]],
    ['outside the photo', [2000, 2000, 2400, 2300]],
    ['coordinates from 0 to 1', [0, 0, 1, 1]],
    ['too narrow to be a card', [100, 100, 200, 900]],
    ['too low to be a card', [100, 100, 900, 180]],
  ])('%s is no crop', (_, box) => {
    expect(cropRect(box, 1600, 1200)).toBeNull()
  })
})

test('only a redrawn JPEG can be stored, never the original file', () => {
  const original = new File(['photo'], 'card.jpg', { type: 'image/jpeg' })
  expect(canStore(new Blob(['redrawn'], { type: 'image/jpeg' }), original)).toBe(true)
  expect(canStore(original, original)).toBe(false)
  expect(canStore(new Blob(['other'], { type: 'image/heic' }), original)).toBe(false)
})

test.each([
  ['both sides', { front: 3, back: 2 }],
  ['only the back', { front: null, back: 2 }],
  ['no photo', { front: null, back: null }],
])('importCard sends the checked card with %s', async (_, sizes) => {
  useNodeFiles()
  let form: FormData | undefined
  server.use(
    http.post('/business-cards/import', async ({ request, response }) => {
      form = await request.formData()
      return response(201).json(contact())
    }),
  )
  const photo = (size: number | null) => (size ? new Blob([new Uint8Array(size)], { type: 'image/jpeg' }) : null)
  await importCard(
    testApi(),
    { contact: { name: 'Ada Lovelace', tags: [], ...NO_CHANNEL_BASIS } },
    { front: photo(sizes.front), back: photo(sizes.back) },
  )
  expect(JSON.parse(form?.get('card') as string)).toMatchObject({ contact: { name: 'Ada Lovelace' } })
  for (const side of ['front', 'back'] as const) {
    const file = form?.get(side) as File | null
    expect(file && [file.size, file.type]).toEqual(sizes[side] && [sizes[side], 'image/jpeg'])
  }
})
