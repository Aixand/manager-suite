import { type ApiClient, itemParams, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  Schemas,
  TemplateInstantiationBody,
  TemplateNodeDocument,
  TemplateRelationship,
  WorkItem,
  WorkTemplate,
} from "./types";

export function templatesApi(client: ApiClient) {
  return {
    async listTemplates(workspaceId: string, signal?: AbortSignal) {
      return collectPages<WorkTemplate>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces/{workspace_id}/templates", {
            params: { path: { workspace_id: workspaceId }, query: { offset, limit: 100, include_inactive: true } },
            signal,
          }),
        ),
      );
    },

    async createTemplate(workspaceId: string, body: Schemas["CreateWorkTemplate"], idempotencyKey: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/templates", {
          params: { path: { workspace_id: workspaceId }, header: { "Idempotency-Key": idempotencyKey } },
          body,
        }),
      );
    },

    /** Replaces the nodes and relationships of a template. Node keys must stay unique within it. */
    async updateTemplateStructure(
      template: WorkTemplate,
      nodes: TemplateNodeDocument[],
      relationships: TemplateRelationship[],
    ) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/templates/{template_id}", {
          params: {
            path: { workspace_id: template.workspace_id, template_id: template.id },
            header: { "If-Match": `"${template.version}"` },
          },
          body: { patch: { nodes, relationships }, expected_version: template.version },
        }),
      );
    },

    async templateActive(template: WorkTemplate, active: boolean) {
      const path = active
        ? "/api/v1/workspaces/{workspace_id}/templates/{template_id}/actions/reactivate"
        : "/api/v1/workspaces/{workspace_id}/templates/{template_id}/actions/deactivate";
      return unwrap(
        await client.POST(path, {
          params: {
            path: { workspace_id: template.workspace_id, template_id: template.id },
            header: { "If-Match": `"${template.version}"` },
          },
          body: { expected_version: template.version },
        }),
      );
    },

    async listTemplateInstantiations(template: WorkTemplate, offset: number, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/templates/{template_id}/instantiations", {
          params: { path: { workspace_id: template.workspace_id, template_id: template.id }, query: { offset, limit: 50 } },
          signal,
        }),
      );
    },

    async instantiateTemplatePreview(template: WorkTemplate, input: TemplateInstantiationBody) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/templates/{template_id}/instantiations/preview", {
          params: { path: { workspace_id: template.workspace_id, template_id: template.id } },
          body: input,
        }),
      );
    },

    async instantiateTemplate(template: WorkTemplate, input: TemplateInstantiationBody, idempotencyKey: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/templates/{template_id}/instantiations", {
          params: {
            path: { workspace_id: template.workspace_id, template_id: template.id },
            header: { "Idempotency-Key": idempotencyKey },
          },
          body: input,
        }),
      );
    },

    /** Saves an existing work item and its children as a reusable template. */
    async createTemplateFromWork(item: WorkItem, input: { name: string; description: string; key: string }, idempotencyKey: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/template", {
          params: {
            path: { workspace_id: item.workspace_id, work_item_id: item.id },
            header: { ...itemParams(item).header, "Idempotency-Key": idempotencyKey },
          },
          body: { ...input, key: input.key || undefined, source_version: item.version, include_descendants: true },
        }),
      );
    },

    // ---- Reports ----
  };
}
