import { refreshAfter } from "../../shared/cache";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type { WorkItem, WorkManagerApi } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { notify } from "../../shared/toast";

/** Saves an item and its children as a reusable template. Used from the item's Relations section. */
export function SaveAsTemplate({ api, item }: { api: WorkManagerApi; item: WorkItem }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(item.title);
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [idempotencyKey] = useState(() => crypto.randomUUID());

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const template = await api.createTemplateFromWork(item, { name: name.trim(), description, key: "" }, idempotencyKey);
      refreshAfter(queryClient, item.workspace_id, "templates");
      setOpen(false);
      notify(`Saved ${template.name} as a template.`);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="Save as template">
      <h3 className="section-title">Template</h3>
      <p className="muted small">Save this item and its children as a template to create the same work again.</p>
      <div>
        <Button variant="secondary" onPress={() => setOpen(true)}>
          Save as template…
        </Button>
      </div>
      {open && (
        <ModalDialog
          title="Save as template"
          trigger={<span hidden />}
          open
          onOpenChange={(next) => {
            if (!next && !busy) setOpen(false);
          }}
        >
          <form className="stack" onSubmit={submit}>
            {error && (
              <Alert title="Could not save the template" tone="danger">
                {error}
              </Alert>
            )}
            <TextField label="Template name" name="save_template_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
            <Textarea label="Description" hint="Optional." name="save_template_description" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} disabled={busy} />
            <div className="form-actions">
              <Button variant="ghost" onPress={() => setOpen(false)} disabled={busy}>
                Cancel
              </Button>
              <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
                {busy ? "Saving…" : "Save template"}
              </Button>
            </div>
          </form>
        </ModalDialog>
      )}
    </section>
  );
}
