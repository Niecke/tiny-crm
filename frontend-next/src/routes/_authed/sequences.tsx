import { useQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useState } from "react";
import { z } from "zod";
import type { SequenceEnrollmentRead } from "../../api/types";
import { Pagination } from "../../components/ui/Pagination";
import { PAGE_SIZE } from "../../contacts";
import { formatDateTime } from "../../format";
import { channelLabel, enrollmentsQuery, stepLabel } from "../../sequences";

const searchSchema = z.object({
  page: z.number().int().min(1).optional().catch(undefined),
});

export const Route = createFileRoute("/_authed/sequences")({
  validateSearch: searchSchema,
  component: Sequences,
});

// The running outreach sequences, grouped by the step they are on (#548).
function Sequences() {
  const { api } = Route.useRouteContext();
  const { page = 1 } = Route.useSearch();
  const navigate = Route.useNavigate();
  const { data, error, isPending, isPlaceholderData } = useQuery(
    enrollmentsQuery(api, { page }),
  );
  const [now] = useState(() => Date.now());

  const groups = new Map<number, SequenceEnrollmentRead[]>();
  for (const e of data?.items ?? []) {
    const position = e.current_position ?? 0;
    groups.set(position, [...(groups.get(position) ?? []), e]);
  }

  return (
    <div className="page">
      <header className="page-header">
        <h1>Sequences</h1>
        <p>
          Deals in an outreach sequence, by the step they are on. Each step is a
          task for you; nothing is sent automatically.{" "}
          <Link to="/account/sequences">Edit the sequences</Link>
        </p>
      </header>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.items.length === 0 ? (
        <section className="panel">
          <div className="panel-body">
            <p className="muted">
              No deal is in a sequence. Start one from a deal, when promoting a
              lead, or when logging a letter.
            </p>
          </div>
        </section>
      ) : (
        <>
          {[...groups.entries()].map(([position, items]) => (
            <section
              key={position}
              className="panel"
              aria-label={`Step ${position}`}
            >
              <div className="panel-header">
                <h2>
                  Step {position}{" "}
                  <span className="tab-count">{items.length}</span>
                </h2>
              </div>
              <div className="panel-body">
                <ul className="rows">
                  {items.map((e) => {
                    const late =
                      e.next_due !== null && Date.parse(e.next_due) < now;
                    const current = e.steps.find((s) => s.status === "open");
                    return (
                      <li key={e.id}>
                        <span className="row-main">
                          <Link
                            to="/deals/$dealId"
                            params={{ dealId: e.deal_id }}
                            className="row-link cell-title"
                          >
                            {e.deal_title}
                          </Link>
                          <span className="row-meta">
                            {[e.contact_name, e.organization_name]
                              .filter(Boolean)
                              .join(" · ") || "No contact"}
                            {" · "}
                            {e.template_name}
                            {" · "}
                            {stepLabel(e)}
                            {current && ` · ${channelLabel(current.channel)}`}
                          </span>
                        </span>
                        {e.next_due && (
                          <span
                            className={late ? "row-meta row-late" : "row-meta"}
                          >
                            {late ? "Late since " : "Due "}
                            {formatDateTime(e.next_due)}
                          </span>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </div>
            </section>
          ))}
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={data.total}
            isStale={isPlaceholderData}
            onChange={(next) =>
              void navigate({ search: { page: next > 1 ? next : undefined } })
            }
          />
        </>
      )}
    </div>
  );
}
