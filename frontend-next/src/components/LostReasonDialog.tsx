import { useState } from "react";
import type { DealRead } from "../api/types";
import {
  type LostCategory,
  type LostDetails,
  lostCategoryOptions,
} from "../deals";
import { Button } from "./ui/Button";
import { DatePicker } from "./ui/DatePicker";
import { Modal } from "./ui/Modal";
import { Select } from "./ui/Select";
import { TextField } from "./ui/TextField";

// Why a deal was lost, asked on the way to Lost. Every field is optional on
// purpose: an unexplained loss still beats a deal left sitting in negotiation.
export function LostReasonDialog({
  deal,
  onConfirm,
  onCancel,
}: {
  deal: DealRead | null;
  onConfirm: (lost: LostDetails) => void;
  onCancel: () => void;
}) {
  return (
    <Modal
      title="Mark as lost"
      isOpen={deal !== null}
      onOpenChange={(open) => !open && onCancel()}
    >
      {/* Keyed so the fields start empty for every deal. */}
      {deal && (
        <LostForm
          key={deal.id}
          deal={deal}
          onConfirm={onConfirm}
          onCancel={onCancel}
        />
      )}
    </Modal>
  );
}

function LostForm({
  deal,
  onConfirm,
  onCancel,
}: {
  deal: DealRead;
  onConfirm: (lost: LostDetails) => void;
  onCancel: () => void;
}) {
  const [category, setCategory] = useState<LostCategory | "">("");
  const [revisitAt, setRevisitAt] = useState("");
  const [reason, setReason] = useState("");
  return (
    <form
      className="quick-form"
      onSubmit={(e) => {
        e.preventDefault();
        e.stopPropagation();
        onConfirm({
          reason: reason.trim(),
          category: category || null,
          revisitAt: revisitAt || null,
        });
      }}
    >
      <p>
        <strong>{deal.title}</strong> moves to Lost; its probability goes to 0%.
      </p>
      <div className="form-row">
        <Select
          label="Lost category"
          options={lostCategoryOptions}
          value={category}
          onChange={setCategory}
          emptyLabel="Not filed"
        />
        <DatePicker
          label="Revisit on"
          value={revisitAt}
          onChange={setRevisitAt}
          description="Optional. The briefing brings it back on that day."
        />
      </div>
      <TextField
        label="Why was it lost?"
        value={reason}
        onChange={setReason}
        rows={2}
        autoFocus
        description="Optional. Price, timing, went with someone else…"
      />
      <div className="form-actions">
        <Button variant="quiet" onPress={onCancel}>
          Cancel
        </Button>
        <Button type="submit">Mark as lost</Button>
      </div>
    </form>
  );
}
