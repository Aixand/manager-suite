import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type { DocumentationExport, DocumentationReportKind, WorkManagerApi } from "../../api";
import { errorMessage, isForbidden } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { Select } from "../../bbb/components/Select/Select";
import { ItemPicker } from "../work/ItemPicker";
import { TextField } from "../../bbb/components/TextField/TextField";
import { fileStamp, saveFile } from "../../shared/download";
import { notify } from "../../shared/toast";

/**
 * What a report is about. Each kind needs one subject; known issues and technical debt also need a label.
 */
type Scope = "project" | "collection" | "work_item" | "decision" | "identifier" | "none";

type ReportKind =
  | "status"
  | "handover"
  | "overview"
  | "change-log"
  | "release"
  | "decision-log"
  | "adr"
  | "known-issues"
  | "technical-debt"
  | "verification"
  | "acceptance"
  | "evidence-register"
  | "traceability"
  | "outcome"
  | "work-trace"
  | "knowledge";

const reportKinds: { id: ReportKind; label: string; scope: Scope; needsLabel?: boolean }[] = [
  { id: "status", label: "Project status", scope: "project" },
  { id: "handover", label: "Project handover", scope: "project" },
  { id: "overview", label: "Project overview", scope: "project" },
  { id: "change-log", label: "Change log", scope: "project" },
  { id: "known-issues", label: "Known issues", scope: "project", needsLabel: true },
  { id: "technical-debt", label: "Technical debt", scope: "project", needsLabel: true },
  { id: "release", label: "Release (collection)", scope: "collection" },
  { id: "decision-log", label: "Decision log", scope: "none" },
  { id: "adr", label: "Architecture decision record", scope: "decision" },
  { id: "verification", label: "Verification (work item)", scope: "work_item" },
  { id: "acceptance", label: "Acceptance (work item)", scope: "work_item" },
  { id: "evidence-register", label: "Evidence register (work item)", scope: "work_item" },
  { id: "traceability", label: "Traceability matrix (work item)", scope: "work_item" },
  { id: "outcome", label: "Outcome (work item)", scope: "work_item" },
  { id: "work-trace", label: "Work trace (work item)", scope: "work_item" },
  { id: "knowledge", label: "Knowledge record (by identifier)", scope: "identifier" },
];

/** Builds the request body for a report kind from the chosen subject. */
function bodyFor(kind: ReportKind, subject: string, labelId: string, identifier: string): Record<string, unknown> {
  switch (kind) {
    case "overview":
    case "change-log":
      return { project_id: subject, options: {} };
    case "known-issues":
    case "technical-debt":
      return { project_id: subject, label_id: labelId, options: {} };
    case "decision-log":
      return { selection: "history", limit: null, project_id: null };
    case "adr":
      return { decision_id: subject, include_history: true, limit: null, visibility: "available" };
    case "verification":
    case "acceptance":
    case "evidence-register":
    case "traceability":
    case "outcome":
    case "work-trace":
      return { work_item_id: subject, limit: null, visibility: "available" };
    case "knowledge":
      return { identifier, visibility: "available" };
    default:
      return { project_id: subject, options: {} };
  }
}

/**
 * Reports are generated on the server. The page previews the markdown and
 * offers the markdown, CSV, and structured data as downloads.
 */
export function ReportsView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [kind, setKind] = useState<ReportKind>("status");
  const [subject, setSubject] = useState<string | null>(null);
  const [labelId, setLabelId] = useState<string | null>(null);
  const [identifier, setIdentifier] = useState("");
  const [report, setReport] = useState<DocumentationExport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const definition = reportKinds.find((entry) => entry.id === kind) ?? reportKinds[0]!;
  const scope = definition.scope;

  const collections = useQuery({
    queryKey: queryKeys.collections(workspaceId),
    queryFn: ({ signal }) => api.listCollections(workspaceId, signal),
    staleTime: 30_000,
    enabled: scope === "collection",
  });
  const decisions = useQuery({
    queryKey: queryKeys.decisions(workspaceId),
    queryFn: ({ signal }) => api.listDecisions(workspaceId, 0, signal),
    staleTime: 30_000,
    enabled: scope === "decision",
  });
  const labels = useQuery({
    queryKey: queryKeys.labels(workspaceId),
    queryFn: ({ signal }) => api.listLabels(workspaceId, signal),
    staleTime: 30_000,
    enabled: definition.needsLabel === true,
  });

  const options =
    scope === "collection"
      ? (collections.data ?? []).map((collection) => ({ id: collection.id, label: collection.name }))
      : (decisions.data?.items ?? []).map((decision) => ({ id: decision.id, label: decision.title }));

  const hasSubject = scope === "none" || scope === "identifier" ? identifier.trim() !== "" : subject !== null;
  const hasLabel = !definition.needsLabel || labelId !== null;
  const ready = scope === "none" || (hasSubject && hasLabel);

  async function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    setReport(null);
    try {
      const result =
        kind === "release" && subject
          ? await api.releaseReport(workspaceId, subject)
          : kind === "status" || kind === "handover"
            ? await api.projectStatusReport(workspaceId, subject ?? "", kind)
            : await api.documentationReport(workspaceId, kind as DocumentationReportKind, bodyFor(kind, subject ?? "", labelId ?? "", identifier.trim()));
      setReport(result);
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  function downloadAs(format: "md" | "csv" | "json") {
    if (!report) return;
    const stem = report.filename.replace(/\.[a-z]+$/i, "") || `report-${fileStamp()}`;
    if (format === "md") saveFile(`${stem}.md`, report.markdown, "text/markdown");
    if (format === "csv" && report.csv) saveFile(`${stem}.csv`, report.csv, "text/csv");
    if (format === "json") saveFile(`${stem}.json`, JSON.stringify(report.data, null, 2), "application/json");
    notify("Download started.");
  }

  return (
    <div className="stack">
      <form className="inline-row" onSubmit={generate}>
        <Select
          label="Report"
          options={reportKinds.map((entry) => ({ id: entry.id, label: entry.label }))}
          value={kind}
          onChange={(value) => {
            setKind(value as ReportKind);
            setSubject(null);
            setLabelId(null);
            setIdentifier("");
            setReport(null);
          }}
          disabled={busy}
        />
        {scope === "identifier" && (
          <TextField label="Identifier" name="report_identifier" value={identifier} onChange={(event) => setIdentifier(event.target.value)} disabled={busy} />
        )}
        {(scope === "project" || scope === "work_item") && (
          <ItemPicker
            api={api}
            workspaceId={workspaceId}
            label={scopeLabel(scope)}
            value={subject}
            onChange={setSubject}
            disabled={busy}
            placeholder={scopePlaceholder(scope)}
          />
        )}
        {(scope === "collection" || scope === "decision") && (
          <Select
            label={scopeLabel(scope)}
            options={options}
            value={subject}
            onChange={setSubject}
            disabled={busy || (scope === "collection" ? collections.isPending : decisions.isPending)}
            placeholder={scopePlaceholder(scope)}
          />
        )}
        {definition.needsLabel && (
          <Select
            label="Label"
            options={(labels.data ?? []).map((label) => ({ id: label.id, label: label.name }))}
            value={labelId}
            onChange={setLabelId}
            disabled={busy || labels.isPending}
            placeholder="Choose a label"
          />
        )}
        <Button type="submit" variant="primary" disabled={busy || !ready}>
          {busy ? "Generating…" : "Generate"}
        </Button>
      </form>
      {kind === "adr" && (
        <p className="muted small">An architecture decision record covers decisions of type Architecture.</p>
      )}
      {error != null && (
        <Alert
          title={isForbidden(error) ? "Reports are not available" : "Could not generate the report"}
          tone={isForbidden(error) ? "info" : "danger"}
        >
          {isForbidden(error) ? "Reports need the history read capability for this credential." : errorMessage(error)}
        </Alert>
      )}
      {report && (
        <section className="stack" aria-label="Report preview">
          <div className="row-between">
            <h2 className="side-title">{report.title}</h2>
            <div className="button-row">
              <Button variant="secondary" size="sm" onPress={() => downloadAs("md")}>
                Download Markdown
              </Button>
              {report.csv && (
                <Button variant="secondary" size="sm" onPress={() => downloadAs("csv")}>
                  Download CSV
                </Button>
              )}
              <Button variant="ghost" size="sm" onPress={() => downloadAs("json")}>
                Download data
              </Button>
            </div>
          </div>
          {report.truncated && (
            <Alert title="Report truncated" tone="warning">
              The report reached its size limit. Narrow the scope for the full picture.
            </Alert>
          )}
          <pre className="report-body">{report.markdown}</pre>
        </section>
      )}
    </div>
  );
}

function scopePlaceholder(scope: Scope): string {
  return `Choose a ${scopeLabel(scope).toLowerCase()}`;
}

function scopeLabel(scope: Scope): string {
  switch (scope) {
    case "collection":
      return "Collection";
    case "decision":
      return "Decision";
    case "work_item":
      return "Work item";
    default:
      return "Project";
  }
}
