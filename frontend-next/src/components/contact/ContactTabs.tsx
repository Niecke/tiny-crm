import { useQuery } from '@tanstack/react-query'
import { useNavigate, useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { Tab, TabList, TabPanel, Tabs } from 'react-aria-components'
import type { ContactRead, TimelineItemType } from '../../api/types'
import { type ContactTab, contactTabs, contactTimelineQuery } from '../../contacts'
import { linkedDealsQuery } from '../../deals'
import { linkedDocumentsQuery } from '../../documents'
import { linkedInteractionsQuery, useToggleHappened } from '../../interactions'
import { linkedTasksQuery, useToggleDone } from '../../tasks'
import { useSelectedTabInView } from '../../useSelectedTabInView'
import type { ContactFilters } from './ContactHeader'
import { DealsPanel } from './DealsPanel'
import { DocumentsPanel } from './DocumentsPanel'
import { InteractionsPanel } from './InteractionsPanel'
import { TasksPanel } from './TasksPanel'
import { TimelinePanel } from './TimelinePanel'

// The records linked to a contact, one tab each. What has to survive a tab
// switch lives here, because the panel that is not shown is unmounted: the
// filters, and the two ticking-off mutations, which the timeline shares with
// the Tasks and Interactions tabs along with their notices and errors.
export function ContactTabs({
  contact: c,
  tab,
  filters,
}: {
  contact: ContactRead
  tab: ContactTab
  filters: ContactFilters
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const navigate = useNavigate()
  const [timelineType, setTimelineType] = useState<string>('all')
  const timelineFilter =
    timelineType === 'all' ? undefined : { types: [timelineType as TimelineItemType] }
  const [showDone, setShowDone] = useState(false)
  const taskToggle = useToggleDone(api)
  const interactionToggle = useToggleHappened(api)
  const [now] = useState(() => Date.now())
  const tabsRef = useSelectedTabInView(tab, true)

  // Every tab's records are fetched at once, not when it opens: the labels
  // show counts, and switching tabs should not wait on a request. The panels
  // ask with the same options, so they read the same cache entries.
  const timeline = useQuery(contactTimelineQuery(api, c.id, timelineFilter))
  const tasks = useQuery(linkedTasksQuery(api, { contact_id: c.id }, showDone))
  const interactions = useQuery(linkedInteractionsQuery(api, { contact_id: c.id }))
  const deals = useQuery(linkedDealsQuery(api, { contact_id: c.id }))
  const documents = useQuery(linkedDocumentsQuery(api, { contact_id: c.id }))
  const counts: Record<ContactTab, number | undefined> = {
    timeline: timeline.data?.total,
    tasks: tasks.data?.total,
    interactions: interactions.data?.total,
    deals: deals.data?.total,
    documents: documents.data?.total,
  }

  return (
    <Tabs
      className="panel"
      selectedKey={tab}
      onSelectionChange={(key) => {
        const next = contactTabs.find((t) => t === key) ?? 'timeline'
        void navigate({
          to: '.',
          search: { ...filters, tab: next === 'timeline' ? undefined : next },
          replace: true,
        })
      }}
    >
      <TabList className="tabs" aria-label="Linked records" ref={tabsRef}>
        {contactTabs.map((t) => (
          <Tab key={t} id={t} className="tab">
            {t[0].toUpperCase() + t.slice(1)}
            {counts[t] !== undefined && <span className="tab-count">{counts[t]}</span>}
          </Tab>
        ))}
      </TabList>

      <TabPanel id="timeline" className="panel-body">
        <TimelinePanel
          contact={c}
          type={timelineType}
          onTypeChange={setTimelineType}
          filter={timelineFilter}
          taskToggle={taskToggle}
          interactionToggle={interactionToggle}
        />
      </TabPanel>

      <TabPanel id="tasks" className="panel-body">
        <TasksPanel contact={c} showDone={showDone} onShowDoneChange={setShowDone} taskToggle={taskToggle} now={now} />
      </TabPanel>

      <TabPanel id="interactions" className="panel-body">
        <InteractionsPanel contactId={c.id} interactionToggle={interactionToggle} now={now} />
      </TabPanel>

      <TabPanel id="deals" className="panel-body">
        <DealsPanel contactId={c.id} />
      </TabPanel>

      <TabPanel id="documents" className="panel-body">
        <DocumentsPanel contactId={c.id} />
      </TabPanel>
    </Tabs>
  )
}
