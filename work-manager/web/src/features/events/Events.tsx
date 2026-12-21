import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type { DomainEvent, EventSubscription, WorkManagerApi } from "../../api";
import { errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { SegmentedControl } from "../../bbb/components/SegmentedControl/SegmentedControl";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { formatDateTime } from "../../shared/format";
import { notify } from "../../shared/toast";

type Tab = "events" | "subscriptions";

const stateTone: Record<string, "neutral" | "accent" | "success" | "warning"> = {
  active: "success",
  paused: "warning",
  retired: "neutral",
};

/** The domain event stream, and the subscriptions that consume it. */
export function EventsView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [tab, setTab] = useState<Tab>("events");
  return (
    <div className="stack">
      <SegmentedControl
        label="Event section"
        size="md"
        value={tab}
        onChange={(next) => setTab(next as typeof tab)}
        options={[
          { value: "events", label: "Recent events" },
          { value: "subscriptions", label: "Subscriptions" },
        ]}
      />
      {tab === "events" ? (
        <EventStream api={api} workspaceId={workspaceId} />
      ) : (
        <Subscriptions api={api} workspaceId={workspaceId} />
      )}
    </div>
  );
}

function EventStream({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [pages, setPages] = useState<Awaited<ReturnType<WorkManagerApi["listEvents"]>>[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [started, setStarted] = useState(false);
  const events = pages.flatMap((page) => page.events);
  const last = pages[pages.length - 1];

  async function load(cursor?: string) {
    setLoading(true);
    setError("");
    try {
      const page = await api.listEvents(workspaceId, cursor);
      setPages((current) => (cursor ? [...current, page] : [page]));
      setStarted(true);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setLoading(false);
    }
  }

  const columns: TableColumn<DomainEvent>[] = [
    {
      id: "when",
      label: "When",
      rowHeader: true,
      renderCell: (event) => <span className="small">{formatDateTime(event.occurred_at)}</span>,
    },
    {
      id: "type",
      label: "Event",
      renderCell: (event) => <code className="small">{event.event_type}</code>,
    },
    {
      id: "subject",
      label: "Subject",
      renderCell: (event) => <span className="muted small">{event.subject.kind.replace(/_/g, " ")}</span>,
    },
  ];

  return (
    <div className="stack">
      <p className="muted">
        Every change in the workspace, in order. Subscriptions read this stream and confirm what they
        have handled.
      </p>
      {error && (
        <Alert title="Could not load events" tone="danger">
          {error}
        </Alert>
      )}
      {!started && (
        <Button variant="primary" onPress={() => void load()} disabled={loading}>
          {loading ? "Loading…" : "Show recent events"}
        </Button>
      )}
      {started && (
        <Table<DomainEvent>
          label="Domain events"
          rows={events}
          columns={columns}
          getRowId={(event) => event.event_id}
          getRowLabel={(event) => event.event_type}
          emptyState={<EmptyState icon="bell" title="No events yet" description="Changes appear here as people work." />}
        />
      )}
      {started && last?.has_more && (
        <Button variant="secondary" onPress={() => void load(last.next_cursor ?? undefined)} disabled={loading}>
          {loading ? "Loading…" : "Load older events"}
        </Button>
      )}
    </div>
  );
}

function Subscriptions({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const subscriptions = useQuery({
    queryKey: queryKeys.subscriptions(workspaceId),
    queryFn: ({ signal }) => api.listSubscriptions(workspaceId, signal),
  });
  const active = subscriptions.data?.find((entry) => entry.id === selectedId);

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            A subscription follows the stream from the point it was created. Poll it to read new events,
            then confirm them so the next poll moves on.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)}>
            New subscription
          </Button>
        </div>
        {subscriptions.isError && (
          <Alert title="Could not load subscriptions" tone="danger">
            {errorMessage(subscriptions.error)}
          </Alert>
        )}
        {subscriptions.isPending && <Skeleton variant="title" />}
        {subscriptions.data && (
          <Table<EventSubscription>
            label="Event subscriptions"
            rows={subscriptions.data}
            columns={[
              {
                id: "name",
                label: "Name",
                rowHeader: true,
                renderCell: (entry) => (
                  <button className="link-button" type="button" onClick={() => setSelectedId(entry.id)}>
                    <strong>{entry.name}</strong>
                  </button>
                ),
              },
              {
                id: "state",
                label: "State",
                renderCell: (entry) => <Badge tone={stateTone[entry.state] ?? "neutral"}>{entry.state}</Badge>,
              },
              {
                id: "filter",
                label: "Filter",
                renderCell: (entry) => (
                  <span className="muted small">
                    {entry.filter.event_types?.length ? entry.filter.event_types.join(", ") : "All events"}
                  </span>
                ),
              },
            ]}
            getRowId={(entry) => entry.id}
            getRowLabel={(entry) => entry.name}
            emptyState={<EmptyState icon="bell" title="No subscriptions" description="Subscribe to follow a set of events." />}
          />
        )}
      </div>
      <aside className="split-side" aria-label="Selected subscription">
        {active ? (
          <SubscriptionPanel
            key={`${active.id}-${active.version}`}
            api={api}
            workspaceId={workspaceId}
            subscription={active}
          />
        ) : (
          <p className="muted">Choose a subscription to read its events.</p>
        )}
      </aside>
      {creating && (
        <CreateSubscription
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(entry) => {
            setCreating(false);
            setSelectedId(entry.id);
            refreshAfter(queryClient, workspaceId, "subscriptions");
            notify(`Subscribed to ${entry.name}.`);
          }}
        />
      )}
    </div>
  );
}

function SubscriptionPanel({
  api,
  workspaceId,
  subscription,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  subscription: EventSubscription;
}) {
  const queryClient = useQueryClient();
  const [batch, setBatch] = useState<Awaited<ReturnType<WorkManagerApi["pollSubscription"]>> | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function act(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    try {
      await action();
      refreshAfter(queryClient, workspaceId, "subscriptions");
      notify(done);
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This subscription changed since you opened it. Reselect it." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function poll() {
    setBusy(true);
    setError("");
    try {
      setBatch(await api.pollSubscription(subscription, 20));
      refreshAfter(queryClient, workspaceId, "subscriptions");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <h2 className="side-title">{subscription.name}</h2>
      <p>
        <Badge tone={stateTone[subscription.state] ?? "neutral"}>{subscription.state}</Badge>
      </p>
      {error && (
        <Alert title="Could not change the subscription" tone="danger">
          {error}
        </Alert>
      )}
      <div className="inline-row">
        {subscription.state === "active" && (
          <Button variant="secondary" onPress={() => void act(() => api.subscriptionAction(subscription, "pause"), "Subscription paused.")} disabled={busy}>
            Pause
          </Button>
        )}
        {subscription.state === "paused" && (
          <Button variant="secondary" onPress={() => void act(() => api.subscriptionAction(subscription, "resume"), "Subscription resumed.")} disabled={busy}>
            Resume
          </Button>
        )}
        {subscription.state !== "retired" && (
          <>
            <Button variant="primary" onPress={() => void poll()} disabled={busy || subscription.state !== "active"}>
              Read new events
            </Button>
            <Button variant="ghost" onPress={() => void act(() => api.subscriptionAction(subscription, "retire"), "Subscription retired.")} disabled={busy}>
              Retire
            </Button>
          </>
        )}
      </div>
      {batch && (
        <section className="stack" aria-label="Event batch">
          <h3 className="section-title">
            {batch.events.length} event{batch.events.length === 1 ? "" : "s"}
            {batch.has_more ? " (more waiting)" : ""}
          </h3>
          {batch.events.length === 0 && <p className="muted">Nothing new.</p>}
          {batch.events.length > 0 && (
            <ul className="plain-list">
              {batch.events.map((event) => (
                <li key={event.event_id} className="row-between">
                  <code className="small">{event.event_type}</code>
                  <span className="muted small">{formatDateTime(event.occurred_at)}</span>
                </li>
              ))}
            </ul>
          )}
          {batch.events.length > 0 && batch.acknowledgement && (
            <div>
              <Button
                variant="secondary"
                disabled={busy}
                onPress={() =>
                  void act(async () => {
                    await api.acknowledgeEvents(subscription, batch.acknowledgement as string);
                    setBatch(null);
                  }, "Events confirmed.")
                }
              >
                Confirm these events
              </Button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}

function CreateSubscription({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (entry: EventSubscription) => void;
}) {
  const [name, setName] = useState("");
  const [types, setTypes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const eventTypes = types
        .split(",")
        .map((entry) => entry.trim())
        .filter(Boolean);
      onCreated(await api.createSubscription(workspaceId, { name: name.trim(), eventTypes }));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="New subscription"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not subscribe" tone="danger">
            {error}
          </Alert>
        )}
        <TextField label="Name" name="subscription_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
        <TextField
          label="Event types"
          hint="Optional. Separate names with commas, such as work_item.created, work_item.updated. Leave empty for all events."
          name="subscription_types"
          value={types}
          onChange={(event) => setTypes(event.target.value)}
          disabled={busy}
        />
        <p className="muted small">The subscription starts at the newest event, so it only sees changes from now on.</p>
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
            {busy ? "Subscribing…" : "Subscribe"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}
