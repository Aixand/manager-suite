import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import type {
  ExportRequest,
  ImportConfiguration,
  ImportPreview,
  ImportResult,
  ImportValidationResult,
  PackageInspection,
  PortabilityPackage,
  WorkManagerApi,
} from "../../api";
import { errorMessage, isForbidden } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Badge } from "../../bbb/components/Badge/Badge";
import { Button } from "../../bbb/components/Button/Button";
import { Checkbox } from "../../bbb/components/Checkbox/Checkbox";
import { NativeSelect } from "../../bbb/components/NativeSelect/NativeSelect";
import { Select } from "../../bbb/components/Select/Select";
import { fileStamp, saveFile } from "../../shared/download";
import { notify } from "../../shared/toast";

/** Admin page: portable exports and imports of a workspace or a part of it. */
export function PortabilityView({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  return (
    <div className="split-view">
      <div className="split-main stack">
        <ExportPanel api={api} workspaceId={workspaceId} />
      </div>
      <div className="split-main stack">
        <ImportPanel api={api} workspaceId={workspaceId} />
      </div>
    </div>
  );
}

type ExportScope = "workspace" | "project" | "collection" | "work_item";

function ExportPanel({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [scope, setScope] = useState<ExportScope>("workspace");
  const [subject, setSubject] = useState<string | null>(null);
  const [profile, setProfile] = useState<"definition" | "current_state" | "full">("current_state");
  const [includeHistory, setIncludeHistory] = useState(false);
  const [preview, setPreview] = useState<Awaited<ReturnType<WorkManagerApi["previewExport"]>> | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const items = useQuery({
    queryKey: queryKeys.candidates(workspaceId),
    queryFn: async ({ signal }) =>
      (await api.listWork(workspaceId, "all", { limit: 100, sort: "title", direction: "asc" }, signal)).items,
    staleTime: 30_000,
    enabled: scope === "project" || scope === "work_item",
  });
  const collections = useQuery({
    queryKey: queryKeys.collections(workspaceId),
    queryFn: ({ signal }) => api.listCollections(workspaceId, signal),
    staleTime: 30_000,
    enabled: scope === "collection",
  });

  const options =
    scope === "collection"
      ? (collections.data ?? []).map((collection) => ({ id: collection.id, label: collection.name }))
      : (items.data ?? []).map((item) => ({ id: item.id, label: item.title }));
  const needsSubject = scope !== "workspace";

  function request(): ExportRequest {
    return {
      kind: scope,
      identifier: needsSubject ? subject : null,
      options: {
        profile,
        closure: "include_related",
        visibility: "available",
        include: includeHistory ? ["history"] : [],
      },
    } as ExportRequest;
  }

  async function run(action: "preview" | "download") {
    if (needsSubject && !subject) return;
    setBusy(true);
    setError(null);
    try {
      if (action === "preview") {
        setPreview(await api.previewExport(workspaceId, request()));
      } else {
        const pkg = await api.createExport(workspaceId, request());
        saveFile(`work-manager-${scope}-${fileStamp()}.json`, JSON.stringify(pkg, null, 2), "application/json");
        notify("Export downloaded.");
      }
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-labelledby="export-title">
      <h2 id="export-title" className="side-title">Export</h2>
      <p className="muted small">
        A portable package of work, definitions, and state. Preview shows what would be included before you download.
      </p>
      {error != null && (
        <Alert
          title={isForbidden(error) ? "Export is not available" : "Export failed"}
          tone={isForbidden(error) ? "info" : "danger"}
        >
          {isForbidden(error) ? "Exports need the export capability for this credential." : errorMessage(error)}
        </Alert>
      )}
      <Select
        label="Scope"
        options={[
          { id: "workspace", label: "Whole workspace" },
          { id: "project", label: "A project" },
          { id: "collection", label: "A collection" },
          { id: "work_item", label: "One work item" },
        ]}
        value={scope}
        onChange={(value) => {
          setScope(value as ExportScope);
          setSubject(null);
          setPreview(null);
        }}
        disabled={busy}
      />
      {needsSubject && (
        <Select
          label={scope === "collection" ? "Collection" : "Work item"}
          options={options}
          value={subject}
          onChange={(value) => {
            setSubject(value);
            setPreview(null);
          }}
          disabled={busy}
          placeholder="Choose one"
        />
      )}
      <NativeSelect
        label="Profile"
        hint="Definition exports the plan only; current state adds progress and status; full adds history."
        value={profile}
        onChange={(event) => setProfile(event.target.value as typeof profile)}
        disabled={busy}
      >
        <option value="definition">Definition</option>
        <option value="current_state">Current state</option>
        <option value="full">Full</option>
      </NativeSelect>
      <Checkbox
        label="Include change history"
        isSelected={includeHistory}
        onChange={setIncludeHistory}
        disabled={busy}
      />
      <div className="button-row">
        <Button variant="secondary" disabled={busy || (needsSubject && !subject)} onPress={() => void run("preview")}>
          Preview
        </Button>
        <Button variant="primary" disabled={busy || (needsSubject && !subject)} onPress={() => void run("download")}>
          Download package
        </Button>
      </div>
      {preview && (
        <div className="stack">
          <p>
            <Badge>{preview.closure_policy.replace(/_/g, " ")}</Badge>{" "}
            <span className="muted small">{preview.included_families.length} resource types</span>
          </p>
          <dl className="stat-row">
            {Object.entries(preview.resource_counts).map(([name, count]) => (
              <div key={name}>
                <dt>{name.replace(/_/g, " ")}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
          {preview.omissions.length > 0 && (
            <Alert title={`${preview.omissions.length} omitted`} tone="warning">
              Some records were left out by the export options.
            </Alert>
          )}
          {preview.unresolved_references.length > 0 && (
            <Alert title={`${preview.unresolved_references.length} unresolved references`} tone="warning">
              Some links point outside this export.
            </Alert>
          )}
        </div>
      )}
    </section>
  );
}

/** Groups conflicts by resource family and reason so a large plan stays readable. */
function conflictSummary(conflicts: { family: string; reason: string }[]): [string, string, number][] {
  const counts = new Map<string, [string, string, number]>();
  for (const conflict of conflicts) {
    const key = `${conflict.family}\u0000${conflict.reason}`;
    const entry = counts.get(key);
    if (entry) entry[2] += 1;
    else counts.set(key, [conflict.family, conflict.reason, 1]);
  }
  return [...counts.values()].sort((a, b) => b[2] - a[2]);
}

const emptyConfig = (workspaceId: string): ImportConfiguration => ({
  mode: "preserve_identity",
  conflict_policy: "reject",
  target_workspace_id: workspaceId,
  configuration_mappings: [],
});

/**
 * Imports run in four steps: check the file, validate it, plan the import, then
 * execute. Execute is only offered for a plan that reports it as executable, and it
 * writes after a confirmation.
 */
function ImportPanel({ api, workspaceId }: { api: WorkManagerApi; workspaceId: string }) {
  const [pkg, setPkg] = useState<PortabilityPackage | null>(null);
  const [fileName, setFileName] = useState("");
  const [config, setConfig] = useState<ImportConfiguration>(emptyConfig(workspaceId));
  const [inspection, setInspection] = useState<PackageInspection | null>(null);
  const [validation, setValidation] = useState<ImportValidationResult | null>(null);
  const [plan, setPlan] = useState<ImportPreview | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [fileError, setFileError] = useState("");

  function reset() {
    setInspection(null);
    setValidation(null);
    setPlan(null);
    setResult(null);
    setConfirmed(false);
    setError(null);
  }

  async function loadFile(event: FormEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    reset();
    setPkg(null);
    setFileError("");
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text()) as PortabilityPackage;
      if (!parsed || typeof parsed !== "object" || !("resources" in parsed) || !("manifest" in parsed)) {
        setFileError("This file is not a Work Manager export package.");
        return;
      }
      setPkg(parsed);
      setFileName(file.name);
    } catch {
      setFileError("This file is not valid JSON.");
    }
  }

  async function step(name: "inspect" | "plan" | "execute") {
    if (!pkg || busy) return;
    setBusy(true);
    setError(null);
    try {
      if (name === "inspect") {
        setInspection(await api.inspectPackage(workspaceId, pkg));
        setValidation(await api.validatePackage(workspaceId, pkg));
      } else if (name === "plan") {
        setPlan(await api.previewImport(workspaceId, config, pkg));
      } else if (name === "execute" && plan) {
        setResult(await api.executeImport(workspaceId, plan, config, pkg));
        notify("Import finished.");
      }
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  const canExecute = Boolean(plan?.executable) && confirmed && !result;

  return (
    <section className="stack" aria-labelledby="import-title">
      <h2 id="import-title" className="side-title">Import</h2>
      <p className="muted small">
        Import changes this workspace. Check and plan first; nothing is written until you confirm.
      </p>
      <label className="stack">
        <span>Package file (JSON)</span>
        <input
          type="file"
          accept="application/json,.json"
          onChange={(event) => void loadFile(event)}
          disabled={busy}
        />
      </label>
      {fileError && (
        <Alert title="Cannot use this file" tone="danger">
          {fileError}
        </Alert>
      )}
      {pkg && <p className="muted small">Loaded {fileName}.</p>}
      {error != null && (
        <Alert
          title={isForbidden(error) ? "Import is not available" : "Import step failed"}
          tone={isForbidden(error) ? "info" : "danger"}
        >
          {isForbidden(error)
            ? "Imports need the import and history read capabilities for this credential."
            : errorMessage(error)}
        </Alert>
      )}
      <Select
        label="Identity"
        options={[
          { id: "preserve_identity", label: "Keep original identities" },
          { id: "remap_identity", label: "Create new identities" },
        ]}
        value={config.mode}
        onChange={(value) => {
          setConfig({ ...config, mode: value as ImportConfiguration["mode"] });
          setPlan(null);
        }}
        disabled={busy || Boolean(result)}
      />
      <Select
        label="When something already exists"
        options={[
          { id: "reject", label: "Stop the import" },
          { id: "reuse_identical", label: "Reuse identical records" },
          { id: "remap_eligible_definition", label: "Remap eligible definitions" },
        ]}
        value={config.conflict_policy}
        onChange={(value) => {
          setConfig({ ...config, conflict_policy: value as ImportConfiguration["conflict_policy"] });
          setPlan(null);
        }}
        disabled={busy || Boolean(result)}
      />
      <div className="button-row">
        <Button variant="secondary" disabled={busy || !pkg} onPress={() => void step("inspect")}>
          1. Check file
        </Button>
        <Button variant="secondary" disabled={busy || !pkg || !inspection} onPress={() => void step("plan")}>
          2. Plan import
        </Button>
      </div>

      {validation && (
        <div className="stack" aria-label="Validation">
          {validation.errors.length > 0 && (
            <Alert title={`${validation.errors.length} errors`} tone="danger">
              <ul>
                {validation.errors.map((diagnostic, index) => (
                  <li key={index}>{JSON.stringify(diagnostic)}</li>
                ))}
              </ul>
            </Alert>
          )}
          {validation.warnings.length > 0 && (
            <Alert title={`${validation.warnings.length} warnings`} tone="warning">
              Review these before importing.
            </Alert>
          )}
          {validation.errors.length === 0 && (
            <p className="muted small">Validation passed.</p>
          )}
        </div>
      )}

      {inspection && (
        <div className="stack">
          <p>
            <Badge tone={inspection.integrity_verified ? "success" : "warning"}>
              {inspection.integrity_verified ? "Integrity verified" : "Integrity not verified"}
            </Badge>{" "}
            <span className="muted small">
              Exported {new Date(inspection.manifest.exported_at).toLocaleString()} · format{" "}
              {inspection.domain_schema_version}
            </span>
          </p>
        </div>
      )}

      {plan && (
        <div className="stack" aria-label="Import plan">
          <p>
            <Badge tone={plan.executable ? "success" : "warning"}>
              {plan.executable ? "Ready to import" : "Cannot import as configured"}
            </Badge>
          </p>
          {!plan.executable && (
            <p className="muted small">
              Choose “Create new identities” to import alongside existing records, or change the
              conflict policy, then plan again.
            </p>
          )}
          {plan.conflicts.length > 0 && (
            <Alert title={`${plan.conflicts.length} conflicts`} tone="warning">
              <ul>
                {conflictSummary(plan.conflicts).map(([family, reason, count]) => (
                  <li key={`${family}-${reason}`}>
                    {family.replace(/_/g, " ")}: {count} · {reason.replace(/_/g, " ")}
                  </li>
                ))}
              </ul>
            </Alert>
          )}
          <p className="muted small">
            {plan.identity_mapping.length} identities mapped into workspace {plan.target_workspace_id.slice(0, 8)}…
          </p>
          {!result && (
            <>
              <Checkbox
                label="I understand this writes records to this workspace"
                isSelected={confirmed}
                onChange={setConfirmed}
                disabled={busy || !plan.executable}
              />
              <div className="button-row">
                <Button variant="primary" disabled={busy || !canExecute} onPress={() => void step("execute")}>
                  3. Import into this workspace
                </Button>
              </div>
            </>
          )}
        </div>
      )}

      {result && (
        <Alert title={result.committed ? "Import complete" : "Import not committed"} tone={result.committed ? "success" : "warning"}>
          <dl className="stat-row">
            {Object.entries(result.created_counts).map(([name, count]) => (
              <div key={name}>
                <dt>Created {name.replace(/_/g, " ")}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
        </Alert>
      )}
    </section>
  );
}
