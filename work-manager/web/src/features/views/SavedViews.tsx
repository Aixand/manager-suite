import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type {
  DiscoveryRecord,
  QueryCapabilities,
  QueryPage,
  QueryFieldDefinition,
  QueryPredicate,
  QuerySpec,
  SavedView,
  Status,
  WorkManagerApi,
} from "../../api";
import { errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { Checkbox } from "../../bbb/components/Checkbox/Checkbox";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { NativeSelect } from "../../bbb/components/NativeSelect/NativeSelect";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { formatDate, priorityLabels, statusLabel } from "../../shared/format";
import { notify } from "../../shared/toast";
import { badgeToneFor } from "../work/WorkTable";

/** Operators that take no value. */
const NO_VALUE_OPS = new Set(["is_null", "is_not_null", "has_no_labels", "metadata_exists", "metadata_missing"]);
/** Operators that take a list, entered as comma-separated values. */
const LIST_OPS = new Set(["in", "not_in", "has_any", "has_all", "has_none"]);

interface Row {
  id: number;
  field: string;
  op: string;
  value: string;
}

let nextRowId = 1;
function newRow(field = "title", op = "contains", value = ""): Row {
  return { id: nextRowId++, field, op, value };
}

function humanize(name: string): string {
  return name.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());
}

/** Turns the text typed in the builder into the value the query grammar expects. */
export function toPredicateValue(field: QueryFieldDefinition | undefined, op: string, raw: string): unknown {
  const type = field?.value_type ?? "string";
  const convert = (text: string): unknown => {
    const clean = text.trim();
    if (type === "integer") return Number(clean);
    if (type === "boolean") return clean === "true";
    if (type === "datetime") return clean.includes("T") ? clean : `${clean}T00:00:00Z`;
    return clean;
  };
  if (NO_VALUE_OPS.has(op)) return undefined;
  if (LIST_OPS.has(op) || op === "between") {
    const parts = raw.split(",").map((part) => part.trim()).filter(Boolean);
    return parts.map(convert);
  }
  return convert(raw);
}

export function buildFilter(rows: Row[], fields: QueryFieldDefinition[]): QuerySpec {
  const predicates: QueryPredicate[] = rows.map((row) => {
    const field = fields.find((entry) => entry.field === row.field);
    const value = toPredicateValue(field, row.op, row.value);
    return value === undefined
      ? { field: row.field, op: row.op as QueryPredicate["op"] }
      : { field: row.field, op: row.op as QueryPredicate["op"], value: value as never };
  });
  return {
    family: "work_item",
    grammar_version: 1,
    ...(predicates.length ? { where: { all: predicates.map((predicate) => ({ ...predicate })) as never } } : {}),
  } as QuerySpec;
}

/** Rebuilds builder rows from a stored filter, when it is simple enough to show. */
function rowsFromFilter(filter: QuerySpec): Row[] {
  const where = filter.where as unknown as { all?: QueryPredicate[] } | undefined;
  if (!where?.all) return [newRow()];
  return where.all.map((predicate) => {
    const raw = predicate.value;
    const text = Array.isArray(raw) ? raw.join(", ") : raw === undefined || raw === null ? "" : String(raw);
    return newRow(predicate.field, predicate.op, text.replace(/T00:00:00Z$/, ""));
  });
}

export function SavedViewsView({
  api,
  workspaceId,
  statuses,
  onOpen,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  statuses: Status[];
  onOpen: (id: string) => void;
}) {
  const queryClient = useQueryClient();
  const [includeArchived, setIncludeArchived] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [editing, setEditing] = useState<SavedView | "new" | null>(null);
  const views = useQuery({
    queryKey: queryKeys.savedViews(workspaceId, includeArchived),
    queryFn: ({ signal }) => api.listSavedViews(workspaceId, includeArchived, signal),
  });
  const active = views.data?.find((view) => view.id === selectedId);

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            Saved views are queries you keep. Each one runs the same way every time, so the list is
            always current.
          </p>
          <Button variant="secondary" onPress={() => setEditing("new")}>
            New view
          </Button>
        </div>
        <Checkbox label="Show archived" isSelected={includeArchived} onChange={setIncludeArchived} />
        {views.isError && (
          <Alert title="Could not load saved views" tone="danger">
            {errorMessage(views.error)}
          </Alert>
        )}
        {views.isPending && <Skeleton variant="title" />}
        {views.data && (
          <Table<SavedView>
            label="Saved views"
            rows={views.data}
            columns={[
              {
                id: "name",
                label: "Name",
                rowHeader: true,
                renderCell: (view) => (
                  <button className="link-button" type="button" onClick={() => setSelectedId(view.id)}>
                    <strong>{view.name}</strong>
                  </button>
                ),
              },
              {
                id: "state",
                label: "Status",
                renderCell: (view) =>
                  view.archived ? <Badge tone="warning">Archived</Badge> : <Badge tone="success">Active</Badge>,
              },
            ]}
            getRowId={(view) => view.id}
            getRowLabel={(view) => view.name}
            emptyState={
              <EmptyState
                icon="panels-top-left"
                title="No saved views"
                description="Create a view to keep a query you run often, such as this week's high-priority work."
              />
            }
          />
        )}
      </div>
      <aside className="split-side" aria-label="Selected saved view">
        {active ? (
          <ViewResults
            key={`${active.id}-${active.version}`}
            api={api}
            view={active}
            statuses={statuses}
            onOpen={onOpen}
            onEdit={() => setEditing(active)}
            onChanged={() => refreshAfter(queryClient, workspaceId, "savedViews")}
            onSelect={setSelectedId}
          />
        ) : (
          <p className="muted">Choose a view to run it.</p>
        )}
      </aside>
      {editing && (
        <ViewEditor
          api={api}
          workspaceId={workspaceId}
          view={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(view) => {
            setEditing(null);
            setSelectedId(view.id);
            notify(`Saved ${view.name}.`);
          }}
        />
      )}
    </div>
  );
}

function ViewResults({
  api,
  view,
  statuses,
  onOpen,
  onEdit,
  onChanged,
  onSelect,
}: {
  api: WorkManagerApi;
  view: SavedView;
  statuses: Status[];
  onOpen: (id: string) => void;
  onEdit: () => void;
  onChanged: () => void;
  onSelect: (id: string) => void;
}) {
  const [pages, setPages] = useState<QueryPage[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [started, setStarted] = useState(false);
  const statusById = new Map(statuses.map((status) => [status.id, status]));
  const records = pages.flatMap((page) => page.items);
  const last = pages[pages.length - 1];

  async function run(cursor?: string) {
    setLoading(true);
    setError("");
    try {
      const page = await api.runSavedView(view, cursor);
      setPages((current) => (cursor ? [...current, page] : [page]));
      setStarted(true);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setLoading(false);
    }
  }

  async function lifecycle(archived: boolean) {
    setError("");
    try {
      await api.setSavedViewArchived(view, archived);
      onChanged();
      notify(archived ? "View archived." : "View restored.");
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This view changed since you opened it. Reselect it." : errorMessage(failure));
    }
  }

  async function duplicate() {
    setError("");
    try {
      const copy = await api.duplicateSavedView(view, `${view.name} (copy)`);
      onChanged();
      onSelect(copy.id);
      notify("Duplicated the view.");
    } catch (failure) {
      setError(errorMessage(failure));
    }
  }

  const columns: TableColumn<DiscoveryRecord>[] = [
    {
      id: "title",
      label: "Title",
      rowHeader: true,
      renderCell: (record) => {
        const id = String(record.document.id ?? record.target.id);
        return (
          <button className="link-button" type="button" onClick={() => onOpen(id)}>
            {String(record.document.title ?? "Untitled")}
          </button>
        );
      },
    },
    {
      id: "status",
      label: "Status",
      renderCell: (record) => {
        const status = statusById.get(String(record.document.status_id ?? ""));
        return <Badge tone={badgeToneFor(status)}>{statusLabel(status)}</Badge>;
      },
    },
    {
      id: "priority",
      label: "Priority",
      renderCell: (record) => {
        const priority = record.document.priority as unknown as keyof typeof priorityLabels | null | undefined;
        return priority ? priorityLabels[priority] : <span className="muted">—</span>;
      },
    },
    {
      id: "due",
      label: "Due",
      renderCell: (record) =>
        record.document.due_at ? formatDate(String(record.document.due_at)) : <span className="muted">—</span>,
    },
  ];

  return (
    <div className="stack">
      <h2 className="side-title">{view.name}</h2>
      {view.description && <p className="muted">{view.description}</p>}
      {view.archived && <Badge tone="warning">Archived</Badge>}
      <div className="inline-row">
        <Button variant="secondary" onPress={onEdit} disabled={view.archived}>
          Edit
        </Button>
        <Button variant="ghost" onPress={() => void duplicate()}>
          Duplicate
        </Button>
        {view.archived ? (
          <Button variant="ghost" onPress={() => void lifecycle(false)}>
            Restore
          </Button>
        ) : (
          <Button variant="ghost" onPress={() => void lifecycle(true)}>
            Archive
          </Button>
        )}
      </div>
      {error && (
        <Alert title="Could not change the view" tone="danger">
          {error}
        </Alert>
      )}
      {!started && (
        <Button variant="primary" onPress={() => void run()} disabled={loading}>
          {loading ? "Running…" : "Run view"}
        </Button>
      )}
      {started && records.length === 0 && !loading && <p className="muted">Nothing matches this view right now.</p>}
      {started && records.length > 0 && (
        <Table<DiscoveryRecord>
          label={`Results for ${view.name}`}
          rows={records}
          columns={columns}
          getRowId={(record) => String(record.target.id)}
          getRowLabel={(record) => String(record.document.title ?? record.target.id)}
        />
      )}
      {started && last?.has_more && (
        <Button variant="secondary" onPress={() => void run(last.next_cursor ?? undefined)} disabled={loading}>
          {loading ? "Loading…" : "Load more"}
        </Button>
      )}
      {started && <p className="muted small">{last?.total ?? 0} in total.</p>}
    </div>
  );
}

function ViewEditor({
  api,
  workspaceId,
  view,
  onClose,
  onSaved,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  view: SavedView | null;
  onClose: () => void;
  onSaved: (view: SavedView) => void;
}) {
  const queryClient = useQueryClient();
  const capabilities = useQuery({
    queryKey: queryKeys.queryCapabilities(workspaceId),
    queryFn: ({ signal }) => api.queryCapabilities(workspaceId, signal),
    staleTime: 5 * 60_000,
  });
  const fields = workFields(capabilities.data);
  const [name, setName] = useState(view?.name ?? "");
  const [description, setDescription] = useState(view?.description ?? "");
  const [rows, setRows] = useState<Row[]>(() => (view ? rowsFromFilter(view.filter) : [newRow()]));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ tone: "info" | "danger" | "success"; text: string } | null>(null);
  const presentation = { layout: "table" as const, visible_fields: [] };

  function update(id: number, patch: Partial<Row>) {
    setRows((current) => current.map((row) => (row.id === id ? { ...row, ...patch } : row)));
  }

  async function check() {
    setBusy(true);
    setMessage(null);
    try {
      await api.validateSavedView(workspaceId, buildFilter(rows, fields), presentation);
      setMessage({ tone: "success", text: "The view is valid." });
    } catch (failure) {
      setMessage({ tone: "danger", text: errorMessage(failure) });
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setMessage(null);
    try {
      const filter = buildFilter(rows, fields);
      const saved = view
        ? await api.updateSavedView(view, { name: name.trim(), description, filter, presentation })
        : await api.createSavedView(workspaceId, { name: name.trim(), description, filter, presentation });
      refreshAfter(queryClient, workspaceId, "savedViews");
      onSaved(saved);
    } catch (failure) {
      setMessage({
        tone: "danger",
        text: isVersionConflict(failure)
          ? "This view changed since you opened it. Close and reopen it to see the latest version."
          : errorMessage(failure),
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title={view ? `Edit ${view.name}` : "New saved view"}
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {message && (
          <Alert title={message.tone === "success" ? "Checked" : "Check the view"} tone={message.tone === "success" ? "success" : "danger"}>
            {message.text}
          </Alert>
        )}
        <TextField label="Name" name="view_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
        <Textarea
          label="Description"
          hint="Optional."
          name="view_description"
          rows={2}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        {capabilities.isPending && <Skeleton variant="line" />}
        {capabilities.isError && (
          <Alert title="Could not load the fields" tone="danger">
            {errorMessage(capabilities.error)}
          </Alert>
        )}
        {fields.length > 0 && (
          <fieldset className="stack filter-builder">
            <legend>Show work where every condition holds</legend>
            {rows.map((row) => (
              <FilterRow
                key={row.id}
                row={row}
                fields={fields}
                disabled={busy}
                canRemove={rows.length > 1}
                onChange={(patch) => update(row.id, patch)}
                onRemove={() => setRows((current) => current.filter((entry) => entry.id !== row.id))}
              />
            ))}
            <div>
              <Button variant="ghost" onPress={() => setRows((current) => [...current, newRow()])} disabled={busy}>
                Add condition
              </Button>
            </div>
          </fieldset>
        )}
        <div className="form-actions">
          <Button variant="ghost" onPress={() => void check()} disabled={busy}>
            Check view
          </Button>
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
            {busy ? "Saving…" : "Save view"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

function workFields(capabilities: QueryCapabilities | undefined): QueryFieldDefinition[] {
  const family = capabilities?.families.find((entry) => entry.family === "work_item");
  return (family?.fields ?? []).filter((field) => field.operators.length > 0);
}

function FilterRow({
  row,
  fields,
  disabled,
  canRemove,
  onChange,
  onRemove,
}: {
  row: Row;
  fields: QueryFieldDefinition[];
  disabled: boolean;
  canRemove: boolean;
  onChange: (patch: Partial<Row>) => void;
  onRemove: () => void;
}) {
  const field = fields.find((entry) => entry.field === row.field) ?? fields[0];
  const operators = field?.operators ?? [];
  const needsValue = !NO_VALUE_OPS.has(row.op);
  const label = `Condition ${humanize(row.field)}`;

  return (
    <div className="filter-row">
      <NativeSelect
        label={`${label}: field`}
        hideLabel
        value={row.field}
        disabled={disabled}
        onChange={(event) => {
          const next = fields.find((entry) => entry.field === event.target.value);
          onChange({ field: event.target.value, op: next?.operators[0] ?? "eq", value: "" });
        }}
      >
        {fields.map((entry) => (
          <option key={entry.field} value={entry.field}>
            {humanize(entry.field)}
          </option>
        ))}
      </NativeSelect>
      <NativeSelect
        label={`${label}: operator`}
        hideLabel
        value={row.op}
        disabled={disabled}
        onChange={(event) => onChange({ op: event.target.value })}
      >
        {operators.map((op) => (
          <option key={op} value={op}>
            {op.replace(/_/g, " ")}
          </option>
        ))}
      </NativeSelect>
      {needsValue && <ValueInput row={row} field={field} disabled={disabled} label={label} onChange={onChange} />}
      {canRemove && (
        <Button variant="ghost" size="sm" onPress={onRemove} disabled={disabled}>
          Remove
        </Button>
      )}
    </div>
  );
}

function ValueInput({
  row,
  field,
  disabled,
  label,
  onChange,
}: {
  row: Row;
  field: QueryFieldDefinition | undefined;
  disabled: boolean;
  label: string;
  onChange: (patch: Partial<Row>) => void;
}) {
  const listy = LIST_OPS.has(row.op) || row.op === "between";
  if (field?.enum_values.length && !listy) {
    return (
      <NativeSelect label={`${label}: value`} hideLabel value={row.value} disabled={disabled} onChange={(event) => onChange({ value: event.target.value })}>
        <option value="">Choose…</option>
        {field.enum_values.map((value) => (
          <option key={value} value={value}>
            {value.replace(/_/g, " ")}
          </option>
        ))}
      </NativeSelect>
    );
  }
  if (field?.value_type === "boolean") {
    return (
      <NativeSelect label={`${label}: value`} hideLabel value={row.value} disabled={disabled} onChange={(event) => onChange({ value: event.target.value })}>
        <option value="">Choose…</option>
        <option value="true">Yes</option>
        <option value="false">No</option>
      </NativeSelect>
    );
  }
  const hint = listy ? "Separate values with commas." : field?.value_type === "datetime" ? "Use YYYY-MM-DD." : undefined;
  return (
    <TextField
      label={`${label}: value`}
      hideLabel
      placeholder={hint ?? "Value"}
      name={`value-${row.id}`}
      value={row.value}
      disabled={disabled}
      onChange={(event) => onChange({ value: event.target.value })}
    />
  );
}
