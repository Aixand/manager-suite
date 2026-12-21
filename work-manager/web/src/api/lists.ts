import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  View,
  WorkItemPage,
  WorkQuery,
} from "./types";

export function listsApi(client: ApiClient) {
  return {
    /** Runs a work-item query against one of the intake, planning or accountability views. */
    async listWork(
      workspaceId: string,
      view: View,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      const path = {
        inbox: "/api/v1/workspaces/{workspace_id}/intake/queues/inbox/query",
        backlog: "/api/v1/workspaces/{workspace_id}/intake/queues/backlog/query",
        selected:
          "/api/v1/workspaces/{workspace_id}/intake/queues/selected/query",
        deferred:
          "/api/v1/workspaces/{workspace_id}/intake/queues/deferred/query",
        all: "/api/v1/workspaces/{workspace_id}/work-items/query",
      } as const;
      return unwrap(
        await client.POST(path[view], {
          params: { path: { workspace_id: workspaceId } },
          body: query,
          signal,
        }),
      );
    },

    /** Work items that have a review date due, from the deferred queue. */
    async listDeferredDue(
      workspaceId: string,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/intake/queues/deferred/due/query",
          {
            params: { path: { workspace_id: workspaceId } },
            body: { query, as_of: new Date().toISOString() },
            signal,
          },
        ),
      );
    },

    async listOverdue(
      workspaceId: string,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/planning/work/overdue/query",
          {
            params: { path: { workspace_id: workspaceId } },
            body: { query, as_of: new Date().toISOString() },
            signal,
          },
        ),
      );
    },

    async listDueSoon(
      workspaceId: string,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/planning/work/due-soon/query",
          {
            params: { path: { workspace_id: workspaceId } },
            body: { query, as_of: new Date().toISOString() },
            signal,
          },
        ),
      );
    },

    async listUnplanned(
      workspaceId: string,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/planning/work/unplanned/query",
          {
            params: { path: { workspace_id: workspaceId } },
            body: query,
            signal,
          },
        ),
      );
    },

    /** Work scheduled to start or end inside the next seven days. */
    async listThisWeek(
      workspaceId: string,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/planning/horizon",
          {
            params: { path: { workspace_id: workspaceId } },
            body: {
              horizon: "next_7_days",
              timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
              query,
            },
            signal,
          },
        ),
      );
    },

    async listUnassigned(
      workspaceId: string,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/accountability/unassigned/query",
          {
            params: { path: { workspace_id: workspaceId } },
            body: query,
            signal,
          },
        ),
      );
    },

    async listUnowned(
      workspaceId: string,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/accountability/unowned/query",
          {
            params: { path: { workspace_id: workspaceId } },
            body: query,
            signal,
          },
        ),
      );
    },

    async search(
      workspaceId: string,
      text: string,
      cursor: string | undefined,
      signal: AbortSignal,
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/search", {
          params: { path: { workspace_id: workspaceId } },
          body: {
            text,
            cursor,
            families: ["work_item"],
            include_excerpt: true,
            page_size: 25,
          },
          signal,
        }),
      );
    },
  };
}
