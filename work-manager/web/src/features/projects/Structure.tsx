import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import type { FormEvent } from "react";
import type { Collection, WorkTreeNode, WorkManagerApi, Status } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { Select } from "../../bbb/components/Select/Select";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { TreeView } from "../../bbb/components/TreeView/TreeView";
import type { TreeViewItem } from "../../bbb/components/TreeView/TreeView";
import { collectionKindLabels, statusLabel } from "../../shared/format";
import { notify } from "../../shared/toast";
import { badgeToneFor } from "../work/WorkTable";

const collectionKinds = Object.keys(collectionKindLabels) as Collection["kind"][];

function toTree(nodes: WorkTreeNode[]): TreeViewItem[] {
  return nodes.map((node) => ({
    id: node.item.id,
    label: node.item.title,
    children: node.children.length ? toTree(node.children) : undefined,
  }));
}

/** Every item in the tree, so the whole hierarchy starts expanded. */
function allIds(nodes: WorkTreeNode[]): string[] {
  return nodes.flatMap((node) => [node.item.id, ...allIds(node.children)]);
}

export function WorkTreeView({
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
  const tree = useQuery({
    queryKey: queryKeys.tree(workspaceId),
    queryFn: ({ signal }) => api.workTree(workspaceId, signal),
  });
  const items = useMemo(() => (tree.data ? toTree(tree.data.roots) : []), [tree.data]);
  const expanded = useMemo(() => (tree.data ? allIds(tree.data.roots) : []), [tree.data]);
  const [selected, setSelected] = useState("");
  const statusById = new Map(statuses.map((status) => [status.id, status]));

  if (tree.isPending) return <Skeleton variant="title" />;
  if (tree.isError)
    return (
      <Alert title="Could not load the work tree" tone="danger">
        {errorMessage(tree.error)}
      </Alert>
    );
  if (items.length === 0)
    return (
      <EmptyState
        icon="layers"
        title="No work yet"
        description="Create work and nest it under a project to see the structure here."
      />
    );

  const picked = findNode(tree.data.roots, selected);
  return (
    <div className="split-view">
      <div className="split-main">
        {tree.data.truncated && (
          <p className="muted small">
            Showing the first 100 items. Open a project to see the rest of its
            work.
          </p>
        )}
        <TreeView
          label="Work hierarchy"
          items={items}
          selectedId={selected || undefined}
          onSelectionChange={setSelected}
          defaultExpandedIds={expanded}
        />
      </div>
      <aside className="split-side" aria-label="Selected work item">
        {picked ? (
          <div className="stack">
            <h2 className="side-title">{picked.item.title}</h2>
            <p>
              <Badge tone={badgeToneFor(statusById.get(picked.item.status_id))}>
                {statusLabel(statusById.get(picked.item.status_id))}
              </Badge>{" "}
              <span className="muted small">
                {picked.children.length} direct child
                {picked.children.length === 1 ? "" : "ren"}
              </span>
            </p>
            <Button variant="secondary" onPress={() => onOpen(picked.item.id)}>
              Open item
            </Button>
          </div>
        ) : (
          <p className="muted">Select an item to see its details.</p>
        )}
      </aside>
    </div>
  );
}

function findNode(nodes: WorkTreeNode[], id: string): WorkTreeNode | undefined {
  for (const node of nodes) {
    if (node.item.id === id) return node;
    const inner = findNode(node.children, id);
    if (inner) return inner;
  }
  return undefined;
}

export function CollectionsView({
  api,
  workspaceId,
  onOpen,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onOpen: (id: string) => void;
}) {
  const queryClient = useQueryClient();
  const collections = useQuery({
    queryKey: queryKeys.collections(workspaceId),
    queryFn: ({ signal }) => api.listCollections(workspaceId, signal),
  });
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const active = collections.data?.find((entry) => entry.id === selectedId);

  const columns: TableColumn<Collection>[] = [
    {
      id: "name",
      label: "Name",
      rowHeader: true,
      renderCell: (collection) => (
        <button className="link-button" type="button" onClick={() => setSelectedId(collection.id)}>
          {collection.name}
        </button>
      ),
    },
    {
      id: "kind",
      label: "Kind",
      renderCell: (collection) => (
        <Badge>{collectionKindLabels[collection.kind]}</Badge>
      ),
    },
    {
      id: "window",
      label: "Dates",
      align: "end",
      renderCell: (collection) =>
        collection.start_at || collection.end_at ? (
          <span className="muted small">
            {collection.start_at?.slice(0, 10) ?? "…"} → {collection.end_at?.slice(0, 10) ?? "…"}
          </span>
        ) : (
          <span className="muted">—</span>
        ),
    },
  ];

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            Collections group work into lists, releases, iterations, portfolios and categories.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)}>
            New collection
          </Button>
        </div>
        {collections.isError && (
          <Alert title="Could not load collections" tone="danger">
            {errorMessage(collections.error)}
          </Alert>
        )}
        {collections.isPending && <Skeleton variant="title" />}
        {collections.data && (
          <Table<Collection>
            label="Collections"
            rows={collections.data}
            columns={columns}
            getRowId={(collection) => collection.id}
            getRowLabel={(collection) => collection.name}
            selection={undefined}
            emptyState={
              <EmptyState
                icon="rows-2"
                title="No collections"
                description="Create a release, iteration or list to group work."
              />
            }
          />
        )}
      </div>
      <aside className="split-side" aria-label="Collection members">
        {active ? (
          <CollectionMembers
            api={api}
            workspaceId={workspaceId}
            collection={active}
            onOpen={onOpen}
            onChanged={() =>
              refreshAfter(queryClient, workspaceId, "membership")
            }
          />
        ) : (
          <p className="muted">Choose a collection to see its work.</p>
        )}
      </aside>
      {creating && (
        <CreateCollection
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(collection) => {
            setCreating(false);
            setSelectedId(collection.id);
            refreshAfter(queryClient, workspaceId, "collections");
            notify(`Created ${collection.name}.`);
          }}
        />
      )}
    </div>
  );
}

function CollectionMembers({
  api,
  workspaceId,
  collection,
  onOpen,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  collection: Collection;
  onOpen: (id: string) => void;
  onChanged: () => void;
}) {
  const members = useQuery({
    queryKey: queryKeys.members(workspaceId, collection.id),
    queryFn: ({ signal }) =>
      api.listCollectionMembers(workspaceId, collection.id, 0, signal),
  });

  return (
    <div className="stack">
      <h2 className="side-title">{collection.name}</h2>
      <p className="muted small">{collectionKindLabels[collection.kind]}</p>
      {members.isPending && <Skeleton variant="line" />}
      {members.isError && (
        <Alert title="Could not load members" tone="danger">
          {errorMessage(members.error)}
        </Alert>
      )}
      {members.data && members.data.items.length === 0 && (
        <p className="muted">No work in this collection yet.</p>
      )}
      {members.data && members.data.items.length > 0 && (
        <ul className="plain-list">
          {members.data.items.map((entry) => (
            <li key={entry.membership.id} className="row-between">
              <button className="link-button" type="button" onClick={() => onOpen(entry.item.id)}>
                {entry.item.title}
              </button>
              <Button
                size="sm"
                variant="ghost"
                onPress={() => {
                  void api
                    .removeMembership(workspaceId, entry.membership.id)
                    .then(() => {
                      onChanged();
                      notify("Removed from collection.");
                    })
                    .catch((failure) => notify("Could not remove", errorMessage(failure)));
                }}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      {members.data?.has_more && (
        <p className="muted small">Showing the first {members.data.items.length} members.</p>
      )}
    </div>
  );
}

function CreateCollection({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (collection: Collection) => void;
}) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<Collection["kind"]>("list");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [key] = useState(() => crypto.randomUUID());

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const clean = name.trim();
    if (!clean || busy) return;
    setBusy(true);
    setError("");
    try {
      onCreated(await api.createCollection(workspaceId, { name: clean, kind, description }, key));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="New collection"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && <Alert title="Could not create the collection" tone="danger">{error}</Alert>}
        <TextField
          label="Name"
          name="collection_name"
          value={name}
          onChange={(event) => setName(event.target.value)}
          required
          disabled={busy}
        />
        <Select
          label="Kind"
          options={collectionKinds.map((value) => ({
            id: value,
            label: collectionKindLabels[value],
          }))}
          value={kind}
          onChange={(value) => setKind(value as Collection["kind"])}
          disabled={busy}
        />
        <Textarea
          label="Description"
          hint="Optional."
          name="collection_description"
          rows={3}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
            {busy ? "Creating…" : "Create collection"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}
