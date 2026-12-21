import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  BulkWorkMutation,
} from "./types";

export function bulkApi(client: ApiClient) {
  return {
    /** Runs a bulk work mutation as a preview. Nothing is written. */
    async previewBulk(workspaceId: string, request: BulkWorkMutation) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/bulk/work-items/preview",
          {
            params: { path: { workspace_id: workspaceId } },
            body: request,
          },
        ),
      );
    },

    async executeBulk(workspaceId: string, request: BulkWorkMutation) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/bulk/work-items/execute",
          {
            params: { path: { workspace_id: workspaceId } },
            body: request,
          },
        ),
      );
    },

    // ---------------------------------------------------------------- Lifecycle actions
  };
}
