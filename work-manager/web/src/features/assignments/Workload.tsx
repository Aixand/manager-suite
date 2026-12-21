import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import type { ActorWorkload, WorkManagerApi } from "../../api";
import { errorMessage, isForbidden } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { minutesLabel } from "../../shared/format";

const numeric = (value: number) => <span className="numeric">{value}</span>;

export function WorkloadView({
  api,
  workspaceId,
}: {
  api: WorkManagerApi;
  workspaceId: string;
}) {
  const summary = useQuery({
    queryKey: queryKeys.workload(workspaceId),
    queryFn: ({ signal }) => api.workload(workspaceId, signal),
  });
  const actors = useQuery({
    queryKey: queryKeys.actors(workspaceId),
    queryFn: ({ signal }) => api.listActors(workspaceId, signal),
    staleTime: 60_000,
  });

  if (summary.isPending) return <Skeleton variant="title" />;
  if (summary.isError) {
    return (
      <Alert
        title={isForbidden(summary.error) ? "Workload is not available" : "Could not load workload"}
        tone={isForbidden(summary.error) ? "info" : "danger"}
      >
        {errorMessage(summary.error)}
      </Alert>
    );
  }

  const names = new Map((actors.data ?? []).map((actor) => [actor.id, actor.name]));
  const totals = summary.data.totals;
  const rows: ActorWorkload[] = summary.data.actors.items;

  const columns: TableColumn<ActorWorkload>[] = [
    {
      id: "actor",
      label: "Person or agent",
      rowHeader: true,
      renderCell: (row) => names.get(row.actor_id) ?? "Actor",
    },
    { id: "outstanding", label: "Open", align: "end", renderCell: (row) => numeric(row.outstanding_assigned_count) },
    { id: "ready", label: "Ready", align: "end", renderCell: (row) => numeric(row.ready_count) },
    { id: "blocked", label: "Blocked", align: "end", renderCell: (row) => numeric(row.blocked_count) },
    { id: "overdue", label: "Overdue", align: "end", renderCell: (row) => numeric(row.overdue_count) },
    { id: "due-soon", label: "Due soon", align: "end", renderCell: (row) => numeric(row.due_soon_count) },
    { id: "deferred", label: "Deferred", align: "end", renderCell: (row) => numeric(row.deferred_count) },
    {
      id: "effort",
      label: "Estimated",
      align: "end",
      renderCell: (row) => minutesLabel(row.associated_estimated_effort_minutes),
    },
  ];

  return (
    <div className="stack">
      <dl className="stat-row">
        <div>
          <dt>Open work</dt>
          <dd>{totals.outstanding_work_count}</dd>
        </div>
        <div>
          <dt>Assigned people</dt>
          <dd>{rows.length}</dd>
        </div>
        <div>
          <dt>Estimated effort</dt>
          <dd>{minutesLabel(totals.associated_estimated_effort_minutes)}</dd>
        </div>
        <div>
          <dt>Without an estimate</dt>
          <dd>{totals.unknown_estimate_count}</dd>
        </div>
      </dl>
      <Table<ActorWorkload>
        label="Workload by person or agent"
        rows={rows}
        columns={columns}
        getRowId={(row) => row.actor_id}
        getRowLabel={(row) => names.get(row.actor_id) ?? "Actor"}
        emptyState={
          <EmptyState
            icon="user-round"
            title="No assigned work"
            description="Assign work to people or agents to see their load here."
          />
        }
      />
    </div>
  );
}
