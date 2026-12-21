import { lazy } from "react";
import { TodayPage } from "../features/planner/TodayPage";
import { UpcomingPage } from "../features/planner/UpcomingPage";
import { isListView } from "./views";
import type { ViewId } from "./views";
import { useWork } from "../features/work/work-context";
import { WorkTable } from "../features/work/WorkTable";

// Less-used areas load on first visit, so the main lists and item panel stay small.
const ProjectsPage = lazy(() => import("../features/projects/ProjectPages").then((m) => ({ default: m.ProjectsPage })));
const CollectionsView = lazy(() => import("../features/projects/Structure").then((m) => ({ default: m.CollectionsView })));
const WorkloadView = lazy(() => import("../features/assignments/Workload").then((m) => ({ default: m.WorkloadView })));
const ActorsView = lazy(() => import("../features/assignments/Actors").then((m) => ({ default: m.ActorsView })));
const SavedViewsView = lazy(() => import("../features/views/SavedViews").then((m) => ({ default: m.SavedViewsView })));
const LabelsView = lazy(() => import("../features/labels/Labels").then((m) => ({ default: m.LabelsView })));
const RecurrencesView = lazy(() => import("../features/recurrences/Recurrences").then((m) => ({ default: m.RecurrencesView })));
const KnowledgeView = lazy(() => import("../features/knowledge/Knowledge").then((m) => ({ default: m.KnowledgeView })));
const EventsView = lazy(() => import("../features/events/Events").then((m) => ({ default: m.EventsView })));
const HistoryView = lazy(() => import("../features/history/History").then((m) => ({ default: m.HistoryView })));
const LifecycleView = lazy(() => import("../features/lifecycle/Lifecycle").then((m) => ({ default: m.LifecycleView })));
const ReportsView = lazy(() => import("../features/reports/Reports").then((m) => ({ default: m.ReportsView })));
const PortabilityView = lazy(() => import("../features/portability/Portability").then((m) => ({ default: m.PortabilityView })));

/** The content of one page. Today and Upcoming bring their own headings; the shell adds the rest. */
export function PageBody({
  view,
  capabilities,
  onView,
}: {
  view: ViewId;
  capabilities: ReadonlySet<string> | undefined;
  onView: (view: ViewId) => void;
}) {
  const { api, workspaceId, statuses, open } = useWork();
  if (isListView(view)) return <WorkTable key={view} view={view} />;
  switch (view) {
    case "today":
      return <TodayPage capabilities={capabilities} onView={onView} />;
    case "upcoming":
      return <UpcomingPage onView={onView} />;
    case "projects":
      return <ProjectsPage />;
    case "collections":
      return <CollectionsView api={api} workspaceId={workspaceId} onOpen={open} />;
    case "knowledge":
      return <KnowledgeView api={api} workspaceId={workspaceId} />;
    case "saved-views":
      return <SavedViewsView api={api} workspaceId={workspaceId} statuses={statuses} onOpen={open} />;
    case "lifecycle":
      return <LifecycleView api={api} workspaceId={workspaceId} />;
    case "labels":
      return <LabelsView api={api} workspaceId={workspaceId} onOpen={open} />;
    case "recurrences":
      return <RecurrencesView api={api} workspaceId={workspaceId} />;
    case "actors":
      return <ActorsView api={api} workspaceId={workspaceId} />;
    case "workload":
      return <WorkloadView api={api} workspaceId={workspaceId} />;
    case "reports":
      return <ReportsView api={api} workspaceId={workspaceId} />;
    case "events":
      return <EventsView api={api} workspaceId={workspaceId} />;
    case "history":
      return <HistoryView api={api} workspaceId={workspaceId} />;
    case "portability":
      return <PortabilityView api={api} workspaceId={workspaceId} />;
  }
}
