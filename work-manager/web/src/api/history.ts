import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  HistoryTarget,
} from "./types";

export function historyApi(client: ApiClient) {
  return {
    /** Recent activity for one work item. Requires the workspace history capability. */
    async activity(
      workspaceId: string,
      itemId: string,
      signal?: AbortSignal,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/history/activity/query",
          {
            params: { path: { workspace_id: workspaceId } },
            body: {
              resource_id: itemId,
              resource_kind: "work_item",
              direction: "desc",
              limit: 50,
            },
            signal,
          },
        ),
      );
    },

    async listRevisions(workspaceId: string, target: HistoryTarget, offset: number, signal?: AbortSignal) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/history/revisions/query", {
          params: { path: { workspace_id: workspaceId } },
          body: { target, query: { limit: 50, offset, direction: "desc" } },
          signal,
        }),
      );
    },

    async restorationPreview(workspaceId: string, revisionId: string) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/history/revisions/{revision_id}/restoration/preview",
          { params: { path: { workspace_id: workspaceId, revision_id: revisionId } } },
        ),
      );
    },

    async restoreRevision(workspaceId: string, revisionId: string, target: HistoryTarget, reason: string, expectedVersion: number | null) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/history/revisions/{revision_id}/restoration", {
          params: { path: { workspace_id: workspaceId, revision_id: revisionId } },
          body: { target, reason, expected_version: expectedVersion },
        }),
      );
    },
  };
}
