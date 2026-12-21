import { queryKeys } from "../../shared/cache";
import {
  keepPreviousData,
  useQuery,
} from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import type {
  BulkWorkMutation,
  Disposition,
  Priority,
  Status,
  WorkItem,
} from "../../api";
import { errorMessage, isForbidden } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { BulkActionBar } from "../../bbb/components/BulkActionBar/BulkActionBar";
import { Button } from "../../bbb/components/Button/Button";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { NativeSelect } from "../../bbb/components/NativeSelect/NativeSelect";
import { Icon } from "../../bbb/components/Icon/Icon";
import { Pagination } from "../../bbb/components/Pagination/Pagination";
import { SegmentedControl } from "../../bbb/components/SegmentedControl/SegmentedControl";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn, TableSort } from "../../bbb/components/Table/Table";
import {
  dispositionLabels,
  formatDate,
  priorityLabels,
  scheduleLabel,
} from "../../shared/format";
import { InlineAdd } from "./InlineAdd";
import { usePreference } from "../../app/preferences";
import { notify } from "../../shared/toast";
import { listViews } from "../../app/views";
import type { ListViewId } from "../../app/views";
import { useWork } from "./work-context";
import { WorkRows } from "./WorkRow";

const PAGE_SIZE = 25;
const SORT_FIELDS: Record<string, "title" | "priority" | "due_at" | "updated_at"> = {
  title: "title",
  priority: "priority",
  due: "due_at",
  updated: "updated_at",
};
const SORT_COLUMNS = Object.fromEntries(
  Object.entries(SORT_FIELDS).map(([column, field]) => [field, column]),
) as Record<string, string>;
const priorities: Priority[] = ["critical", "high", "normal", "low", "none"];

export function badgeToneFor(status: Status | undefined) {
  switch (status?.category) {
    case "completed":
      return "success" as const;
    case "active":
      return "accent" as const;
    default:
      return "neutral" as const;
  }
}

const SORT_OPTIONS = [
  { id: "updated:descending", label: "Recently updated" },
  { id: "due:ascending", label: "Due date" },
  { id: "priority:descending", label: "Priority" },
  { id: "title:ascending", label: "Title" },
];

/** Queue pages take new items straight into that queue. */
const addTo = { inbox: "inbox", backlog: "backlog", selected: "selected" } as const;

/** A page of work, as rows to work through or as a table to compare. */
export function WorkTable({ view }: { view: ListViewId }) {
  const { api, workspaceId, statuses, open: onOpen, create, canWrite, changed } = useWork();
  const [layout, setLayout] = usePreference("list-layout", ["list", "table"] as const, "list");
  const [selecting, setSelecting] = useState(false);
  const definition = listViews[view];
  const [offset, setOffset] = useState(0);
  const [statusId, setStatusId] = useState("");
  const [sort, setSort] = useState<TableSort>({
    column: "updated",
    direction: "descending",
  });
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkPriority, setBulkPriority] = useState<Priority>("normal");

  const sortField = SORT_FIELDS[sort.column] ?? "updated_at";
  const direction = sort.direction === "ascending" ? "asc" : "desc";
  const query = useQuery({
    queryKey: queryKeys.work(workspaceId, view, offset, statusId, sortField, direction),
    queryFn: ({ signal }) =>
      definition.load(
        api,
        workspaceId,
        {
          offset,
          limit: PAGE_SIZE,
          status_id: statusId || undefined,
          sort: sortField,
          direction,
        },
        signal,
      ),
    placeholderData: keepPreviousData,
  });

  const page = query.data;
  const rows = page?.items ?? [];
  const statusById = useMemo(
    () => new Map(statuses.map((status) => [status.id, status])),
    [statuses],
  );
  const selectedRows = rows.filter((row) => selected.has(row.id));
  const selectable = definition.bulk && canWrite;

  // Finishing or moving the last rows of a page leaves it empty, so step back to one that has rows.
  useEffect(() => {
    if (page && page.items.length === 0 && page.total > 0 && offset > 0 && !query.isPlaceholderData)
      setOffset(Math.max(0, Math.ceil(page.total / PAGE_SIZE) - 1) * PAGE_SIZE);
  }, [page, offset, query.isPlaceholderData]);

  async function runBulk(command: BulkWorkMutation, description: string) {
    if (bulkBusy || selectedRows.length === 0) return;
    setBulkBusy(true);
    try {
      const preview = await api.previewBulk(workspaceId, command);
      if (!preview.valid) {
        const failure = preview.results.find((result) => result.state === "failed");
        notify(
          "Nothing changed",
          failure?.message ??
            "Some items cannot take this change. Refresh and try again.",
        );
        return;
      }
      const result = await api.executeBulk(workspaceId, command);
      const count = result.successful_count;
      notify(
        result.failed_count
          ? `${count} updated, ${result.failed_count} failed`
          : `${count} ${count === 1 ? "item" : "items"} ${description}.`,
      );
      setSelected(new Set());
      changed();
    } catch (failure) {
      notify("Bulk change failed", errorMessage(failure));
    } finally {
      setBulkBusy(false);
    }
  }

  function bulkCommand(
    command_type: "set_work_disposition" | "set_work_priority",
    payload: { disposition: Disposition } | { priority: Priority },
  ) {
    return {
      command_type,
      payload,
      selection: {
        identifiers: selectedRows.map((row) => ({
          id: row.id,
          expected_version: row.version,
        })),
        maximum_targets: selectedRows.length,
      },
    } as unknown as BulkWorkMutation;
  }

  const columns: TableColumn<WorkItem>[] = [
    {
      id: "title",
      label: "Title",
      rowHeader: true,
      sortable: true,
      renderCell: (item) => (
        <button
          className="link-button"
          type="button"
          onClick={() => onOpen(item.id)}
        >
          {item.title}
        </button>
      ),
    },
    {
      id: "status",
      label: "Status",
      renderCell: (item) => {
        const status = statusById.get(item.status_id);
        return (
          <Badge tone={badgeToneFor(status)}>{status?.name ?? "Unknown"}</Badge>
        );
      },
    },
    {
      id: "priority",
      label: "Priority",
      sortable: true,
      renderCell: (item) => {
        const priority = item.planning?.priority ?? "none";
        return priority === "none" ? (
          <span className="muted">—</span>
        ) : (
          <Badge tone={priority === "critical" || priority === "high" ? "warning" : "neutral"}>
            {priorityLabels[priority]}
          </Badge>
        );
      },
    },
    {
      id: "due",
      label: "Schedule",
      sortable: true,
      renderCell: (item) => scheduleLabel(item) ?? <span className="muted">—</span>,
    },
    {
      id: "updated",
      label: "Updated",
      sortable: true,
      align: "end",
      renderCell: (item) => (
        <time dateTime={item.updated_at}>{formatDate(item.updated_at)}</time>
      ),
    },
  ];

  const sortColumnId = SORT_COLUMNS[sortField] ?? "updated";
  const sortId = `${sortColumnId}:${sort.direction}`;
  const directionLabel = sort.direction === "ascending" ? "ascending" : "descending";
  const sortOptions = SORT_OPTIONS.some((option) => option.id === sortId)
    ? SORT_OPTIONS
    : [...SORT_OPTIONS, { id: sortId, label: `${columns.find((column) => column.id === sortColumnId)?.label}, ${directionLabel}` }];
  function changeSort(next: TableSort) {
    setSort({ column: next.column in SORT_FIELDS ? next.column : "updated", direction: next.direction });
    setOffset(0);
    setSelected(new Set());
  }
  const emptyState = (
    <EmptyState
      icon="inbox"
      title={statusId ? "No matching work" : definition.title}
      description={statusId ? "Try another status or clear the filter." : definition.empty}
      action={
        canWrite && !statusId && (view === "all" || view === "inbox") ? (
          <Button variant="secondary" onPress={() => create()}>
            New work item
          </Button>
        ) : undefined
      }
    />
  );

  return (
    <section className="list-section" aria-label={`${definition.title} items`}>
      <div className="list-toolbar">
        <p className="list-count" aria-live="polite">
          {page
            ? `${page.total} ${page.total === 1 ? "item" : "items"}`
            : "Loading…"}
        </p>
        <div className="list-filters">
          <NativeSelect
            label="Status"
            hideLabel
            value={statusId}
            onChange={(event) => {
              setStatusId(event.target.value);
              setOffset(0);
              setSelected(new Set());
            }}
          >
            <option value="">All statuses</option>
            {statuses.map((status) => (
              <option key={status.id} value={status.id}>
                {status.name}
              </option>
            ))}
          </NativeSelect>
          {layout === "list" && (
            <NativeSelect
              label="Sort by"
              hideLabel
              value={sortId}
              onChange={(event) => {
                const [column, direction] = event.target.value.split(":");
                changeSort({ column: column ?? "updated", direction: direction === "ascending" ? "ascending" : "descending" });
              }}
            >
              {sortOptions.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </NativeSelect>
          )}
          {selectable && layout === "list" && rows.length > 0 && (
            <Button
              variant="ghost"
              size="sm"
              aria-pressed={selecting}
              onPress={() => {
                setSelecting(!selecting);
                setSelected(new Set());
              }}
            >
              {selecting ? "Done selecting" : "Select"}
            </Button>
          )}
          <SegmentedControl
            label="Layout"
            size="md"
            value={layout}
            onChange={(value) => setLayout(value as typeof layout)}
            options={[
              { value: "list", label: "List", icon: <Icon name="rows-2" /> },
              { value: "table", label: "Table", icon: <Icon name="layout-grid" /> },
            ]}
          />
        </div>
      </div>

      {selectable && selectedRows.length > 0 && (
        <BulkActionBar
          count={selectedRows.length}
          scope={definition.title}
          onClear={() => setSelected(new Set())}
        >
          {(["inbox", "backlog", "selected", "deferred"] as Disposition[])
            .filter((disposition) => disposition !== view)
            .map((disposition) => (
              <Button
                key={disposition}
                size="sm"
                variant="secondary"
                disabled={bulkBusy}
                onPress={() =>
                  void runBulk(
                    bulkCommand("set_work_disposition", { disposition }),
                    `moved to ${dispositionLabels[disposition].toLowerCase()}`,
                  )
                }
              >
                Move to {dispositionLabels[disposition]}
              </Button>
            ))}
          <NativeSelect
            label="Priority"
            hideLabel
            value={bulkPriority}
            onChange={(event) => setBulkPriority(event.target.value as Priority)}
          >
            {priorities.map((priority) => (
              <option key={priority} value={priority}>
                {priorityLabels[priority]}
              </option>
            ))}
          </NativeSelect>
          <Button
            size="sm"
            variant="secondary"
            disabled={bulkBusy}
            onPress={() =>
              void runBulk(
                bulkCommand("set_work_priority", { priority: bulkPriority }),
                `set to ${priorityLabels[bulkPriority].toLowerCase()} priority`,
              )
            }
          >
            Set priority
          </Button>
        </BulkActionBar>
      )}

      {query.isError && (
        <Alert
          title={
            isForbidden(query.error)
              ? "Not available for this credential"
              : "Could not load work"
          }
          tone="danger"
        >
          <p>{errorMessage(query.error)}</p>
          <Button size="sm" variant="secondary" onPress={() => void query.refetch()}>
            Try again
          </Button>
        </Alert>
      )}

      {query.isPending && !page && (
        <div className="skeleton-stack" aria-busy="true">
          <Skeleton variant="line" />
          <Skeleton variant="line" />
          <Skeleton variant="line" short />
        </div>
      )}

      {page && !query.isError && layout === "list" && (
        <div aria-busy={query.isPlaceholderData || undefined}>
          {rows.length > 0 ? (
            <WorkRows
              items={rows}
              label={`${definition.title} work items`}
              selection={
                selectable && selecting
                  ? {
                      selected,
                      onChange: (id, checked) => {
                        const next = new Set(selected);
                        if (checked) next.add(id);
                        else next.delete(id);
                        setSelected(next);
                      },
                    }
                  : undefined
              }
            />
          ) : (
            emptyState
          )}
          {view in addTo && !statusId && <InlineAdd defaults={{ disposition: addTo[view as keyof typeof addTo] }} />}
        </div>
      )}

      {page && !query.isError && layout === "table" && (
        <Table<WorkItem>
          label={`${definition.title} work items`}
          rows={rows}
          columns={columns}
          getRowId={(item) => item.id}
          getRowLabel={(item) => item.title}
          sort={{ column: sortColumnId, direction: sort.direction }}
          onSortChange={changeSort}
          selection={
            selectable
              ? {
                  selectedIds: selected,
                  onChange: (ids) => setSelected(new Set(ids)),
                }
              : undefined
          }
          loading={query.isPlaceholderData}
          emptyState={emptyState}
        />
      )}

      {page && page.total > PAGE_SIZE && (
        <Pagination
          page={Math.floor(offset / PAGE_SIZE) + 1}
          pageSize={PAGE_SIZE}
          totalItems={page.total}
          onPageChange={(next) => {
            setOffset((next - 1) * PAGE_SIZE);
            setSelected(new Set());
          }}
        />
      )}
    </section>
  );
}
