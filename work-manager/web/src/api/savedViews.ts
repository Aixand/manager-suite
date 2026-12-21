import { type ApiClient, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  QuerySpec,
  SavedView,
  SavedViewPresentation,
} from "./types";

export function savedViewsApi(client: ApiClient) {
  return {
    async queryCapabilities(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/query/capabilities", {
          params: { path: { workspace_id: workspaceId } },
          signal,
        }),
      );
    },

    async listSavedViews(workspaceId: string, includeArchived: boolean, signal?: AbortSignal) {
      return collectPages<SavedView>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces/{workspace_id}/saved-views", {
            params: {
              path: { workspace_id: workspaceId },
              query: { offset, limit: 100, include_archived: includeArchived },
            },
            signal,
          }),
        ),
      );
    },

    async validateSavedView(workspaceId: string, filter: QuerySpec, presentation: SavedViewPresentation | null) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/saved-views/validate", {
          params: { path: { workspace_id: workspaceId } },
          body: { filter, presentation: presentation ?? undefined },
        }),
      );
    },

    async createSavedView(
      workspaceId: string,
      input: { name: string; description: string; filter: QuerySpec; presentation: SavedViewPresentation | null },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/saved-views", {
          params: { path: { workspace_id: workspaceId } },
          body: input,
        }),
      );
    },

    async updateSavedView(
      view: SavedView,
      patch: { name?: string; description?: string; filter?: QuerySpec; presentation?: SavedViewPresentation | null },
    ) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/saved-views/{view_id}", {
          params: {
            path: { workspace_id: view.workspace_id, view_id: view.id },
            header: { "If-Match": `"${view.version}"` },
          },
          body: { patch, expected_version: view.version },
        }),
      );
    },

    async setSavedViewArchived(view: SavedView, archived: boolean) {
      const params = {
        path: { workspace_id: view.workspace_id, view_id: view.id },
        header: { "If-Match": `"${view.version}"` },
      };
      if (archived)
        return unwrap(
          await client.POST("/api/v1/workspaces/{workspace_id}/saved-views/{view_id}/actions/archive", { params }),
        );
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/saved-views/{view_id}/actions/restore", { params }),
      );
    },

    async duplicateSavedView(view: SavedView, name: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/saved-views/{view_id}/actions/duplicate", {
          params: { path: { workspace_id: view.workspace_id, view_id: view.id } },
          body: { name },
        }),
      );
    },

    /** Runs a saved view, one page at a time. Pass the cursor from the previous page. */
    async runSavedView(view: SavedView, cursor: string | undefined, signal?: AbortSignal) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/saved-views/{view_id}/query", {
          params: { path: { workspace_id: view.workspace_id, view_id: view.id } },
          body: { page_size: 50, cursor },
          signal,
        }),
      );
    },

    // ---- Knowledge records and decisions ----
  };
}
