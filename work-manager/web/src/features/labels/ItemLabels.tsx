import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { Label, WorkManagerApi } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { Icon } from "../../bbb/components/Icon/Icon";
import { Select } from "../../bbb/components/Select/Select";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { notify } from "../../shared/toast";

/** The resource a label can be attached to. */
export interface LabelSubject {
  workspaceId: string;
  kind: "work_item" | "knowledge_record";
  id: string;
  version: number;
}

export function Swatch({ color }: { color: string | null }) {
  if (!color) return null;
  return (
    <span
      aria-hidden="true"
      className="swatch"
      style={{ background: color }}
    />
  );
}

/** Lists the labels on one item or record, and lets the user attach or detach them. */
export function ItemLabels({ api, subject }: { api: WorkManagerApi; subject: LabelSubject }) {
  const queryClient = useQueryClient();
  const onItem = useQuery({
    queryKey: queryKeys.itemLabels(subject.workspaceId, subject.kind, subject.id, subject.version),
    queryFn: ({ signal }) =>
      api.labelsOn({ workspace_id: subject.workspaceId, ref: { kind: subject.kind, id: subject.id } }, signal),
  });
  const all = useQuery({
    queryKey: queryKeys.labels(subject.workspaceId),
    queryFn: ({ signal }) => api.listLabels(subject.workspaceId, signal),
    staleTime: 30_000,
  });
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const attachedIds = new Set((onItem.data ?? []).map((label) => label.id));
  const available = (all.data ?? []).filter((label) => !attachedIds.has(label.id) && !label.archived_at);

  function refresh() {
    refreshAfter(queryClient, subject.workspaceId, "labels");
  }

  async function attach() {
    if (!choice || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.attachLabel(subject.workspaceId, choice, { kind: subject.kind, id: subject.id });
      setChoice("");
      refresh();
      notify("Label added.");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function detach(label: Label) {
    setBusy(true);
    setError("");
    try {
      await api.detachLabel(label, { kind: subject.kind, id: subject.id });
      refresh();
      notify("Label removed.");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="Labels">
      <h3 className="section-title">Labels</h3>
      {error && (
        <Alert title="Could not change labels" tone="danger">
          {error}
        </Alert>
      )}
      {onItem.isPending && <Skeleton variant="line" />}
      {onItem.isError && (
        <Alert title="Could not load labels" tone="danger">
          {errorMessage(onItem.error)}
        </Alert>
      )}
      {onItem.data && onItem.data.length === 0 && <p className="muted">No labels yet.</p>}
      {onItem.data && onItem.data.length > 0 && (
        <ul className="chip-list">
          {onItem.data.map((label) => (
            <li key={label.id} className="chip">
              <Swatch color={label.color} />
              {label.name}
              <button
                className="chip-remove"
                type="button"
                aria-label={`Remove label ${label.name}`}
                disabled={busy}
                onClick={() => void detach(label)}
              >
                <Icon name="x" />
              </button>
            </li>
          ))}
        </ul>
      )}
      {available.length > 0 && (
        <div className="inline-row">
          <Select
            label="Add a label"
            options={available.map((label) => ({ id: label.id, label: label.name }))}
            value={choice || null}
            onChange={setChoice}
            placeholder="Choose a label"
            disabled={busy}
          />
          <Button variant="secondary" onPress={() => void attach()} disabled={busy || !choice}>
            Add label
          </Button>
        </div>
      )}
    </section>
  );
}
