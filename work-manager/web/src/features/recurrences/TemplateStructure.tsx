import { useState } from "react";
import type { FormEvent } from "react";
import type { TemplateNodeDocument, TemplateRelationship, WorkManagerApi, WorkTemplate } from "../../api";
import { errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { Select } from "../../bbb/components/Select/Select";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { notify } from "../../shared/toast";

const TOP_LEVEL = "__top_level__";

/** Keys are stable identifiers inside one template. New nodes get a key nothing else uses. */
function newKey(existing: Set<string>): string {
  let index = existing.size + 1;
  while (existing.has(`item-${index}`)) index += 1;
  return `item-${index}`;
}

/**
 * Edits the items a template creates: their titles, descriptions, and parents.
 * Relationships stay as they are, except that those touching a removed item are dropped.
 */
export function TemplateStructureDialog({
  api,
  template,
  onClose,
  onSaved,
}: {
  api: WorkManagerApi;
  template: WorkTemplate;
  onClose: () => void;
  onSaved: () => void;
}) {
  // The server omits parent_key on top-level items, so read it as null everywhere here.
  const [nodes, setNodes] = useState<TemplateNodeDocument[]>(() =>
    template.definition.nodes.map((node) => ({ ...node, parent_key: node.parent_key ?? null })),
  );
  const [relationships, setRelationships] = useState<TemplateRelationship[]>(() => [...template.definition.relationships]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const rootCount = nodes.filter((node) => node.parent_key === null).length;
  const valid = nodes.length > 0 && rootCount === 1 && nodes.every((node) => node.title.trim() !== "");

  function update(key: string, patch: Partial<TemplateNodeDocument>) {
    setNodes((current) => current.map((node) => (node.key === key ? { ...node, ...patch } : node)));
  }

  function add() {
    const key = newKey(new Set(nodes.map((node) => node.key)));
    const parent = nodes.find((node) => node.parent_key === null)?.key ?? null;
    setNodes((current) => [
      ...current,
      {
        key,
        title: "New item",
        description: "",
        parent_key: parent,
        intent: null,
        expected_outcome: null,
        literal_text: false,
        metadata: {},
        planning: { due_at: null, estimated_minutes: null, planned_end_at: null, planned_start_at: null, priority: "none" },
        bindings: {},
        references: [],
        criteria: [],
      },
    ]);
  }

  function remove(key: string) {
    // Children move up to the removed item's parent, so the hierarchy stays connected.
    setNodes((current) => {
      const removed = current.find((node) => node.key === key);
      return current
        .filter((node) => node.key !== key)
        .map((node) => (node.parent_key === key ? { ...node, parent_key: removed?.parent_key ?? null } : node));
    });
    setRelationships((current) => current.filter((link) => link.source_key !== key && link.target_key !== key));
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.updateTemplateStructure(template, nodes, relationships);
      notify("Template saved.");
      onSaved();
    } catch (failure) {
      setError(
        isVersionConflict(failure)
          ? "This template changed since you opened it. Close and reopen it to see the latest version."
          : errorMessage(failure),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title={`Edit ${template.name}`}
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={save} aria-label="Template items">
        {error && (
          <Alert title="Could not save the template" tone="danger">
            {error}
          </Alert>
        )}
        {rootCount !== 1 && (
          <Alert title="One top-level item is needed" tone="warning">
            Exactly one item must have no parent. Right now there are {rootCount}.
          </Alert>
        )}
        {nodes.map((node) => {
          const parentOptions = [
            { id: TOP_LEVEL, label: "Top level" },
            ...nodes.filter((other) => other.key !== node.key).map((other) => ({ id: other.key, label: other.title || other.key })),
          ];
          return (
            <fieldset key={node.key} className="stack template-node">
              <legend className="small muted">{node.parent_key === null ? "Top-level item" : "Item"}</legend>
              <TextField
                label="Title"
                name={`template-title-${node.key}`}
                value={node.title}
                onChange={(event) => update(node.key, { title: event.target.value })}
                required
                disabled={busy}
              />
              <Textarea
                label="Description"
                hint="Optional."
                name={`template-description-${node.key}`}
                rows={2}
                value={node.description ?? ""}
                onChange={(event) => update(node.key, { description: event.target.value })}
                disabled={busy}
              />
              <Select
                label="Under"
                options={parentOptions}
                value={node.parent_key ?? TOP_LEVEL}
                onChange={(value) => update(node.key, { parent_key: value === TOP_LEVEL ? null : value })}
                disabled={busy}
              />
              {node.parent_key !== null && (
                <div>
                  <Button variant="ghost" size="sm" onPress={() => remove(node.key)} disabled={busy}>
                    Remove this item
                  </Button>
                </div>
              )}
            </fieldset>
          );
        })}
        <div>
          <Button variant="secondary" onPress={add} disabled={busy}>
            Add an item
          </Button>
        </div>
        <p className="muted small">
          {relationships.length} relationship{relationships.length === 1 ? "" : "s"} kept. Changing relationships is not
          supported here yet.
        </p>
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !valid}>
            {busy ? "Saving…" : "Save items"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}
