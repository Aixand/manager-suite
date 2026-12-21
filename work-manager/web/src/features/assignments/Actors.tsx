import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type { Actor, ActorKind, ExternalIdentity, WorkManagerApi } from "../../api";
import { ApiError, errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { Checkbox } from "../../bbb/components/Checkbox/Checkbox";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { NativeSelect } from "../../bbb/components/NativeSelect/NativeSelect";
import { Select } from "../../bbb/components/Select/Select";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { actorKindLabels } from "../../shared/format";
import { notify } from "../../shared/toast";

const actorKinds = Object.keys(actorKindLabels) as ActorKind[];

/** The actor that records changes made by the system itself, such as scheduled work. */
function SystemActorSection({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const queryClient = useQueryClient();
  const defaults = useQuery({
    queryKey: queryKeys.workspaceDefaults(workspaceId),
    queryFn: ({ signal }) => api.workspaceDefaults(workspaceId, signal),
  });
  const everyone = useQuery({
    queryKey: queryKeys.actors(workspaceId),
    queryFn: ({ signal }) => api.listActors(workspaceId, signal),
    staleTime: 60_000,
  });
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const current = everyone.data?.find((actor) => actor.id === defaults.data?.system_actor_id);
  // The server only accepts an active actor of kind System here.
  const systemActors = (everyone.data ?? []).filter((actor) => actor.active && actor.kind === "system");

  async function save() {
    if (!choice || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.setSystemActor(workspaceId, choice);
      setChoice("");
      refreshAfter(queryClient, workspaceId, "workspaceDefaults");
      notify("System actor updated.");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack system-actor" aria-label="System actor">
      <div className="row-between">
        <p className="muted small">
          System actor: {current ? current.name : defaults.isPending ? "Loading…" : "Not set"}. It records
          changes the system makes on its own, such as recurring work. It must be an actor of kind System.
        </p>
        {error && (
          <Alert title="Could not set the system actor" tone="danger">
            {error}
          </Alert>
        )}
      </div>
      {everyone.data && systemActors.length === 0 && (
        <p className="muted small">There is no active actor of kind System yet. Create one below, then choose it here.</p>
      )}
      {everyone.data && systemActors.length > 0 && (
        <div className="inline-row">
          <Select
            label="New system actor"
            options={systemActors.map((actor) => ({ id: actor.id, label: actor.name }))}
            value={choice || null}
            onChange={setChoice}
            placeholder="Choose a system actor"
            disabled={busy}
          />
          <Button variant="secondary" onPress={() => void save()} disabled={busy || !choice}>
            Set system actor
          </Button>
        </div>
      )}
    </section>
  );
}

export function ActorsView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const queryClient = useQueryClient();
  const [includeInactive, setIncludeInactive] = useState(false);
  const [kind, setKind] = useState<"" | ActorKind>("");
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);

  const actors = useQuery({
    queryKey: queryKeys.actorsAdmin(workspaceId, includeInactive, kind),
    queryFn: ({ signal }) =>
      api.listActors(workspaceId, signal, {
        includeInactive,
        kind: kind || undefined,
      }),
  });
  const active = actors.data?.find((actor) => actor.id === selectedId);

  function refresh() {
    // Pickers on items read the same actor list, so they are refreshed too.
    refreshAfter(queryClient, workspaceId, "actors");
  }

  const columns: TableColumn<Actor>[] = [
    {
      id: "name",
      label: "Name",
      rowHeader: true,
      renderCell: (actor) => (
        <button className="link-button" type="button" onClick={() => setSelectedId(actor.id)}>
          <strong>{actor.name}</strong>
        </button>
      ),
    },
    {
      id: "key",
      label: "Key",
      renderCell: (actor) => <span className="muted small">{actor.key}</span>,
    },
    {
      id: "kind",
      label: "Kind",
      renderCell: (actor) => <Badge>{actorKindLabels[actor.kind]}</Badge>,
    },
    {
      id: "status",
      label: "Status",
      renderCell: (actor) =>
        actor.active ? (
          <Badge tone="success">Active</Badge>
        ) : (
          <Badge tone="warning">Inactive</Badge>
        ),
    },
  ];

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            People and agents who own, are assigned to, or are named on work. Deactivate
            someone who has left; their history stays.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)}>
            New actor
          </Button>
        </div>

        <SystemActorSection api={api} workspaceId={workspaceId} />

        <FindByIdentity
          api={api}
          workspaceId={workspaceId}
          onFound={(actor) => {
            setIncludeInactive(includeInactive || !actor.active);
            setKind("");
            setSelectedId(actor.id);
          }}
        />

        <div className="inline-row">
          <NativeSelect
            label="Kind"
            value={kind}
            onChange={(event) => setKind(event.target.value as "" | ActorKind)}
          >
            <option value="">All kinds</option>
            {actorKinds.map((value) => (
              <option key={value} value={value}>
                {actorKindLabels[value]}
              </option>
            ))}
          </NativeSelect>
          <Checkbox
            label="Show inactive"
            isSelected={includeInactive}
            onChange={setIncludeInactive}
          />
        </div>

        {actors.isError && (
          <Alert title="Could not load actors" tone="danger">
            {errorMessage(actors.error)}
          </Alert>
        )}
        {actors.isPending && <Skeleton variant="title" />}
        {actors.data && (
          <Table<Actor>
            label="Actors"
            rows={actors.data}
            columns={columns}
            getRowId={(actor) => actor.id}
            getRowLabel={(actor) => actor.name}
            emptyState={
              <EmptyState
                icon="user-round"
                title="No actors"
                description="Add people or agents here before assigning them work."
              />
            }
          />
        )}
      </div>

      <aside className="split-side" aria-label="Selected actor">
        {active ? (
          <ActorPanel
            key={`${active.id}-${active.version}`}
            api={api}
            workspaceId={workspaceId}
            actor={active}
            onChanged={refresh}
          />
        ) : (
          <p className="muted">Choose an actor to edit, check their work, or manage their identities.</p>
        )}
      </aside>

      {creating && (
        <CreateActor
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(actor) => {
            setCreating(false);
            setSelectedId(actor.id);
            refresh();
            notify(`Added ${actor.name}.`);
          }}
        />
      )}
    </div>
  );
}

function FindByIdentity({
  api,
  workspaceId,
  onFound,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onFound: (actor: Actor) => void;
}) {
  const [namespace, setNamespace] = useState("");
  const [externalId, setExternalId] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ tone: "info" | "danger"; text: string } | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const ns = namespace.trim();
    const id = externalId.trim();
    if (!ns || !id || busy) return;
    setBusy(true);
    setMessage(null);
    try {
      const actor = await api.resolveActorByIdentity(
        workspaceId,
        { namespace: ns, external_id: id },
        true,
      );
      setMessage({ tone: "info", text: `${actor.name} uses that identity.` });
      onFound(actor);
    } catch (failure) {
      const notFound = failure instanceof ApiError && failure.status === 404;
      setMessage({
        tone: "danger",
        text: notFound ? "No actor uses that identity." : errorMessage(failure),
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="finder">
      <summary>Find an actor by external identity</summary>
      <form className="inline-row" onSubmit={submit}>
        <TextField
          label="Namespace"
          name="identity_namespace"
          placeholder="e.g. github"
          value={namespace}
          onChange={(event) => setNamespace(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="External ID"
          name="identity_external_id"
          value={externalId}
          onChange={(event) => setExternalId(event.target.value)}
          disabled={busy}
        />
        <Button type="submit" variant="secondary" disabled={busy || !namespace.trim() || !externalId.trim()}>
          Find
        </Button>
      </form>
      {message && (
        <Alert tone={message.tone} title={message.tone === "info" ? "Found" : "Not found"}>
          {message.text}
        </Alert>
      )}
    </details>
  );
}

function ActorPanel({
  api,
  workspaceId,
  actor,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  actor: Actor;
  onChanged: () => void;
}) {
  const context = useQuery({
    queryKey: queryKeys.actorContext(workspaceId, actor.id, actor.version),
    queryFn: ({ signal }) => api.actorContext(workspaceId, actor.id, signal),
  });
  const [retiring, setRetiring] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function reactivate() {
    setBusy(true);
    setError("");
    try {
      await api.reactivateActor(actor);
      onChanged();
      notify(`${actor.name} is active again.`);
    } catch (failure) {
      setError(lifecycleMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <h2 className="side-title">{actor.name}</h2>
      <p>
        <Badge>{actorKindLabels[actor.kind]}</Badge>{" "}
        {actor.active ? (
          <Badge tone="success">Active</Badge>
        ) : (
          <Badge tone="warning">Inactive</Badge>
        )}{" "}
        <span className="muted small">{actor.key}</span>
      </p>

      {error && (
        <Alert title="Could not change the actor" tone="danger">
          {error}
        </Alert>
      )}

      {context.isPending && <Skeleton variant="line" />}
      {context.isError && (
        <Alert title="Could not load the actor's work" tone="danger">
          {errorMessage(context.error)}
        </Alert>
      )}
      {context.data && (
        <dl className="facts">
          <dt>Active work</dt>
          <dd>{context.data.workload.active_count}</dd>
          <dt>Blocked</dt>
          <dd>{context.data.workload.blocked_count}</dd>
          <dt>Overdue</dt>
          <dd>{context.data.workload.overdue_count}</dd>
          <dt>Assignments</dt>
          <dd>{context.data.active_assignments.total}</dd>
          <dt>Accountability issues</dt>
          <dd>{context.data.accountability_issues.total}</dd>
        </dl>
      )}

      <EditActor key={actor.version} api={api} actor={actor} onSaved={onChanged} />

      <IdentitiesSection api={api} actor={actor} onChanged={onChanged} />

      <section className="stack" aria-label="Lifecycle">
        <h3 className="section-title">Status</h3>
        {actor.active ? (
          <div>
            <Button variant="danger" onPress={() => setRetiring(true)} disabled={busy}>
              Deactivate…
            </Button>
          </div>
        ) : (
          <div>
            <Button variant="secondary" onPress={() => void reactivate()} disabled={busy}>
              {busy ? "Reactivating…" : "Reactivate"}
            </Button>
          </div>
        )}
      </section>

      {retiring && (
        <DeactivateDialog
          api={api}
          workspaceId={workspaceId}
          actor={actor}
          onClose={() => setRetiring(false)}
          onDone={() => {
            setRetiring(false);
            onChanged();
            notify(`${actor.name} is deactivated.`);
          }}
        />
      )}
    </div>
  );
}

function lifecycleMessage(failure: unknown): string {
  if (isVersionConflict(failure)) {
    return "This actor changed since you opened it. Close and reopen it to see the latest version.";
  }
  return errorMessage(failure);
}

function EditActor({
  api,
  actor,
  onSaved,
}: {
  api: WorkManagerApi;
  actor: Actor;
  onSaved: () => void;
}) {
  const [name, setName] = useState(actor.name);
  const [description, setDescription] = useState(actor.description ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const dirty = name !== actor.name || description !== (actor.description ?? "");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const clean = name.trim();
    if (!clean || !dirty || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.updateActor(actor, { name: clean, description });
      onSaved();
      notify("Actor saved.");
    } catch (failure) {
      setError(lifecycleMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={submit} aria-label="Edit actor">
      <h3 className="section-title">Details</h3>
      {error && (
        <Alert title="Could not save" tone="danger">
          {error}
        </Alert>
      )}
      <TextField
        label="Name"
        name={`actor-name-${actor.id}`}
        value={name}
        onChange={(event) => setName(event.target.value)}
        required
        disabled={busy}
      />
      <Textarea
        label="Description"
        name={`actor-description-${actor.id}`}
        rows={3}
        value={description}
        onChange={(event) => setDescription(event.target.value)}
        disabled={busy}
      />
      <p className="muted small">The key and kind are fixed once an actor is created.</p>
      <div>
        <Button type="submit" variant="primary" disabled={busy || !dirty || !name.trim()}>
          {busy ? "Saving…" : "Save details"}
        </Button>
      </div>
    </form>
  );
}

function IdentitiesSection({
  api,
  actor,
  onChanged,
}: {
  api: WorkManagerApi;
  actor: Actor;
  onChanged: () => void;
}) {
  const identities = useQuery({
    queryKey: queryKeys.actorIdentities(actor.workspace_id, actor.id, actor.version),
    queryFn: ({ signal }) => api.listActorIdentities(actor.workspace_id, actor.id, signal),
  });
  const [namespace, setNamespace] = useState("");
  const [externalId, setExternalId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const ns = namespace.trim();
    const id = externalId.trim();
    if (!ns || !id || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.addActorIdentity(actor, { namespace: ns, external_id: id });
      setNamespace("");
      setExternalId("");
      onChanged();
      notify("Identity added.");
    } catch (failure) {
      setError(lifecycleMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function remove(identity: ExternalIdentity) {
    setBusy(true);
    setError("");
    try {
      await api.removeActorIdentity(actor, {
        namespace: identity.namespace,
        external_id: identity.external_id,
      });
      onChanged();
      notify("Identity removed.");
    } catch (failure) {
      setError(lifecycleMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="External identities">
      <h3 className="section-title">External identities</h3>
      <p className="muted small">
        Accounts in other systems that point to this actor, such as a chat or ticket login.
        Each one must be unique within the workspace.
      </p>
      {error && (
        <Alert title="Could not change identities" tone="danger">
          {error}
        </Alert>
      )}
      {identities.isPending && <Skeleton variant="line" />}
      {identities.isError && (
        <Alert title="Could not load identities" tone="danger">
          {errorMessage(identities.error)}
        </Alert>
      )}
      {identities.data && identities.data.length === 0 && (
        <p className="muted">No external identities yet.</p>
      )}
      {identities.data && identities.data.length > 0 && (
        <ul className="plain-list">
          {identities.data.map((identity) => (
            <li key={`${identity.namespace}:${identity.external_id}`} className="row-between">
              <span>
                <span className="muted small">{identity.namespace}</span>{" "}
                {identity.external_id}
              </span>
              <Button size="sm" variant="ghost" onPress={() => void remove(identity)} disabled={busy}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      <form className="inline-row" onSubmit={add} aria-label="Add identity">
        <TextField
          label="Namespace"
          name={`identity-namespace-${actor.id}`}
          value={namespace}
          onChange={(event) => setNamespace(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="External ID"
          name={`identity-external-${actor.id}`}
          value={externalId}
          onChange={(event) => setExternalId(event.target.value)}
          disabled={busy}
        />
        <Button type="submit" variant="secondary" disabled={busy || !namespace.trim() || !externalId.trim()}>
          Add identity
        </Button>
      </form>
    </section>
  );
}

function CreateActor({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (actor: Actor) => void;
}) {
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<ActorKind>("human");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [idempotencyKey] = useState(() => crypto.randomUUID());

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const cleanKey = key.trim();
    const cleanName = name.trim();
    if (!cleanKey || !cleanName || busy) return;
    setBusy(true);
    setError("");
    try {
      onCreated(
        await api.createActor(
          workspaceId,
          { key: cleanKey, name: cleanName, kind, description },
          idempotencyKey,
        ),
      );
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="New actor"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not create the actor" tone="danger">
            {error}
          </Alert>
        )}
        <TextField
          label="Name"
          name="actor_name"
          value={name}
          onChange={(event) => setName(event.target.value)}
          required
          disabled={busy}
        />
        <TextField
          label="Key"
          name="actor_key"
          hint="A short, unique identifier, such as a username. It cannot be changed later."
          value={key}
          onChange={(event) => setKey(event.target.value)}
          required
          disabled={busy}
        />
        <Select
          label="Kind"
          options={actorKinds.map((value) => ({ id: value, label: actorKindLabels[value] }))}
          value={kind}
          onChange={(value) => setKind(value as ActorKind)}
          disabled={busy}
        />
        <Textarea
          label="Description"
          hint="Optional."
          name="actor_description"
          rows={3}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !key.trim() || !name.trim()}>
            {busy ? "Adding…" : "Add actor"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

function DeactivateDialog({
  api,
  workspaceId,
  actor,
  onClose,
  onDone,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  actor: Actor;
  onClose: () => void;
  onDone: () => void;
}) {
  const impact = useQuery({
    queryKey: queryKeys.actorImpact(workspaceId, actor.id, actor.version),
    queryFn: ({ signal }) => api.actorRetirementImpact(workspaceId, actor.id, signal),
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function confirm() {
    setBusy(true);
    setError("");
    try {
      await api.deactivateActor(actor);
      onDone();
    } catch (failure) {
      setError(lifecycleMessage(failure));
      setBusy(false);
    }
  }

  const data = impact.data;
  const hasOpenWork =
    data !== undefined &&
    (data.outstanding_owned_work.total > 0 || data.outstanding_assigned_work.total > 0);

  return (
    <ModalDialog
      title={`Deactivate ${actor.name}?`}
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <div className="stack">
        {error && (
          <Alert title="Could not deactivate" tone="danger">
            {error}
          </Alert>
        )}
        {impact.isPending && <Skeleton variant="line" />}
        {impact.isError && (
          <Alert title="Could not check the impact" tone="danger">
            {errorMessage(impact.error)}
          </Alert>
        )}
        {data && (
          <>
            <p>
              Deactivating removes {actor.name} from pickers and new assignments. Their
              history stays, and they can be reactivated later.
            </p>
            <dl className="facts">
              <dt>Owned work still open</dt>
              <dd>{data.outstanding_owned_work.total}</dd>
              <dt>Assigned work still open</dt>
              <dd>{data.outstanding_assigned_work.total}</dd>
              <dt>Other active responsibilities</dt>
              <dd>{data.other_active_responsibilities.total}</dd>
              <dt>Projects affected</dt>
              <dd>{data.affected_projects.total}</dd>
              <dt>Collections affected</dt>
              <dd>{data.affected_collections.total}</dd>
            </dl>
            {data.required_default_references.length > 0 && (
              <Alert title="This actor is a workspace default" tone="warning">
                Change these defaults before deactivating: {data.required_default_references.join(", ")}.
              </Alert>
            )}
            {hasOpenWork && (
              <Alert title="Open work will need a new owner or assignee" tone="warning">
                Review it from the item's People section before deactivating, so it does not stay with someone who has left.
              </Alert>
            )}
            {data.truncated && (
              <p className="muted small">The counts are capped. Open the actor's work to see all of it.</p>
            )}
          </>
        )}
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="danger" onPress={() => void confirm()} disabled={busy || !data}>
            {busy ? "Deactivating…" : "Deactivate actor"}
          </Button>
        </div>
      </div>
    </ModalDialog>
  );
}
