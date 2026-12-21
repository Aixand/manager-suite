import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  DocumentationExport,
  DocumentationReportKind,
} from "./types";

export function reportsApi(client: ApiClient) {
  return {
    /** Project status report. Returns markdown, optional CSV, and structured data. */
    async projectStatusReport(workspaceId: string, projectId: string, kind: "status" | "handover") {
      const path = kind === "status"
        ? "/api/v1/workspaces/{workspace_id}/reports/status"
        : "/api/v1/workspaces/{workspace_id}/reports/handover";
      return unwrap(
        await client.POST(path, {
          params: { path: { workspace_id: workspaceId } },
          body: { project_id: projectId, options: {} },
        }),
      );
    },

    async releaseReport(workspaceId: string, collectionId: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/reports/release", {
          params: { path: { workspace_id: workspaceId } },
          body: { collection_id: collectionId, visibility: "available" },
        }),
      );
    },

    // ---------------------------------------------------------------- Portability

    /** Runs one of the documentation reports. The body depends on the report kind. */
    async documentationReport(workspaceId: string, kind: DocumentationReportKind, body: Record<string, unknown>) {
      const path = `/api/v1/workspaces/{workspace_id}/reports/${kind}`;
      // The path is built at runtime, so the typed client cannot match it to one operation.
      const result = await client.POST(path as never, {
        params: { path: { workspace_id: workspaceId } },
        body: body as never,
      } as never);
      return unwrap(result as { data?: DocumentationExport; error?: unknown; response: Response });
    },

    // ---- Workspace system actor ----
  };
}
