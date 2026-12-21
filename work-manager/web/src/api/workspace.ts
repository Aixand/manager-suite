import { type ApiClient, collectPages } from "./client";
import { unwrap, ApiError } from "./errors";
import type {
  Workspace,
} from "./types";

export function workspaceApi(client: ApiClient) {
  return {
    listWorkspaces(signal?: AbortSignal) {
      return collectPages<Workspace>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces", {
            params: { query: { offset, limit: 100 } },
            signal,
          }),
        ),
      );
    },

    /** Work types are a short list, returned in one response. */
    listWorkTypes(workspaceId: string, signal?: AbortSignal) {
      return client
        .GET("/api/v1/workspaces/{workspace_id}/work-types", {
          params: { path: { workspace_id: workspaceId } },
          signal,
        })
        .then(unwrap);
    },

    /** The capabilities this credential holds in the workspace. Used to hide pages it cannot open. */
    async workspaceAccess(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/access", {
          params: { path: { workspace_id: workspaceId } },
          signal,
        }),
      );
    },

    async workspaceDefaults(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/defaults", {
          params: { path: { workspace_id: workspaceId }, query: { include_archived: false } },
          signal,
        }),
      );
    },

    /** Sets the system actor. The workspace version is read first, so the change is not blind. */
    async setSystemActor(workspaceId: string, actorId: string) {
      const workspace = (
        await collectPages<Workspace>(async (offset) =>
          unwrap(
            await client.GET("/api/v1/workspaces", { params: { query: { offset, limit: 100 } } }),
          ),
        )
      ).find((entry) => entry.id === workspaceId);
      if (!workspace) throw new ApiError(404, undefined, undefined, "The workspace was not found.");
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/defaults/actions/set-system-actor", {
          params: {
            path: { workspace_id: workspaceId },
            header: { "If-Match": `"${workspace.version}"` },
          },
          body: { actor_id: actorId, expected_version: workspace.version },
        }),
      );
    },

    // ---- Events and subscriptions ----
  };
}
