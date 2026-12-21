import { queryKeys, refreshAfter } from "../../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { AssessmentResult, EvidenceKind } from "../../../api";
import { errorMessage, isForbidden } from "../../../api";
import { Alert } from "../../../bbb/components/Alert/Alert";
import { Badge } from "../../../bbb/components/Badge/Badge";
import { Button } from "../../../bbb/components/Button/Button";
import { Select } from "../../../bbb/components/Select/Select";
import { Skeleton } from "../../../bbb/components/Skeleton/Skeleton";
import { Textarea } from "../../../bbb/components/Textarea/Textarea";
import { TextField } from "../../../bbb/components/TextField/TextField";
import { formatDateTime, statusLabel } from "../../../shared/format";
import { actionLabels, availableActions } from "../lifecycle-actions";
import type { DetailTabContext } from "./DetailPanels";
import { notify } from "../../../shared/toast";
import { CriteriaSection } from "./Criteria";
import { Checkbox } from "../../../bbb/components/Checkbox/Checkbox";

const EVIDENCE_KINDS: EvidenceKind[] = [
  "test_result",
  "inspection",
  "review",
  "measurement",
  "artifact",
  "demonstration",
  "observation",
  "external_report",
  "attestation",
  "other",
];

const ASSESSMENT_RESULTS: AssessmentResult[] = [
  "achieved",
  "partially_achieved",
  "not_achieved",
  "inconclusive",
];
const ASSESSMENT_LABELS: Record<AssessmentResult, string> = {
  achieved: "Achieved",
  partially_achieved: "Partially achieved",
  not_achieved: "Not achieved",
  inconclusive: "Inconclusive",
};

function reportError(error: unknown) {
  notify("Could not complete that change", errorMessage(error));
}

// ---------------------------------------------------------------- Lifecycle

export function LifecycleControls({
  api,
  item,
  statuses,
  busy,
  commit,
}: DetailTabContext) {
  const [reason, setReason] = useState("");
  const current = statuses.find((entry) => entry.id === item.status_id);
  const actions = availableActions(current);
  const history = useQuery({
    queryKey: queryKeys.lifecycleHistory(item.workspace_id, item.id, item.version),
    queryFn: ({ signal }) => api.lifecycleHistory(item.workspace_id, item.id, signal),
  });

  return (
    <section className="tab-section">
      <h3>Lifecycle</h3>
      <p className="muted small">
        {statusLabel(current)}
        {item.started_at ? ` · started ${formatDateTime(item.started_at)}` : ""}
        {item.completed_at ? ` · completed ${formatDateTime(item.completed_at)}` : ""}
      </p>
      {actions.length > 0 && (
        <>
          <div className="button-row">
            {actions.map((action) => (
              <Button
                key={action}
                variant={action === "cancel" ? "ghost" : "secondary"}
                disabled={busy || (action === "reopen" && !reason.trim())}
                onPress={() =>
                  void commit(
                    (current) =>
                      action === "reopen"
                        ? api.reopenItem(current, reason.trim())
                        : api.lifecycleAction(current, action, reason.trim() || undefined),
                    `${actionLabels[action]}: done.`,
                  )
                }
              >
                {actionLabels[action]}
              </Button>
            ))}
          </div>
          <TextField
            label="Reason"
            hint={actions.includes("reopen") ? "Required to reopen. Recorded with the change." : "Optional. Recorded with the change."}
            name="lifecycle_reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            disabled={busy}
          />
        </>
      )}
      {history.isPending && <Skeleton variant="line" />}
      {history.isError && !isForbidden(history.error) && (
        <Alert title="Could not load lifecycle history" tone="danger">
          {errorMessage(history.error)}
        </Alert>
      )}
      {history.data && history.data.items.length > 0 && (
        <ol className="timeline">
          {history.data.items.map((entry, index) => (
            <li key={`${entry.occurred_at}-${index}`}>
              <div className="timeline-head">
                <strong>{entry.event_type.replace(/^work_item\./, "").replace(/_/g, " ")}</strong>
                <time dateTime={entry.occurred_at} className="muted small">
                  {formatDateTime(entry.occurred_at)}
                </time>
              </div>
              {entry.reason && <div className="muted small">{entry.reason}</div>}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- Progress

export function ProgressLog({ api, item, busy, commit }: DetailTabContext) {
  const [percent, setPercent] = useState(String(item.progress?.percent ?? ""));
  const [note, setNote] = useState("");
  const [error, setError] = useState("");

  async function report() {
    const value = Number(percent);
    if (!Number.isInteger(value) || value < 0 || value > 100) {
      setError("Enter a whole percentage from 0 to 100.");
      return;
    }
    setError("");
    const saved = await commit(
      (current) => api.reportProgress(current, value, note.trim()),
      `Progress reported at ${value}%.`,
    );
    if (saved) setNote("");
  }

  return (
    <section className="tab-section">
      <h3>Progress</h3>
      <p className="muted small">
        {item.progress
          ? `${item.progress.percent}% reported ${formatDateTime(item.progress.reported_at)}${
              item.progress.note ? ` — ${item.progress.note}` : ""
            }`
          : "No progress reported yet."}
      </p>
      {error && (
        <Alert title="Check the progress" tone="warning">
          {error}
        </Alert>
      )}
      <div className="inline-row">
        <TextField
          label="Percent complete"
          name="percent"
          type="number"
          min={0}
          max={100}
          value={percent}
          onChange={(event) => setPercent(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="Note"
          name="progress_note"
          value={note}
          onChange={(event) => setNote(event.target.value)}
          disabled={busy}
        />
        <Button variant="secondary" disabled={busy || percent === ""} onPress={() => void report()}>
          Report progress
        </Button>
      </div>
      {item.progress && (
        <Button
          variant="ghost"
          size="sm"
          disabled={busy}
          onPress={() =>
            void commit((current) => api.clearProgress(current), "Progress cleared.")
          }
        >
          Clear progress
        </Button>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- Owner

export function OwnerSection({ api, workspaceId, item, busy }: DetailTabContext) {
  const queryClient = useQueryClient();
  const owner = useQuery({
    queryKey: queryKeys.owner(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.owner(workspaceId, item.id, signal),
  });
  const actors = useQuery({
    queryKey: queryKeys.actors(workspaceId),
    queryFn: ({ signal }) => api.listActors(workspaceId, signal),
    // Someone may have been added since the page loaded, so check again whenever a picker opens.
    staleTime: 0,
  });
  const [actorId, setActorId] = useState("");
  const current = owner.data ?? null;
  const actorName = (id: string) => actors.data?.find((actor) => actor.id === id)?.name ?? "Actor";

  if (owner.isPending) return <Skeleton variant="line" />;
  if (owner.isError)
    return (
      <Alert title="Could not load the owner" tone="danger">
        {errorMessage(owner.error)}
      </Alert>
    );

  return (
    <section className="tab-section">
      <h3>Owner</h3>
      <p>
        {current ? (
          <>
            <strong>{actorName(current.actor_id)}</strong> <Badge>Owner</Badge>
          </>
        ) : (
          <span className="muted">No accountable owner.</span>
        )}
      </p>
      <Select
        label={current ? "Transfer to" : "Owner"}
        options={(actors.data ?? [])
          .filter((actor) => actor.active && actor.id !== current?.actor_id)
          .map((actor) => ({ id: actor.id, label: actor.name }))}
        value={actorId || null}
        onChange={setActorId}
        disabled={busy || actors.isPending}
        placeholder="Choose an actor"
      />
      <div className="button-row">
        {!current ? (
          <Button
            variant="secondary"
            disabled={busy || !actorId}
            onPress={() =>
              void api
                .setOwner(item, actorId, null)
                .then(() => {
                  setActorId("");
                  refreshAfter(queryClient, workspaceId, "assignments", item.id);
                  notify("Owner set.");
                })
                .catch(reportError)
            }
          >
            Set owner
          </Button>
        ) : (
          <>
            <Button
              variant="secondary"
              disabled={busy || !actorId}
              onPress={() =>
                void api
                  .transferOwner(item, actorId, current)
                  .then(() => {
                    setActorId("");
                    refreshAfter(queryClient, workspaceId, "assignments", item.id);
                    notify("Ownership transferred.");
                  })
                  .catch(reportError)
              }
            >
              Transfer
            </Button>
            <Button
              variant="ghost"
              disabled={busy}
              onPress={() =>
                void api
                  .clearOwner(item, current)
                  .then(() => {
                    refreshAfter(queryClient, workspaceId, "assignments", item.id);
                    notify("Owner cleared.");
                  })
                  .catch(reportError)
              }
            >
              Clear owner
            </Button>
          </>
        )}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- Blockers

export function BlockersSection({ api, workspaceId, item, busy }: DetailTabContext) {
  const queryClient = useQueryClient();
  const [showResolved, setShowResolved] = useState(false);
  const blockers = useQuery({
    queryKey: queryKeys.blockers(workspaceId, item.id, item.version, showResolved),
    queryFn: ({ signal }) =>
      api.blockers(workspaceId, item.id, showResolved ? "any" : "active", signal),
  });
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [resolution, setResolution] = useState<Record<string, string>>({});

  function refresh() {
    refreshAfter(queryClient, workspaceId, "blockers", item.id);
  }

  return (
    <section className="tab-section">
      <div className="row-between">
        <h3>Blockers</h3>
        <Button variant="ghost" size="sm" onPress={() => setShowResolved(!showResolved)}>
          {showResolved ? "Hide resolved" : "Show resolved"}
        </Button>
      </div>
      {blockers.isError && (
        <Alert title="Could not load blockers" tone="danger">
          {errorMessage(blockers.error)}
        </Alert>
      )}
      {blockers.data && blockers.data.items.length === 0 && (
        <p className="muted">No blockers recorded.</p>
      )}
      <ul className="plain-list">
        {blockers.data?.items.map((blocker) => {
          const resolved = Boolean(blocker.resolved_at);
          return (
            <li key={blocker.id}>
              <div className="row-between">
                <span>
                  <strong>{blocker.title}</strong>{" "}
                  <Badge tone={resolved ? "success" : "warning"}>
                    {resolved ? "Resolved" : "Open"}
                  </Badge>
                </span>
              </div>
              {blocker.description && <p className="muted small">{blocker.description}</p>}
              {resolved && blocker.resolution_reason && (
                <p className="muted small">Resolved: {blocker.resolution_reason}</p>
              )}
              <div className="inline-row">
                <TextField
                  label={resolved ? "Reopen reason" : "Resolution"}
                  hideLabel
                  name={`resolution-${blocker.id}`}
                  value={resolution[blocker.id] ?? ""}
                  onChange={(event) =>
                    setResolution({ ...resolution, [blocker.id]: event.target.value })
                  }
                  disabled={busy}
                />
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy}
                  onPress={() => {
                    const reason = resolution[blocker.id] ?? "";
                    const call = resolved
                      ? api.reopenBlocker(workspaceId, blocker, reason)
                      : api.resolveBlocker(workspaceId, blocker, reason);
                    void call
                      .then(() => {
                        notify(resolved ? "Blocker reopened." : "Blocker resolved.");
                        refresh();
                      })
                      .catch(reportError);
                  }}
                >
                  {resolved ? "Reopen" : "Resolve"}
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
      <form
        className="tab-stack"
        onSubmit={(event) => {
          event.preventDefault();
          if (!title.trim()) return;
          void api
            .createBlocker(item, title.trim(), description.trim())
            .then(() => {
              setTitle("");
              setDescription("");
              notify("Blocker added.");
              refresh();
            })
            .catch(reportError);
        }}
      >
        <TextField
          label="Blocked by"
          name="blocker_title"
          placeholder="What is in the way?"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          disabled={busy}
        />
        <Textarea
          label="Details"
          hint="Optional."
          name="blocker_description"
          rows={2}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        <div className="form-actions">
          <Button type="submit" variant="secondary" disabled={busy || !title.trim()}>
            Add blocker
          </Button>
        </div>
      </form>
    </section>
  );
}

// ---------------------------------------------------------------- Outcome

export function OutcomeTab({ api, workspaceId, item, busy }: DetailTabContext) {
  const queryClient = useQueryClient();
  const verification = useQuery({
    queryKey: queryKeys.verification(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.verification(workspaceId, item.id, signal),
  });
  const acceptance = useQuery({
    queryKey: queryKeys.acceptance(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.acceptance(workspaceId, item.id, signal),
  });
  const result = useQuery({
    queryKey: queryKeys.latestResult(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.latestResult(workspaceId, item.id, signal),
  });
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [resultSummary, setResultSummary] = useState("");
  const [resultDetails, setResultDetails] = useState("");
  const [resultLimits, setResultLimits] = useState("");
  const [assessment, setAssessment] = useState<AssessmentResult>("achieved");
  const [rationale, setRationale] = useState("");
  const [assessSummary, setAssessSummary] = useState("");
  const [evidenceKind, setEvidenceKind] = useState<EvidenceKind>("test_result");
  const [evidenceTitle, setEvidenceTitle] = useState("");
  const [evidenceSummary, setEvidenceSummary] = useState("");
  const [selectedEvidence, setSelectedEvidence] = useState<Set<string>>(new Set());
  const [evidenceCriteria, setEvidenceCriteria] = useState<Set<string>>(new Set());
  const criteria = useQuery({
    queryKey: queryKeys.criteria(workspaceId, item.id, item.version, false),
    queryFn: ({ signal }) => api.listCriteria(workspaceId, item.id, false, signal),
  });
  const activeCriteria = criteria.data?.items.filter((entry) => !entry.removed_at) ?? [];
  const evidence = useQuery({
    queryKey: queryKeys.evidence(workspaceId, item.id, item.version),
    queryFn: ({ signal }) => api.listEvidence(workspaceId, item.id, item.definition_revision, signal),
  });

  if (verification.isPending || acceptance.isPending || result.isPending)
    return <Skeleton variant="title" />;
  const failure = verification.error ?? acceptance.error ?? result.error;
  if (failure)
    return (
      <Alert
        title={isForbidden(failure) ? "Outcomes are not available" : "Could not load the outcome"}
        tone={isForbidden(failure) ? "info" : "danger"}
      >
        {isForbidden(failure)
          ? "Outcome verification needs the history read capability for this credential."
          : errorMessage(failure)}
      </Alert>
    );

  const verif = verification.data;
  const accept = acceptance.data;
  const latest = result.data;
  const record = accept?.record ?? null;
  const canDecide = Boolean(latest && verif?.outcome_assessment_id);

  function refresh() {
    refreshAfter(queryClient, workspaceId, "outcomes", item.id);
  }

  function registerEvidence() {
    if (!evidenceTitle.trim() || !evidenceSummary.trim()) return;
    void api
      .registerEvidence(item, {
        kind: evidenceKind,
        title: evidenceTitle.trim(),
        summary: evidenceSummary.trim(),
        claim: "supporting",
        work_result_id: latest?.id ?? null,
        criterion_ids: [...evidenceCriteria],
      })
      .then((created) => {
        setEvidenceTitle("");
        setEvidenceSummary("");
        setEvidenceCriteria(new Set());
        setSelectedEvidence(new Set([...selectedEvidence, created.id]));
        notify("Evidence registered.");
        refresh();
      })
      .catch(reportError);
  }

  function recordResult() {
    if (!resultSummary.trim()) return;
    void api
      .recordResult(item, {
        summary: resultSummary.trim(),
        details: resultDetails.trim(),
        limitations: resultLimits
          .split("\n")
          .map((line) => line.trim())
          .filter(Boolean),
      })
      .then(() => {
        setResultSummary("");
        setResultDetails("");
        setResultLimits("");
        notify("Result recorded.");
        refresh();
      })
      .catch(reportError);
  }

  function assess() {
    if (!latest || !rationale.trim()) return;
    void api
      .assessOutcome(item, {
        result: assessment,
        rationale: rationale.trim(),
        summary: assessSummary.trim(),
        work_result_id: latest.id,
        expected_assessment_id: verif?.outcome_assessment_id ?? null,
        definition_revision: item.definition_revision,
        evidence_ids: [...selectedEvidence],
      })
      .then(() => {
        setRationale("");
        setAssessSummary("");
        setSelectedEvidence(new Set());
        notify("Outcome assessed.");
        refresh();
      })
      .catch(reportError);
  }

  function decide(decision: "accept" | "reject" | "accept-with-exception") {
    if (!latest || !verif?.outcome_assessment_id) return;
    if (decision !== "accept" && !reason.trim()) {
      setError("A reason is required for this decision.");
      return;
    }
    setError("");
    void api
      .decideAcceptance(item, decision, {
        definition_revision: verif.definition_revision,
        expected_acceptance_id: record?.id ?? null,
        outcome_assessment_id: verif.outcome_assessment_id,
        work_result_id: latest.id,
        reason: reason.trim(),
      })
      .then(() => {
        setReason("");
        notify(
          decision === "accept"
            ? "Outcome accepted."
            : decision === "reject"
              ? "Outcome rejected."
              : "Outcome accepted with an exception.",
        );
        refresh();
      })
      .catch(reportError);
  }

  return (
    <div className="tab-stack">
      <CriteriaSection api={api} workspaceId={workspaceId} item={item} busy={busy} />
      <section className="tab-section">
        <h3>Verification</h3>
        <p>
          <Badge tone={verif?.status === "verified" ? "success" : "neutral"}>
            {verif?.status.replace(/_/g, " ") ?? "unknown"}
          </Badge>
        </p>
        {verif && (
          <p className="muted small">
            {verif.satisfied_required_count} of {verif.required_criteria_count} required criteria
            satisfied
            {verif.unsatisfied_required_count > 0 &&
              ` · ${verif.unsatisfied_required_count} unsatisfied`}
            {verif.stale_required_count > 0 && ` · ${verif.stale_required_count} stale`}
            {verif.unassessed_required_count > 0 &&
              ` · ${verif.unassessed_required_count} not assessed`}
          </p>
        )}
        {verif && verif.diagnostics.length > 0 && (
          <ul className="plain-list small">
            {verif.diagnostics.map((diagnostic, index) => (
              <li key={`${diagnostic.kind}-${index}`} className="muted">
                {diagnostic.kind.replace(/_/g, " ").toLowerCase()}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="tab-section">
        <h3>Acceptance</h3>
        <p>
          <Badge tone={accept?.state === "accepted" ? "success" : "neutral"}>
            {accept?.state.replace(/_/g, " ") ?? "not decided"}
          </Badge>
        </p>
        {record && (
          <p className="muted small">
            {record.decision} {formatDateTime(record.decided_at)}
            {record.reason ? ` — ${record.reason}` : ""}
          </p>
        )}
        {latest ? (
          <p className="muted small">
            Latest result: {latest.summary} ({formatDateTime(latest.reported_at)})
          </p>
        ) : (
          <p className="muted small">No work result has been recorded yet.</p>
        )}
        {!verif?.outcome_assessment_id && (
          <p className="muted small">Assess the outcome before deciding acceptance.</p>
        )}
      </section>

      <form
        className="tab-section"
        onSubmit={(event) => {
          event.preventDefault();
          recordResult();
        }}
      >
        <h3>Record a result</h3>
        <p className="muted small">
          What was produced at definition revision {item.definition_revision}.
        </p>
        <TextField
          label="Summary"
          name="result_summary"
          value={resultSummary}
          onChange={(event) => setResultSummary(event.target.value)}
          disabled={busy}
        />
        <Textarea
          label="Details"
          hint="Optional."
          name="result_details"
          rows={3}
          value={resultDetails}
          onChange={(event) => setResultDetails(event.target.value)}
          disabled={busy}
        />
        <Textarea
          label="Limitations"
          hint="One per line. Optional."
          name="result_limitations"
          rows={2}
          value={resultLimits}
          onChange={(event) => setResultLimits(event.target.value)}
          disabled={busy}
        />
        <div className="form-actions">
          <Button type="submit" variant="secondary" disabled={busy || !resultSummary.trim()}>
            Record result
          </Button>
        </div>
      </form>

      <form
        className="tab-section"
        onSubmit={(event) => {
          event.preventDefault();
          assess();
        }}
      >
        <h3>Assess the outcome</h3>
        <p className="muted small">
          {latest
            ? `Against the latest result from ${formatDateTime(latest.reported_at)}.`
            : "Record a result first. An assessment is made against it."}
        </p>
        <fieldset className="stack evidence-picker">
          <legend>Evidence to attach</legend>
          {evidence.data?.items.length === 0 && (
            <p className="muted small">
              No evidence for definition revision {item.definition_revision}. Evidence from earlier
              revisions must be registered again. An achieved result needs at least one.
            </p>
          )}
          {evidence.data?.items.map((entry) => (
            <Checkbox
              key={entry.id}
              label={`${entry.title} (${entry.kind.replace(/_/g, " ")})`}
              isSelected={selectedEvidence.has(entry.id)}
              onChange={(checked) => {
                const next = new Set(selectedEvidence);
                if (checked) next.add(entry.id);
                else next.delete(entry.id);
                setSelectedEvidence(next);
              }}
              disabled={busy}
            />
          ))}
        </fieldset>
        <Select
          label="Result"
          options={ASSESSMENT_RESULTS.map((value) => ({ id: value, label: ASSESSMENT_LABELS[value] }))}
          value={assessment}
          onChange={(value) => setAssessment(value as AssessmentResult)}
          disabled={busy || !latest}
        />
        <Textarea
          label="Rationale"
          hint="Why this result follows from the evidence."
          name="rationale"
          rows={2}
          value={rationale}
          onChange={(event) => setRationale(event.target.value)}
          disabled={busy || !latest}
        />
        <TextField
          label="Summary"
          hint="Optional."
          name="assessment_summary"
          value={assessSummary}
          onChange={(event) => setAssessSummary(event.target.value)}
          disabled={busy || !latest}
        />
        <div className="form-actions">
          <Button
            type="submit"
            variant="secondary"
            disabled={busy || !latest || !rationale.trim()}
          >
            Save assessment
          </Button>
        </div>
      </form>

      <form
        className="tab-section"
        onSubmit={(event) => {
          event.preventDefault();
          registerEvidence();
        }}
      >
        <h3>Register evidence</h3>
        <p className="muted small">
          Evidence is what an assessment rests on. Registered evidence is selected for the next assessment.
        </p>
        <Select
          label="Kind"
          options={EVIDENCE_KINDS.map((value) => ({ id: value, label: value.replace(/_/g, " ") }))}
          value={evidenceKind}
          onChange={(value) => setEvidenceKind(value as EvidenceKind)}
          disabled={busy}
        />
        <TextField
          label="Title"
          name="evidence_title"
          value={evidenceTitle}
          onChange={(event) => setEvidenceTitle(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="Summary"
          hint="What the evidence shows. Required."
          name="evidence_summary"
          value={evidenceSummary}
          onChange={(event) => setEvidenceSummary(event.target.value)}
          disabled={busy}
        />
        <fieldset className="stack evidence-picker">
          <legend>Supports criteria</legend>
          {activeCriteria.length === 0 && (
            <p className="muted small">Add criteria to link evidence to them. Unlinked evidence cannot assess a criterion.</p>
          )}
          {activeCriteria.map((entry) => (
            <Checkbox
              key={entry.id}
              label={entry.title}
              isSelected={evidenceCriteria.has(entry.id)}
              onChange={(checked) => {
                const next = new Set(evidenceCriteria);
                if (checked) next.add(entry.id);
                else next.delete(entry.id);
                setEvidenceCriteria(next);
              }}
              disabled={busy}
            />
          ))}
        </fieldset>
        <div className="form-actions">
          <Button
            type="submit"
            variant="secondary"
            disabled={busy || !evidenceTitle.trim() || !evidenceSummary.trim()}
          >
            Register evidence
          </Button>
        </div>
      </form>

      {error && (
        <Alert title="Add a reason" tone="warning">
          {error}
        </Alert>
      )}
      <div className="tab-section">
        <TextField
          label="Decision reason"
          hint="Required for rejection and exceptions."
          name="decision_reason"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          disabled={busy}
        />
        <div className="button-row">
          <Button variant="primary" disabled={busy || !canDecide} onPress={() => decide("accept")}>
            Accept
          </Button>
          <Button variant="secondary" disabled={busy || !canDecide} onPress={() => decide("accept-with-exception")}>
            Accept with exception
          </Button>
          <Button variant="ghost" disabled={busy || !canDecide} onPress={() => decide("reject")}>
            Reject
          </Button>
          {record && record.decision === "accepted" && (
            <Button
              variant="ghost"
              disabled={busy}
              onPress={() =>
                void api
                  .withdrawAcceptance(item, record.id, reason.trim())
                  .then(() => {
                    setReason("");
                    notify("Acceptance withdrawn.");
                    refresh();
                  })
                  .catch(reportError)
              }
            >
              Withdraw acceptance
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
