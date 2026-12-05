import { defaultParseSearch } from '@tanstack/react-router'
import { describe, expect, it } from 'vitest'
import { Route as ContactsRoute } from './routes/_authed/contacts/route'
import { Route as DocumentsRoute } from './routes/_authed/documents/route'
import { Route as InteractionsRoute } from './routes/_authed/interactions/route'
import { Route as TasksRoute } from './routes/_authed/tasks/route'

const routes = { contacts: ContactsRoute, tasks: TasksRoute, interactions: InteractionsRoute, documents: DocumentsRoute }

// What a list route makes of a URL query, through the router's own parser.
const tagsFrom = (route: (typeof routes)[keyof typeof routes], query: string) =>
  (route.options.validateSearch as unknown as { parse: (v: unknown) => { tag?: string[] } }).parse(
    defaultParseSearch(query),
  ).tag

describe.each(Object.entries(routes))('the %s list tag param', (_, route) => {
  it.each([
    ['?tag=vip', ['vip']],
    ['?tag=2024', ['2024']],
    ['?tag=true', ['true']],
    ['?tag=null', ['null']],
    ['?tag=%5B%22a%22%2C%22b%22%5D', ['a', 'b']],
    ['?tag=%5B2024%2C%22b%22%5D', ['2024', 'b']],
  ])('reads %s as a tag filter', (query, tags) => {
    expect(tagsFrom(route, query)).toEqual(tags)
  })

  it('has no tag filter without the param', () => {
    expect(tagsFrom(route, '')).toBeUndefined()
  })
})
