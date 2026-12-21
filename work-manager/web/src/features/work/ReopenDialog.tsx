import { useState } from "react";
import type { FormEvent } from "react";
import type { WorkItem } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { TextField } from "../../bbb/components/TextField/TextField";
import { dispositionLabels } from "../../shared/format";
import { notify } from "../../shared/toast";
import { useWork } from "./work-context";

/** Asks why finished work is being reopened. The server records the reason and will not reopen without one. */
export function ReopenDialog({ item, onClose }: { item: WorkItem; onClose: () => void }) {
  const { api, changed } = useWork();
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!reason.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const reopened = await api.reopenItem(item, reason.trim());
      changed(reopened);
      notify(`${item.title} was reopened.`, `It is in ${dispositionLabels[reopened.disposition]}.`);
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="Reopen this item?"
      description={item.title}
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not reopen the item" tone="danger">
            {error}
          </Alert>
        )}
        <TextField
          label="Reason"
          hint="Recorded in the item's history."
          name="reopen_reason"
          maxLength={4000}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          disabled={busy}
          required
          autoFocus
        />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !reason.trim()}>
            {busy ? "Reopening…" : "Reopen"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}
