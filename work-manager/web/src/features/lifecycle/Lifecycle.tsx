import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type { Status, StatusCategory, StatusTransition, WorkManagerApi } from "../../api";
import { errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { Checkbox } from "../../bbb/components/Checkbox/Checkbox";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { NativeSelect } from "../../bbb/components/NativeSelect/NativeSelect";
import { Select } from "../../bbb/components/Select/Select";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { notify } from "../../shared/toast";

const categories: StatusCategory[] = ["pending", "active", "completed", "cancelled"];
const categoryLabels: Record<StatusCategory, string> = {
  pending: "Pending",
  active: "Active",
  completed: "Completed",
  cancelled: "Cancelled",
};

/** Statuses and the moves between them. Changes apply to every new move, not to existing items. */
export function LifecycleView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const queryClient = useQueryClient();
  const lifecycle = useQuery({
    queryKey: queryKeys.lifecycle(workspaceId),
    queryFn: ({ signal }) => api.getLifecycle(workspaceId, signal),
  });
  const statuses = useQuery({
    queryKey: queryKeys.statusesAdmin(workspaceId),
    queryFn: ({ signal }) => api.listAllStatuses(workspaceId, signal),
  });
  const transitions = useQuery({
    queryKey: queryKeys.transitionsAdmin(workspaceId),
    queryFn: ({ signal }) => api.listTransitions(workspaceId, true, signal),
  });

  function refresh() {
    refreshAfter(queryClient, workspaceId, "lifecycle");
  }

  return (
    <div className="stack">
      <p className="muted">
        Statuses describe where work is. Transitions say which moves are allowed. In restricted mode only
        listed transitions are allowed; in flexible mode any move is allowed and listed transitions only add
        rules.
      </p>
      {lifecycle.isPending && <Skeleton variant="line" />}
      {lifecycle.isError && (
        <Alert title="Could not load the lifecycle" tone="danger">
          {errorMessage(lifecycle.error)}
        </Alert>
      )}
      {lifecycle.data && (
        <ModeSection
          api={api}
          workspaceId={workspaceId}
          mode={lifecycle.data.transition_mode}
          version={lifecycle.data.version}
          onChanged={refresh}
        />
      )}
      <StatusSection api={api} workspaceId={workspaceId} statuses={statuses.data} loading={statuses.isPending} onChanged={refresh} />
      <TransitionSection
        api={api}
        workspaceId={workspaceId}
        statuses={statuses.data ?? []}
        transitions={transitions.data}
        loading={transitions.isPending}
        onChanged={refresh}
      />
    </div>
  );
}

function ModeSection({
  api,
  workspaceId,
  mode,
  version,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  mode: "flexible" | "restricted";
  version: number;
  onChanged: () => void;
}) {
  const [choice, setChoice] = useState(mode);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function save() {
    setBusy(true);
    setError("");
    try {
      await api.setTransitionMode(workspaceId, choice, version);
      onChanged();
      notify("Transition mode saved.");
    } catch (failure) {
      setError(isVersionConflict(failure) ? "The lifecycle changed. Reload to see the latest settings." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="Transition mode">
      <h3 className="section-title">Transition mode</h3>
      {error && (
        <Alert title="Could not save the mode" tone="danger">
          {error}
        </Alert>
      )}
      <div className="inline-row">
        <NativeSelect label="Mode" value={choice} onChange={(event) => setChoice(event.target.value as "flexible" | "restricted")} disabled={busy}>
          <option value="flexible">Flexible: any move, rules only where listed</option>
          <option value="restricted">Restricted: only listed moves</option>
        </NativeSelect>
        <Button variant="secondary" onPress={() => void save()} disabled={busy || choice === mode}>
          Save mode
        </Button>
      </div>
    </section>
  );
}

function StatusSection({
  api,
  workspaceId,
  statuses,
  loading,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  statuses: Status[] | undefined;
  loading: boolean;
  onChanged: () => void;
}) {
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<Status | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function toggle(status: Status) {
    setBusy(true);
    setError("");
    try {
      await api.setStatusActive(status, !status.active);
      onChanged();
      notify(status.active ? "Status deactivated." : "Status reactivated.");
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This status changed. Reload to see the latest version." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  const columns: TableColumn<Status>[] = [
    {
      id: "name",
      label: "Name",
      rowHeader: true,
      renderCell: (status) => (
        <button className="link-button" type="button" onClick={() => setEditing(status)}>
          <strong>{status.name}</strong>
        </button>
      ),
    },
    {
      id: "category",
      label: "Category",
      renderCell: (status) => <Badge>{categoryLabels[status.category]}</Badge>,
    },
    {
      id: "state",
      label: "State",
      renderCell: (status) =>
        status.active ? <Badge tone="success">Active</Badge> : <Badge tone="warning">Inactive</Badge>,
    },
    {
      id: "actions",
      label: "",
      align: "end",
      renderCell: (status) => (
        <Button size="sm" variant="ghost" onPress={() => void toggle(status)} disabled={busy}>
          {status.active ? "Deactivate" : "Reactivate"}
        </Button>
      ),
    },
  ];

  return (
    <section className="stack" aria-label="Statuses">
      <div className="row-between">
        <h3 className="section-title">Statuses</h3>
        <Button variant="secondary" onPress={() => setCreating(true)}>
          New status
        </Button>
      </div>
      {error && (
        <Alert title="Could not change the status" tone="danger">
          {error}
        </Alert>
      )}
      {loading && <Skeleton variant="title" />}
      {statuses && (
        <Table<Status>
          label="Statuses"
          rows={statuses}
          columns={columns}
          getRowId={(status) => status.id}
          getRowLabel={(status) => status.name}
        />
      )}
      {creating && (
        <CreateStatus
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(name) => {
            setCreating(false);
            onChanged();
            notify(`Added ${name}.`);
          }}
        />
      )}
      {editing && (
        <EditStatus
          api={api}
          status={editing}
          onClose={() => setEditing(null)}
          onSaved={(name) => {
            setEditing(null);
            onChanged();
            notify(`Saved ${name}.`);
          }}
        />
      )}
    </section>
  );
}

function CreateStatus({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (name: string) => void;
}) {
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [category, setCategory] = useState<StatusCategory>("pending");
  const [color, setColor] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!key.trim() || !name.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.createStatus(workspaceId, { key: key.trim(), name: name.trim(), category, color: color.trim() || null, description });
      onCreated(name.trim());
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog title="New status" trigger={<span hidden />} open onOpenChange={(open) => !open && !busy && onClose()}>
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not create the status" tone="danger">
            {error}
          </Alert>
        )}
        <TextField label="Name" name="status_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
        <TextField label="Key" hint="A short unique identifier, such as in_review." name="status_key" value={key} onChange={(event) => setKey(event.target.value)} required disabled={busy} />
        <Select
          label="Category"
          options={categories.map((value) => ({ id: value, label: categoryLabels[value] }))}
          value={category}
          onChange={(value) => setCategory(value as StatusCategory)}
          disabled={busy}
        />
        <TextField label="Color" hint="Optional. A CSS color." name="status_color" value={color} onChange={(event) => setColor(event.target.value)} disabled={busy} />
        <Textarea label="Description" hint="Optional." name="status_description" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} disabled={busy} />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !key.trim() || !name.trim()}>
            {busy ? "Adding…" : "Add status"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

function EditStatus({
  api,
  status,
  onClose,
  onSaved,
}: {
  api: WorkManagerApi;
  status: Status;
  onClose: () => void;
  onSaved: (name: string) => void;
}) {
  const [name, setName] = useState(status.name);
  const [description, setDescription] = useState(status.description);
  const [color, setColor] = useState(status.color ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.updateStatus(status, { name: name.trim(), description, color: color.trim() || null });
      onSaved(name.trim());
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This status changed. Reopen it to see the latest version." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog title={`Edit ${status.name}`} trigger={<span hidden />} open onOpenChange={(open) => !open && !busy && onClose()}>
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not save" tone="danger">
            {error}
          </Alert>
        )}
        <p className="muted small">Key {status.key} · {categoryLabels[status.category]}. The key and category are fixed.</p>
        <TextField label="Name" name="edit_status_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
        <TextField label="Color" hint="Optional. A CSS color." name="edit_status_color" value={color} onChange={(event) => setColor(event.target.value)} disabled={busy} />
        <Textarea label="Description" name="edit_status_description" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} disabled={busy} />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
            {busy ? "Saving…" : "Save status"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

function TransitionSection({
  api,
  workspaceId,
  statuses,
  transitions,
  loading,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  statuses: Status[];
  transitions: StatusTransition[] | undefined;
  loading: boolean;
  onChanged: () => void;
}) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [reasonRequired, setReasonRequired] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const name = new Map(statuses.map((status) => [status.id, status.name]));
  const activeStatuses = statuses.filter((status) => status.active);

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!from || !to || from === to || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.createTransition(workspaceId, { from, to, name: null, description: "", reasonRequired });
      setFrom("");
      setTo("");
      setReasonRequired(false);
      onChanged();
      notify("Transition added.");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function act(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    try {
      await action();
      onChanged();
      notify(done);
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This transition changed. Reload to see the latest version." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="Transitions">
      <h3 className="section-title">Transitions</h3>
      {error && (
        <Alert title="Could not change the transition" tone="danger">
          {error}
        </Alert>
      )}
      {loading && <Skeleton variant="line" />}
      {transitions && transitions.length === 0 && <p className="muted">No transitions yet.</p>}
      {transitions && transitions.length > 0 && (
        <ul className="plain-list">
          {transitions.map((transition) => (
            <li key={transition.id} className="row-between">
              <span>
                {name.get(transition.from_status_id) ?? "Unknown"} → {name.get(transition.to_status_id) ?? "Unknown"}{" "}
                {!transition.active && <Badge tone="warning">Inactive</Badge>}{" "}
                {transition.reason_required && <Badge>Reason required</Badge>}
              </span>
              <span className="inline-row">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy}
                  onPress={() => void act(() => api.updateTransition(transition, { active: !transition.active }), transition.active ? "Transition turned off." : "Transition turned on.")}
                >
                  {transition.active ? "Turn off" : "Turn on"}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy}
                  onPress={() => void act(() => api.updateTransition(transition, { reason_required: !transition.reason_required }), "Reason setting saved.")}
                >
                  {transition.reason_required ? "Reason optional" : "Require reason"}
                </Button>
                <Button size="sm" variant="ghost" disabled={busy} onPress={() => void act(() => api.removeTransition(transition), "Transition removed.")}>
                  Remove
                </Button>
              </span>
            </li>
          ))}
        </ul>
      )}
      <form className="stack" onSubmit={add} aria-label="Add transition">
        <div className="inline-row">
          <Select label="From" options={activeStatuses.map((status) => ({ id: status.id, label: status.name }))} value={from || null} onChange={setFrom} placeholder="Choose a status" disabled={busy} />
          <Select
            label="To"
            options={activeStatuses.filter((status) => status.id !== from).map((status) => ({ id: status.id, label: status.name }))}
            value={to || null}
            onChange={setTo}
            placeholder="Choose a status"
            disabled={busy}
          />
        </div>
        <Checkbox label="Require a reason for this move" isSelected={reasonRequired} onChange={setReasonRequired} disabled={busy} />
        <div>
          <Button type="submit" variant="secondary" disabled={busy || !from || !to || from === to}>
            Add transition
          </Button>
        </div>
      </form>
    </section>
  );
}
