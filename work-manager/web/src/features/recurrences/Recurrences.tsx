import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type {
  CreateRecurrenceBody,
  RecurrenceDefinition,
  RecurrenceOccurrence,
  WorkManagerApi,
  WorkTemplate,
} from "../../api";
import { errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { SegmentedControl } from "../../bbb/components/SegmentedControl/SegmentedControl";
import { Checkbox } from "../../bbb/components/Checkbox/Checkbox";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { Select } from "../../bbb/components/Select/Select";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import type { TableColumn } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { formatDate } from "../../shared/format";
import { notify } from "../../shared/toast";
import { TemplateStructureDialog } from "./TemplateStructure";

type Section = "recurrences" | "templates" | "due";

const weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"] as const;
const frequencies = ["daily", "weekly", "monthly", "yearly"] as const;

const stateTone: Record<string, "neutral" | "accent" | "success" | "warning"> = {
  active: "success",
  paused: "warning",
  retired: "neutral",
  upcoming: "neutral",
  due: "accent",
  missed: "warning",
  materialized: "success",
  skipped: "neutral",
};

function humanize(value: string): string {
  return value.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());
}

/** Work that repeats on a schedule, and the templates it creates from. */
export function RecurrencesView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [section, setSection] = useState<Section>("recurrences");
  return (
    <div className="stack">
      <SegmentedControl
        label="Recurrence section"
        size="md"
        value={section}
        onChange={(next) => setSection(next as typeof section)}
        options={[
          { value: "recurrences", label: "Recurring work" },
          { value: "templates", label: "Templates" },
          { value: "due", label: "Due now" },
        ]}
      />
      {section === "recurrences" && <RecurrenceList api={api} workspaceId={workspaceId} />}
      {section === "templates" && <TemplateList api={api} workspaceId={workspaceId} />}
      {section === "due" && <DueList api={api} workspaceId={workspaceId} />}
    </div>
  );
}

function RecurrenceList({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const recurrences = useQuery({
    queryKey: queryKeys.recurrences(workspaceId),
    queryFn: ({ signal }) => api.listRecurrences(workspaceId, signal),
  });
  const templates = useQuery({
    queryKey: queryKeys.templates(workspaceId),
    queryFn: ({ signal }) => api.listTemplates(workspaceId, signal),
    staleTime: 30_000,
  });
  const templateName = new Map((templates.data ?? []).map((template) => [template.id, template.name]));
  const active = recurrences.data?.find((entry) => entry.id === selectedId);

  const columns: TableColumn<RecurrenceDefinition>[] = [
    {
      id: "name",
      label: "Name",
      rowHeader: true,
      renderCell: (entry) => (
        <button className="link-button" type="button" onClick={() => setSelectedId(entry.id)}>
          <strong>{entry.name}</strong>
        </button>
      ),
    },
    {
      id: "template",
      label: "Creates",
      renderCell: (entry) => <span className="muted small">{templateName.get(entry.template_id) ?? "Template"}</span>,
    },
    {
      id: "state",
      label: "State",
      renderCell: (entry) => <Badge tone={stateTone[entry.state] ?? "neutral"}>{humanize(entry.state)}</Badge>,
    },
    {
      id: "schedule",
      label: "Schedule",
      renderCell: (entry) => <span className="muted small">{scheduleText(entry)}</span>,
    },
  ];

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            A recurrence creates work from a template on a schedule. Skip an occurrence you do not need,
            or create it now.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)} disabled={!templates.data?.some((entry) => entry.active)}>
            New recurrence
          </Button>
        </div>
        {recurrences.isError && (
          <Alert title="Could not load recurrences" tone="danger">
            {errorMessage(recurrences.error)}
          </Alert>
        )}
        {recurrences.isPending && <Skeleton variant="title" />}
        {recurrences.data && (
          <Table<RecurrenceDefinition>
            label="Recurring work"
            rows={recurrences.data}
            columns={columns}
            getRowId={(entry) => entry.id}
            getRowLabel={(entry) => entry.name}
            emptyState={
              <EmptyState icon="refresh-cw" title="Nothing repeats yet" description="Create a template, then schedule it." />
            }
          />
        )}
      </div>
      <aside className="split-side" aria-label="Selected recurrence">
        {active ? (
          <RecurrencePanel
            key={`${active.id}-${active.version}`}
            api={api}
            workspaceId={workspaceId}
            recurrence={active}
            templateName={templateName.get(active.template_id) ?? "Template"}
          />
        ) : (
          <p className="muted">Choose a recurrence to pause it, skip an occurrence, or create one now.</p>
        )}
      </aside>
      {creating && (
        <CreateRecurrence
          api={api}
          workspaceId={workspaceId}
          templates={(templates.data ?? []).filter((entry) => entry.active)}
          onClose={() => setCreating(false)}
          onCreated={(entry) => {
            setCreating(false);
            setSelectedId(entry.id);
            refreshAfter(queryClient, workspaceId, "recurrences");
            notify(`Scheduled ${entry.name}.`);
          }}
        />
      )}
    </div>
  );
}

function scheduleText(entry: RecurrenceDefinition): string {
  const schedule = entry.schedule;
  const unit = { daily: "day", weekly: "week", monthly: "month", yearly: "year" }[schedule.frequency];
  const every = (schedule.interval ?? 1) > 1 ? `every ${schedule.interval} ${unit}s` : schedule.frequency;
  const days = schedule.weekdays?.length ? ` on ${schedule.weekdays.map((day) => day.slice(0, 3)).join(", ")}` : "";
  return `${every}${days} at ${schedule.local_time} (${schedule.timezone})`;
}

function RecurrencePanel({
  api,
  workspaceId,
  recurrence,
  templateName,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  recurrence: RecurrenceDefinition;
  templateName: string;
}) {
  const queryClient = useQueryClient();
  const occurrences = useQuery({
    queryKey: queryKeys.occurrences(workspaceId, recurrence.id, recurrence.version),
    queryFn: ({ signal }) => api.recurrenceOccurrences(workspaceId, recurrence.id, signal),
  });
  const upcoming = useQuery({
    queryKey: queryKeys.upcoming(workspaceId, recurrence.id, recurrence.version),
    queryFn: () => {
      const start = new Date();
      const end = new Date(start.getTime() + 60 * 24 * 60 * 60 * 1000);
      return api.previewOccurrences(recurrence, start.toISOString(), end.toISOString());
    },
    enabled: recurrence.state === "active",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [skipping, setSkipping] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  async function act(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    try {
      await action();
      refreshAfter(queryClient, workspaceId, "occurrences");
      notify(done);
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This recurrence changed since you opened it. Reselect it." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  const open = (occurrences.data?.items ?? []).filter((entry) => entry.state === "due" || entry.state === "upcoming" || entry.state === "missed");

  return (
    <div className="stack">
      <h2 className="side-title">{recurrence.name}</h2>
      <p>
        <Badge tone={stateTone[recurrence.state] ?? "neutral"}>{humanize(recurrence.state)}</Badge>{" "}
        <span className="muted small">Creates {templateName}</span>
      </p>
      <p className="muted small">{scheduleText(recurrence)}</p>
      {error && (
        <Alert title="Could not change the recurrence" tone="danger">
          {error}
        </Alert>
      )}
      <div className="inline-row">
        {recurrence.state === "active" && (
          <Button variant="secondary" onPress={() => void act(() => api.recurrenceAction(recurrence, "pause"), "Recurrence paused.")} disabled={busy}>
            Pause
          </Button>
        )}
        {recurrence.state === "paused" && (
          <Button variant="secondary" onPress={() => void act(() => api.recurrenceAction(recurrence, "resume"), "Recurrence resumed.")} disabled={busy}>
            Resume
          </Button>
        )}
        {recurrence.state !== "retired" && (
          <Button variant="ghost" onPress={() => void act(() => api.recurrenceAction(recurrence, "retire"), "Recurrence retired.")} disabled={busy}>
            Retire
          </Button>
        )}
      </div>

      <section className="stack" aria-label="Upcoming">
        <h3 className="section-title">Upcoming</h3>
        {recurrence.state !== "active" && <p className="muted">Resume the recurrence to see upcoming occurrences.</p>}
        {upcoming.isPending && recurrence.state === "active" && <Skeleton variant="line" />}
        {upcoming.isError && (
          <Alert title="Could not preview the schedule" tone="danger">
            {errorMessage(upcoming.error)}
          </Alert>
        )}
        {upcoming.data && upcoming.data.items.length === 0 && <p className="muted">Nothing in the next 60 days.</p>}
        {upcoming.data && upcoming.data.items.length > 0 && (
          <ul className="plain-list">
            {upcoming.data.items.slice(0, 8).map((entry) => (
              <li key={entry.scheduled_for} className="row-between">
                <span>{formatDate(entry.scheduled_for)}</span>
                <span className="muted small">{humanize(entry.state)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="stack" aria-label="Occurrences">
        <h3 className="section-title">Occurrences</h3>
        {occurrences.isPending && <Skeleton variant="line" />}
        {occurrences.isError && (
          <Alert title="Could not load occurrences" tone="danger">
            {errorMessage(occurrences.error)}
          </Alert>
        )}
        {occurrences.data && occurrences.data.items.length === 0 && <p className="muted">No occurrences yet.</p>}
        {open.length > 0 && (
          <ul className="plain-list">
            {open.map((entry) => (
              <OccurrenceRow
                key={entry.id}
                entry={entry}
                busy={busy}
                skipping={skipping === entry.scheduled_for}
                reason={reason}
                onReason={setReason}
                onStartSkip={() => setSkipping(entry.scheduled_for)}
                onCancelSkip={() => setSkipping(null)}
                onSkip={() =>
                  void act(async () => {
                    await api.skipOccurrence(recurrence, entry.scheduled_for, reason || "Skipped");
                    setSkipping(null);
                    setReason("");
                  }, "Occurrence skipped.")
                }
                onCreate={() => void act(() => api.materializeOccurrence(recurrence, entry.scheduled_for), "Work created.")}
              />
            ))}
          </ul>
        )}
        {occurrences.data && occurrences.data.items.filter((entry) => !open.includes(entry)).length > 0 && (
          <>
            <h4 className="small muted">History</h4>
            <ul className="plain-list">
              {occurrences.data.items
                .filter((entry) => !open.includes(entry))
                .map((entry) => (
                  <li key={entry.id} className="row-between">
                    <span className="muted small">{formatDate(entry.scheduled_for)}</span>
                    <Badge tone={stateTone[entry.state] ?? "neutral"}>{humanize(entry.state)}</Badge>
                  </li>
                ))}
            </ul>
          </>
        )}
      </section>
    </div>
  );
}

function OccurrenceRow({
  entry,
  busy,
  skipping,
  reason,
  onReason,
  onStartSkip,
  onCancelSkip,
  onSkip,
  onCreate,
}: {
  entry: RecurrenceOccurrence;
  busy: boolean;
  skipping: boolean;
  reason: string;
  onReason: (value: string) => void;
  onStartSkip: () => void;
  onCancelSkip: () => void;
  onSkip: () => void;
  onCreate: () => void;
}) {
  return (
    <li className="stack occurrence">
      <div className="row-between">
        <span>
          {formatDate(entry.scheduled_for)} <Badge tone={stateTone[entry.state] ?? "neutral"}>{humanize(entry.state)}</Badge>
        </span>
        <span className="inline-row">
          <Button size="sm" variant="secondary" onPress={onCreate} disabled={busy}>
            Create now
          </Button>
          <Button size="sm" variant="ghost" onPress={onStartSkip} disabled={busy || skipping}>
            Skip
          </Button>
        </span>
      </div>
      {skipping && (
        <form
          className="inline-row"
          onSubmit={(event: FormEvent<HTMLFormElement>) => {
            event.preventDefault();
            onSkip();
          }}
        >
          <TextField label="Reason for skipping" name={`skip-${entry.id}`} value={reason} onChange={(event) => onReason(event.target.value)} required disabled={busy} />
          <Button type="submit" variant="danger" disabled={busy || !reason.trim()}>
            Skip occurrence
          </Button>
          <Button variant="ghost" onPress={onCancelSkip} disabled={busy}>
            Cancel
          </Button>
        </form>
      )}
    </li>
  );
}

function CreateRecurrence({
  api,
  workspaceId,
  templates,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  templates: WorkTemplate[];
  onClose: () => void;
  onCreated: (entry: RecurrenceDefinition) => void;
}) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const [name, setName] = useState("");
  const [templateId, setTemplateId] = useState(templates[0]?.id ?? "");
  const [startsOn, setStartsOn] = useState(new Date().toISOString().slice(0, 10));
  const [frequency, setFrequency] = useState<(typeof frequencies)[number]>("weekly");
  const [interval, setInterval] = useState("1");
  const [localTime, setLocalTime] = useState("09:00");
  const [timezone, setTimezone] = useState(zone);
  const [days, setDays] = useState<string[]>(["monday"]);
  const [dayOfMonth, setDayOfMonth] = useState("1");
  const [endsOn, setEndsOn] = useState("");
  const [maximum, setMaximum] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [idempotencyKey] = useState(() => crypto.randomUUID());
  const template = templates.find((entry) => entry.id === templateId);

  function toggleDay(day: string, on: boolean) {
    setDays((current) => (on ? [...current, day] : current.filter((entry) => entry !== day)));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!template || !name.trim() || busy) return;
    setBusy(true);
    setError("");
    const schedule: CreateRecurrenceBody["schedule"] = {
      frequency,
      interval: Math.max(1, Number(interval) || 1),
      local_time: localTime,
      timezone,
      ...(frequency === "weekly" ? { weekdays: days as CreateRecurrenceBody["schedule"]["weekdays"] } : {}),
      ...(frequency === "monthly" ? { day_of_month: Math.min(31, Math.max(1, Number(dayOfMonth) || 1)) } : {}),
    };
    try {
      onCreated(
        await api.createRecurrence(
          workspaceId,
          {
            name: name.trim(),
            template_id: template.id,
            template_content_revision: template.content_revision,
            starts_at: `${startsOn}T00:00:00Z`,
            ends_at: endsOn ? `${endsOn}T00:00:00Z` : null,
            maximum_occurrences: maximum ? Number(maximum) : null,
            schedule,
            parameters: {},
          },
          idempotencyKey,
        ),
      );
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="New recurrence"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not schedule" tone="danger">
            {error}
          </Alert>
        )}
        <TextField label="Name" name="recurrence_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
        <Select
          label="Template"
          options={templates.map((entry) => ({ id: entry.id, label: entry.name }))}
          value={templateId || null}
          onChange={setTemplateId}
          disabled={busy}
        />
        <TextField label="Starts on" hint="YYYY-MM-DD" name="recurrence_start" value={startsOn} onChange={(event) => setStartsOn(event.target.value)} required disabled={busy} />
        <Select
          label="Repeats"
          options={frequencies.map((value) => ({ id: value, label: humanize(value) }))}
          value={frequency}
          onChange={(value) => setFrequency(value as (typeof frequencies)[number])}
          disabled={busy}
        />
        <TextField label="Every" hint="Interval, such as 2 for every second week." name="recurrence_interval" value={interval} onChange={(event) => setInterval(event.target.value)} disabled={busy} />
        {frequency === "weekly" && (
          <fieldset className="stack">
            <legend>On</legend>
            <div className="inline-row">
              {weekdays.map((day) => (
                <Checkbox key={day} label={humanize(day).slice(0, 3)} isSelected={days.includes(day)} onChange={(on) => toggleDay(day, on)} disabled={busy} />
              ))}
            </div>
          </fieldset>
        )}
        {frequency === "monthly" && (
          <TextField label="Day of month" name="recurrence_day" value={dayOfMonth} onChange={(event) => setDayOfMonth(event.target.value)} disabled={busy} />
        )}
        <TextField label="At" hint="24-hour local time, HH:MM" name="recurrence_time" value={localTime} onChange={(event) => setLocalTime(event.target.value)} required disabled={busy} />
        <TextField label="Time zone" name="recurrence_zone" value={timezone} onChange={(event) => setTimezone(event.target.value)} required disabled={busy} />
        <TextField label="Ends on" hint="Optional. YYYY-MM-DD." name="recurrence_end" value={endsOn} onChange={(event) => setEndsOn(event.target.value)} disabled={busy} />
        <TextField label="Maximum occurrences" hint="Optional." name="recurrence_max" value={maximum} onChange={(event) => setMaximum(event.target.value)} disabled={busy} />
        {template && <p className="muted small">Each occurrence creates work from “{template.name}”.</p>}
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim() || !template}>
            {busy ? "Scheduling…" : "Schedule"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

function TemplateList({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const templates = useQuery({
    queryKey: queryKeys.templates(workspaceId),
    queryFn: ({ signal }) => api.listTemplates(workspaceId, signal),
  });
  const active = templates.data?.find((entry) => entry.id === selectedId);

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            A template is a reusable piece of work. Create work from one by hand, or on a schedule. Save an
            existing item as a template from its Relations section.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)}>
            New template
          </Button>
        </div>
        {templates.isError && (
          <Alert title="Could not load templates" tone="danger">
            {errorMessage(templates.error)}
          </Alert>
        )}
        {templates.isPending && <Skeleton variant="title" />}
        {templates.data && (
          <Table<WorkTemplate>
            label="Templates"
            rows={templates.data}
            columns={[
              {
                id: "name",
                label: "Name",
                rowHeader: true,
                renderCell: (entry) => (
                  <button className="link-button" type="button" onClick={() => setSelectedId(entry.id)}>
                    <strong>{entry.name}</strong>
                  </button>
                ),
              },
              {
                id: "state",
                label: "Status",
                renderCell: (entry) =>
                  entry.active ? <Badge tone="success">Active</Badge> : <Badge tone="warning">Inactive</Badge>,
              },
              {
                id: "revision",
                label: "Revision",
                align: "end",
                renderCell: (entry) => <span className="muted small">{entry.content_revision}</span>,
              },
            ]}
            getRowId={(entry) => entry.id}
            getRowLabel={(entry) => entry.name}
            emptyState={<EmptyState icon="layers" title="No templates" description="Create one to start creating work from a pattern." />}
          />
        )}
      </div>
      <aside className="split-side" aria-label="Selected template">
        {active ? (
          <TemplatePanel
            key={`${active.id}-${active.version}`}
            api={api}
            workspaceId={workspaceId}
            template={active}
            onChanged={() => refreshAfter(queryClient, workspaceId, "templates")}
          />
        ) : (
          <p className="muted">Choose a template to create work from it, or to deactivate it.</p>
        )}
      </aside>
      {creating && (
        <CreateTemplate
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(entry) => {
            setCreating(false);
            setSelectedId(entry.id);
            refreshAfter(queryClient, workspaceId, "templates");
            notify(`Created ${entry.name}.`);
          }}
        />
      )}
    </div>
  );
}

function TemplatePanel({
  api,
  workspaceId,
  template,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  template: WorkTemplate;
  onChanged: () => void;
}) {
  const queryClient = useQueryClient();
  const instantiations = useQuery({
    queryKey: queryKeys.instantiations(workspaceId, template.id, template.version),
    queryFn: ({ signal }) => api.listTemplateInstantiations(template, 0, signal),
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [editing, setEditing] = useState(false);
  const [idempotencyKey] = useState(() => crypto.randomUUID());
  const rootCount = template.definition.nodes?.length ?? 0;

  async function toggle() {
    setBusy(true);
    setError("");
    try {
      await api.templateActive(template, !template.active);
      onChanged();
      notify(template.active ? "Template deactivated." : "Template reactivated.");
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This template changed since you opened it. Reselect it." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function create() {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const plan = await api.instantiateTemplate(
        template,
        { parameters: {}, target_collection_ids: [], target_parent_id: null, template_content_revision: template.content_revision },
        idempotencyKey,
      );
      setMessage(`Created ${plan.work_item_ids.length} work item${plan.work_item_ids.length === 1 ? "" : "s"}.`);
      refreshAfter(queryClient, workspaceId, "instantiation");
      notify("Work created from the template.");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <h2 className="side-title">{template.name}</h2>
      <p className="muted small">
        {template.key} · revision {template.content_revision} · {rootCount} item{rootCount === 1 ? "" : "s"}
      </p>
      {template.description && <p>{template.description}</p>}
      {error && (
        <Alert title="Could not change the template" tone="danger">
          {error}
        </Alert>
      )}
      {message && <Alert title="Done" tone="success">{message}</Alert>}
      <div className="inline-row">
        <Button variant="primary" onPress={() => void create()} disabled={busy || !template.active}>
          Create work from template
        </Button>
        <Button variant="ghost" onPress={() => void toggle()} disabled={busy}>
          {template.active ? "Deactivate" : "Reactivate"}
        </Button>
        <Button variant="secondary" onPress={() => setEditing(true)} disabled={busy}>
          Edit items…
        </Button>
      </div>
      {editing && (
        <TemplateStructureDialog
          api={api}
          template={template}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            onChanged();
          }}
        />
      )}
      <section className="stack" aria-label="Created from this template">
        <h3 className="section-title">Created from this template</h3>
        {instantiations.isPending && <Skeleton variant="line" />}
        {instantiations.data && instantiations.data.items.length === 0 && <p className="muted">Nothing yet.</p>}
        {instantiations.data && instantiations.data.items.length > 0 && (
          <ul className="plain-list">
            {instantiations.data.items.map((entry) => (
              <li key={entry.id} className="row-between">
                <span className="muted small">{formatDate(entry.created_at)}</span>
                <span className="small">{entry.work_item_ids.length} item{entry.work_item_ids.length === 1 ? "" : "s"}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function CreateTemplate({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (entry: WorkTemplate) => void;
}) {
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const [description, setDescription] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [idempotencyKey] = useState(() => crypto.randomUUID());

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || !title.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const slug = key.trim() || name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
      onCreated(
        await api.createTemplate(
          workspaceId,
          {
            name: name.trim(),
            key: slug,
            description,
            definition: { title: title.trim(), description: "" },
          },
          idempotencyKey,
        ),
      );
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="New template"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not create the template" tone="danger">
            {error}
          </Alert>
        )}
        <TextField label="Name" name="template_name" value={name} onChange={(event) => setName(event.target.value)} required disabled={busy} />
        <TextField label="Work item title" hint="The title each created item gets." name="template_title" value={title} onChange={(event) => setTitle(event.target.value)} required disabled={busy} />
        <TextField label="Key" hint="Optional. Generated from the name if empty." name="template_key" value={key} onChange={(event) => setKey(event.target.value)} disabled={busy} />
        <Textarea label="Description" hint="Optional." name="template_description" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} disabled={busy} />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim() || !title.trim()}>
            {busy ? "Creating…" : "Create template"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

function DueList({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const queryClient = useQueryClient();
  const due = useQuery({
    queryKey: queryKeys.dueRecurrences(workspaceId),
    queryFn: ({ signal }) => api.dueRecurrences(workspaceId, signal),
  });
  const recurrences = useQuery({
    queryKey: queryKeys.recurrences(workspaceId),
    queryFn: ({ signal }) => api.listRecurrences(workspaceId, signal),
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const names = new Map((recurrences.data ?? []).map((entry) => [entry.id, entry.name]));

  async function materializeAll() {
    setBusy(true);
    setError("");
    try {
      const result = await api.materializeDueRecurrences(workspaceId);
      refreshAfter(queryClient, workspaceId, "occurrences");
      notify(`Created work for ${result.attempts.length} occurrence${result.attempts.length === 1 ? "" : "s"}.`);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <div className="row-between">
        <p className="muted">Occurrences whose time has come and that do not have work yet.</p>
        <Button variant="secondary" onPress={() => void materializeAll()} disabled={busy || !due.data?.items.length}>
          Create all due
        </Button>
      </div>
      {error && (
        <Alert title="Could not create work" tone="danger">
          {error}
        </Alert>
      )}
      {due.isPending && <Skeleton variant="title" />}
      {due.isError && (
        <Alert title="Could not load due occurrences" tone="danger">
          {errorMessage(due.error)}
        </Alert>
      )}
      {due.data && due.data.items.length === 0 && (
        <EmptyState icon="check" title="Nothing is due" description="Scheduled work appears here when its time comes." />
      )}
      {due.data && due.data.items.length > 0 && (
        <ul className="plain-list">
          {due.data.items.map((entry) => (
            <li key={entry.id} className="row-between">
              <span>
                {names.get(entry.recurrence_id) ?? "Recurrence"} <span className="muted small">{formatDate(entry.scheduled_for)}</span>
              </span>
              <Badge tone={stateTone[entry.state] ?? "neutral"}>{humanize(entry.state)}</Badge>
            </li>
          ))}
        </ul>
      )}
      {due.data?.has_more && <p className="muted small">There are more due occurrences than shown.</p>}
    </div>
  );
}
