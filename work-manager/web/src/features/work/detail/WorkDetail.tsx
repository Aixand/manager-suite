import { queryKeys } from "../../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type { Disposition, Priority, WorkItem, WorkItemPatch } from "../../../api";
import { errorMessage, isVersionConflict } from "../../../api";
import { Alert } from "../../../bbb/components/Alert/Alert";
import { Button } from "../../../bbb/components/Button/Button";
import { Checkbox } from "../../../bbb/components/Checkbox/Checkbox";
import { DropdownMenu } from "../../../bbb/components/DropdownMenu/DropdownMenu";
import { Icon } from "../../../bbb/components/Icon/Icon";
import type { IconName } from "../../../bbb/components/Icon/Icon";
import { Select } from "../../../bbb/components/Select/Select";
import { Skeleton } from "../../../bbb/components/Skeleton/Skeleton";
import { Textarea } from "../../../bbb/components/Textarea/Textarea";
import { TextField } from "../../../bbb/components/TextField/TextField";
import { relativeDay, timeOfDay } from "../../../shared/dates";
import {
  dispositionLabels,
  formatDateTime,
  fromLocalInput,
  minutesInput,
  minutesLabel,
  parseMinutes,
  priorityLabels,
  statusLabel,
  toLocalInput,
} from "../../../shared/format";
import type { DetailTabContext } from "./DetailPanels";
import { ItemLabels } from "../../labels/ItemLabels";
import {
  ActivityTab,
  DependenciesTab,
  PeopleTab,
  QueueTab,
  StructureTab,
} from "./DetailPanels";
import {
  LifecycleControls,
  OutcomeTab,
  ProgressLog,
} from "./ItemSections";
import { notify } from "../../../shared/toast";
import { useWork } from "../work-context";
import { priorityColors, useCompletion, WorkMenu } from "../WorkRow";

const priorities: Priority[] = ["none", "low", "normal", "high", "critical"];

/** The open item, beside the page it was opened from. */
export function WorkDetail({
  itemId,
  onClose,
  onUnsaved,
}: {
  itemId: string;
  onClose: () => void;
  /** Reports whether the panel holds edits that would be lost by closing it. */
  onUnsaved: (unsaved: boolean) => void;
}) {
  const { api, workspaceId, statuses, projectTitles, open, openProject, changed } = useWork();
  const queryClient = useQueryClient();
  const detail = useQuery({
    queryKey: queryKeys.item(workspaceId, itemId),
    queryFn: ({ signal }) => api.getWork(workspaceId, itemId, signal),
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const panel = useRef<HTMLDivElement>(null);

  // Move focus into the panel, and back to where it was when the panel closes.
  useEffect(() => {
    const previous = document.activeElement;
    panel.current?.focus({ preventScroll: true });
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, []);

  const unsavedForms = useRef(new Set<string>());
  const reportUnsaved = useCallback(
    (form: string, unsaved: boolean) => {
      if (unsaved) unsavedForms.current.add(form);
      else unsavedForms.current.delete(form);
      onUnsaved(unsavedForms.current.size > 0);
    },
    // The parent passes a new function each render; it only writes to a ref, so the first one stays valid.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  /** Runs one change against the latest item and refreshes everything that shows it. */
  async function commit(
    item: WorkItem,
    change: (current: WorkItem) => Promise<WorkItem>,
    message: string,
  ): Promise<WorkItem | null> {
    if (busy) return null;
    setBusy(true);
    try {
      const updated = await change(item);
      setConflict(false);
      queryClient.setQueryData(queryKeys.item(workspaceId, itemId), updated);
      // The panel already has the new copy; passing it on updates the rows.
      changed(updated);
      notify(message);
      return updated;
    } catch (failure) {
      if (isVersionConflict(failure)) {
        setConflict(true);
      } else {
        notify("Could not save", errorMessage(failure));
      }
      return null;
    } finally {
      setBusy(false);
    }
  }

  const item = detail.data;
  const parentTitle = item?.parent_id ? projectTitles.get(item.parent_id) : undefined;

  return (
    <div className="item-panel" ref={panel} tabIndex={-1}>
      <header className="item-panel__bar">
        {item?.parent_id ? (
          <Button variant="ghost" size="sm" onPress={() => openProject(item.parent_id!)}>
            <Icon name="folder" /> {parentTitle ?? "Parent project"}
          </Button>
        ) : (
          <span className="muted small">{item ? "Top level" : ""}</span>
        )}
        <div className="button-row">
          {item && <WorkMenu item={item} />}
          <Button variant="ghost" size="sm" iconOnly aria-label="Close item" onPress={onClose}>
            <Icon name="x" />
          </Button>
        </div>
      </header>
      <div className="item-panel__body">
        {!item && detail.isError && (
          <Alert title="Could not open this item" tone="danger">
            <p>{errorMessage(detail.error)}</p>
            <Button size="sm" variant="secondary" onPress={() => void detail.refetch()}>
              Try again
            </Button>
          </Alert>
        )}
        {!item && !detail.isError && (
          <div className="skeleton-stack" aria-busy="true">
            <Skeleton variant="title" />
            <Skeleton variant="line" />
            <Skeleton variant="line" short />
          </div>
        )}
        {item && (
          <WorkItemEditor
            context={{
              api,
              workspaceId,
              item,
              statuses,
              busy: busy || conflict,
              commit: (change, message) => commit(item, change, message),
              onOpenItem: open,
              reportUnsaved,
            }}
            conflict={conflict}
            reload={() => {
              setConflict(false);
              void detail.refetch();
            }}
          />
        )}
      </div>
    </div>
  );
}

const sections = ["Details", "Plan", "People", "Outcome", "Relations", "Activity"] as const;
type SectionName = (typeof sections)[number];

function WorkItemEditor({
  context,
  conflict,
  reload,
}: {
  context: DetailTabContext;
  conflict: boolean;
  reload: () => void;
}) {
  const { item, busy } = context;
  const { canWrite, statusById } = useWork();
  const completion = useCompletion();
  const [openSections, setOpenSections] = useState<ReadonlySet<SectionName>>(new Set(["Details"]));
  const toggle = (name: SectionName, open: boolean) =>
    setOpenSections((current) => {
      if (current.has(name) === open) return current;
      const next = new Set(current);
      if (open) next.add(name);
      else next.delete(name);
      return next;
    });

  const planning = item.planning;
  // Each form restarts only when the fields it edits change, so saving one keeps what is typed in another.
  const detailsKey = JSON.stringify([item.title, item.description, item.intent, item.expected_outcome]);
  const planningKey = JSON.stringify([
    planning?.priority,
    planning?.estimated_minutes,
    planning?.due_at,
    planning?.planned_start_at,
    planning?.planned_end_at,
  ]);
  const content: Record<SectionName, () => ReactNode> = {
    Details: () => <DetailsTab key={detailsKey} {...context} />,
    Plan: () => (
      <div className="tab-stack">
        <TabGroup title="Status">
          <StatusTab key={item.version} {...context} />
          <LifecycleControls key={`lifecycle-${item.version}`} {...context} />
        </TabGroup>
        <TabGroup title="Planning">
          <PlanningTab key={planningKey} {...context} />
        </TabGroup>
        <TabGroup title="Queue">
          <QueueTab key={item.version} {...context} />
        </TabGroup>
      </div>
    ),
    People: () => <PeopleTab key={item.version} {...context} />,
    Outcome: () => <OutcomeTab key={item.id} {...context} />,
    // Where the item sits (parent, children, collections) and what it waits on.
    Relations: () => (
      <div className="tab-stack">
        <TabGroup title="Structure">
          <StructureTab key={item.version} {...context} />
        </TabGroup>
        <TabGroup title="Dependencies">
          <DependenciesTab key={item.version} {...context} />
        </TabGroup>
      </div>
    ),
    Activity: () => <ActivityTab key={item.version} {...context} />,
  };

  return (
    <div className="editor">
      <div className="item-title">
        {canWrite && statusById.get(item.status_id)?.category !== "cancelled" && (
          <Checkbox
            label={`Complete ${item.title}`}
            hideLabel
            isSelected={completion.isCompleted(item)}
            onChange={(completed) => void completion.setCompleted(item, completed)}
            disabled={busy || completion.busy}
            color={priorityColors[planning?.priority ?? "none"]}
          />
        )}
        <h2>{item.title}</h2>
      </div>

      {conflict && (
        <Alert title="This item changed while you were editing" tone="warning">
          <p>Load the latest version to review your changes before saving again.</p>
          <Button size="sm" variant="secondary" onPress={reload}>
            Load latest version
          </Button>
        </Alert>
      )}

      <QuickFields context={context} onPlan={() => toggle("Plan", true)} />

      <div>
        {sections.map((name) => (
          <ItemSection key={name} title={name} open={openSections.has(name)} onToggle={(open) => toggle(name, open)}>
            {content[name]}
          </ItemSection>
        ))}
      </div>
      <p className="muted small">
        Version {item.version} · Updated {formatDateTime(item.updated_at)}
      </p>
    </div>
  );
}

/** Status, priority, queue and due date at a glance. Each opens a menu, or the Plan section for the full form. */
function QuickFields({ context, onPlan }: { context: DetailTabContext; onPlan: () => void }) {
  const { api, workspaceId, item, statuses, busy, commit } = context;
  const { canWrite } = useWork();
  const transitions = useQuery({
    queryKey: queryKeys.transitions(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.allowedTransitions(item, signal),
  });
  const planning = item.planning;
  const priority = planning?.priority ?? "none";
  const overdue =
    planning?.due_at !== undefined &&
    planning.due_at !== null &&
    !item.completed_at &&
    !item.cancelled_at &&
    new Date(planning.due_at).getTime() < Date.now();

  function changeStatus(id: string) {
    const target = transitions.data?.find((option) => option.destination.id === id);
    if (!target) return;
    if (target.reason_required) {
      onPlan();
      notify("This change needs a reason", "Choose the status in the Plan section to add one.");
      return;
    }
    void commit((current) => api.transition(current, target), `Status changed to ${target.destination.name}.`);
  }

  return (
    <div className="quick-fields">
      <QuickField
        name="status"
        value={statusLabel(statuses.find((entry) => entry.id === item.status_id))}
        icon="workflow"
        disabled={!canWrite || busy || !transitions.data?.length}
        items={(transitions.data ?? []).map((option) => ({
          id: option.destination.id,
          label: option.reopening_required ? `Reopen as ${option.destination.name}` : option.destination.name,
        }))}
        onAction={changeStatus}
      />
      <QuickField
        name="priority"
        value={priorityLabels[priority]}
        icon="flag"
        color={priority === "none" ? undefined : priorityColors[priority]}
        disabled={!canWrite || busy}
        items={priorities
          .filter((value) => value !== priority)
          .map((value) => ({ id: value, label: priorityLabels[value] }))}
        onAction={(value) =>
          void commit(
            (current) => api.updatePlanning(current, { priority: value as Priority }),
            `Priority: ${priorityLabels[value as Priority]}.`,
          )
        }
      />
      <QuickField
        name="queue"
        value={dispositionLabels[item.disposition]}
        icon="layers"
        disabled={!canWrite || busy}
        items={(["inbox", "backlog", "selected", "deferred"] as const)
          .filter((value) => value !== item.disposition)
          .map((value) => ({ id: value, label: dispositionLabels[value] }))}
        onAction={(id) => {
          const queue = id as Disposition;
          void commit(
            (current) =>
              queue === "deferred"
                ? api.defer(current, null)
                : current.disposition === "deferred"
                  ? api.resumeDeferred(current, queue)
                  : api.setDisposition(current, queue),
            `Moved to ${dispositionLabels[queue]}.`,
          );
        }}
      />
      <div className="quick-field" data-tone={overdue ? "danger" : undefined}>
        <span>Due</span>
        <Button variant="ghost" size="sm" onPress={onPlan}>
          <Icon name="calendar" />
          {planning?.due_at ? `${relativeDay(planning.due_at)}, ${timeOfDay(planning.due_at)}` : "No date"}
          {overdue && <span className="visually-hidden"> (overdue)</span>}
        </Button>
      </div>
    </div>
  );
}

function QuickField({
  name,
  value,
  icon,
  color,
  disabled,
  items,
  onAction,
}: {
  name: string;
  value: string;
  icon: IconName;
  color?: string;
  disabled: boolean;
  items: { id: string; label: string }[];
  onAction: (id: string) => void;
}) {
  return (
    <div className="quick-field">
      <span>{name.charAt(0).toUpperCase() + name.slice(1)}</span>
      <DropdownMenu
        label={`Change ${name}`}
        trigger={
          <Button variant="ghost" size="sm" aria-label={`Change ${name}: ${value}`} disabled={disabled}>
            <span className="quick-field__icon" style={{ color }}>
              <Icon name={icon} />
            </span>
            {value}
          </Button>
        }
        items={items}
        onAction={onAction}
      />
    </div>
  );
}

/** A section of the item. A closed section renders nothing, so its fields and requests wait until it is opened. */
function ItemSection({
  title,
  open,
  onToggle,
  children,
}: {
  title: string;
  open: boolean;
  onToggle: (open: boolean) => void;
  children: () => ReactNode;
}) {
  return (
    <details className="item-section" open={open} onToggle={(event) => onToggle(event.currentTarget.open)}>
      <summary>{title}</summary>
      {open && <div className="item-section-body">{children()}</div>}
    </details>
  );
}

/** A titled group inside a section. */
function TabGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="tab-section">
      <h3>{title}</h3>
      {children}
    </section>
  );
}

/** Tells the panel while a form holds edits that are not saved. */
function useUnsaved(form: string, unsaved: boolean, report: DetailTabContext["reportUnsaved"]) {
  useEffect(() => {
    report(form, unsaved);
    return () => report(form, false);
  }, [form, unsaved, report]);
}

function DetailsTab({ api, item, busy, commit, reportUnsaved }: DetailTabContext) {
  const [title, setTitle] = useState(item.title);
  const [description, setDescription] = useState(item.description ?? "");
  const [intent, setIntent] = useState(item.intent ?? "");
  const [expectedOutcome, setExpectedOutcome] = useState(
    item.expected_outcome ?? "",
  );

  const patch: WorkItemPatch = {};
  const cleanTitle = title.trim();
  if (cleanTitle && cleanTitle !== item.title) patch.title = cleanTitle;
  if (description !== (item.description ?? "")) patch.description = description;
  if (intent.trim() !== (item.intent ?? "")) patch.intent = intent.trim() || null;
  if (expectedOutcome.trim() !== (item.expected_outcome ?? ""))
    patch.expected_outcome = expectedOutcome.trim() || null;
  const changed = Object.keys(patch).length > 0;
  useUnsaved("details", changed || title !== item.title, reportUnsaved);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!changed || !cleanTitle) return;
    const saved = await commit(
      (current) => api.updateWork(current, patch),
      "Changes saved.",
    );
    if (saved) {
      setTitle(saved.title);
      setDescription(saved.description ?? "");
      setIntent(saved.intent ?? "");
      setExpectedOutcome(saved.expected_outcome ?? "");
    }
  }

  return (
    <>
    <form className="tab-form" onSubmit={save}>
      <TextField
        label="Title"
        name="title"
        value={title}
        onChange={(event) => setTitle(event.target.value)}
        required
        disabled={busy}
      />
      <Textarea
        label="Intent"
        hint="Why this work matters."
        name="intent"
        rows={2}
        value={intent}
        onChange={(event) => setIntent(event.target.value)}
        disabled={busy}
      />
      <Textarea
        label="Description"
        name="description"
        rows={5}
        value={description}
        onChange={(event) => setDescription(event.target.value)}
        disabled={busy}
      />
      <Textarea
        label="Expected outcome"
        hint="What done looks like."
        name="expected_outcome"
        rows={2}
        value={expectedOutcome}
        onChange={(event) => setExpectedOutcome(event.target.value)}
        disabled={busy}
      />
      <div className="form-actions">
        <Button type="submit" variant="primary" disabled={busy || !changed || !cleanTitle}>
          Save changes
        </Button>
      </div>
    </form>
      <ItemLabels
        api={api}
        subject={{ workspaceId: item.workspace_id, kind: "work_item", id: item.id, version: item.version }}
      />
    </>
  );
}

function StatusTab({
  api,
  workspaceId,
  item,
  statuses,
  busy,
  commit,
}: DetailTabContext) {
  const transitions = useQuery({
    queryKey: queryKeys.transitions(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.allowedTransitions(item, signal),
  });
  const [targetId, setTargetId] = useState("");
  const [reason, setReason] = useState("");
  const target = transitions.data?.find(
    (option) => option.destination.id === targetId,
  );

  const options = (transitions.data ?? []).map((option) => ({
    id: option.destination.id,
    label: option.reopening_required
      ? `Reopen as ${option.destination.name}`
      : option.destination.name,
  }));

  async function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!target) return;
    if (target.reason_required && !reason.trim()) return;
    const saved = await commit(
      (current) => api.transition(current, target, reason.trim() || undefined),
      target.reopening_required ? "Work item reopened." : "Status updated.",
    );
    if (saved) {
      setTargetId("");
      setReason("");
    }
  }

  return (
    <form className="tab-form" onSubmit={apply}>
      <p className="muted">
        Current status:{" "}
        <strong>
          {statusLabel(statuses.find((entry) => entry.id === item.status_id))}
        </strong>
      </p>
      {transitions.isPending && <p className="muted">Checking available statuses…</p>}
      {transitions.isError && (
        <Alert title="Could not load statuses" tone="danger">
          {errorMessage(transitions.error)}
        </Alert>
      )}
      {transitions.data && transitions.data.length === 0 && (
        <p className="muted">No status changes are available for this item.</p>
      )}
      {transitions.data && transitions.data.length > 0 && (
        <>
          <Select
            label="New status"
            options={options}
            value={targetId || null}
            onChange={(value) => {
              setTargetId(value);
              setReason("");
            }}
            disabled={busy}
            placeholder="Choose a status"
          />
          {target && (
            <Textarea
              label="Reason"
              hint={target.reason_required ? "Required for this change." : "Optional."}
              name="reason"
              rows={2}
              maxLength={4000}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              required={target.reason_required}
              disabled={busy}
            />
          )}
          <div className="form-actions">
            <Button
              type="submit"
              variant="secondary"
              disabled={
                busy ||
                !target ||
                (Boolean(target?.reason_required) && !reason.trim())
              }
            >
              {target?.reopening_required ? "Reopen item" : "Change status"}
            </Button>
          </div>
        </>
      )}
    </form>
  );
}

function PlanningTab(ctx: DetailTabContext) {
  const { api, item, busy, commit, reportUnsaved } = ctx;
  const planning = item.planning;
  const [priority, setPriority] = useState<Priority>(planning?.priority ?? "none");
  const [estimate, setEstimate] = useState(minutesInput(planning?.estimated_minutes));
  const [dueAt, setDueAt] = useState(toLocalInput(planning?.due_at));
  const [plannedStart, setPlannedStart] = useState(toLocalInput(planning?.planned_start_at));
  const [plannedEnd, setPlannedEnd] = useState(toLocalInput(planning?.planned_end_at));
  const [formError, setFormError] = useState("");
  useUnsaved(
    "planning",
    priority !== (planning?.priority ?? "none") ||
      estimate !== minutesInput(planning?.estimated_minutes) ||
      dueAt !== toLocalInput(planning?.due_at) ||
      plannedStart !== toLocalInput(planning?.planned_start_at) ||
      plannedEnd !== toLocalInput(planning?.planned_end_at),
    reportUnsaved,
  );

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError("");
    const minutes = parseMinutes(estimate);
    if (minutes === "invalid") {
      setFormError("Enter the estimate as minutes, or as hours and minutes such as 1h 30m.");
      return;
    }
    const start = fromLocalInput(plannedStart);
    const end = fromLocalInput(plannedEnd);
    if (start && end && new Date(end) < new Date(start)) {
      setFormError("The planned end must be after the planned start.");
      return;
    }
    await commit(
      (current) =>
        api.updatePlanning(current, {
          priority,
          estimated_minutes: minutes,
          due_at: fromLocalInput(dueAt),
          planned_start_at: start,
          planned_end_at: end,
        }),
      "Planning saved.",
    );
  }

  return (
    <div className="tab-stack">
    <form className="tab-form" onSubmit={save}>
      {formError && (
        <Alert title="Check the planning details" tone="warning">
          {formError}
        </Alert>
      )}
      <Select
        label="Priority"
        options={priorities.map((value) => ({ id: value, label: priorityLabels[value] }))}
        value={priority}
        onChange={(value) => setPriority(value as Priority)}
        disabled={busy}
      />
      <div className="field-row">
        <TextField
          label="Due"
          type="datetime-local"
          name="due"
          value={dueAt}
          onChange={(event) => setDueAt(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="Estimate"
          hint="Minutes, or hours and minutes such as 1h 30m."
          name="estimate"
          value={estimate}
          onChange={(event) => setEstimate(event.target.value)}
          disabled={busy}
        />
      </div>
      <div className="field-row">
        <TextField
          label="Planned start"
          type="datetime-local"
          name="planned_start"
          value={plannedStart}
          onChange={(event) => setPlannedStart(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="Planned end"
          type="datetime-local"
          name="planned_end"
          value={plannedEnd}
          onChange={(event) => setPlannedEnd(event.target.value)}
          disabled={busy}
        />
      </div>
      <div className="form-actions">
        <Button type="submit" variant="primary" disabled={busy}>
          Save planning
        </Button>
      </div>
    </form>
    <ProgressLog {...ctx} />
    <EffortLog api={api} item={item} busy={busy} commit={commit} />
    </div>
  );
}

function EffortLog({
  api,
  item,
  busy,
  commit,
}: Pick<DetailTabContext, "api" | "item" | "busy" | "commit">) {
  const [minutesText, setMinutesText] = useState("");
  const [error, setError] = useState("");

  async function log() {
    const minutes = parseMinutes(minutesText);
    if (minutes === "invalid" || minutes === null || minutes === 0) {
      setError("Enter the time you spent, such as 45 or 1h 15m.");
      return;
    }
    setError("");
    const saved = await commit(
      (current) => api.addEffort(current, minutes),
      `Logged ${minutes} minutes.`,
    );
    if (saved) setMinutesText("");
  }

  return (
    <section className="tab-section">
      <h3>Actual effort</h3>
      <p className="muted small">
        {item.planning?.actual_minutes
          ? `${minutesLabel(item.planning.actual_minutes)} logged so far.`
          : "No time logged yet."}
      </p>
      {error && (
        <Alert title="Check the time" tone="warning">
          {error}
        </Alert>
      )}
      <div className="inline-row">
        <TextField
          label="Time spent"
          hint="Minutes, or hours and minutes such as 1h 15m."
          name="time_spent"
          value={minutesText}
          onChange={(event) => setMinutesText(event.target.value)}
          disabled={busy}
        />
        <Button variant="secondary" disabled={busy || !minutesText.trim()} onPress={() => void log()}>
          Log time
        </Button>
      </div>
    </section>
  );
}
