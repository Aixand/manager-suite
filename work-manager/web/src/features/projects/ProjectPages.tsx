import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import type { Status, WorkItem } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { Icon } from "../../bbb/components/Icon/Icon";
import { PageHeader } from "../../bbb/components/PageHeader/PageHeader";
import { SegmentedControl } from "../../bbb/components/SegmentedControl/SegmentedControl";
import { relativeDay } from "../../shared/dates";
import { InlineAdd } from "../work/InlineAdd";
import { usePreference } from "../../app/preferences";
import { ProgressRing } from "./ProgressRing";
import { projectShare, useProjects } from "./projects";
import { Section } from "../work/detail/Section";
import { WorkTreeView } from "./Structure";
import { ListSkeleton } from "../planner/TodayPage";
import { useWork } from "../work/work-context";
import { WorkRows } from "../work/WorkRow";

/** Every project as a card, then the whole hierarchy. */
export function ProjectsPage() {
  const { api, workspaceId, statuses, statusById, openProject, open, create, canWrite } = useWork();
  const query = useProjects(api, workspaceId, statusById);
  return (
    <div className="page-sections">
      <Section
        title="All projects"
        count={query.data?.projects.length}
        action={
          canWrite && (
            <Button size="sm" variant="secondary" onPress={() => create({ typeKey: "project" })}>
              New project
            </Button>
          )
        }
      >
        {query.isPending && <ListSkeleton />}
        {query.isError && (
          <Alert title="Could not load projects" tone="danger">
            {errorMessage(query.error)}
          </Alert>
        )}
        {query.data?.projects.length === 0 && (
          <EmptyState icon="folder" title="No projects yet" description="Create a project, or add work inside any item." />
        )}
        {query.data && query.data.projects.length > 0 && (
          <ul className="project-cards">
            {query.data.projects.map((project) => (
              <li key={project.item.id}>
                <a
                  href={`#project/${project.item.id}`}
                  onClick={(event) => {
                    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
                    event.preventDefault();
                    openProject(project.item.id);
                  }}
                >
                  <ProgressRing value={projectShare(project)} size={28} />
                  <span>
                    <strong>{project.item.title}</strong>
                    {project.item.description && <small>{project.item.description}</small>}
                    <small>
                      {project.total === 0
                        ? "No work yet"
                        : `${project.open} open of ${project.total}${project.partial ? " or more" : ""}`}
                      {project.item.planning?.due_at ? ` · due ${relativeDay(project.item.planning.due_at)}` : ""}
                    </small>
                  </span>
                </a>
              </li>
            ))}
          </ul>
        )}
        {query.data?.hasMore && <p className="muted small">Showing the first 100 projects.</p>}
      </Section>
      <Section title="Work tree">
        <WorkTreeView api={api} workspaceId={workspaceId} statuses={statuses} onOpen={open} />
      </Section>
    </div>
  );
}

/** One project: its work as a list grouped by state, or as a board with a column per status. */
export function ProjectPage({ id }: { id: string }) {
  const { api, workspaceId, statuses, statusById, open, openProject } = useWork();
  const [layout, setLayout] = usePreference("project-layout", ["list", "board"] as const, "list");
  const project = useQuery({
    queryKey: queryKeys.work(workspaceId, "project", id),
    queryFn: async ({ signal }) => {
      const [item, children] = await Promise.all([api.getWork(workspaceId, id, signal), api.listChildren(workspaceId, id, signal)]);
      return { item, children };
    },
  });

  if (project.isPending) return <ListSkeleton />;
  if (project.isError)
    return (
      <Alert title="Could not open this project" tone="danger">
        <p>{errorMessage(project.error)}</p>
        <Button size="sm" variant="secondary" onPress={() => void project.refetch()}>
          Try again
        </Button>
      </Alert>
    );

  const { item, children } = project.data;
  const category = (child: WorkItem) => statusById.get(child.status_id)?.category;
  const counted = children.filter((child) => category(child) !== "cancelled");
  const openCount = counted.filter((child) => category(child) !== "completed").length;

  return (
    <>
      <PageHeader
        className="page-header"
        eyebrow={counted.length === 0 ? "No work yet" : `${counted.length - openCount} of ${counted.length} done`}
        title={item.title}
        description={item.description || undefined}
        breadcrumbs={
          item.parent_id ? (
            <Button variant="ghost" size="sm" onPress={() => openProject(item.parent_id!)}>
              <Icon name="arrow-left" /> Parent project
            </Button>
          ) : undefined
        }
        actions={
          <>
            <Button variant="secondary" onPress={() => open(item.id)}>
              Details
            </Button>
            <SegmentedControl
              label="Layout"
              size="md"
              value={layout}
              onChange={(value) => setLayout(value as typeof layout)}
              options={[
                { value: "list", label: "List", icon: <Icon name="rows-2" /> },
                { value: "board", label: "Board", icon: <Icon name="columns-2" /> },
              ]}
            />
          </>
        }
      />
      {layout === "board" ? (
        <Board project={item} items={children} statuses={statuses} />
      ) : (
        <div className="page-sections">
          {(
            [
              ["active", "In progress"],
              ["pending", "To do"],
            ] as const
          ).map(([key, title]) => {
            const items = children.filter((child) => category(child) === key);
            if (key === "active" && items.length === 0) return null;
            return (
              <Section key={key} title={title} count={items.length || undefined}>
                {items.length > 0 && <WorkRows items={items} label={title} showParent={false} />}
                {key === "pending" && <InlineAdd defaults={{ parentId: item.id }} />}
              </Section>
            );
          })}
          {children.length > 0 && openCount < children.length && (
            <Section title="Finished" count={children.length - openCount} collapsible defaultOpen={false}>
              <WorkRows
                items={children.filter((child) => category(child) === "completed" || category(child) === "cancelled")}
                label="Finished"
                showParent={false}
              />
            </Section>
          )}
        </div>
      )}
    </>
  );
}

function Board({ project, items, statuses }: { project: WorkItem; items: WorkItem[]; statuses: Status[] }) {
  const used = new Set(items.map((item) => item.status_id));
  const order = ["pending", "active", "completed", "cancelled"];
  const columns = statuses
    // Inactive and cancelled statuses only take up space when something is in them.
    .filter((status) => used.has(status.id) || (status.active && status.category !== "cancelled"))
    .sort((a, b) => order.indexOf(a.category) - order.indexOf(b.category) || (a.position ?? 0) - (b.position ?? 0));
  const firstPending = columns.find((status) => status.category === "pending")?.id;
  return (
    <div className="board" role="group" aria-label="Board" tabIndex={0}>
      {columns.map((status) => {
        const column = items.filter((item) => item.status_id === status.id);
        return (
          <section key={status.id} className="board__column" aria-label={status.name}>
            <header className="wm-section__header">
              <h2>{status.name}</h2>
              <span className="wm-section__hint">{column.length}</span>
            </header>
            {column.length > 0 && <WorkRows items={column} label={status.name} showParent={false} showStatus={false} />}
            {status.id === firstPending && <InlineAdd defaults={{ parentId: project.id }} />}
            {column.length === 0 && status.id !== firstPending && <p className="muted small">Nothing here.</p>}
          </section>
        );
      })}
    </div>
  );
}
