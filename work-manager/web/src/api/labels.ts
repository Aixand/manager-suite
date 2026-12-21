import { type ApiClient, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  Label,
  LabelTarget,
} from "./types";

export function labelsApi(client: ApiClient) {
  return {
    listLabels(workspaceId: string, signal?: AbortSignal, includeArchived = false) {
      return collectPages<Label>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces/{workspace_id}/labels", {
            params: {
              path: { workspace_id: workspaceId },
              query: { offset, limit: 100, include_archived: includeArchived },
            },
            signal,
          }),
        ),
      );
    },

    async createLabel(
      workspaceId: string,
      input: { name: string; key: string; description: string; color: string | null },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/labels", {
          params: { path: { workspace_id: workspaceId } },
          body: { ...input, key: input.key || undefined, color: input.color || null },
        }),
      );
    },

    async updateLabel(label: Label, patch: { name?: string; description?: string; color?: string | null }) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/labels/{label_id}", {
          params: {
            path: { workspace_id: label.workspace_id, label_id: label.id },
            header: { "If-Match": `"${label.version}"` },
          },
          body: { patch, expected_version: label.version },
        }),
      );
    },

    async setLabelArchived(label: Label, archived: boolean) {
      const params = {
        path: { workspace_id: label.workspace_id, label_id: label.id },
        header: { "If-Match": `"${label.version}"` },
      };
      if (archived)
        return unwrap(
          await client.POST("/api/v1/workspaces/{workspace_id}/labels/{label_id}/actions/archive", { params }),
        );
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/labels/{label_id}/actions/restore", { params }),
      );
    },

    /** Labels attached to one work item or knowledge record. */
    async labelsOn(target: LabelTarget, signal?: AbortSignal) {
      return collectPages<Label>(async (offset) =>
        unwrap(
          await client.POST("/api/v1/workspaces/{workspace_id}/resource-labels/query", {
            params: { path: { workspace_id: target.workspace_id }, query: { offset, limit: 100 } },
            body: target.ref,
            signal,
          }),
        ),
      );
    },

    async attachLabel(workspaceId: string, labelId: string, target: LabelTarget["ref"]) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/labels/{label_id}/actions/attach", {
          params: { path: { workspace_id: workspaceId, label_id: labelId } },
          body: target,
        }),
      );
    },

    async detachLabel(label: Label, target: LabelTarget["ref"]) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/labels/{label_id}/actions/detach", {
          params: {
            path: { workspace_id: label.workspace_id, label_id: label.id },
            header: { "If-Match": `"${label.version}"` },
          },
          body: { target, expected_version: label.version },
        }),
      );
    },

    /** Resources carrying a label. Each entry is a reference with a kind and id. */
    async labelTargets(workspaceId: string, labelId: string, offset: number, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/labels/{label_id}/targets", {
          params: {
            path: { workspace_id: workspaceId, label_id: labelId },
            query: { offset, limit: 100 },
          },
          signal,
        }),
      );
    },

    // ---- Saved views and the query builder ----
  };
}
