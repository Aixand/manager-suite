import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { WorkItem } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { Icon } from "../../bbb/components/Icon/Icon";
import { PageHeader } from "../../bbb/components/PageHeader/PageHeader";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { dayKey, dueOn, endOfDay, startOfDay } from "../../shared/dates";
import { DayTimeline } from "./DayTimeline";
import { minutesLabel } from "../../shared/format";
import { InlineAdd } from "../work/InlineAdd";
import { Section } from "../work/detail/Section";
import { notify, notifyWithUndo } from "../../shared/toast";
import { canOpenView, listViews } from "../../app/views";
import type { ListViewId, ViewId } from "../../app/views";
import { useWork } from "../work/work-context";
import { WorkRows } from "../work/WorkRow";

const FOCUS_SIZE = 3;
const PAGE = 100;
const rank = { critical: 0, high: 1, normal: 2, low: 3, none: 4 } as const;

/** Most urgent first, then by the time it is planned or due. */
function byFocus(a: WorkItem, b: WorkItem) {
  const when = (item: WorkItem) => item.planning?.planned_start_at ?? item.planning?.due_at ?? "9";
  return rank[a.planning?.priority ?? "none"] - rank[b.planning?.priority ?? "none"] || when(a).localeCompare(when(b));
}

/** Today as a plan for the day: what is late, what matters most, the schedule, and what waits for review. */
export function TodayPage({
  capabilities,
  onView,
}: {
  capabilities: ReadonlySet<string> | undefined;
  onView: (view: ViewId) => void;
}) {
  const { api, workspaceId, changed, canWrite } = useWork();
  const today = dayKey(new Date());
  const query = useQuery({
    queryKey: queryKeys.work(workspaceId, "today", today),
    queryFn: async ({ signal }) => {
      const from = startOfDay().toISOString();
      const to = endOfDay().toISOString();
      const list = (filter: Parameters<typeof api.listWork>[2]) =>
        api.listWork(workspaceId, "all", { limit: PAGE, ...filter }, signal);
      const [late, due, planned, done] = await Promise.all([
        list({ due_to: new Date(startOfDay().getTime() - 1).toISOString(), include_terminal: false, sort: "due_at", direction: "asc" }),
        list({ due_from: from, due_to: to, include_terminal: false }),
        list({ planned_start_from: from, planned_start_to: to, include_terminal: false }),
        list({ completed_from: from, completed_to: to, lifecycle_category: "completed", sort: "updated_at", direction: "desc" }),
      ]);
      const lateIds = new Set(late.items.map((item) => item.id));
      const items = new Map([...due.items, ...planned.items].map((item) => [item.id, item]));
      return {
        late,
        done,
        planned: planned.items,
        items: [...items.values()].filter((item) => !lateIds.has(item.id)).sort(byFocus),
        hasMore: due.has_more || planned.has_more,
      };
    },
  });

  const items = query.data?.items ?? [];
  const focus = items.slice(0, FOCUS_SIZE);
  const rest = items.slice(FOCUS_SIZE);
  const estimates = items.map((item) => item.planning?.estimated_minutes ?? 0);
  const minutes = estimates.reduce((sum, value) => sum + value, 0);
  const withoutEstimate = estimates.filter((value) => value === 0).length;
  const done = query.data?.done.total ?? 0;
  const total = done + items.length;
  const shown = new Set([...items, ...(query.data?.late.items ?? [])].map((item) => item.id));

  return (
    <>
      <PageHeader
        className="page-header"
        eyebrow={new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })}
        title="Today"
      />
      {query.isPending && <ListSkeleton />}
      {query.isError && (
        <Alert title="Could not load today’s work" tone="danger">
          <p>{errorMessage(query.error)}</p>
          <Button size="sm" variant="secondary" onPress={() => void query.refetch()}>
            Try again
          </Button>
        </Alert>
      )}
      {query.data && (
        <>
          <div className="day-strip">
            <div
              className="day-strip__bar"
              role="progressbar"
              aria-label="Done today"
              aria-valuemin={0}
              aria-valuemax={Math.max(total, 1)}
              aria-valuenow={done}
            >
              <span style={{ width: `${total ? (done / total) * 100 : 0}%` }} />
            </div>
            <span>
              <strong>
                {done} of {total}
              </strong>{" "}
              done
            </span>
            <span className="muted">
              {minutes > 0 ? `${minutesLabel(minutes)} estimated` : "No estimates yet"}
              {minutes > 0 && withoutEstimate > 0 ? `, ${withoutEstimate} without one` : ""}
            </span>
          </div>
          <div className="day-columns">
            <div className="page-sections">
              {query.data.late.items.length > 0 && (
                <LateWork items={query.data.late.items} total={query.data.late.total} canWrite={canWrite} onChanged={changed} onView={onView} />
              )}
              <Section title="Focus" hint={focus.length > 0 ? "what matters most today" : undefined}>
                {focus.length > 0 ? (
                  <WorkRows items={focus} label="Focus" ranked />
                ) : (
                  <EmptyState
                    icon="sparkles"
                    title="Nothing due today"
                    description="Pull something forward from Upcoming, or enjoy the calm."
                  />
                )}
              </Section>
              <Section title="Also today" count={rest.length || undefined}>
                {rest.length > 0 && <WorkRows items={rest} label="Also today" />}
                <InlineAdd defaults={{ dueAt: dueOn(new Date()) }} />
                {query.data.hasMore && (
                  <p className="muted small">Only the first {PAGE} items are shown. Find the rest in Due soon.</p>
                )}
              </Section>
              <ViewSection view="this-week" title="Planned this week" onView={onView} exclude={shown} />
              <ViewSection view="review" title="Ready to review" onView={onView} />
              {canOpenView("outcome-verify", capabilities) && (
                <ViewSection view="outcome-verify" title="Needs verification" onView={onView} />
              )}
              {query.data.done.items.length > 0 && (
                <Section title="Completed today" count={done} collapsible defaultOpen={false}>
                  <WorkRows items={query.data.done.items} label="Completed today" />
                </Section>
              )}
            </div>
            <DayTimeline items={query.data.planned} />
          </div>
        </>
      )}
    </>
  );
}

export function ListSkeleton() {
  return (
    <div className="skeleton-stack" aria-busy="true">
      <Skeleton variant="title" />
      <Skeleton variant="line" />
      <Skeleton variant="line" short />
    </div>
  );
}

/** The day `dueAt` falls on becomes today; the time of day stays. */
function sameTimeToday(dueAt: string): string {
  const from = new Date(dueAt);
  const to = startOfDay();
  to.setHours(from.getHours(), from.getMinutes());
  return to.toISOString();
}

export function LateWork({
  items,
  total,
  canWrite,
  onChanged,
  onView,
}: {
  items: WorkItem[];
  total: number;
  canWrite: boolean;
  onChanged: () => void;
  onView: (view: ViewId) => void;
}) {
  const { api } = useWork();
  const [busy, setBusy] = useState(false);
  const [first] = items;

  /** Sets new due dates one item at a time, so one conflict does not stop the others. */
  async function reschedule(changes: { item: WorkItem; dueAt: string }[]) {
    const moved: { item: WorkItem; dueAt: string }[] = [];
    let failure: unknown;
    for (const { item, dueAt } of changes) {
      try {
        const updated = await api.updatePlanning(item, { due_at: dueAt });
        moved.push({ item: updated, dueAt: item.planning?.due_at ?? dueAt });
      } catch (error) {
        failure = error;
      }
    }
    onChanged();
    return { moved, failure };
  }

  async function moveToToday() {
    setBusy(true);
    const { moved, failure } = await reschedule(
      items.flatMap((item) => (item.planning?.due_at ? [{ item, dueAt: sameTimeToday(item.planning.due_at) }] : [])),
    );
    setBusy(false);
    if (failure) notify(`${items.length - moved.length} could not be moved`, errorMessage(failure));
    if (moved.length === 0) return;
    notifyWithUndo(moved.length === 1 ? "1 item is now due today." : `${moved.length} items are now due today.`, () =>
      void reschedule(moved).then((undone) => {
        if (undone.failure) notify("Some due dates were not restored", errorMessage(undone.failure));
      }),
    );
  }

  return (
    <div className="late-work">
      <p>
        <strong>{first?.title}</strong>{" "}
        {total > 1 ? `and ${total - 1} more ${total === 2 ? "is" : "are"} overdue` : "is overdue"}
      </p>
      <Button size="sm" variant="ghost" onPress={() => onView("overdue")}>
        Show
      </Button>
      {canWrite && (
        <Button size="sm" variant="ghost" disabled={busy} onPress={() => void moveToToday()}>
          {busy ? "Moving…" : items.length < total ? `Move ${items.length} to today` : "Move to today"}
          <Icon name="arrow-right" />
        </Button>
      )}
    </div>
  );
}

const PREVIEW = 5;

/** The first few items of a list page, with a link to all of it. Left out when there is nothing to add. */
export function ViewSection({
  view,
  title,
  onView,
  exclude,
}: {
  view: ListViewId;
  title: string;
  onView: (view: ViewId) => void;
  /** Items the page already shows. */
  exclude?: ReadonlySet<string>;
}) {
  const { api, workspaceId } = useWork();
  const query = useQuery({
    queryKey: queryKeys.work(workspaceId, "preview", view),
    queryFn: ({ signal }) => listViews[view].load(api, workspaceId, { offset: 0, limit: 25 }, signal),
    staleTime: 20_000,
  });
  if (query.isError)
    return (
      <Alert title={`Could not load “${title}”`} tone="warning">
        {errorMessage(query.error)}
      </Alert>
    );
  const items = (query.data?.items ?? []).filter((item) => !exclude?.has(item.id));
  if (!query.data || items.length === 0) return null;
  return (
    <Section
      title={title}
      count={exclude ? undefined : query.data.total}
      action={
        (items.length > PREVIEW || query.data.has_more) && (
          <Button size="sm" variant="ghost" onPress={() => onView(view)}>
            See all
          </Button>
        )
      }
    >
      <WorkRows items={items.slice(0, PREVIEW)} label={title} />
    </Section>
  );
}
