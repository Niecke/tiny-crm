import { useQuery } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useRef, useState } from 'react'
import { Button as AriaButton, ComboBox, Input, ListBox, ListBoxItem, Popover } from 'react-aria-components'
import { tagsQuery } from '../tags'
import { Button } from './ui/Button'

// A list's tag filter (#15): pick from the tags that exist, never type a new
// one — a tag nobody carries can only ever filter to an empty list. The look
// and the combobox are TagPicker's, without its "Add …" option. Several tags
// narrow: a record has to carry every one of them, as the API reads `?tag=`.
export function TagFilter({
  label = 'Tags',
  value,
  onChange,
  archived = false,
}: {
  label?: string
  value: string[]
  onChange: (tags: string[]) => void
  // The list shows archived records: offer the tags those carry.
  archived?: boolean
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const { data: allTags = [] } = useQuery(tagsQuery(api, archived))
  const [text, setText] = useState('')
  // The label of the option just picked: the combobox writes it into the
  // input on selection, which must not become the next search.
  const picked = useRef<string | null>(null)

  const query = text.trim().toLowerCase()
  // Exact, as the API matches: "Client" and "client" are two tags.
  const options = allTags
    .filter((t) => !value.includes(t))
    .filter((t) => !query || t.toLowerCase().includes(query))
    .map((t) => ({ id: t, label: t }))

  const handleInputChange = (t: string) => {
    if (picked.current !== null && (t === picked.current || t === '')) {
      picked.current = null
      setText('')
      return
    }
    picked.current = null
    setText(t)
  }

  const handleSelectionChange = (key: string | number | null) => {
    if (key === null) return
    const tag = String(key)
    if (allTags.includes(tag) && !value.includes(tag)) {
      picked.current = tag
      onChange([...value, tag])
    }
    setText('')
  }

  return (
    <div className="tag-filter">
      <ComboBox
        className="field"
        aria-label={`Filter by ${label.toLowerCase()}`}
        items={options}
        selectedKey={null}
        onSelectionChange={handleSelectionChange}
        inputValue={text}
        onInputChange={handleInputChange}
        menuTrigger="focus"
        allowsEmptyCollection
      >
        <div className="picker">
          <Input
            className="input"
            placeholder={value.length ? 'Add a tag…' : 'Any tag'}
            onBlur={() => setText('')}
            onKeyDown={(e) => {
              if (e.key === 'Backspace' && text === '' && value.length > 0) {
                e.preventDefault()
                onChange(value.slice(0, -1))
              }
            }}
          />
          <AriaButton className="picker-button" aria-label={`Show ${label.toLowerCase()}`}>
            <span aria-hidden="true">▾</span>
          </AriaButton>
        </div>
        <Popover className="popover" offset={4}>
          <ListBox
            className="listbox"
            renderEmptyState={() => (
              <div className="listbox-empty">
                {allTags.length === 0 ? 'No tags yet.' : text.trim() ? `No tag matches “${text.trim()}”.` : 'No more tags.'}
              </div>
            )}
          >
            {(option: { id: string; label: string }) => (
              <ListBoxItem id={option.id} textValue={option.label} className="listbox-item">
                {option.label}
              </ListBoxItem>
            )}
          </ListBox>
        </Popover>
      </ComboBox>
      {value.length > 0 && (
        <ul className="chips" aria-label={`Filtered by ${label.toLowerCase()}`}>
          {value.map((tag) => (
            <li key={tag} className="chip">
              <span>{tag}</span>
              <Button
                variant="quiet"
                className="chip-remove"
                onPress={() => onChange(value.filter((v) => v !== tag))}
                aria-label={`Remove tag filter ${tag}`}
              >
                ×
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
