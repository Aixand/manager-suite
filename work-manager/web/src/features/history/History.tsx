import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { HistoryTarget, Revision, RestorationPreview, WorkManagerApi } from "../../api";
import { errorMessage, isForbidden, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { NativeSelect } from "../../bbb/components/NativeSelect/NativeSelect";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { formatDateTime } from "../../shared/format";
import { notify } from "../../shared/toast";

/** Targets whose history can be read here. Work items are picked from a list; others are entered by id. */
const targetKinds: { id: HistoryTarget["kind"]; label: string }[] = [
  { id: "work_item", label: "Work item" },
  { id: "knowledge_record", label: "Knowledge record" },
  { id: "collection", label: "Collection" },
  { id: "actor", label: "Actor" },
  { id: "label", label: "Label" },
  { id: "saved_view", label: "Saved view" },
  { id: "work_template", label: "Template" },
  { id: "recurrence", label: "Recurrence" },
];

function humanize(value: string): string {
  return value.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());
}

function changePath(change: unknown): string {
  if (typeof change !== "object" || change === null) return "";
  const path = (change as { path?: unknown }).path;
  if (Array.isArray(path)) return path.join(".");
  return typeof path === "string" ? path : "";
}

function changeOperation(change: unknown): string {
  if (typeof change !== "object" || change === null) return "";
  const op = (change as { operation?: unknown }).operation;
  return typeof op === "string" ? op : "";
}

/** Revision history for one record, with a preview and a confirmed restore. */
export function HistoryView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [kind, setKind] = useState<HistoryTarget["kind"]>("work_item");
  const [targetId, setTargetId] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Revision | null>(null);
  const items = useQuery({
    queryKey: queryKeys.candidates(workspaceId),
    queryFn: async ({ signal }) =>
      (await api.listWork(workspaceId, "all", { limit: 100, sort: "title", direction: "asc" }, signal)).items,
    staleTime: 30_000,
    enabled: kind === "work_item",
  });
  const target: HistoryTarget | null = targetId ? { kind, id: targetId } : null;
  const revisions = useQuery({
    queryKey: queryKeys.revisions(workspaceId, kind, targetId, offset),
    queryFn: ({ signal }) => (target ? api.listRevisions(workspaceId, target, offset, signal) : Promise.resolve(null)),
    enabled: target !== null,
  });

  return (
    <div className="stack">
      <p className="muted">
        Every recorded change to a record, newest first. Restoring a revision writes a new change; it does
        not erase history. Reading history needs the history read capability.
      </p>
      <div className="inline-row">
        <NativeSelect
          label="Record type"
          value={kind}
          onChange={(event) => {
            setKind(event.target.value as HistoryTarget["kind"]);
            setTargetId("");
            setOffset(0);
            setSelected(null);
          }}
        >
          {targetKinds.map((entry) => (
            <option key={entry.id} value={entry.id}>
              {entry.label}
            </option>
          ))}
        </NativeSelect>
        {kind === "work_item" ? (
          <NativeSelect
            label="Work item"
            value={targetId}
            onChange={(event) => {
              setTargetId(event.target.value);
              setOffset(0);
              setSelected(null);
            }}
          >
            <option value="">Choose an item</option>
            {(items.data ?? []).map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </NativeSelect>
        ) : (
          <TextField
            label="Record id"
            name="history_target_id"
            hint="The id of the record."
            value={targetId}
            onChange={(event) => {
              setTargetId(event.target.value.trim());
              setOffset(0);
              setSelected(null);
            }}
          />
        )}
      </div>

      {!target && <p className="muted">Choose a record to see its history.</p>}
      {revisions.isPending && target && <Skeleton variant="title" />}
      {revisions.isError && (
        <Alert title={isForbidden(revisions.error) ? "History needs the read capability" : "Could not load history"} tone="danger">
          {isForbidden(revisions.error)
            ? "Your access does not include reading workspace history. Ask an administrator to grant it."
            : errorMessage(revisions.error)}
        </Alert>
      )}
      {revisions.data && (
        <div className="split-view">
          <div className="split-main stack">
            <Table<Revision>
              label="Revisions"
              rows={revisions.data.items}
              columns={[
                {
                  id: "number",
                  label: "No.",
                  rowHeader: true,
                  renderCell: (revision) => (
                    <button className="link-button" type="button" onClick={() => setSelected(revision)}>
                      <strong>{revision.revision_number}</strong>
                    </button>
                  ),
                },
                {
                  id: "when",
                  label: "Recorded",
                  renderCell: (revision) => <span className="small">{formatDateTime(revision.recorded_at)}</span>,
                },
                {
                  id: "kind",
                  label: "Kind",
                  renderCell: (revision) => <Badge>{humanize(revision.revision_kind)}</Badge>,
                },
                {
                  id: "reason",
                  label: "Reason",
                  renderCell: (revision) => <span className="muted small">{revision.reason ?? "—"}</span>,
                },
              ]}
              getRowId={(revision) => revision.id}
              getRowLabel={(revision) => `Revision ${revision.revision_number}`}
              emptyState={<EmptyState icon="rotate-ccw-clock" title="No history" description="Changes to this record will appear here." />}
            />
            {(revisions.data.has_more || offset > 0) && (
              <div className="inline-row">
                <Button variant="ghost" onPress={() => setOffset(Math.max(0, offset - 50))} disabled={offset === 0}>
                  Newer
                </Button>
                <Button variant="ghost" onPress={() => setOffset(offset + 50)} disabled={!revisions.data.has_more}>
                  Older
                </Button>
              </div>
            )}
          </div>
          <aside className="split-side" aria-label="Selected revision">
            {selected ? (
              <RevisionDetail
                key={selected.id}
                api={api}
                workspaceId={workspaceId}
                revision={selected}
                onRestored={() => {
                  setSelected(null);
                  void revisions.refetch();
                }}
              />
            ) : (
              <p className="muted">Choose a revision to see what changed and to restore it.</p>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}

function RevisionDetail({
  api,
  workspaceId,
  revision,
  onRestored,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  revision: Revision;
  onRestored: () => void;
}) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const preview = useQuery({
    queryKey: queryKeys.restorePreview(workspaceId, revision.id),
    queryFn: () => api.restorationPreview(workspaceId, revision.id),
    retry: false,
  });

  async function restore() {
    if (!reason.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.restoreRevision(
        workspaceId,
        revision.id,
        revision.target as HistoryTarget,
        reason.trim(),
        preview.data?.current_version ?? null,
      );
      setConfirming(false);
      refreshAfter(queryClient, workspaceId, "restoration");
      notify("Revision restored.");
      onRestored();
    } catch (failure) {
      setError(
        isVersionConflict(failure)
          ? "The record changed after this preview. Reselect the revision to preview again."
          : errorMessage(failure),
      );
    } finally {
      setBusy(false);
    }
  }

  const data: RestorationPreview | undefined = preview.data;
  const blocked = Boolean(data && data.validation_errors.length > 0);

  return (
    <div className="stack">
      <h2 className="side-title">Revision {revision.revision_number}</h2>
      <p className="muted small">
        {formatDateTime(revision.recorded_at)}
        {revision.restored_from_revision_id ? " · restored from an earlier revision" : ""}
      </p>
      {revision.reason && <p>{revision.reason}</p>}

      <section className="stack" aria-label="Changes">
        <h3 className="section-title">Changes</h3>
        {revision.changes.length === 0 && <p className="muted">No field changes recorded.</p>}
        {revision.changes.length > 0 && (
          <ul className="plain-list">
            {revision.changes.map((change, index) => (
              <li key={index} className="row-between">
                <span className="small">{changePath(change) || "(record)"}</span>
                <span className="muted small">{humanize(changeOperation(change))}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="stack" aria-label="Restore">
        <h3 className="section-title">Restore this revision</h3>
        {error && (
          <Alert title="Could not restore" tone="danger">
            {error}
          </Alert>
        )}
        {preview.isPending && <Skeleton variant="line" />}
        {preview.isError && (
          <Alert title="Restoring is not available" tone="warning">
            {errorMessage(preview.error)}
          </Alert>
        )}
        {data && (
          <>
            <p className="small">
              {data.eligible_paths.length} field{data.eligible_paths.length === 1 ? "" : "s"} can be restored
              {data.unchanged_paths.length > 0 ? `, ${data.unchanged_paths.length} already match` : ""}
              {data.specialized_paths.length > 0 ? `, ${data.specialized_paths.length} need a dedicated screen` : ""}.
            </p>
            {data.validation_errors.map((message) => (
              <Alert key={message} tone="warning" title="Cannot restore">
                {message}
              </Alert>
            ))}
            {data.stale_targets.length > 0 && (
              <Alert tone="warning" title="Some related records have changed">
                Review them before restoring.
              </Alert>
            )}
            {data.truncated && <p className="muted small">The preview was capped; the list may be incomplete.</p>}
          </>
        )}
        <TextField
          label="Reason"
          hint="Required. Stored with the restore."
          name="restore_reason"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          disabled={busy}
        />
        <div>
          <Button variant="danger" onPress={() => setConfirming(true)} disabled={busy || blocked || !data || !reason.trim()}>
            Restore…
          </Button>
        </div>
      </section>

      {confirming && (
        <ModalDialog
          title={`Restore revision ${revision.revision_number}?`}
          trigger={<span hidden />}
          open
          onOpenChange={(open) => {
            if (!open && !busy) setConfirming(false);
          }}
        >
          <div className="stack">
            <p>This writes a new change that sets the record back to this revision. Earlier history stays.</p>
            <div className="form-actions">
              <Button variant="ghost" onPress={() => setConfirming(false)} disabled={busy}>
                Cancel
              </Button>
              <Button variant="danger" onPress={() => void restore()} disabled={busy}>
                {busy ? "Restoring…" : "Restore revision"}
              </Button>
            </div>
          </div>
        </ModalDialog>
      )}
    </div>
  );
}
