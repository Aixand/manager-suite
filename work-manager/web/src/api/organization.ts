import { type ApiClient, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  Collection,
} from "./types";

export function organizationApi(client: ApiClient) {
  return {
    listCollections(workspaceId: string, signal?: AbortSignal) {
      return collectPages<Collection>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces/{workspace_id}/collections", {
            params: {
              path: { workspace_id: workspaceId },
              query: { offset, limit: 100 },
            },
            signal,
          }),
        ),
      );
    },

    async createCollection(
      workspaceId: string,
      input: { name: string; kind: Collection["kind"]; description: string },
      key: string,
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/collections", {
          params: {
            path: { workspace_id: workspaceId },
            header: { "Idempotency-Key": key },
          },
          body: { workspace_id: workspaceId, ...input },
        }),
      );
    },

    /** Lists the members of a collection with their work items. */
    async listCollectionMembers(
      workspaceId: string,
      collectionId: string,
      offset: number,
      signal?: AbortSignal,
    ) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/collections/{collection_id}/members",
          {
            params: {
              path: { workspace_id: workspaceId, collection_id: collectionId },
              query: { offset, limit: 50 },
            },
            signal,
          },
        ),
      );
    },

    async addToCollection(
      workspaceId: string,
      collectionId: string,
      workItemId: string,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/collections/{collection_id}/members",
          {
            params: {
              path: { workspace_id: workspaceId, collection_id: collectionId },
            },
            body: { work_item_id: workItemId },
          },
        ),
      );
    },

    async removeMembership(workspaceId: string, membershipId: string) {
      return unwrap(
        await client.DELETE(
          "/api/v1/workspaces/{workspace_id}/memberships/{membership_id}",
          {
            params: {
              path: { workspace_id: workspaceId, membership_id: membershipId },
            },
          },
        ),
      );
    },
  };
}
