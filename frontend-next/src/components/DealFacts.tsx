import { Link } from '@tanstack/react-router'
import type { DealRead } from '../api/types'
import { labelOf, sourceOptions } from '../contacts'
import {
  cpvTypeOptions,
  deadlineDistance,
  dealValue,
  fitOptions,
  isDecided,
  lostCategoryOptions,
  optionLabel,
  probabilityFact,
  procedureOptions,
  type Stage,
  stageOptions,
  triStateLabel,
} from '../deals'
import { formatDateTime, formatDay } from '../format'
import { Fact, Facts } from './RecordPage'
import { Select } from './ui/Select'

export function DealFacts({ deal: d, onMove, moving }: { deal: DealRead; onMove: (stage: Stage) => void; moving: boolean }) {
  const { headline, detail } = dealValue(d)
  const decided = isDecided(d.stage)
  const probability = probabilityFact(d)
  return (
    <Facts
      before={
        <div className="deal-head">
          <div className="deal-value">
            <span className="deal-headline">{headline ?? <span className="muted">No value yet</span>}</span>
            {detail && <span className="row-meta">{detail}</span>}
          </div>
          {/* The one move the pipeline is made of; Lost asks why first. An
              archived deal cannot be moved, and its stage is in the header. */}
          {!d.archived_at && !d.anonymized_at && (
            <Select
              label={moving ? 'Stage (moving…)' : 'Stage'}
              options={stageOptions}
              value={d.stage}
              onChange={(v) => v && onMove(v)}
            />
          )}
        </div>
      }
    >
      {d.contact_id && (
        <Fact label="Contact">
          <Link to="/contacts/$contactId" params={{ contactId: d.contact_id }}>
            {d.contact_name}
          </Link>
        </Fact>
      )}
      {d.expected_close_date && (
        <Fact label={decided ? 'Was expected to close' : 'Expected close'}>{formatDay(d.expected_close_date)}</Fact>
      )}
      {d.closed_at && <Fact label="Decided">{formatDateTime(d.closed_at)}</Fact>}
      {probability && (
        <Fact label="Probability">
          {probability.value}
          {probability.stageDefault && <span className="muted"> (stage default)</span>}
        </Fact>
      )}
      {d.lost_category && <Fact label="Lost category">{labelOf(lostCategoryOptions, d.lost_category)}</Fact>}
      {d.lost_reason && <Fact label="Lost because">{d.lost_reason}</Fact>}
      {d.revisit_at && <Fact label="Revisit on">{formatDay(d.revisit_at)}</Fact>}
      {d.source && <Fact label="Source">{labelOf(sourceOptions, d.source)}</Fact>}
    </Facts>
  )
}

// The tender half of a deal (#129): the deadline first, because it is the one
// fact that cannot be fixed later; then the facts the bid/no-bid rests on.
export function TenderFacts({ deal: d, now }: { deal: DealRead; now: number }) {
  return (
    <Facts label="Public tender" before={<h2 className="record-notes-title">Public tender</h2>}>
      <Fact label="Submission deadline">
        {d.submission_deadline ? (
          <>
            {formatDateTime(d.submission_deadline)}{' '}
            <span className="row-meta">({deadlineDistance(d.submission_deadline, new Date(now))})</span>
          </>
        ) : (
          <span className="muted">Not known yet</span>
        )}
      </Fact>
      {d.organization_name && <Fact label="Contracting authority">{d.organization_name}</Fact>}
      {d.procedure && <Fact label="Procedure">{optionLabel(procedureOptions, d.procedure)}</Fact>}
      {d.cpv_type && <Fact label="Type">{optionLabel(cpvTypeOptions, d.cpv_type)}</Fact>}
      <Fact label="SME suitable">{triStateLabel(d.sme_suitable)}</Fact>
      <Fact label="Consortium (ARGE) allowed">{triStateLabel(d.consortium_allowed)}</Fact>
      <Fact label="Several roles">{triStateLabel(d.multi_role)}</Fact>
      <Fact label="Fit">
        {d.fit ? (
          <>
            {optionLabel(fitOptions, d.fit)}
            {d.fit_reason && <span className="row-meta"> — {d.fit_reason}</span>}
          </>
        ) : (
          <span className="muted">Not decided</span>
        )}
      </Fact>
    </Facts>
  )
}
