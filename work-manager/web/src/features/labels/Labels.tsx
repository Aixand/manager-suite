import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type { Label, WorkManagerApi } from "../../api";
import { errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { Checkbox } from "../../bbb/components/Checkbox/Checkbox";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { notify } from "../../shared/toast";
import { Swatch } from "./ItemLabels";

export function LabelsView({ api, workspaceId, onOpen }: { api: WorkManagerApi; workspaceId: string; onOpen: (id: string) => void }) {
  const [includeArchived, setIncludeArchived] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const queryClient = useQueryClient();
  const labels = useQuery({
    queryKey: queryKeys.labelsAdmin(workspaceId, includeArchived),
    queryFn: ({ signal }) => api.listLabels(workspaceId, signal, includeArchived),
  });
  const active = labels.data?.find((label) => label.id === selectedId);

  const columns: TableColumn<Label>[] = [
    {
      id: "name",
      label: "Name",
      rowHeader: true,
      renderCell: (label) => (
        <button className="link-button" type="button" onClick={() => setSelectedId(label.id)}>
          <Swatch color={label.color} />
          <strong>{label.name}</strong>
        </button>
      ),
    },
    {
      id: "key",
      label: "Key",
      renderCell: (label) => <span className="muted small">{label.key}</span>,
    },
    {
      id: "status",
      label: "Status",
      renderCell: (label) =>
        label.archived_at ? <Badge tone="warning">Archived</Badge> : <Badge tone="success">Active</Badge>,
    },
  ];

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            Labels group work and knowledge across collections and projects. Attach them from an
            item&apos;s Details section.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)}>
            New label
          </Button>
        </div>
        <Checkbox label="Show archived" isSelected={includeArchived} onChange={setIncludeArchived} />
        {labels.isError && (
          <Alert title="Could not load labels" tone="danger">
            {errorMessage(labels.error)}
          </Alert>
        )}
        {labels.isPending && <Skeleton variant="title" />}
        {labels.data && (
          <Table<Label>
            label="Labels"
            rows={labels.data}
            columns={columns}
            getRowId={(label) => label.id}
            getRowLabel={(label) => label.name}
            emptyState={
              <EmptyState icon="bookmark" title="No labels" description="Create a label to start tagging work." />
            }
          />
        )}
      </div>
      <aside className="split-side" aria-label="Selected label">
        {active ? (
          <LabelPanel
            key={`${active.id}-${active.version}`}
            api={api}
            label={active}
            onOpen={onOpen}
            onChanged={() => refreshAfter(queryClient, workspaceId, "labels")}
          />
        ) : (
          <p className="muted">Choose a label to edit it or see what it is attached to.</p>
        )}
      </aside>
      {creating && (
        <CreateLabel
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(label) => {
            setCreating(false);
            setSelectedId(label.id);
            refreshAfter(queryClient, workspaceId, "labels");
            notify(`Created ${label.name}.`);
          }}
        />
      )}
    </div>
  );
}

function LabelPanel({
  api,
  label,
  onOpen,
  onChanged,
}: {
  api: WorkManagerApi;
  label: Label;
  onOpen: (id: string) => void;
  onChanged: () => void;
}) {
  const [name, setName] = useState(label.name);
  const [description, setDescription] = useState(label.description);
  const [color, setColor] = useState(label.color ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const dirty = name !== label.name || description !== label.description || (color || null) !== label.color;
  const targets = useQuery({
    queryKey: queryKeys.labelTargets(label.workspace_id, label.id, label.version),
    queryFn: ({ signal }) => api.labelTargets(label.workspace_id, label.id, 0, signal),
  });

  function fail(failure: unknown) {
    setError(
      isVersionConflict(failure)
        ? "This label changed since you opened it. Reselect it to see the latest version."
        : errorMessage(failure),
    );
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!dirty || busy || !name.trim()) return;
    setBusy(true);
    setError("");
    try {
      await api.updateLabel(label, { name: name.trim(), description, color: color.trim() || null });
      onChanged();
      notify("Label saved.");
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function setArchived(archived: boolean) {
    setBusy(true);
    setError("");
    try {
      await api.setLabelArchived(label, archived);
      onChanged();
      notify(archived ? "Label archived." : "Label restored.");
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <h2 className="side-title">{label.name}</h2>
      <p className="muted small">{label.key}</p>
      {error && (
        <Alert title="Could not change the label" tone="danger">
          {error}
        </Alert>
      )}
      <form className="stack" onSubmit={save} aria-label="Edit label">
        <TextField
          label="Name"
          name={`label-name-${label.id}`}
          value={name}
          onChange={(event) => setName(event.target.value)}
          required
          disabled={busy}
        />
        <TextField
          label="Color"
          name={`label-color-${label.id}`}
          hint="Optional. A CSS color such as #2563eb."
          value={color}
          onChange={(event) => setColor(event.target.value)}
          disabled={busy}
        />
        <Textarea
          label="Description"
          name={`label-description-${label.id}`}
          rows={2}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        <div className="form-actions">
          <Button type="submit" variant="primary" disabled={busy || !dirty || !name.trim()}>
            Save label
          </Button>
          {label.archived_at ? (
            <Button variant="secondary" onPress={() => void setArchived(false)} disabled={busy}>
              Restore
            </Button>
          ) : (
            <Button variant="ghost" onPress={() => void setArchived(true)} disabled={busy}>
              Archive
            </Button>
          )}
        </div>
      </form>

      <section className="stack" aria-label="Attached to">
        <h3 className="section-title">Attached to</h3>
        {targets.isPending && <Skeleton variant="line" />}
        {targets.isError && (
          <Alert title="Could not load attachments" tone="danger">
            {errorMessage(targets.error)}
          </Alert>
        )}
        {targets.data && targets.data.items.length === 0 && (
          <p className="muted">Not attached to anything yet.</p>
        )}
        {targets.data && targets.data.items.length > 0 && (
          <ul className="plain-list">
            {targets.data.items.map((ref) => (
              <li key={`${ref.kind}:${ref.id}`} className="row-between">
                <span className="muted small">{ref.kind.replace("_", " ")}</span>
                {ref.kind === "work_item" && (
                  <button className="link-button" type="button" onClick={() => onOpen(ref.id)}>
                    Open item
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        {targets.data?.has_more && <p className="muted small">Showing the first {targets.data.items.length}.</p>}
      </section>
    </div>
  );
}

function CreateLabel({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (label: Label) => void;
}) {
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const [color, setColor] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      onCreated(
        await api.createLabel(workspaceId, {
          name: name.trim(),
          key: key.trim(),
          description,
          color: color.trim() || null,
        }),
      );
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="New label"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not create the label" tone="danger">
            {error}
          </Alert>
        )}
        <TextField label="Name" name="label_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
        <TextField
          label="Key"
          name="label_key"
          hint="Optional. A short unique identifier, such as a slug."
          value={key}
          onChange={(event) => setKey(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="Color"
          name="label_color"
          hint="Optional. A CSS color such as #2563eb."
          value={color}
          onChange={(event) => setColor(event.target.value)}
          disabled={busy}
        />
        <Textarea
          label="Description"
          name="label_description"
          rows={2}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
            {busy ? "Creating…" : "Create label"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}
