import { queryKeys, refreshAfter } from "../../../shared/cache";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type {
  Assignment,
  AssignmentRole,
  Disposition,
  Maturity,
  Status,
  WorkItem,
  WorkManagerApi,
} from "../../../api";
import { errorMessage, isForbidden } from "../../../api";
import { Alert } from "../../../bbb/components/Alert/Alert";
import { Badge } from "../../../bbb/components/Badge/Badge";
import { Button } from "../../../bbb/components/Button/Button";
import { Select } from "../../../bbb/components/Select/Select";
import { Skeleton } from "../../../bbb/components/Skeleton/Skeleton";
import { TextField } from "../../../bbb/components/TextField/TextField";
import {
  collectionKindLabels,
  dispositionLabels,
  formatDate,
  formatDateTime,
  fromLocalInput,
  maturityLabels,
  roleLabels,
} from "../../../shared/format";
import { notify } from "../../../shared/toast";
import { BlockersSection, OwnerSection } from "./ItemSections";
import { ItemPicker } from "../ItemPicker";
import { SaveAsTemplate } from "../../recurrences/SaveAsTemplate";

export interface DetailTabContext {
  api: WorkManagerApi;
  workspaceId: string;
  item: WorkItem;
  statuses: Status[];
  busy: boolean;
  commit: (
    change: (current: WorkItem) => Promise<WorkItem>,
    message: string,
  ) => Promise<WorkItem | null>;
  onOpenItem: (id: string) => void;
  /** Marks a form as holding edits that are not saved yet. */
  reportUnsaved: (form: string, unsaved: boolean) => void;
}

const maturities = Object.keys(maturityLabels) as Maturity[];
const roles = Object.keys(roleLabels) as AssignmentRole[];
const NO_PARENT = "__none__";

function useActors(api: WorkManagerApi, workspaceId: string) {
  return useQuery({
    queryKey: queryKeys.actors(workspaceId),
    queryFn: ({ signal }) => api.listActors(workspaceId, signal),
    // Someone may have been added since the page loaded, so check again whenever a picker opens.
    staleTime: 0,
  });
}

function useCollections(api: WorkManagerApi, workspaceId: string) {
  return useQuery({
    queryKey: queryKeys.collections(workspaceId),
    queryFn: ({ signal }) => api.listCollections(workspaceId, signal),
    staleTime: 30_000,
  });
}

function reportError(error: unknown) {
  notify("Could not complete that change", errorMessage(error));
}

// ---------------------------------------------------------------- Queue

export function QueueTab({
  api,
  item,
  busy,
  commit,
  workspaceId,
}: DetailTabContext) {
  const [reviewAt, setReviewAt] = useState("");
  const [resumeTo, setResumeTo] = useState<Exclude<Disposition, "deferred">>("backlog");
  const [unselectTo, setUnselectTo] = useState<Exclude<Disposition, "selected">>("backlog");
  const [maturity, setMaturity] = useState<Maturity>(item.maturity);
  const [duplicateOf, setDuplicateOf] = useState("");
  const deferred = item.deferral;

  function move(disposition: Exclude<Disposition, "deferred">, message: string) {
    return commit((current) => api.setDisposition(current, disposition), message);
  }

  return (
    <div className="tab-stack">
      <p>
        In <strong>{dispositionLabels[item.disposition as Disposition] ?? item.disposition}</strong>
        {deferred?.review_at && (
          <span className="muted"> · review {formatDate(deferred.review_at)}</span>
        )}
      </p>

      {item.disposition === "deferred" ? (
        <div className="tab-section">
          <h3>Resume</h3>
          <div className="inline-row">
            <Select
              label="Move to"
              options={(["inbox", "backlog", "selected"] as const).map((value) => ({
                id: value,
                label: dispositionLabels[value],
              }))}
              value={resumeTo}
              onChange={(value) => setResumeTo(value as typeof resumeTo)}
              disabled={busy}
            />
            <Button
              variant="secondary"
              disabled={busy}
              onPress={() =>
                void commit(
                  (current) => api.resumeDeferred(current, resumeTo),
                  `Resumed in ${dispositionLabels[resumeTo]}.`,
                )
              }
            >
              Resume
            </Button>
          </div>
        </div>
      ) : (
        <div className="tab-section">
          <h3>Move</h3>
          <div className="button-row">
            {(["inbox", "backlog", "selected"] as const)
              .filter((value) => value !== item.disposition)
              .map((value) => (
                <Button
                  key={value}
                  variant="secondary"
                  disabled={busy}
                  onPress={() =>
                    void move(value, `Moved to ${dispositionLabels[value]}.`)
                  }
                >
                  {dispositionLabels[value]}
                </Button>
              ))}
          </div>
        </div>
      )}

      {item.disposition === "selected" && (
        <div className="tab-section">
          <h3>Unselect</h3>
          <div className="inline-row">
            <Select
              label="Return to"
              options={(["inbox", "backlog", "deferred"] as const).map((value) => ({
                id: value,
                label: dispositionLabels[value],
              }))}
              value={unselectTo}
              onChange={(value) => setUnselectTo(value as typeof unselectTo)}
              disabled={busy}
            />
            <Button
              variant="secondary"
              disabled={busy}
              onPress={() =>
                void commit(
                  (current) => api.unselect(current, unselectTo),
                  `Unselected to ${dispositionLabels[unselectTo]}.`,
                )
              }
            >
              Unselect
            </Button>
          </div>
        </div>
      )}

      {item.disposition !== "deferred" && (
        <DeferForm
          reviewAt={reviewAt}
          setReviewAt={setReviewAt}
          busy={busy}
          onDefer={() =>
            void commit(
              (current) => api.defer(current, fromLocalInput(reviewAt)),
              "Deferred.",
            )
          }
        />
      )}

      <div className="tab-section">
        <h3>Maturity</h3>
        <div className="inline-row">
          <Select
            label="Maturity"
            options={maturities.map((value) => ({
              id: value,
              label: maturityLabels[value],
            }))}
            value={maturity}
            onChange={(value) => setMaturity(value as Maturity)}
            disabled={busy}
          />
          <Button
            variant="secondary"
            disabled={busy || maturity === item.maturity}
            onPress={() =>
              void commit(
                (current) => api.setMaturity(current, maturity),
                "Maturity updated.",
              )
            }
          >
            Save
          </Button>
        </div>
      </div>

      <div className="tab-section">
        <h3>Duplicate</h3>
        <div className="inline-row">
          <ItemPicker
            api={api}
            workspaceId={workspaceId}
            label="Duplicate of"
            value={duplicateOf || null}
            onChange={setDuplicateOf}
            excludeId={item.id}
            disabled={busy}
            placeholder="Choose the original item"
          />
          <Button
            variant="secondary"
            disabled={busy || !duplicateOf}
            onPress={() =>
              void commit(
                (current) => api.markDuplicate(current, duplicateOf),
                "Marked as duplicate.",
              )
            }
          >
            Mark duplicate
          </Button>
        </div>
        <Button
          variant="ghost"
          size="sm"
          disabled={busy}
          onPress={() =>
            void commit(
              (current) => api.unmarkDuplicate(current),
              "Duplicate mark removed.",
            )
          }
        >
          Clear duplicate mark
        </Button>
      </div>
    </div>
  );
}

function DeferForm({
  reviewAt,
  setReviewAt,
  busy,
  onDefer,
}: {
  reviewAt: string;
  setReviewAt: (value: string) => void;
  busy: boolean;
  onDefer: () => void;
}) {
  return (
    <div className="tab-section">
      <h3>Defer</h3>
      <div className="inline-row">
        <TextField
          label="Review on"
          hint="Optional."
          type="datetime-local"
          name="review_at"
          value={reviewAt}
          onChange={(event) => setReviewAt(event.target.value)}
          disabled={busy}
        />
        <Button variant="secondary" disabled={busy} onPress={onDefer}>
          Defer
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- Structure

export function StructureTab({
  api,
  workspaceId,
  item,
  busy,
  commit,
  onOpenItem,
}: DetailTabContext) {
  const queryClient = useQueryClient();
  const organization = useQuery({
    queryKey: queryKeys.organization(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.getOrganization(workspaceId, item.id, signal),
  });
  const children = useQuery({
    queryKey: queryKeys.children(workspaceId, item.id),
    queryFn: ({ signal }) => api.listChildren(workspaceId, item.id, signal),
  });
  const collections = useCollections(api, workspaceId);
  const [parentChoice, setParentChoice] = useState(
    item.parent_id ?? NO_PARENT,
  );
  const [childTitle, setChildTitle] = useState("");
  const [collectionChoice, setCollectionChoice] = useState("");

  const parent = organization.data?.parent ?? null;
  const memberships = organization.data?.memberships.items ?? [];
  const memberIds = new Set(memberships.map((entry) => entry.collection.id));
  const addable = (collections.data ?? []).filter((collection) => !memberIds.has(collection.id));

  async function addChild(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const title = childTitle.trim();
    if (!title || busy) return;
    try {
      await api.createChild(
        item,
        { title, description: "" },
        crypto.randomUUID(),
      );
      setChildTitle("");
      refreshAfter(queryClient, workspaceId, "children");
      notify("Child item added.");
    } catch (failure) {
      reportError(failure);
    }
  }

  return (
    <div className="tab-stack">
      <div className="tab-section">
        <SaveAsTemplate api={api} item={item} />
      </div>
      <div className="tab-section">
        <h3>Parent</h3>
        {organization.isPending && <Skeleton variant="line" short />}
        {organization.isError && (
          <Alert title="Could not load structure" tone="danger">
            {errorMessage(organization.error)}
          </Alert>
        )}
        {organization.data && (
          <p className="muted">
            {parent ? (
              <button className="link-button" type="button" onClick={() => onOpenItem(parent.id)}>
                {parent.title}
              </button>
            ) : (
              "Top level"
            )}
          </p>
        )}
        <div className="inline-row">
          <ItemPicker
            api={api}
            workspaceId={workspaceId}
            label="Move under"
            noneOption={{ id: NO_PARENT, label: "Top level" }}
            value={parentChoice}
            onChange={setParentChoice}
            excludeId={item.id}
            disabled={busy}
            placeholder="Choose a parent"
          />
          <Button
            variant="secondary"
            disabled={busy || parentChoice === (item.parent_id ?? NO_PARENT)}
            onPress={() =>
              void commit(
                (current) =>
                  api.moveParent(
                    current,
                    parentChoice === NO_PARENT ? null : parentChoice,
                  ),
                "Moved.",
              )
            }
          >
            Move
          </Button>
        </div>
      </div>

      <div className="tab-section">
        <h3>Children</h3>
        {children.isPending && <Skeleton variant="line" />}
        {children.isError && (
          <Alert title="Could not load children" tone="danger">
            {errorMessage(children.error)}
          </Alert>
        )}
        {children.data && children.data.length === 0 && (
          <p className="muted">No child items yet.</p>
        )}
        {children.data && children.data.length > 0 && (
          <ul className="plain-list">
            {children.data.map((child) => (
              <li key={child.id}>
                <button className="link-button" type="button" onClick={() => onOpenItem(child.id)}>
                  {child.title}
                </button>
              </li>
            ))}
          </ul>
        )}
        <form className="inline-row" onSubmit={addChild}>
          <TextField
            label="New child item"
            name="child_title"
            placeholder="What is the next step?"
            value={childTitle}
            onChange={(event) => setChildTitle(event.target.value)}
            disabled={busy}
          />
          <Button type="submit" variant="secondary" disabled={busy || !childTitle.trim()}>
            Add child
          </Button>
        </form>
      </div>

      <div className="tab-section">
        <h3>Collections</h3>
        {memberships.length === 0 && <p className="muted">Not in any collection.</p>}
        <ul className="plain-list">
          {memberships.map((entry) => (
            <li key={entry.membership.id} className="row-between">
              <span>{entry.collection.name}</span>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy}
                onPress={() => {
                  void api
                    .removeMembership(workspaceId, entry.membership.id)
                    .then(() => {
                      refreshAfter(queryClient, workspaceId, "membership");
                      notify("Removed from collection.");
                    })
                    .catch(reportError);
                }}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
        {addable.length > 0 && (
          <div className="inline-row">
            <Select
              label="Add to collection"
              options={addable.map((collection) => ({
                id: collection.id,
                label: `${collection.name} (${collectionKindLabels[collection.kind]})`,
              }))}
              value={collectionChoice || null}
              onChange={setCollectionChoice}
              disabled={busy}
              placeholder="Choose a collection"
            />
            <Button
              variant="secondary"
              disabled={busy || !collectionChoice}
              onPress={() => {
                void api
                  .addToCollection(workspaceId, collectionChoice, item.id)
                  .then(() => {
                    setCollectionChoice("");
                    refreshAfter(queryClient, workspaceId, "membership");
                    notify("Added to collection.");
                  })
                  .catch(reportError);
              }}
            >
              Add
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- People

export function PeopleTab(ctx: DetailTabContext) {
  const { api, workspaceId, item, busy } = ctx;
  const queryClient = useQueryClient();
  const actors = useActors(api, workspaceId);
  const assignments = useQuery({
    queryKey: queryKeys.assignments(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.assignments(workspaceId, item.id, signal),
  });
  const [actorId, setActorId] = useState("");
  const [role, setRole] = useState<AssignmentRole>("assignee");
  const actorName = new Map((actors.data ?? []).map((actor) => [actor.id, actor.name]));

  function refresh() {
    refreshAfter(queryClient, workspaceId, "assignments", item.id);
  }

  async function assign(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!actorId) return;
    try {
      await api.assign(workspaceId, {
        work_item_id: item.id,
        actor_id: actorId,
        role,
      });
      setActorId("");
      refresh();
      notify("Assigned.");
    } catch (failure) {
      reportError(failure);
    }
  }

  async function end(assignment: Assignment) {
    try {
      await api.endAssignment(assignment);
      refresh();
      notify("Assignment ended.");
    } catch (failure) {
      reportError(failure);
    }
  }

  const active = (assignments.data ?? []).filter((entry) => !entry.ended_at);
  const ended = (assignments.data ?? []).filter((entry) => entry.ended_at);

  return (
    <div className="tab-stack">
      <OwnerSection {...ctx} />
      {assignments.isError && (
        <Alert title="Could not load assignments" tone="danger">
          {errorMessage(assignments.error)}
        </Alert>
      )}
      <div className="tab-section">
        <h3>Current</h3>
        {assignments.isPending && <Skeleton variant="line" />}
        {assignments.data && active.length === 0 && (
          <p className="muted">Nobody is assigned yet.</p>
        )}
        <ul className="plain-list">
          {active.map((assignment) => (
            <li key={assignment.id} className="row-between">
              <span>
                <strong>{actorName.get(assignment.actor_id) ?? "Actor"}</strong>{" "}
                <Badge>{roleLabels[assignment.role]}</Badge>
                <span className="muted small"> since {formatDate(assignment.created_at)}</span>
              </span>
              <Button size="sm" variant="ghost" disabled={busy} onPress={() => void end(assignment)}>
                End
              </Button>
            </li>
          ))}
        </ul>
        {ended.length > 0 && (
          <details className="history-toggle">
            <summary>Ended assignments ({ended.length})</summary>
            <ul className="plain-list">
              {ended.map((assignment) => (
                <li key={assignment.id} className="muted">
                  {actorName.get(assignment.actor_id) ?? "Actor"} ·{" "}
                  {roleLabels[assignment.role]} · ended{" "}
                  {formatDate(assignment.ended_at ?? assignment.updated_at)}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
      <form className="tab-section" onSubmit={assign}>
        <h3>Assign</h3>
        <div className="inline-row">
          <Select
            label="Person or agent"
            options={(actors.data ?? [])
              .filter((actor) => actor.active)
              .map((actor) => ({ id: actor.id, label: actor.name }))}
            value={actorId || null}
            onChange={setActorId}
            disabled={busy || actors.isPending}
            placeholder="Choose an actor"
          />
          <Select
            label="Role"
            options={roles.map((value) => ({ id: value, label: roleLabels[value] }))}
            value={role}
            onChange={(value) => setRole(value as AssignmentRole)}
            disabled={busy}
          />
          <Button type="submit" variant="secondary" disabled={busy || !actorId}>
            Assign
          </Button>
        </div>
      </form>
    </div>
  );
}

// ---------------------------------------------------------------- Dependencies

export function DependenciesTab(ctx: DetailTabContext) {
  const { api, workspaceId, item, busy, onOpenItem } = ctx;
  const queryClient = useQueryClient();
  const context = useQuery({
    queryKey: queryKeys.dependencies(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.dependencyContext(workspaceId, item.id, signal),
  });
  const [prerequisite, setPrerequisite] = useState("");
  const linkedIds = [
    ...(context.data?.prerequisites ?? []),
    ...(context.data?.dependents ?? []),
  ]
    .map((info) => otherSide(info.relationship, item.id))
    .filter((id): id is string => Boolean(id));
  // Titles for linked items are loaded one by one, so the list never depends on the picker.
  const linkedTitles = useQueries({
    queries: [...new Set(linkedIds)].map((id) => ({
      queryKey: queryKeys.itemTitle(workspaceId, id),
      queryFn: ({ signal }: { signal: AbortSignal }) => api.getWork(workspaceId, id, signal),
      staleTime: 60_000,
    })),
  });
  const titles = new Map(
    linkedTitles.flatMap((query) => (query.data ? [[query.data.id, query.data.title] as const] : [])),
  );

  function refresh() {
    refreshAfter(queryClient, workspaceId, "dependencies");
  }

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!prerequisite) return;
    try {
      await api.addDependency(workspaceId, item.id, prerequisite);
      setPrerequisite("");
      refresh();
      notify("Dependency added.");
    } catch (failure) {
      reportError(failure);
    }
  }

  return (
    <div className="tab-stack">
      <BlockersSection {...ctx} />
      {context.isError && (
        <Alert
          title={
            isForbidden(context.error)
              ? "Dependency readiness is not available"
              : "Could not load dependencies"
          }
          tone={isForbidden(context.error) ? "info" : "danger"}
        >
          {isForbidden(context.error)
            ? "Showing prerequisites and readiness needs the history read capability for this credential. You can still add prerequisites below."
            : errorMessage(context.error)}
        </Alert>
      )}
      {context.data && (
        <>
          <div className="tab-section">
            <h3>Waiting on</h3>
            {context.data.prerequisites.length === 0 && (
              <p className="muted">No prerequisites.</p>
            )}
            <ul className="plain-list">
              {context.data.prerequisites.map((info) => {
                const other = otherSide(info.relationship, item.id);
                return (
                  <li key={info.relationship.id} className="row-between">
                    <span>
                      <button
                        className="link-button"
                        type="button"
                        onClick={() => other && onOpenItem(other)}
                      >
                        {(other && titles.get(other)) ?? "Work item"}
                      </button>{" "}
                      <Badge tone={info.satisfied ? "success" : "warning"}>
                        {info.satisfied ? "Satisfied" : "Open"}
                      </Badge>
                    </span>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onPress={() => {
                        void api
                          .removeDependency(workspaceId, info.relationship.id)
                          .then(refresh)
                          .catch(reportError);
                      }}
                    >
                      Remove
                    </Button>
                  </li>
                );
              })}
            </ul>
          </div>
          <div className="tab-section">
            <h3>Blocks</h3>
            {context.data.dependents.length === 0 && (
              <p className="muted">Nothing depends on this item.</p>
            )}
            <ul className="plain-list">
              {context.data.dependents.map((info) => {
                const other = otherSide(info.relationship, item.id);
                return (
                  <li key={info.relationship.id}>
                    <button
                      className="link-button"
                      type="button"
                      onClick={() => other && onOpenItem(other)}
                    >
                      {(other && titles.get(other)) ?? "Work item"}
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        </>
      )}
      {context.isPending && <Skeleton variant="line" />}
      <form className="tab-section" onSubmit={add}>
        <h3>Add prerequisite</h3>
        <div className="inline-row">
          <ItemPicker
            api={api}
            workspaceId={workspaceId}
            label="Must be done first"
            value={prerequisite || null}
            onChange={setPrerequisite}
            excludeId={item.id}
            disabled={busy}
            placeholder="Choose an item"
          />
          <Button type="submit" variant="secondary" disabled={busy || !prerequisite}>
            Add
          </Button>
        </div>
      </form>
    </div>
  );
}

function otherSide(
  relationship: { source: { id: string }; target: { id: string } },
  selfId: string,
): string | undefined {
  if (relationship.source.id === selfId) return relationship.target.id;
  if (relationship.target.id === selfId) return relationship.source.id;
  return undefined;
}

// ---------------------------------------------------------------- Activity

export function ActivityTab({ api, workspaceId, item }: DetailTabContext) {
  const actors = useActors(api, workspaceId);
  const activity = useQuery({
    queryKey: queryKeys.activity(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.activity(workspaceId, item.id, signal),
  });
  const actorName = new Map((actors.data ?? []).map((actor) => [actor.id, actor.name]));

  if (activity.isError) {
    return (
      <Alert
        title={isForbidden(activity.error) ? "Activity is not available" : "Could not load activity"}
        tone={isForbidden(activity.error) ? "info" : "danger"}
      >
        {isForbidden(activity.error)
          ? "This credential needs the history read capability to see activity."
          : errorMessage(activity.error)}
      </Alert>
    );
  }
  if (activity.isPending) return <Skeleton variant="line" />;

  return (
    <ol className="timeline">
      {activity.data.items.length === 0 && <p className="muted">No activity yet.</p>}
      {activity.data.items.map((event) => (
        <li key={event.id}>
          <div className="timeline-head">
            <strong>{humanEvent(event.event_type)}</strong>
            <time dateTime={event.occurred_at} className="muted small">
              {formatDateTime(event.occurred_at)}
            </time>
          </div>
          <div className="muted small">
            {actorName.get(event.actor_id) ?? "Someone"}
            {event.reason ? ` — ${event.reason}` : ""}
          </div>
        </li>
      ))}
    </ol>
  );
}

function humanEvent(type: string) {
  return type
    .replace(/[._]/g, " ")
    .replace(/^\w/, (letter) => letter.toUpperCase());
}
