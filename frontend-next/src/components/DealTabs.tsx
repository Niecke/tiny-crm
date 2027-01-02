import { Tab, TabList, TabPanel, Tabs } from 'react-aria-components'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { type DealTabId, dealTabs } from '../useDealTabCounts'
import { useSelectedTabInView } from '../useSelectedTabInView'
import { DealDocuments } from './DealDocuments'
import { DealInteractions } from './DealInteractions'
import { DealLetters } from './DealLetters'
import { DealProjects } from './DealProjects'
import { DealTasks } from './DealTasks'
import { LinkedNotes } from './LinkedNotes'

// The deal page's linked records, one tab each. A section goes inside its
// TabPanel, never around it: React Aria also renders the children of Tabs in a
// hidden tree to collect them, and the section's hooks would run twice.
export function DealTabs({
  api,
  dealId,
  deal,
  now,
  tab,
  onTabChange,
  counts,
  showDone,
  onShowDoneChange,
}: {
  api: Api
  // The URL's, which the counts are keyed on; `deal.id` can differ in case.
  dealId: string
  deal: DealRead
  now: number
  tab: DealTabId
  onTabChange: (tab: DealTabId) => void
  counts: Record<DealTabId, number | undefined>
  showDone: boolean
  onShowDoneChange: (showDone: boolean) => void
}) {
  const tabsRef = useSelectedTabInView(tab, true)

  return (
    <Tabs
      className="panel"
      selectedKey={tab}
      onSelectionChange={(key) => onTabChange(dealTabs.find((t) => t === key) ?? 'tasks')}
    >
      <TabList className="tabs" aria-label="Linked records" ref={tabsRef}>
        {dealTabs.map((t) => (
          <Tab key={t} id={t} className="tab">
            {t[0].toUpperCase() + t.slice(1)}
            {counts[t] !== undefined && <span className="tab-count">{counts[t]}</span>}
          </Tab>
        ))}
      </TabList>

      <TabPanel id="tasks" className="panel-body">
        <DealTasks api={api} dealId={dealId} deal={deal} now={now} showDone={showDone} onShowDoneChange={onShowDoneChange} />
      </TabPanel>
      <TabPanel id="interactions" className="panel-body">
        <DealInteractions api={api} dealId={dealId} deal={deal} now={now} />
      </TabPanel>
      <TabPanel id="documents" className="panel-body">
        <DealDocuments api={api} dealId={dealId} deal={deal} />
      </TabPanel>
      <TabPanel id="letters" className="panel-body">
        <DealLetters api={api} dealId={dealId} deal={deal} />
      </TabPanel>
      <TabPanel id="projects" className="panel-body">
        <DealProjects api={api} dealId={dealId} />
      </TabPanel>
      <TabPanel id="notes" className="panel-body">
        <LinkedNotes
          key={dealId}
          link={{ deal: { id: dealId, title: deal.title } }}
          alsoLink={{
            contact: deal.contact_id ? { id: deal.contact_id, name: deal.contact_name ?? '' } : undefined,
            organization: deal.organization_id
              ? { id: deal.organization_id, name: deal.organization_name ?? '' }
              : undefined,
          }}
        />
      </TabPanel>
    </Tabs>
  )
}
