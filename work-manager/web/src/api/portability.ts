import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  ExportRequest,
  ImportConfiguration,
  ImportPreview,
  PortabilityPackage,
} from "./types";

export function portabilityApi(client: ApiClient) {
  return {
    /** Preview of what an export would contain. Writes nothing. */
    async previewExport(workspaceId: string, request: ExportRequest) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/exports/preview", {
          params: { path: { workspace_id: workspaceId } },
          body: request,
        }),
      );
    },

    /** Builds the portable package. The result is the JSON document itself. */
    async createExport(workspaceId: string, request: ExportRequest) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/exports", {
          params: { path: { workspace_id: workspaceId }, query: { download: true } },
          body: request,
        }),
      ) as PortabilityPackage;
    },

    async inspectPackage(workspaceId: string, pkg: PortabilityPackage) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/imports/inspect", {
          params: { path: { workspace_id: workspaceId } },
          body: { package: pkg as never },
        }),
      );
    },

    async validatePackage(workspaceId: string, pkg: PortabilityPackage) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/imports/validate", {
          params: { path: { workspace_id: workspaceId } },
          body: { package: pkg as never },
        }),
      );
    },

    /** Plans an import without writing. The plan id and target generation are needed to execute. */
    async previewImport(workspaceId: string, configuration: ImportConfiguration, pkg: PortabilityPackage) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/imports/preview", {
          params: { path: { workspace_id: workspaceId } },
          body: { configuration, package: pkg as never },
        }),
      );
    },

    async executeImport(
      workspaceId: string,
      preview: ImportPreview,
      configuration: ImportConfiguration,
      pkg: PortabilityPackage,
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/imports/execute", {
          params: { path: { workspace_id: workspaceId } },
          body: {
            configuration,
            package: pkg as never,
            plan_id: preview.plan_id,
            target_generation: preview.target_generation ?? 0,
          },
        }),
      );
    },
    // ---- Lifecycle administration: statuses, transitions, and the transition mode ----
  };
}
