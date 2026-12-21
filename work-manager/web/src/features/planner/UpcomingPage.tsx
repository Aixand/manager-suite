import { queryKeys } from "../../shared/cache";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import type { WorkItem } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { Icon } from "../../bbb/components/Icon/Icon";
import { PageHeader } from "../../bbb/components/PageHeader/PageHeader";
import { addDays, dayKey, dueOn, endOfDay, relativeDay, startOfDay } from "../../shared/dates";
import { InlineAdd } from "../work/InlineAdd";
import { Section } from "../work/detail/Section";
import { LateWork, ListSkeleton } from "./TodayPage";
import type { ViewId } from "../../app/views";
import { useWork } from "../work/work-context";
import { WorkRows } from "../work/WorkRow";

/** The most rows the server returns at once with its default settings. */
const PAGE = 100;

function mondayOf(date: Date): Date {
  return addDays(startOfDay(date), -((date.getDay() + 6) % 7));
}

/** A week at a time: a strip of days, then each day's work. */
export function UpcomingPage({ onView }: { onView: (view: ViewId) => void }) {
  const { api, workspaceId, changed, canWrite } = useWork();
  const [week, setWeek] = useState(0);
  const sections = useRef(new Map<string, HTMLElement>());
  const today = startOfDay();
  const start = addDays(mondayOf(today), week * 7);
  const days = Array.from({ length: 7 }, (_, index) => addDays(start, index));
  // The current week also shows the week after it, so the page never ends at the weekend.
  const span = week === 0 ? 14 : 7;
  const from = week === 0 ? today : start;
  const to = endOfDay(addDays(start, span - 1));

  const query = useQuery({
    queryKey: queryKeys.work(workspaceId, "agenda", dayKey(from), dayKey(to)),
    queryFn: ({ signal }) =>
      api.listWork(
        workspaceId,
        "all",
        { due_from: from.toISOString(), due_to: to.toISOString(), include_terminal: false, sort: "due_at", direction: "asc", limit: PAGE },
        signal,
      ),
    placeholderData: keepPreviousData,
  });
  const late = useQuery({
    queryKey: queryKeys.work(workspaceId, "agenda", "late", dayKey(today)),
    queryFn: ({ signal }) =>
      api.listWork(
        workspaceId,
        "all",
        { due_to: new Date(today.getTime() - 1).toISOString(), include_terminal: false, sort: "due_at", direction: "asc", limit: 100 },
        signal,
      ),
    enabled: week === 0,
  });

  const byDay = new Map<string, WorkItem[]>();
  for (const item of query.data?.items ?? []) {
    if (!item.planning?.due_at) continue;
    const key = dayKey(item.planning.due_at);
    byDay.set(key, [...(byDay.get(key) ?? []), item]);
  }
  const agenda = Array.from({ length: span }, (_, index) => addDays(start, index)).filter((day) => day >= today);
  const total = query.data?.total;

  return (
    <>
      <PageHeader
        className="page-header"
        eyebrow={total === undefined ? "Loading…" : `${total} ${total === 1 ? "item" : "items"} due ${week === 0 ? "in the next two weeks" : "this week"}`}
        title="Upcoming"
        actions={
          <div className="week-controls" role="group" aria-label="Week">
            <span>{start.toLocaleDateString(undefined, { month: "long", year: "numeric" })}</span>
            <Button variant="secondary" size="sm" iconOnly aria-label="Previous week" disabled={week === 0} onPress={() => setWeek(week - 1)}>
              <Icon name="chevron-left" />
            </Button>
            <Button variant="secondary" size="sm" disabled={week === 0} onPress={() => setWeek(0)}>
              This week
            </Button>
            <Button variant="secondary" size="sm" iconOnly aria-label="Next week" onPress={() => setWeek(week + 1)}>
              <Icon name="chevron-right" />
            </Button>
          </div>
        }
      />
      <div className="week-strip" role="group" aria-label="Days">
        {days.map((day) => {
          const key = dayKey(day);
          const count = byDay.get(key)?.length ?? 0;
          return (
            <button
              key={key}
              type="button"
              disabled={day < today}
              data-today={key === dayKey(today) || undefined}
              aria-label={`${day.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })}, ${count} due`}
              onClick={() => sections.current.get(key)?.scrollIntoView({ block: "start" })}
            >
              <span>{day.toLocaleDateString(undefined, { weekday: "short" })}</span>
              <strong>{day.getDate()}</strong>
              <span className="week-strip__dots" aria-hidden="true">
                {Array.from({ length: Math.min(count, 3) }, (_, index) => (
                  <i key={index} />
                ))}
              </span>
            </button>
          );
        })}
      </div>
      {query.isPending && <ListSkeleton />}
      {(query.isError || late.isError) && (
        <Alert title="Could not load upcoming work" tone="danger">
          <p>{errorMessage(query.error ?? late.error)}</p>
          <Button
            size="sm"
            variant="secondary"
            onPress={() => {
              void query.refetch();
              if (week === 0) void late.refetch();
            }}
          >
            Try again
          </Button>
        </Alert>
      )}
      {query.data && (
        <div className="page-sections" aria-busy={query.isPlaceholderData || undefined}>
          {week === 0 && late.data && late.data.items.length > 0 && (
            <LateWork items={late.data.items} total={late.data.total} canWrite={canWrite} onChanged={changed} onView={onView} />
          )}
          {query.data.has_more && (
            <p className="muted small">Only the first {PAGE} items are shown. Open Due soon or All work to see the rest.</p>
          )}
          {agenda.map((day) => {
            const key = dayKey(day);
            const items = byDay.get(key) ?? [];
            const name = day.toLocaleDateString(undefined, { month: "short", day: "numeric" });
            const weekday = day.toLocaleDateString(undefined, { weekday: "long" });
            const relative = relativeDay(day);
            return (
              <div
                key={key}
                className="agenda-day"
                ref={(element) => {
                  if (element) sections.current.set(key, element);
                  else sections.current.delete(key);
                }}
              >
                <Section
                  title={name}
                  hint={relative === weekday || relative === name ? weekday : `${relative} · ${weekday}`}
                  count={items.length || undefined}
                >
                  {items.length > 0 && <WorkRows items={items} label={`Due ${name}`} showDay={false} />}
                  <InlineAdd defaults={{ dueAt: dueOn(day) }} />
                </Section>
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}
