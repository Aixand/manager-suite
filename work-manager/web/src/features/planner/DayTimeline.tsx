import { useEffect, useRef, useState } from "react";
import type { WorkItem } from "../../api";
import { addDays, startOfDay, timeOfDay } from "../../shared/dates";
import { useWork } from "../work/work-context";
import { priorityColors } from "../work/WorkRow";

const HOUR = 3_600_000;
/** Height of one hour, in rem. */
const SCALE = 4;

interface Block {
  item: WorkItem;
  start: number;
  end: number;
  lane: number;
  lanes: number;
}

/** Places overlapping blocks side by side. Each run of overlapping blocks shares its lane count. */
function layOut(items: WorkItem[], dayStart: number): Block[] {
  const blocks = items
    .flatMap((item) => {
      const from = item.planning?.planned_start_at;
      if (!from) return [];
      const start = (new Date(from).getTime() - dayStart) / HOUR;
      const planned = item.planning?.planned_end_at;
      const end = planned
        ? (new Date(planned).getTime() - dayStart) / HOUR
        : start + (item.planning?.estimated_minutes ?? 30) / 60;
      return [{ item, start, end: Math.min(Math.max(end, start + 0.25), 24), lane: 0, lanes: 1 }];
    })
    .sort((a, b) => a.start - b.start);
  let run: Block[] = [];
  let runEnd = -1;
  for (const block of blocks) {
    // A block is drawn at least half an hour tall, so short ones count as that long here.
    const visibleEnd = Math.max(block.end, block.start + 0.5);
    if (block.start >= runEnd) run = [];
    const used = new Set(run.filter((other) => Math.max(other.end, other.start + 0.5) > block.start).map((other) => other.lane));
    while (used.has(block.lane)) block.lane += 1;
    run.push(block);
    const lanes = Math.max(...run.map((other) => other.lane + 1));
    for (const other of run) other.lanes = lanes;
    runEnd = Math.max(runEnd, visibleEnd);
  }
  return blocks;
}

/** Today's planned windows against the clock. */
export function DayTimeline({ items }: { items: WorkItem[] }) {
  const { open, openId, statusById } = useWork();
  const [now, setNow] = useState(() => Date.now());
  const scroller = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const day = startOfDay(new Date(now));
  const blocks = layOut(items, day.getTime());
  const nowHour = (now - day.getTime()) / HOUR;
  const first = Math.max(0, Math.floor(Math.min(8, ...blocks.map((block) => block.start))));
  const last = Math.min(24, Math.ceil(Math.max(18, ...blocks.map((block) => block.end))));
  const top = (hour: number) => `${(hour - first) * SCALE}rem`;
  const hours = Array.from({ length: last - first + 1 }, (_, index) => first + index);

  // Start at the current time when it is on the schedule.
  useEffect(() => {
    const line = scroller.current?.querySelector<HTMLElement>("[data-now]");
    if (line && scroller.current) scroller.current.scrollTop = line.offsetTop - 120;
  }, []);

  return (
    <aside className="timeline-panel" aria-label="Schedule">
      <header className="wm-section__header">
        <h2>Schedule</h2>
        <span className="wm-section__hint">{blocks.length === 0 ? "nothing planned" : `${blocks.length} planned`}</span>
      </header>
      <div className="timeline-scroll" ref={scroller}>
        <div className="day-timeline" style={{ height: `${(last - first) * SCALE + 1}rem` }}>
          {hours.map((hour) => (
            <div key={hour} className="day-timeline__hour" style={{ top: top(hour) }} aria-hidden="true">
              <span>
                {new Date(addDays(day, 0).getTime() + hour * HOUR).toLocaleTimeString(undefined, { hour: "numeric" })}
              </span>
            </div>
          ))}
          <div className="day-timeline__blocks">
            {blocks.map(({ item, start, end, lane, lanes }) => (
              <button
                key={item.id}
                type="button"
                className="day-timeline__block"
                data-selected={openId === item.id || undefined}
                data-finished={statusById.get(item.status_id)?.category === "completed" || undefined}
                style={{
                  top: top(start),
                  height: `${Math.max(end - start, 0.5) * SCALE - 0.25}rem`,
                  left: `${(lane / lanes) * 100}%`,
                  width: `calc(${100 / lanes}% - 0.25rem)`,
                  borderInlineStartColor: priorityColors[item.planning?.priority ?? "none"],
                }}
                onClick={() => open(item.id)}
              >
                <strong>{item.title}</strong>
                <span>
                  {timeOfDay(new Date(day.getTime() + start * HOUR))} – {timeOfDay(new Date(day.getTime() + end * HOUR))}
                </span>
              </button>
            ))}
          </div>
          {nowHour >= first && nowHour <= last && (
            <div className="day-timeline__now" style={{ top: top(nowHour) }} data-now aria-hidden="true" />
          )}
        </div>
      </div>
      {blocks.length === 0 && (
        <p className="muted small">Give an item a planned start in its Plan section to place it here.</p>
      )}
    </aside>
  );
}
