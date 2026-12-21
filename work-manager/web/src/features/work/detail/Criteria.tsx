import { queryKeys, refreshAfter } from "../../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type {
  AcceptanceCriterion,
  CriterionAssessment,
  CriterionResult,
  WorkItem,
  WorkManagerApi,
} from "../../../api";
import { errorMessage } from "../../../api";
import { Alert } from "../../../bbb/components/Alert/Alert";
import { Badge } from "../../../bbb/components/Badge/Badge";
import { Button } from "../../../bbb/components/Button/Button";
import { Checkbox } from "../../../bbb/components/Checkbox/Checkbox";
import { Select } from "../../../bbb/components/Select/Select";
import { Skeleton } from "../../../bbb/components/Skeleton/Skeleton";
import { Textarea } from "../../../bbb/components/Textarea/Textarea";
import { TextField } from "../../../bbb/components/TextField/TextField";
import { notify } from "../../../shared/toast";

const CRITERION_RESULTS: CriterionResult[] = ["satisfied", "unsatisfied", "inconclusive", "not_applicable"];
const CRITERION_LABELS: Record<CriterionResult, string> = {
  satisfied: "Satisfied",
  unsatisfied: "Unsatisfied",
  inconclusive: "Inconclusive",
  not_applicable: "Not applicable",
};

function reportError(error: unknown) {
  notify("Could not complete that change", errorMessage(error));
}

/**
 * Acceptance criteria for one item. Each change is made against the item's definition
 * revision, so the server rejects changes based on a stale definition.
 */
export function CriteriaSection({
  api,
  workspaceId,
  item,
  busy,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  item: WorkItem;
  busy: boolean;
}) {
  const queryClient = useQueryClient();
  const [showRemoved, setShowRemoved] = useState(false);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [required, setRequired] = useState(true);
  const criteria = useQuery({
    queryKey: queryKeys.criteria(workspaceId, item.id, item.version, showRemoved),
    queryFn: ({ signal }) => api.listCriteria(workspaceId, item.id, showRemoved, signal),
  });

  /** Criteria changes alter the definition, so the item itself is refreshed too. */
  function refresh() {
    refreshAfter(queryClient, workspaceId, "criteria", item.id);
  }

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!title.trim()) return;
    try {
      await api.addCriterion(item, { title: title.trim(), description: description.trim(), required });
      setTitle("");
      setDescription("");
      setRequired(true);
      notify("Criterion added.");
      refresh();
    } catch (failure) {
      reportError(failure);
    }
  }

  const items = criteria.data?.items ?? [];
  const active = items.filter((entry) => !entry.removed_at);

  return (
    <section className="tab-section" aria-labelledby="criteria-heading">
      <div className="row-between">
        <h3 id="criteria-heading">Acceptance criteria</h3>
        <Button variant="ghost" size="sm" onPress={() => setShowRemoved(!showRemoved)}>
          {showRemoved ? "Hide removed" : "Show removed"}
        </Button>
      </div>
      {criteria.isPending && <Skeleton variant="line" />}
      {criteria.isError && (
        <Alert title="Could not load criteria" tone="danger">
          {errorMessage(criteria.error)}
        </Alert>
      )}
      {criteria.data && items.length === 0 && (
        <p className="muted small">No criteria yet. Add what must be true for this work to count as done.</p>
      )}
      <ol className="criteria-list">
        {items.map((criterion) => (
          <CriterionRow
            key={`${criterion.id}-${criterion.version}`}
            api={api}
            workspaceId={workspaceId}
            item={item}
            criterion={criterion}
            busy={busy}
            position={active.findIndex((entry) => entry.id === criterion.id)}
            activeCount={active.length}
            siblings={active}
            onChanged={refresh}
          />
        ))}
      </ol>
      <form className="stack" onSubmit={add}>
        <TextField
          label="New criterion"
          name="criterion_title"
          placeholder="For example: p95 latency is under 200 ms"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          disabled={busy}
        />
        <Textarea
          label="Description"
          hint="Optional."
          name="criterion_description"
          rows={2}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        <Checkbox
          label="Required for acceptance"
          isSelected={required}
          onChange={setRequired}
          disabled={busy}
        />
        <div className="form-actions">
          <Button type="submit" variant="secondary" disabled={busy || !title.trim()}>
            Add criterion
          </Button>
        </div>
      </form>
    </section>
  );
}

function CriterionRow({
  api,
  workspaceId,
  item,
  criterion,
  busy,
  position,
  activeCount,
  siblings,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  item: WorkItem;
  criterion: AcceptanceCriterion;
  busy: boolean;
  position: number;
  activeCount: number;
  siblings: AcceptanceCriterion[];
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [assessing, setAssessing] = useState(false);
  const removed = Boolean(criterion.removed_at);
  const assessment = useQuery({
    queryKey: queryKeys.criterionAssessment(workspaceId, criterion.id, criterion.version),
    queryFn: ({ signal }) => api.criterionAssessment(workspaceId, criterion.id, signal),
    enabled: !removed,
  });
  const current: CriterionAssessment | null = assessment.data ?? null;

  function run(action: () => Promise<unknown>, message: string) {
    void action()
      .then(() => {
        notify(message);
        onChanged();
      })
      .catch(reportError);
  }

  return (
    <li className={`criterion${removed ? " criterion--removed" : ""}`}>
      <div className="row-between">
        <div>
          <strong>{criterion.title}</strong>{" "}
          <Badge>{criterion.required ? "Required" : "Optional"}</Badge>{" "}
          {removed && <Badge tone="warning">Removed</Badge>}
          {current && !removed && <Badge tone={current.result === "satisfied" ? "success" : "neutral"}>{CRITERION_LABELS[current.result]}</Badge>}
        </div>
      </div>
      {criterion.description && <p className="muted small">{criterion.description}</p>}

      {!removed && (
        <div className="button-row">
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || position <= 0}
            onPress={() =>
              run(
                () =>
                  api.reorderCriterion(criterion, item.definition_revision, {
                    before_id: siblings[position - 1]?.id,
                  }),
                "Criterion moved up.",
              )
            }
          >
            Move up
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || position < 0 || position >= activeCount - 1}
            onPress={() =>
              run(
                () =>
                  api.reorderCriterion(criterion, item.definition_revision, {
                    after_id: siblings[position + 1]?.id,
                  }),
                "Criterion moved down.",
              )
            }
          >
            Move down
          </Button>
          <Button size="sm" variant="ghost" disabled={busy} onPress={() => setEditing(!editing)}>
            {editing ? "Cancel edit" : "Edit"}
          </Button>
          <Button size="sm" variant="secondary" disabled={busy} onPress={() => setAssessing(!assessing)}>
            {assessing ? "Close" : "Assess"}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy}
            onPress={() =>
              run(() => api.removeCriterion(criterion, item.definition_revision), "Criterion removed.")
            }
          >
            Remove
          </Button>
        </div>
      )}
      {removed && (
        <Button
          size="sm"
          variant="secondary"
          disabled={busy}
          onPress={() =>
            run(() => api.restoreCriterion(criterion, item.definition_revision), "Criterion restored.")
          }
        >
          Restore
        </Button>
      )}

      {editing && (
        <CriterionEdit
          api={api}
          criterion={criterion}
          item={item}
          busy={busy}
          onDone={() => {
            setEditing(false);
            onChanged();
          }}
        />
      )}
      {assessing && (
        <CriterionAssessForm
          api={api}
          workspaceId={workspaceId}
          item={item}
          criterion={criterion}
          current={current}
          busy={busy}
          onDone={() => {
            setAssessing(false);
            void assessment.refetch();
            onChanged();
          }}
        />
      )}
    </li>
  );
}

function CriterionEdit({
  api,
  criterion,
  item,
  busy,
  onDone,
}: {
  api: WorkManagerApi;
  criterion: AcceptanceCriterion;
  item: WorkItem;
  busy: boolean;
  onDone: () => void;
}) {
  const [title, setTitle] = useState(criterion.title);
  const [description, setDescription] = useState(criterion.description);
  const [required, setRequired] = useState(criterion.required);
  return (
    <form
      className="stack criterion-edit"
      onSubmit={(event) => {
        event.preventDefault();
        void api
          .updateCriterion(criterion, item.definition_revision, {
            title: title.trim(),
            description: description.trim(),
            required,
          })
          .then(() => {
            notify("Criterion saved.");
            onDone();
          })
          .catch(reportError);
      }}
    >
      <TextField label="Title" name={`edit-title-${criterion.id}`} value={title} onChange={(event) => setTitle(event.target.value)} disabled={busy} />
      <Textarea label="Description" name={`edit-desc-${criterion.id}`} rows={2} value={description} onChange={(event) => setDescription(event.target.value)} disabled={busy} />
      <Checkbox label="Required for acceptance" isSelected={required} onChange={setRequired} disabled={busy} />
      <div className="form-actions">
        <Button type="submit" variant="primary" disabled={busy || !title.trim()}>
          Save criterion
        </Button>
      </div>
    </form>
  );
}

function CriterionAssessForm({
  api,
  workspaceId,
  item,
  criterion,
  current,
  busy,
  onDone,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  item: WorkItem;
  criterion: AcceptanceCriterion;
  current: CriterionAssessment | null;
  busy: boolean;
  onDone: () => void;
}) {
  const evidence = useQuery({
    queryKey: queryKeys.evidence(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.listEvidence(workspaceId, item.id, item.definition_revision, signal),
  });
  const applicable = (evidence.data?.items ?? []).filter((entry) =>
    entry.criterion_ids.includes(criterion.id),
  );
  const [result, setResult] = useState<CriterionResult>("satisfied");
  const [rationale, setRationale] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [error, setError] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!rationale.trim()) return;
    setError("");
    void api
      .assessCriterion(criterion, {
        result,
        rationale: rationale.trim(),
        definition_revision: item.definition_revision,
        expected_assessment_id: current?.id ?? null,
        evidence_ids: [...selected],
      })
      .then(() => {
        setRationale("");
        setSelected(new Set());
        onDone();
      })
      .catch((failure) => setError(errorMessage(failure)));
  }

  return (
    <form className="stack criterion-assess" onSubmit={submit}>
      {current && (
        <p className="muted small">
          Current: {CRITERION_LABELS[current.result]} — {current.rationale}
        </p>
      )}
      {error && (
        <Alert title="Could not save the assessment" tone="danger">
          {error}
        </Alert>
      )}
      <Select
        label="Result"
        options={CRITERION_RESULTS.map((value) => ({ id: value, label: CRITERION_LABELS[value] }))}
        value={result}
        onChange={(value) => setResult(value as CriterionResult)}
        disabled={busy}
      />
      <Textarea
        label="Rationale"
        name={`rationale-${criterion.id}`}
        rows={2}
        value={rationale}
        onChange={(event) => setRationale(event.target.value)}
        disabled={busy}
      />
      <fieldset className="stack evidence-picker">
        <legend>Evidence</legend>
        {applicable.length === 0 && (
          <p className="muted small">
            No evidence linked to this criterion for definition revision {item.definition_revision}.
            Register evidence in the Outcome section and link it to this criterion.
          </p>
        )}
        {applicable.map((entry) => (
          <Checkbox
            key={entry.id}
            label={entry.title}
            isSelected={selected.has(entry.id)}
            onChange={(checked) => {
              const next = new Set(selected);
              if (checked) next.add(entry.id);
              else next.delete(entry.id);
              setSelected(next);
            }}
            disabled={busy}
          />
        ))}
      </fieldset>
      <div className="form-actions">
        <Button type="submit" variant="secondary" disabled={busy || !rationale.trim()}>
          Save assessment
        </Button>
      </div>
    </form>
  );
}
