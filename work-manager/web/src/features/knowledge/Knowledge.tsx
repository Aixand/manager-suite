import { queryKeys, refreshAfter } from "../../shared/cache";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import type {
  AssumptionAssessment,
  DecisionRecord,
  ExternalReference,
  ExternalReferenceInput,
  KnowledgeCreateBody,
  KnowledgeKind,
  KnowledgeRecord,
  RiskStatus,
  WorkManagerApi,
} from "../../api";
import { errorMessage, isVersionConflict } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { SegmentedControl } from "../../bbb/components/SegmentedControl/SegmentedControl";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { EmptyState } from "../../bbb/components/EmptyState/EmptyState";
import { NativeSelect } from "../../bbb/components/NativeSelect/NativeSelect";
import { Select } from "../../bbb/components/Select/Select";
import { Skeleton } from "../../bbb/components/Skeleton/Skeleton";
import { Table } from "../../bbb/components/Table/Table";
import { TextField } from "../../bbb/components/TextField/TextField";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { ItemLabels } from "../labels/ItemLabels";
import { formatDate } from "../../shared/format";
import { notify } from "../../shared/toast";

type Section = "decisions" | "knowledge";

const knowledgeKinds: { id: KnowledgeKind; label: string }[] = [
  { id: "document", label: "Document" },
  { id: "note", label: "Note" },
  { id: "finding", label: "Finding" },
  { id: "assumption", label: "Assumption" },
  { id: "risk", label: "Risk" },
];
const decisionTypes = [
  "architecture",
  "technical",
  "product",
  "design",
  "operational",
  "scope",
  "process",
  "business",
  "general",
] as const;
const riskStatuses: RiskStatus[] = ["identified", "monitoring", "mitigated", "accepted", "closed"];
const assessments: AssumptionAssessment[] = ["unassessed", "supported", "contradicted"];
const referenceKinds = ["document", "repository", "commit", "pull_request", "issue", "artifact", "specification", "file", "other"] as const;

const statusTone: Record<string, "neutral" | "accent" | "success" | "warning"> = {
  proposed: "accent",
  accepted: "success",
  rejected: "warning",
  superseded: "neutral",
};

function humanize(value: string): string {
  return value.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());
}

/** Reads one kind-specific field of a knowledge record as text. */
function detailText(record: { details: object }, key: string): string {
  const value = (record.details as Record<string, unknown>)[key];
  return value === undefined || value === null ? "" : String(value);
}

function dateToIso(value: string): string | undefined {
  return value ? `${value}T00:00:00Z` : undefined;
}

/** Knowledge records and decisions: the shared memory of the workspace. */
export function KnowledgeView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [section, setSection] = useState<Section>("decisions");
  return (
    <div className="stack">
      <SegmentedControl
        label="Knowledge section"
        size="md"
        value={section}
        onChange={(next) => setSection(next as typeof section)}
        options={[
          { value: "decisions", label: "Decisions" },
          { value: "knowledge", label: "Knowledge records" },
        ]}
      />
      {section === "decisions" ? (
        <DecisionsSection api={api} workspaceId={workspaceId} />
      ) : (
        <KnowledgeSection api={api} workspaceId={workspaceId} />
      )}
    </div>
  );
}

function DecisionsSection({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const queryClient = useQueryClient();
  const decisions = useQuery({
    queryKey: queryKeys.decisions(workspaceId),
    queryFn: ({ signal }) => api.listDecisions(workspaceId, 0, signal),
  });
  const rows = decisions.data?.items ?? [];

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            Decisions record a choice, why it was made, and whether it stands. A proposed decision is
            accepted, rejected, or later superseded by a newer one.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)}>
            Propose a decision
          </Button>
        </div>
        {decisions.isError && (
          <Alert title="Could not load decisions" tone="danger">
            {errorMessage(decisions.error)}
          </Alert>
        )}
        {decisions.isPending && <Skeleton variant="title" />}
        {decisions.data && (
          <Table<DecisionRecord>
            label="Decisions"
            rows={rows}
            columns={[
              {
                id: "title",
                label: "Title",
                rowHeader: true,
                renderCell: (record) => (
                  <button className="link-button" type="button" onClick={() => setSelectedId(record.id)}>
                    <strong>{record.title}</strong>
                  </button>
                ),
              },
              {
                id: "status",
                label: "Status",
                renderCell: (record) => (
                  <Badge tone={statusTone[record.details.status] ?? "neutral"}>{humanize(record.details.status)}</Badge>
                ),
              },
              {
                id: "type",
                label: "Type",
                renderCell: (record) => <span className="muted small">{humanize(record.details.decision_type)}</span>,
              },
            ]}
            getRowId={(record) => record.id}
            getRowLabel={(record) => record.title}
            emptyState={<EmptyState icon="file-text" title="No decisions yet" description="Propose one to record a choice and its reasons." />}
          />
        )}
        {decisions.data?.has_more && <p className="muted small">Showing the first {rows.length}.</p>}
      </div>
      <aside className="split-side" aria-label="Selected decision">
        {selectedId ? (
          <DecisionPanel
            key={selectedId}
            api={api}
            workspaceId={workspaceId}
            recordId={selectedId}
            decisions={rows}
            onChanged={() => refreshAfter(queryClient, workspaceId, "knowledge")}
          />
        ) : (
          <p className="muted">Choose a decision to read it, accept or reject it, or supersede it.</p>
        )}
      </aside>
      {creating && (
        <ProposeDecision
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(record) => {
            setCreating(false);
            setSelectedId(record.id);
            refreshAfter(queryClient, workspaceId, "knowledge");
            notify(`Proposed ${record.title}.`);
          }}
        />
      )}
    </div>
  );
}

function DecisionPanel({
  api,
  workspaceId,
  recordId,
  decisions,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  recordId: string;
  decisions: DecisionRecord[];
  onChanged: () => void;
}) {
  const record = useQuery({
    queryKey: queryKeys.decision(workspaceId, recordId),
    queryFn: ({ signal }) => api.getDecision(workspaceId, recordId, signal),
  });
  useEffect(() => {
    if (record.data) setRationaleDraft(detailText(record.data, "rationale"));
    // Reset the draft only when a newer version of the decision arrives.
  }, [record.data?.version]);
  const revisions = useQuery({
    queryKey: queryKeys.decisionRevisions(workspaceId, recordId),
    queryFn: ({ signal }) => api.decisionRevisions(workspaceId, recordId, signal),
  });
  const [reason, setReason] = useState("");
  const [rationaleDraft, setRationaleDraft] = useState("");
  const [replacementId, setReplacementId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (record.isPending) return <Skeleton variant="title" />;
  if (record.isError) {
    return (
      <Alert title="Could not load the decision" tone="danger">
        {errorMessage(record.error)}
      </Alert>
    );
  }
  const current = record.data;
  const status = detailText(current, "status");

  const replacements = decisions.filter((entry) => entry.id !== current.id && entry.details.status !== "superseded");

  async function act(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    try {
      await action();
      setReason("");
      await record.refetch();
      onChanged();
      notify(done);
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This decision changed since you opened it. Reselect it." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <h2 className="side-title">{current.title}</h2>
      <p>
        <Badge tone={statusTone[status] ?? "neutral"}>{humanize(status)}</Badge>{" "}
        <span className="muted small">{humanize(detailText(current, "decision_type"))}</span>
      </p>
      {error && (
        <Alert title="Could not change the decision" tone="danger">
          {error}
        </Alert>
      )}
      {current.summary && <p>{current.summary}</p>}
      <dl className="facts">
        <dt>Decision</dt>
        <dd>{detailText(current, "decision")}</dd>
        {detailText(current, "context") && (
          <>
            <dt>Context</dt>
            <dd>{detailText(current, "context")}</dd>
          </>
        )}
        {detailText(current, "rationale") && (
          <>
            <dt>Rationale</dt>
            <dd>{detailText(current, "rationale")}</dd>
          </>
        )}
        {detailText(current, "rejection_reason") && (
          <>
            <dt>Rejected because</dt>
            <dd>{detailText(current, "rejection_reason")}</dd>
          </>
        )}
      </dl>

      {status === "proposed" && (
        <section className="stack" aria-label="Decide">
          <Textarea
            label="Rationale"
            hint="Accepting needs a rationale saved on the decision first."
            name="decision_rationale_edit"
            rows={2}
            value={rationaleDraft}
            onChange={(event) => setRationaleDraft(event.target.value)}
            disabled={busy}
          />
          <div>
            <Button
              variant="secondary"
              disabled={busy || rationaleDraft.trim() === detailText(current, "rationale")}
              onPress={() =>
                void act(
                  () =>
                    api.updateDecisionDraft(current, {
                      details: {
                        decision: detailText(current, "decision"),
                        context: detailText(current, "context"),
                        rationale: rationaleDraft.trim(),
                        decision_type: detailText(current, "decision_type"),
                        constraints: (current.details.constraints as string[] | undefined) ?? [],
                        alternatives: (current.details.alternatives as never[] | undefined) ?? [],
                      },
                    }),
                  "Rationale saved.",
                )
              }
            >
              Save rationale
            </Button>
          </div>
          <TextField label="Reason" hint="Optional. Stored with the decision." name="decision_reason" value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} />
          <div className="inline-row">
            <Button variant="primary" onPress={() => void act(() => api.decisionTransition(current, "accept", reason || null), "Decision accepted.")} disabled={busy || !detailText(current, "rationale")}>
              Accept
            </Button>
            <Button variant="danger" onPress={() => void act(() => api.decisionTransition(current, "reject", reason || null), "Decision rejected.")} disabled={busy}>
              Reject
            </Button>
          </div>
        </section>
      )}
      {status === "rejected" && (
        <div>
          <Button variant="secondary" onPress={() => void act(() => api.decisionTransition(current, "reopen", null), "Decision reopened.")} disabled={busy}>
            Reopen as proposed
          </Button>
        </div>
      )}
      {status === "accepted" && (
        <section className="stack" aria-label="Supersede">
          <h3 className="section-title">Supersede</h3>
          <p className="muted small">Replace this decision with a newer one. The old one stays in the record.</p>
          {replacements.length === 0 ? (
            <p className="muted">There is no other decision to replace it with yet.</p>
          ) : (
            <>
              <Select
                label="Replaced by"
                options={replacements.map((entry) => ({ id: entry.id, label: entry.title }))}
                value={replacementId || null}
                onChange={setReplacementId}
                placeholder="Choose the replacement"
                disabled={busy}
              />
              <TextField label="Reason" name="supersede_reason" value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} />
              <div>
                <Button
                  variant="danger"
                  disabled={busy || !replacementId}
                  onPress={() => {
                    const replacement = replacements.find((entry) => entry.id === replacementId);
                    if (replacement) void act(() => api.supersedeDecision(current, replacement, reason || null), "Decision superseded.");
                  }}
                >
                  Supersede this decision
                </Button>
              </div>
            </>
          )}
        </section>
      )}

      <ItemLabels api={api} subject={{ workspaceId, kind: "knowledge_record", id: current.id, version: current.version }} />
      <ReferencesSection api={api} record={current} />

      <section className="stack" aria-label="Revisions">
        <h3 className="section-title">Revisions</h3>
        {revisions.isPending && <Skeleton variant="line" />}
        {revisions.data && revisions.data.items.length === 0 && <p className="muted">No revisions recorded.</p>}
        {revisions.data && revisions.data.items.length > 0 && (
          <ul className="plain-list">
            {revisions.data.items.map((entry) => (
              <li key={entry.content_revision} className="row-between">
                <span>
                  Revision {entry.content_revision} <span className="muted small">{formatDate(entry.recorded_at)}</span>
                </span>
                <span className="muted small">{entry.reason ?? ""}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function ProposeDecision({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (record: DecisionRecord) => void;
}) {
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [decision, setDecision] = useState("");
  const [context, setContext] = useState("");
  const [rationale, setRationale] = useState("");
  const [decisionType, setDecisionType] = useState<(typeof decisionTypes)[number]>("general");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [idempotencyKey] = useState(() => crypto.randomUUID());

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!title.trim() || !decision.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      onCreated(
        await api.createDecision(
          workspaceId,
          {
            title: title.trim(),
            summary,
            details: { decision: decision.trim(), context, rationale, decision_type: decisionType, constraints: [], alternatives: [] },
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
      title="Propose a decision"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not propose the decision" tone="danger">
            {error}
          </Alert>
        )}
        <TextField label="Title" name="decision_title" value={title} onChange={(event) => setTitle(event.target.value)} required disabled={busy} />
        <Select
          label="Type"
          options={decisionTypes.map((value) => ({ id: value, label: humanize(value) }))}
          value={decisionType}
          onChange={(value) => setDecisionType(value as (typeof decisionTypes)[number])}
          disabled={busy}
        />
        <Textarea label="The decision" name="decision_text" rows={2} value={decision} onChange={(event) => setDecision(event.target.value)} required disabled={busy} />
        <Textarea label="Context" hint="Optional." name="decision_context" rows={2} value={context} onChange={(event) => setContext(event.target.value)} disabled={busy} />
        <Textarea label="Rationale" hint="Optional." name="decision_rationale" rows={2} value={rationale} onChange={(event) => setRationale(event.target.value)} disabled={busy} />
        <TextField label="Summary" hint="Optional, one line." name="decision_summary" value={summary} onChange={(event) => setSummary(event.target.value)} disabled={busy} />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !title.trim() || !decision.trim()}>
            {busy ? "Proposing…" : "Propose"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

function KnowledgeSection({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [kind, setKind] = useState<KnowledgeKind | "">("");
  const [offset, setOffset] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const queryClient = useQueryClient();
  const records = useQuery({
    queryKey: queryKeys.knowledge(workspaceId, kind, offset),
    queryFn: ({ signal }) => api.listKnowledge(workspaceId, kind, offset, signal),
  });
  const summary = useQuery({
    queryKey: queryKeys.knowledgeSummary(workspaceId),
    queryFn: ({ signal }) => api.knowledgeSummary(workspaceId, signal),
  });
  const rows = records.data?.items ?? [];

  return (
    <div className="split-view">
      <div className="split-main stack">
        <div className="row-between">
          <p className="muted">
            Documents, notes, findings, assumptions, and risks. Turn a finding into work, or track a risk
            until it is mitigated.
          </p>
          <Button variant="secondary" onPress={() => setCreating(true)}>
            New record
          </Button>
        </div>
        {summary.data && (
          <p className="muted small">
            {summary.data.total} active record{summary.data.total === 1 ? "" : "s"}
            {" · "}
            {Object.entries(summary.data.by_kind)
              .map(([name, count]) => `${count} ${name}`)
              .join(" · ")}
          </p>
        )}
        <NativeSelect
          label="Kind"
          value={kind}
          onChange={(event) => {
            setKind(event.target.value as KnowledgeKind | "");
            setOffset(0);
          }}
        >
          <option value="">All kinds</option>
          <option value="decision">Decision</option>
          {knowledgeKinds.map((entry) => (
            <option key={entry.id} value={entry.id}>
              {entry.label}
            </option>
          ))}
          <option value="note">Note</option>
        </NativeSelect>
        {records.isError && (
          <Alert title="Could not load knowledge records" tone="danger">
            {errorMessage(records.error)}
          </Alert>
        )}
        {records.isPending && <Skeleton variant="title" />}
        {records.data && (
          <Table<KnowledgeRecord>
            label="Knowledge records"
            rows={rows}
            columns={[
              {
                id: "title",
                label: "Title",
                rowHeader: true,
                renderCell: (record) => (
                  <button className="link-button" type="button" onClick={() => setSelectedId(record.id)}>
                    <strong>{record.title}</strong>
                  </button>
                ),
              },
              {
                id: "kind",
                label: "Kind",
                renderCell: (record) => <Badge>{humanize(record.kind)}</Badge>,
              },
              {
                id: "updated",
                label: "Updated",
                align: "end",
                renderCell: (record) => <span className="muted small">{formatDate(record.updated_at)}</span>,
              },
            ]}
            getRowId={(record) => record.id}
            getRowLabel={(record) => record.title}
            emptyState={<EmptyState icon="file-text" title="No records" description="Add a document, finding, assumption, or risk." />}
          />
        )}
        {records.data && (records.data.has_more || offset > 0) && (
          <div className="inline-row">
            <Button variant="ghost" onPress={() => setOffset(Math.max(0, offset - 50))} disabled={offset === 0}>
              Previous
            </Button>
            <Button variant="ghost" onPress={() => setOffset(offset + 50)} disabled={!records.data.has_more}>
              Next
            </Button>
          </div>
        )}
      </div>
      <aside className="split-side" aria-label="Selected record">
        {selectedId ? (
          <KnowledgePanel
            key={selectedId}
            api={api}
            workspaceId={workspaceId}
            recordId={selectedId}
            onChanged={() => refreshAfter(queryClient, workspaceId, "knowledge")}
          />
        ) : (
          <p className="muted">Choose a record to read it, change its status, or manage its references.</p>
        )}
      </aside>
      {creating && (
        <CreateKnowledge
          api={api}
          workspaceId={workspaceId}
          onClose={() => setCreating(false)}
          onCreated={(record) => {
            setCreating(false);
            setSelectedId(record.id);
            refreshAfter(queryClient, workspaceId, "knowledge");
            notify(`Added ${record.title}.`);
          }}
        />
      )}
    </div>
  );
}

function KnowledgePanel({
  api,
  workspaceId,
  recordId,
  onChanged,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  recordId: string;
  onChanged: () => void;
}) {
  const queryClient = useQueryClient();
  const record = useQuery({
    queryKey: queryKeys.knowledgeRecord(workspaceId, recordId),
    queryFn: ({ signal }) => api.getKnowledge(workspaceId, recordId, signal),
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [riskStatus, setRiskStatus] = useState<RiskStatus | "">("");
  const [assessment, setAssessment] = useState<AssumptionAssessment | "">("");
  const [reason, setReason] = useState("");
  const [workTitle, setWorkTitle] = useState("");
  const [workDescription, setWorkDescription] = useState("");
  const [workKey] = useState(() => crypto.randomUUID());

  if (record.isPending) return <Skeleton variant="title" />;
  if (record.isError) {
    return (
      <Alert title="Could not load the record" tone="danger">
        {errorMessage(record.error)}
      </Alert>
    );
  }
  const current = record.data;
  const archived = Boolean(current.archived_at);

  async function act(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    try {
      await action();
      setReason("");
      await record.refetch();
      onChanged();
      notify(done);
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This record changed since you opened it. Reselect it." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <h2 className="side-title">{current.title}</h2>
      <p>
        <Badge>{humanize(current.kind)}</Badge> {archived && <Badge tone="warning">Archived</Badge>}
      </p>
      {error && (
        <Alert title="Could not change the record" tone="danger">
          {error}
        </Alert>
      )}
      {current.summary && <p>{current.summary}</p>}
      {current.content && <p className="pre-wrap">{current.content}</p>}
      {current.kind === "finding" && (
        <dl className="facts">
          <dt>Observation</dt>
          <dd>{detailText(current, "observation")}</dd>
          {detailText(current, "implications") && (
            <>
              <dt>Implications</dt>
              <dd>{detailText(current, "implications")}</dd>
            </>
          )}
        </dl>
      )}
      {current.kind === "assumption" && (
        <dl className="facts">
          <dt>Statement</dt>
          <dd>{detailText(current, "statement")}</dd>
          <dt>Assessment</dt>
          <dd>{humanize(detailText(current, "assessment"))}</dd>
        </dl>
      )}
      {current.kind === "risk" && (
        <dl className="facts">
          <dt>Statement</dt>
          <dd>{detailText(current, "statement")}</dd>
          <dt>Status</dt>
          <dd>{humanize(detailText(current, "status"))}</dd>
          {detailText(current, "mitigation") && (
            <>
              <dt>Mitigation</dt>
              <dd>{detailText(current, "mitigation")}</dd>
            </>
          )}
        </dl>
      )}

      {current.kind === "assumption" && !archived && (
        <section className="stack" aria-label="Assess assumption">
          <Select
            label="Assess as"
            options={assessments.map((value) => ({ id: value, label: humanize(value) }))}
            value={assessment || null}
            onChange={(value) => setAssessment(value as AssumptionAssessment)}
            placeholder="Choose an assessment"
            disabled={busy}
          />
          <TextField label="Reason" hint="Optional." name="assess_reason" value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} />
          <div>
            <Button disabled={busy || !assessment} onPress={() => assessment && void act(() => api.assessAssumption(current, assessment, reason || null), "Assessment saved.")}>
              Save assessment
            </Button>
          </div>
        </section>
      )}
      {current.kind === "risk" && !archived && (
        <section className="stack" aria-label="Risk status">
          <Select
            label="Risk status"
            options={riskStatuses.map((value) => ({ id: value, label: humanize(value) }))}
            value={riskStatus || null}
            onChange={(value) => setRiskStatus(value as RiskStatus)}
            placeholder="Choose a status"
            disabled={busy}
          />
          <TextField label="Reason" hint="Optional." name="risk_reason" value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} />
          <div>
            <Button disabled={busy || !riskStatus} onPress={() => riskStatus && void act(() => api.setRiskStatus(current, riskStatus, reason || null), "Risk status saved.")}>
              Save status
            </Button>
          </div>
        </section>
      )}
      {current.kind === "finding" && !archived && (
        <form
          className="stack"
          aria-label="Create work from finding"
          onSubmit={(event) => {
            event.preventDefault();
            if (!workTitle.trim()) return;
            void act(async () => {
              const created = await api.createWorkFromKnowledge(current, { title: workTitle.trim(), description: workDescription }, workKey);
              refreshAfter(queryClient, workspaceId, "work");
              return created;
            }, "Work created from the finding.");
          }}
        >
          <h3 className="section-title">Create work from this finding</h3>
          <TextField label="Work title" name="finding_work_title" value={workTitle} onChange={(event) => setWorkTitle(event.target.value)} disabled={busy} />
          <Textarea label="Description" hint="Optional." name="finding_work_description" rows={2} value={workDescription} onChange={(event) => setWorkDescription(event.target.value)} disabled={busy} />
          <div>
            <Button type="submit" variant="secondary" disabled={busy || !workTitle.trim()}>
              Create work
            </Button>
          </div>
        </form>
      )}

      <div className="inline-row">
        {archived ? (
          <Button variant="secondary" onPress={() => void act(() => api.knowledgeLifecycle(current, "unarchive"), "Record restored.")} disabled={busy}>
            Unarchive
          </Button>
        ) : (
          <Button variant="ghost" onPress={() => void act(() => api.knowledgeLifecycle(current, "archive"), "Record archived.")} disabled={busy}>
            Archive
          </Button>
        )}
      </div>

      <ItemLabels api={api} subject={{ workspaceId, kind: "knowledge_record", id: current.id, version: current.version }} />
      <ReferencesSection api={api} record={current} />
    </div>
  );
}

/** External references (documents, issues, commits) attached to a knowledge record or decision. */
function ReferencesSection({ api, record }: { api: WorkManagerApi; record: KnowledgeRecord }) {
  const queryClient = useQueryClient();
  const refs = useQuery({
    queryKey: queryKeys.knowledgeRefs(record.workspace_id, record.id, record.version),
    queryFn: ({ signal }) => api.listReferences(record.workspace_id, record.id, 0, signal),
  });
  const [uri, setUri] = useState("");
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<(typeof referenceKinds)[number]>("document");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function refresh() {
    refreshAfter(queryClient, record.workspace_id, "references");
  }

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!uri.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const reference: ExternalReferenceInput = { uri: uri.trim(), title: title.trim(), kind, description: "", metadata: {} };
      await api.addKnowledgeReference(record, reference);
      setUri("");
      setTitle("");
      refresh();
      notify("Reference added.");
    } catch (failure) {
      setError(isVersionConflict(failure) ? "This record changed. Reselect it and try again." : errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function remove(reference: ExternalReference) {
    setBusy(true);
    setError("");
    try {
      await api.removeKnowledgeReference(record, {
        uri: reference.uri,
        title: reference.title,
        kind: reference.kind,
        description: reference.description,
        metadata: {},
      });
      refresh();
      notify("Reference removed.");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="References">
      <h3 className="section-title">References</h3>
      {error && (
        <Alert title="Could not change references" tone="danger">
          {error}
        </Alert>
      )}
      {refs.isPending && <Skeleton variant="line" />}
      {refs.data && refs.data.items.length === 0 && <p className="muted">No references yet.</p>}
      {refs.data && refs.data.items.length > 0 && (
        <ul className="plain-list">
          {refs.data.items.map((reference) => (
            <li key={reference.uri} className="row-between">
              <span>
                <span className="muted small">{humanize(reference.kind ?? "other")}</span>{" "}
                <a href={reference.uri} target="_blank" rel="noreferrer">
                  {reference.title || reference.uri}
                </a>
              </span>
              <Button size="sm" variant="ghost" onPress={() => void remove(reference)} disabled={busy}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      <form className="stack" onSubmit={add} aria-label="Add reference">
        <TextField label="Link" name={`ref-uri-${record.id}`} value={uri} onChange={(event) => setUri(event.target.value)} disabled={busy} />
        <TextField label="Title" hint="Optional." name={`ref-title-${record.id}`} value={title} onChange={(event) => setTitle(event.target.value)} disabled={busy} />
        <Select
          label="Kind"
          options={referenceKinds.map((value) => ({ id: value, label: humanize(value) }))}
          value={kind}
          onChange={(value) => setKind(value as (typeof referenceKinds)[number])}
          disabled={busy}
        />
        <div>
          <Button type="submit" variant="secondary" disabled={busy || !uri.trim()}>
            Add reference
          </Button>
        </div>
      </form>
    </section>
  );
}

function CreateKnowledge({
  api,
  workspaceId,
  onClose,
  onCreated,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  onClose: () => void;
  onCreated: (record: KnowledgeRecord) => void;
}) {
  const [kind, setKind] = useState<KnowledgeKind>("note");
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [content, setContent] = useState("");
  const [statement, setStatement] = useState("");
  const [detailA, setDetailA] = useState("");
  const [detailB, setDetailB] = useState("");
  const [reviewAt, setReviewAt] = useState("");
  const [confidence, setConfidence] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [idempotencyKey] = useState(() => crypto.randomUUID());

  const needsStatement = kind === "assumption" || kind === "risk";
  const canSave = title.trim() !== "" && (!needsStatement || statement.trim() !== "");

  function buildBody(): KnowledgeCreateBody {
    const base = { title: title.trim(), summary, content };
    if (kind === "finding")
      return {
        ...base,
        kind: "finding",
        details: {
          observation: statement || title.trim(),
          context: detailA,
          implications: detailB,
          limitations: "",
          confidence: (confidence || null) as "low" | "medium" | "high" | null,
        },
      };
    if (kind === "assumption")
      return {
        ...base,
        kind: "assumption",
        details: { statement: statement.trim(), basis: detailA, implications: detailB, review_at: dateToIso(reviewAt) ?? null },
      };
    if (kind === "risk")
      return {
        ...base,
        kind: "risk",
        details: { statement: statement.trim(), mitigation: detailA, likelihood: null, impact: null },
      };
    return { ...base, kind };
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSave || busy) return;
    setBusy(true);
    setError("");
    try {
      onCreated(await api.createKnowledge(workspaceId, buildBody(), idempotencyKey));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog
      title="New knowledge record"
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title="Could not add the record" tone="danger">
            {error}
          </Alert>
        )}
        <Select
          label="Kind"
          options={knowledgeKinds.map((entry) => ({ id: entry.id, label: entry.label }))}
          value={kind}
          onChange={(value) => setKind(value as KnowledgeKind)}
          disabled={busy}
        />
        <TextField label="Title" name="knowledge_title" value={title} onChange={(event) => setTitle(event.target.value)} required disabled={busy} />
        {kind === "finding" && (
          <>
            <Textarea label="Observation" hint="Optional. Defaults to the title." name="finding_observation" rows={2} value={statement} onChange={(event) => setStatement(event.target.value)} disabled={busy} />
            <TextField label="Context" hint="Optional." name="finding_context" value={detailA} onChange={(event) => setDetailA(event.target.value)} disabled={busy} />
            <TextField label="Implications" hint="Optional." name="finding_implications" value={detailB} onChange={(event) => setDetailB(event.target.value)} disabled={busy} />
            <Select
              label="Confidence"
              options={[
                { id: "low", label: "Low" },
                { id: "medium", label: "Medium" },
                { id: "high", label: "High" },
              ]}
              value={confidence || null}
              onChange={setConfidence}
              placeholder="Not set"
              disabled={busy}
            />
          </>
        )}
        {needsStatement && (
          <Textarea label="Statement" name="knowledge_statement" rows={2} value={statement} onChange={(event) => setStatement(event.target.value)} required disabled={busy} />
        )}
        {kind === "assumption" && (
          <>
            <TextField label="Basis" hint="Optional." name="assumption_basis" value={detailA} onChange={(event) => setDetailA(event.target.value)} disabled={busy} />
            <TextField label="Implications" hint="Optional." name="assumption_implications" value={detailB} onChange={(event) => setDetailB(event.target.value)} disabled={busy} />
            <TextField label="Review on" hint="Optional. YYYY-MM-DD." name="assumption_review" value={reviewAt} onChange={(event) => setReviewAt(event.target.value)} disabled={busy} />
          </>
        )}
        {kind === "risk" && (
          <TextField label="Mitigation" hint="Optional." name="risk_mitigation" value={detailA} onChange={(event) => setDetailA(event.target.value)} disabled={busy} />
        )}
        {(kind === "document" || kind === "note") && (
          <Textarea label="Content" hint="Optional." name="knowledge_content" rows={4} value={content} onChange={(event) => setContent(event.target.value)} disabled={busy} />
        )}
        <TextField label="Summary" hint="Optional, one line." name="knowledge_summary" value={summary} onChange={(event) => setSummary(event.target.value)} disabled={busy} />
        <div className="form-actions">
          <Button variant="ghost" onPress={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !canSave}>
            {busy ? "Adding…" : "Add record"}
          </Button>
        </div>
      </form>
    </ModalDialog>
  );
}

export type { DecisionRecord, KnowledgeRecord };
