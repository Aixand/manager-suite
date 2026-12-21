import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { Disposition, Priority, WorkItem } from "../../api";
import { errorMessage } from "../../api";
import { Avatar } from "../../bbb/components/Avatar/Avatar";
import { Button } from "../../bbb/components/Button/Button";
import { Checkbox } from "../../bbb/components/Checkbox/Checkbox";
import { DropdownMenu } from "../../bbb/components/DropdownMenu/DropdownMenu";
import type { MenuAction } from "../../bbb/components/DropdownMenu/DropdownMenu";
import { Icon } from "../../bbb/components/Icon/Icon";
import { TaskRow, TaskRowMeta } from "../../bbb/components/TaskRow/TaskRow";
import { daysFromToday, dueOn, relativeDay, timeOfDay } from "../../shared/dates";
import { dispositionLabels, minutesLabel } from "../../shared/format";
import { actionLabels, availableActions } from "./lifecycle-actions";
import type { LifecycleAction } from "./lifecycle-actions";
import { notify, notifyWithUndo } from "../../shared/toast";
import { useWork } from "./work-context";

export const priorityColors: Record<Priority, string> = {
  critical: "var(--bbb-color-priority-1)",
  high: "var(--bbb-color-priority-2)",
  normal: "var(--bbb-color-priority-3)",
  low: "var(--bbb-color-priority-4)",
  none: "var(--bbb-color-priority-4)",
};

/** Completing and reopening an item, with an undo that puts it back where it was. */
export function useCompletion() {
  const { api, statusById, changed, open, reopen } = useWork();
  const [busy, setBusy] = useState(false);

  async function setCompleted(item: WorkItem, completed: boolean) {
    if (busy) return;
    if (!completed) return reopen(item);
    setBusy(true);
    try {
      const done = await api.lifecycleAction(item, "complete");
      changed(done);
      notifyWithUndo(`Completed “${item.title}”`, () => {
        // Reopening defaults to the first status in the Backlog, so name the earlier place.
        const target = {
          target_status_id: item.status_id,
          ...(item.disposition === "deferred" ? {} : { disposition: item.disposition }),
        };
        api
          .reopenItem(done, "Completed by mistake and undone.", target)
          .then(changed, (failure: unknown) => notify("Could not undo", errorMessage(failure)));
      });
    } catch (failure) {
      notify("Could not complete this item", errorMessage(failure));
      open(item.id);
    } finally {
      setBusy(false);
    }
  }

  const isCompleted = (item: WorkItem) => statusById.get(item.status_id)?.category === "completed";
  return { busy, setCompleted, isCompleted };
}

/** Owners and assignees for the rows on screen, read in one request. */
export function useResponsibilities(items: WorkItem[]) {
  const { api, workspaceId } = useWork();
  const ids = items.map((item) => item.id).sort();
  return useQuery({
    queryKey: queryKeys.work(workspaceId, "responsibilities", ids),
    queryFn: ({ signal }) => api.responsibilities(workspaceId, ids, signal),
    enabled: ids.length > 0,
    staleTime: 20_000,
  }).data;
}

export interface WorkRowProps {
  item: WorkItem;
  people?: string[];
  /** Leave out when every row shares the same parent. */
  showParent?: boolean;
  /** Leave out when rows are already grouped by status. */
  showStatus?: boolean;
  /** Leave out when rows are already grouped by day. */
  showDay?: boolean;
  /** A position shown before the checkbox, such as 1 to 3 in Focus. */
  rank?: number;
  /** Replaces the completion checkbox with a selection checkbox. */
  selection?: { selected: boolean; onChange: (selected: boolean) => void };
}

export function WorkRow({ item, people = [], showParent = true, showStatus = true, showDay = true, rank, selection }: WorkRowProps) {
  const { statusById, actorById, projectTitles, openId, open, canWrite } = useWork();
  const { busy, setCompleted, isCompleted } = useCompletion();
  const status = statusById.get(item.status_id);
  const planning = item.planning;
  const finished = status?.category === "completed" || status?.category === "cancelled";
  const parent = showParent && item.parent_id ? projectTitles.get(item.parent_id) : undefined;
  const names = people.map((id) => actorById.get(id)?.name).filter((name) => name !== undefined);

  const meta = [
    showStatus && status && status.category !== "pending" && status.category !== "completed" && (
      <TaskRowMeta key="status" tone={status.category === "active" ? "accent" : "neutral"} dot>
        {status.name}
      </TaskRowMeta>
    ),
    planning?.due_at && <DueMeta key="due" dueAt={planning.due_at} finished={finished} showDay={showDay} />,
    planning?.estimated_minutes ? (
      <TaskRowMeta key="estimate" icon="clock">
        {minutesLabel(planning.estimated_minutes)}
      </TaskRowMeta>
    ) : null,
    item.progress && !finished && (
      <TaskRowMeta key="progress" icon="list-checks">
        {item.progress.percent}%
      </TaskRowMeta>
    ),
  ].filter(Boolean);

  const row = (
    <TaskRow
      title={item.title}
      rank={rank}
      description={item.description || undefined}
      completed={isCompleted(item)}
      // Cancelled work is reopened from its menu, where the choice is spelled out.
      onCompletedChange={
        selection || !canWrite || status?.category === "cancelled"
          ? undefined
          : (completed) => void setCompleted(item, completed)
      }
      disabled={busy}
      color={priorityColors[planning?.priority ?? "none"]}
      onOpen={() => open(item.id)}
      selected={openId === item.id}
      meta={meta.length > 0 ? meta : undefined}
      trailing={
        parent || names.length > 0 ? (
          <>
            {parent && <TaskRowMeta>{parent}</TaskRowMeta>}
            {names.slice(0, 3).map((name) => (
              <Avatar key={name} name={name} size="sm" tone="support" />
            ))}
            {names.length > 3 && <TaskRowMeta>+{names.length - 3}</TaskRowMeta>}
          </>
        ) : undefined
      }
      actions={canWrite && !selection ? <WorkMenu item={item} /> : undefined}
    />
  );
  if (!selection) return row;
  return (
    <div className="selectable-row">
      <Checkbox label={`Select ${item.title}`} hideLabel isSelected={selection.selected} onChange={selection.onChange} />
      {row}
    </div>
  );
}

function DueMeta({ dueAt, finished, showDay }: { dueAt: string; finished: boolean; showDay: boolean }) {
  const overdue = !finished && new Date(dueAt).getTime() < Date.now();
  const today = daysFromToday(dueAt) === 0;
  return (
    <TaskRowMeta icon="calendar" tone={overdue ? "danger" : today && !finished ? "success" : "neutral"}>
      <time dateTime={dueAt}>
        {overdue && <span className="visually-hidden">Overdue, </span>}
        {showDay ? `${relativeDay(dueAt)}${today ? `, ${timeOfDay(dueAt)}` : ""}` : timeOfDay(dueAt)}
      </time>
    </TaskRowMeta>
  );
}

const queues = ["inbox", "backlog", "selected"] as const;

/** Quick changes for one item: lifecycle, queue, and due today. */
export function WorkMenu({ item }: { item: WorkItem }) {
  const { api, statusById, changed, open, reopen } = useWork();
  const actions = availableActions(statusById.get(item.status_id));
  const finished = actions.includes("reopen");

  const items: MenuAction[] = [
    { id: "open", label: "Open" },
    ...actions.filter((action) => action !== "cancel").map((action) => ({ id: `do:${action}`, label: actionLabels[action] })),
    ...(finished
      ? []
      : [
          ...(item.planning?.due_at && daysFromToday(item.planning.due_at) === 0 ? [] : [{ id: "today", label: "Due today" }]),
          ...queues
            .filter((queue) => queue !== item.disposition)
            .map((queue) => ({ id: `queue:${queue}`, label: `Move to ${dispositionLabels[queue]}` })),
        ]),
    ...(actions.includes("cancel") ? [{ id: "do:cancel", label: "Cancel item", danger: true }] : []),
  ];

  async function run(id: string) {
    if (id === "open") return open(item.id);
    if (id === "do:reopen") return reopen(item);
    try {
      let updated: WorkItem;
      let message: string;
      if (id === "today") {
        updated = await api.updatePlanning(item, { due_at: dueOn(new Date()) });
        message = "Due today.";
      } else if (id.startsWith("queue:")) {
        const queue = id.slice(6) as Exclude<Disposition, "deferred">;
        updated =
          item.disposition === "deferred" ? await api.resumeDeferred(item, queue) : await api.setDisposition(item, queue);
        message = `Moved to ${dispositionLabels[queue]}.`;
      } else {
        const action = id.slice(3) as Exclude<LifecycleAction, "reopen">;
        updated = await api.lifecycleAction(item, action);
        message = `${actionLabels[action]}: done.`;
      }
      changed(updated);
      notify(item.title, message);
    } catch (failure) {
      notify("Could not complete that change", errorMessage(failure));
    }
  }

  return (
    <DropdownMenu
      label={`Actions for ${item.title}`}
      trigger={
        <Button variant="ghost" size="sm" iconOnly aria-label={`Actions for ${item.title}`}>
          <Icon name="ellipsis" />
        </Button>
      }
      items={items}
      onAction={(id) => void run(id)}
    />
  );
}

/** Rows with their owners and assignees. */
export function WorkRows({
  items,
  label,
  ranked = false,
  selection,
  ...row
}: {
  items: WorkItem[];
  label: string;
  ranked?: boolean;
  selection?: { selected: ReadonlySet<string>; onChange: (id: string, selected: boolean) => void };
} & Pick<WorkRowProps, "showParent" | "showStatus" | "showDay">) {
  const people = useResponsibilities(items);
  return (
    <ul className="work-rows" aria-label={label}>
      {items.map((item, index) => (
        <li key={item.id}>
          <WorkRow
            {...row}
            item={item}
            people={people?.get(item.id)}
            rank={ranked ? index + 1 : undefined}
            selection={
              selection && {
                selected: selection.selected.has(item.id),
                onChange: (selected) => selection.onChange(item.id, selected),
              }
            }
          />
        </li>
      ))}
    </ul>
  );
}
