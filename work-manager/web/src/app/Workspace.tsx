import { queryKeys, refreshWork } from "../shared/cache";
import { keepPreviousData, useInfiniteQuery, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { WorkItem, WorkManagerApi, Workspace as WorkspaceRecord } from "../api";
import { errorMessage } from "../api";
import { Alert } from "../bbb/components/Alert/Alert";
import { AppShell } from "../bbb/components/AppShell/AppShell";
import { Avatar } from "../bbb/components/Avatar/Avatar";
import { Button } from "../bbb/components/Button/Button";
import { ModalDialog } from "../bbb/components/Dialog/Dialog";
import { DropdownMenu } from "../bbb/components/DropdownMenu/DropdownMenu";
import { EmptyState } from "../bbb/components/EmptyState/EmptyState";
import { Icon } from "../bbb/components/Icon/Icon";
import { KeyboardShortcut } from "../bbb/components/KeyboardShortcut/KeyboardShortcut";
import { PageHeader } from "../bbb/components/PageHeader/PageHeader";
import { SidebarNavigation } from "../bbb/components/SidebarNavigation/SidebarNavigation";
import type { SidebarNavigationGroup } from "../bbb/components/SidebarNavigation/SidebarNavigation";
import type { Density, ThemeMode } from "../bbb/components/ThemeProvider/theme";
import { ThemeSwitcher } from "../bbb/components/ThemeSwitcher/ThemeSwitcher";
import { CreateWork } from "../features/work/CreateWork";
import { dayKey, endOfDay } from "../shared/dates";
import { PageBody } from "./Pages";
import { ProgressRing } from "../features/projects/ProgressRing";
import { projectShare, useProjects } from "../features/projects/projects";
import { ReopenDialog } from "../features/work/ReopenDialog";
import { notify } from "../shared/toast";
import { ListSkeleton } from "../features/planner/TodayPage";
import {
  defaultView,
  isListView,
  listViews,
  parseRoute,
  resolveRoute,
  routeId,
  viewDescription,
  viewIcons,
  viewLabel,
  visibleGroups,
} from "./views";
import type { ListViewId, Route, ViewId } from "./views";
import { WorkProvider } from "../features/work/work-context";
import type { NewWorkDefaults, WorkContextValue } from "../features/work/work-context";
import { WorkDetail } from "../features/work/detail/WorkDetail";
import { WorkPalette } from "./WorkPalette";

const ProjectPage = lazy(() => import("../features/projects/ProjectPages").then((m) => ({ default: m.ProjectPage })));

export interface Appearance {
  mode: ThemeMode;
  density: Density;
  onMode: (mode: ThemeMode) => void;
  onDensity: (density: Density) => void;
}

interface WorkspaceProps {
  api: WorkManagerApi;
  workspaces: WorkspaceRecord[];
  appearance: Appearance;
  onSignOut: () => void;
}

/** Pages whose content opens with its own explanation, so the heading does not repeat it. */
const describesItself = new Set<ViewId>([
  "collections", "saved-views", "labels", "recurrences", "actors", "lifecycle", "events", "history", "knowledge",
]);

/** Sidebar counts, each read from a one-row page of the list. */
const countedViews: ListViewId[] = ["inbox", "selected", "outcome-verify", "outcome-accept", "review"];
/** Projects listed in the sidebar; the Projects page has the rest. */
const SIDEBAR_PROJECTS = 8;

export function Workspace({ api, workspaces, appearance, onSignOut }: WorkspaceProps) {
  const [workspaceId, setWorkspaceId] = useState(workspaces[0]?.id ?? "");
  const workspace = workspaces.find((entry) => entry.id === workspaceId);

  if (!workspace) {
    return (
      <main className="empty-page">
        <EmptyState
          icon="layers"
          title="No workspaces available"
          description="Ask your administrator to grant this credential access to a workspace."
          action={
            <Button variant="secondary" onPress={onSignOut}>
              Sign out
            </Button>
          }
        />
      </main>
    );
  }

  return (
    <WorkspaceView
      key={workspace.id}
      api={api}
      workspace={workspace}
      workspaces={workspaces}
      appearance={appearance}
      onSelect={setWorkspaceId}
      onSignOut={onSignOut}
    />
  );
}

function WorkspaceView({
  api,
  workspace,
  workspaces,
  appearance,
  onSelect,
  onSignOut,
}: WorkspaceProps & { workspace: WorkspaceRecord; onSelect: (id: string) => void }) {
  // The route lives in the URL hash, so reloads and back/forward keep the place.
  const [requested, setRequested] = useState<Route>(() => parseRoute(window.location.hash) ?? { view: defaultView });
  const [searchTerm, setSearchTerm] = useState("");
  const [creating, setCreating] = useState<NewWorkDefaults | null>(null);
  const [reopening, setReopening] = useState<WorkItem | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  // What to do once the reader agrees to lose the edits in the open item.
  const [pending, setPending] = useState<{ run: () => void } | null>(null);
  const unsaved = useRef(false);
  const queryClient = useQueryClient();
  const workspaceId = workspace.id;

  const statusQuery = useQuery({
    queryKey: queryKeys.statuses(workspaceId),
    queryFn: ({ signal }) => api.listStatuses(workspaceId, signal),
    staleTime: 60_000,
  });
  const actors = useQuery({
    queryKey: queryKeys.actors(workspaceId),
    queryFn: ({ signal }) => api.listActors(workspaceId, signal),
    staleTime: 60_000,
  });
  // Pages the credential cannot open are hidden. While the capabilities load, every page shows.
  const access = useQuery({
    queryKey: queryKeys.access(workspaceId),
    queryFn: ({ signal }) => api.workspaceAccess(workspaceId, signal),
    staleTime: 60_000,
  });
  const capabilities = useMemo(() => (access.data ? new Set(access.data.capabilities) : undefined), [access.data]);
  const canWrite = capabilities === undefined || capabilities.has("workspace.write");
  const route = resolveRoute(requested, capabilities);

  const statuses = useMemo(() => statusQuery.data ?? [], [statusQuery.data]);
  const statusById = useMemo(() => new Map(statuses.map((status) => [status.id, status])), [statuses]);
  const actorById = useMemo(() => new Map((actors.data ?? []).map((actor) => [actor.id, actor])), [actors.data]);
  const projects = useProjects(api, workspaceId, statusById);

  const projectNames = useMemo(
    () => (projects.data?.projects ?? []).map(({ item }) => ({ id: item.id, name: item.title })),
    [projects.data],
  );

  const groups = visibleGroups(capabilities);
  const countable = capabilities ? countedViews.filter((view) => groups.some((group) => group.views.includes(view))) : [];
  const counts = useQueries({
    queries: [
      ...countable.map((view) => ({
        queryKey: queryKeys.work(workspaceId, "count", view),
        queryFn: async ({ signal }: { signal: AbortSignal }) =>
          (await listViews[view].load(api, workspaceId, { offset: 0, limit: 1 }, signal)).total,
        staleTime: 20_000,
      })),
      {
        queryKey: queryKeys.work(workspaceId, "count", "today", dayKey(new Date())),
        queryFn: async ({ signal }: { signal: AbortSignal }) =>
          (await api.listWork(workspaceId, "all", { due_to: endOfDay().toISOString(), include_terminal: false, limit: 1 }, signal)).total,
        staleTime: 20_000,
      },
    ],
  });
  function badge(view: ViewId): string | undefined {
    const index = view === "today" ? countable.length : countable.indexOf(view as ListViewId);
    const total = index >= 0 ? counts[index]?.data : undefined;
    return total ? String(total) : undefined;
  }

  /** Runs a step that would close the open item, asking first when it has unsaved edits. */
  const leaveItem = useCallback((run: () => void) => {
    const proceed = () => {
      unsaved.current = false;
      run();
    };
    if (unsaved.current) setPending({ run: proceed });
    else proceed();
  }, []);

  const open = useCallback(
    (id: string) => setOpenIdSafely(id),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [openId],
  );
  function setOpenIdSafely(id: string | null) {
    if (id !== openId) leaveItem(() => setOpenId(id));
  }

  const go = useCallback((next: Route) => {
    setRequested(next);
    setSearchTerm("");
    const id = routeId(next);
    if (window.location.hash !== `#${id}`) window.location.hash = id;
  }, []);
  const goTo = useCallback((view: ViewId) => go({ view }), [go]);

  // Back and forward move between hash entries, so follow the hash when it changes.
  useEffect(() => {
    function onHashChange() {
      const next = parseRoute(window.location.hash);
      if (next) {
        setRequested(next);
        setSearchTerm("");
      }
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const changed = useCallback(
    (item?: WorkItem) => {
      refreshWork(queryClient, workspaceId, item, unsaved.current);
    },
    [queryClient, workspaceId],
  );

  const context = useMemo<WorkContextValue>(
    () => ({
      api,
      workspaceId,
      statuses,
      statusById,
      actorById,
      projects: projectNames,
      projectTitles: projects.data?.titles ?? new Map(),
      canWrite,
      openId,
      open,
      openProject: (id) => go({ project: id }),
      create: (defaults = {}) => setCreating(defaults),
      reopen: setReopening,
      changed,
    }),
    [api, workspaceId, statuses, statusById, actorById, projectNames, projects.data, canWrite, openId, open, go, changed],
  );

  // Single-key shortcuts stay out of the way while typing or while a dialog or menu is open.
  const shortcut = useRef<(event: KeyboardEvent) => void>(() => {});
  shortcut.current = (event) => {
    if (event.defaultPrevented || event.repeat || event.isComposing) return;
    // Toasts also use the alertdialog role, but they do not block the page.
    if (document.querySelector('.bbb-modal-overlay, [role="menu"], [role="listbox"]')) return;
    const palette = (event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "k";
    if (event.key === "Escape" && openId) {
      event.preventDefault();
      setOpenIdSafely(null);
      return;
    }
    const typing = event.target instanceof Element && event.target.closest("input, textarea, select, [contenteditable]");
    if (!palette && (typing || event.metaKey || event.ctrlKey || event.altKey)) return;
    if (palette || event.key === "/") setPaletteOpen(true);
    else if (event.key.toLowerCase() === "q" && canWrite) setCreating({});
    else if (event.key === "?") setShortcutsOpen(true);
    else return;
    event.preventDefault();
  };
  useEffect(() => {
    const listener = (event: KeyboardEvent) => shortcut.current(event);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  // A collapsible group only reads its starting state, so it is remounted when the current page moves
  // into another one. Pages outside these groups leave them as they are.
  const currentGroup = "view" in route ? groups.find((group) => group.collapsible && group.views.includes(route.view))?.id : undefined;
  const [openGroup, setOpenGroup] = useState(currentGroup);
  if (currentGroup && currentGroup !== openGroup) setOpenGroup(currentGroup);

  const sidebarProjects = projects.data?.projects.slice(0, SIDEBAR_PROJECTS) ?? [];
  const currentId = searchTerm ? undefined : routeId(route);
  const navigation: SidebarNavigationGroup[] = groups.map((group) => ({
    id: group.id,
    label: group.label,
    icon: group.icon,
    collapsible: group.collapsible,
    defaultExpanded: group.collapsible ? "view" in route && group.views.includes(route.view) : undefined,
    items: [
      ...(group.id === "projects"
        ? sidebarProjects.map((project) => ({
            id: `project/${project.item.id}`,
            label: project.item.title,
            leading: <ProgressRing value={projectShare(project)} />,
            badge: project.open ? String(project.open) : undefined,
            href: `#project/${project.item.id}`,
          }))
        : []),
      ...group.views.map((view) => ({
        id: view,
        label: view === "projects" ? "All projects" : viewLabel(view),
        icon: viewIcons[view],
        badge: badge(view),
        href: `#${view}`,
      })),
    ],
  }));

  const ownHeading = "project" in route || route.view === "today" || route.view === "upcoming";
  const wide = searchTerm === "" && ("project" in route || !isListView(route.view)) && currentId !== "upcoming";

  return (
    <WorkProvider value={context}>
      <AppShell
        label={`Work Manager, ${workspace.name}`}
        contentLabel="Page"
        navigationLabel="Workspace navigation"
        openNavigationLabel="Open navigation"
        contentWidth="wide"
        inspectorLabel="Work item"
        sidebarHeader={
          <DropdownMenu
            label="Workspace menu"
            trigger={
              <Button variant="ghost" className="workspace-button" aria-label={`Workspace menu: ${workspace.name}`}>
                <Avatar name={workspace.name} size="sm" tone="accent" decorative />
                <span>{workspace.name}</span>
                <Icon name="chevron-down" />
              </Button>
            }
            items={[
              ...(workspaces.length > 1
                ? workspaces.map((entry) => ({
                    id: `workspace:${entry.id}`,
                    label: entry.name,
                    leading: <Icon name={entry.id === workspaceId ? "check" : "layers"} />,
                  }))
                : []),
              {
                id: "density",
                label: appearance.density === "compact" ? "Comfortable spacing" : "Compact spacing",
                leading: <Icon name="rows-2" />,
              },
              { id: "shortcuts", label: "Keyboard shortcuts", leading: <Icon name="square-terminal" /> },
              { id: "sign-out", label: "Sign out", leading: <Icon name="arrow-right" /> },
            ]}
            onAction={(id) => {
              if (id === "density") appearance.onDensity(appearance.density === "compact" ? "comfortable" : "compact");
              else if (id === "shortcuts") setShortcutsOpen(true);
              else if (id === "sign-out") leaveItem(onSignOut);
              else if (id !== `workspace:${workspaceId}`) leaveItem(() => onSelect(id.slice("workspace:".length)));
            }}
          />
        }
        sidebar={({ compact, onNavigate }) => (
          <>
            <div className="sidebar-actions" data-compact={compact || undefined}>
              {canWrite && (
                <Button
                  variant="primary"
                  className="sidebar-new"
                  iconOnly={compact}
                  aria-label="New work item"
                  onPress={() => {
                    onNavigate();
                    setCreating({});
                  }}
                >
                  <Icon name="plus" />
                  {!compact && (
                    <>
                      <span>New item</span>
                      <kbd aria-hidden="true">Q</kbd>
                    </>
                  )}
                </Button>
              )}
              <Button
                variant="secondary"
                iconOnly
                aria-label="Search"
                onPress={() => {
                  onNavigate();
                  setPaletteOpen(true);
                }}
              >
                <Icon name="search" />
              </Button>
            </div>
            <SidebarNavigation
              key={openGroup}
              label="Pages"
              groups={navigation}
              currentId={currentId}
              compact={compact}
              onNavigate={(id) => {
                const next = parseRoute(id);
                if (next) go(next);
                onNavigate();
              }}
            />
          </>
        )}
        sidebarFooter={
          <div className="sidebar-footer">
            <ThemeSwitcher value={appearance.mode} onChange={appearance.onMode} />
          </div>
        }
        inspector={
          openId ? (
            <WorkDetail
              key={openId}
              itemId={openId}
              onClose={() => setOpenIdSafely(null)}
              onUnsaved={(dirty) => {
                unsaved.current = dirty;
              }}
            />
          ) : undefined
        }
      >
        <main className="page" data-readable={wide ? undefined : true} key={searchTerm ? "search" : routeId(route)}>
          {searchTerm ? (
            <PageHeader
              className="page-header"
              title="Search results"
              description={`Work matching “${searchTerm}”.`}
              actions={
                <Button variant="secondary" onPress={() => setSearchTerm("")}>
                  Clear search
                </Button>
              }
            />
          ) : (
            !ownHeading && (
              <PageHeader className="page-header" title={viewLabel(route.view)} description={describesItself.has(route.view) ? undefined : viewDescription(route.view)} />
            )
          )}
          {statusQuery.isError && (
            <Alert title="Could not load statuses" tone="warning">
              {errorMessage(statusQuery.error)}{" "}
              <Button size="sm" variant="ghost" onPress={() => void statusQuery.refetch()}>
                Retry
              </Button>
            </Alert>
          )}
          <Suspense fallback={<ListSkeleton />}>
            {searchTerm ? (
              <SearchResults key={searchTerm} api={api} workspaceId={workspaceId} term={searchTerm} onOpen={open} onView={goTo} />
            ) : "project" in route ? (
              <ProjectPage id={route.project} />
            ) : (
              <PageBody view={route.view} capabilities={capabilities} onView={goTo} />
            )}
          </Suspense>
        </main>
      </AppShell>

      <WorkPalette
        trigger={<span hidden />}
        open={paletteOpen}
        onOpenChange={setPaletteOpen}
        capabilities={capabilities}
        onView={goTo}
        onSearch={setSearchTerm}
      />

      {creating && (
        <CreateWork
          defaults={creating}
          onClose={() => setCreating(null)}
          onCreated={(item, problems) => {
            const isProject = creating.typeKey === "project";
            setCreating(null);
            changed(item);
            if (problems.length > 0) notify(`${item.title} was created, with problems`, problems.join(" "));
            else notify(`${item.title} was created.`);
            if (isProject) go({ project: item.id });
            else open(item.id);
          }}
        />
      )}

      {reopening && <ReopenDialog item={reopening} onClose={() => setReopening(null)} />}

      {pending && (
        <ModalDialog
          role="alertdialog"
          title="Discard unsaved changes?"
          description="The open item has edits that are not saved."
          trigger={<span hidden />}
          open
          onOpenChange={(next) => {
            if (!next) setPending(null);
          }}
        >
          <div className="form-actions">
            <Button variant="secondary" autoFocus onPress={() => setPending(null)}>
              Keep editing
            </Button>
            <Button
              variant="danger"
              onPress={() => {
                pending.run();
                setPending(null);
              }}
            >
              Discard changes
            </Button>
          </div>
        </ModalDialog>
      )}

      {shortcutsOpen && (
        <ModalDialog title="Keyboard shortcuts" trigger={<span hidden />} open onOpenChange={setShortcutsOpen}>
          <dl className="shortcut-list">
            {(
              [
                [["Q"], "New work item"],
                [["⌘ / Ctrl", "K"], "Search and commands"],
                [["/"], "Search and commands"],
                [["Esc"], "Close the open item"],
                [["?"], "This list"],
              ] as const
            ).map(([keys, label]) => (
              <div key={keys.join("+")}>
                <dt>{label}</dt>
                <dd>
                  <KeyboardShortcut keys={[...keys]} />
                </dd>
              </div>
            ))}
          </dl>
        </ModalDialog>
      )}
    </WorkProvider>
  );
}

function SearchResults({
  api,
  workspaceId,
  term,
  onOpen,
  onView,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  term: string;
  onOpen: (id: string) => void;
  onView: (view: ViewId) => void;
}) {
  const query = useInfiniteQuery({
    queryKey: queryKeys.search(workspaceId, term),
    queryFn: ({ signal, pageParam }) => api.search(workspaceId, term, pageParam ?? undefined, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
  const results = query.data?.pages.flatMap((page) => page.items) ?? [];
  const total = query.data?.pages[0]?.total;

  if (query.isPending) return <ListSkeleton />;
  if (query.isError)
    return (
      <Alert title="Search failed" tone="danger">
        {errorMessage(query.error)}
      </Alert>
    );
  if (results.length === 0)
    return <EmptyState icon="search" title="No matching work" description="Try a different search term." />;

  return (
    <section className="list-section" aria-label="Work search results">
      <p className="list-count" aria-live="polite">
        {total} {total === 1 ? "result" : "results"}
      </p>
      <ul className="search-results">
        {results.map((hit) => {
          const isWork = hit.family === "work_item";
          return (
            <li key={`${hit.family}:${hit.target.id}`}>
              <button type="button" onClick={() => (isWork ? onOpen(hit.target.id) : onView("knowledge"))}>
                <Icon name={isWork ? "square-check" : "file-text"} />
                <span>
                  <strong>{hit.title}</strong>
                  {hit.excerpt && <small>{hit.excerpt}</small>}
                  {!isWork && <small>{hit.family.replace(/_/g, " ")}</small>}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {query.hasNextPage && (
        <Button variant="secondary" onPress={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
          {query.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
    </section>
  );
}
