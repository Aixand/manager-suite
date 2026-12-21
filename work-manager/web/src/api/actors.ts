import { type ApiClient, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  Actor,
  ActorKind,
  ExternalIdentity,
  ExternalIdentityInput,
} from "./types";

export function actorsApi(client: ApiClient) {
  return {
    listActors(
      workspaceId: string,
      signal?: AbortSignal,
      options: { includeInactive?: boolean; kind?: ActorKind } = {},
    ) {
      return collectPages<Actor>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces/{workspace_id}/actors", {
            params: {
              path: { workspace_id: workspaceId },
              query: {
                offset,
                limit: 100,
                include_inactive: options.includeInactive ?? false,
                kind: options.kind,
              },
            },
            signal,
          }),
        ),
      );
    },

    async createActor(
      workspaceId: string,
      input: { key: string; name: string; kind: ActorKind; description: string },
      idempotencyKey: string,
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/actors", {
          params: {
            path: { workspace_id: workspaceId },
            header: { "Idempotency-Key": idempotencyKey },
          },
          body: { ...input, external_identities: [], metadata: {} },
        }),
      );
    },

    /** Name and description only. The key and kind are fixed once created. */
    async updateActor(actor: Actor, patch: { name?: string; description?: string }) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/actors/{actor_id}", {
          params: {
            path: { workspace_id: actor.workspace_id, actor_id: actor.id },
            header: { "If-Match": `"${actor.version}"` },
          },
          body: { patch },
        }),
      );
    },

    async deactivateActor(actor: Actor) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/actors/{actor_id}/actions/deactivate",
          {
            params: {
              path: { workspace_id: actor.workspace_id, actor_id: actor.id },
              header: { "If-Match": `"${actor.version}"` },
            },
            body: { expected_version: actor.version },
          },
        ),
      );
    },

    async reactivateActor(actor: Actor) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/actors/{actor_id}/actions/reactivate",
          {
            params: {
              path: { workspace_id: actor.workspace_id, actor_id: actor.id },
              header: { "If-Match": `"${actor.version}"` },
            },
            body: { expected_version: actor.version },
          },
        ),
      );
    },

    async actorRetirementImpact(workspaceId: string, actorId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/actors/{actor_id}/retirement-impact",
          {
            params: { path: { workspace_id: workspaceId, actor_id: actorId } },
            signal,
          },
        ),
      );
    },

    /** Workload, active assignments and recent activity for one actor. */
    async actorContext(workspaceId: string, actorId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/actors/{actor_id}/context", {
          params: { path: { workspace_id: workspaceId, actor_id: actorId } },
          signal,
        }),
      );
    },

    async listActorIdentities(workspaceId: string, actorId: string, signal?: AbortSignal) {
      return collectPages<ExternalIdentity>(async (offset) =>
        unwrap(
          await client.GET(
            "/api/v1/workspaces/{workspace_id}/actors/{actor_id}/identities",
            {
              params: {
                path: { workspace_id: workspaceId, actor_id: actorId },
                query: { offset, limit: 100 },
              },
              signal,
            },
          ),
        ),
      );
    },

    async addActorIdentity(actor: Actor, identity: ExternalIdentityInput) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/actors/{actor_id}/identities/actions/add",
          {
            params: {
              path: { workspace_id: actor.workspace_id, actor_id: actor.id },
              header: { "If-Match": `"${actor.version}"` },
            },
            body: { identity, expected_version: actor.version },
          },
        ),
      );
    },

    async removeActorIdentity(actor: Actor, identity: ExternalIdentityInput) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/actors/{actor_id}/identities/actions/remove",
          {
            params: {
              path: { workspace_id: actor.workspace_id, actor_id: actor.id },
              header: { "If-Match": `"${actor.version}"` },
            },
            body: { identity, expected_version: actor.version },
          },
        ),
      );
    },

    /** Finds the actor that owns an external identity, such as a chat or ticket account. */
    async resolveActorByIdentity(
      workspaceId: string,
      identity: ExternalIdentityInput,
      includeInactive: boolean,
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/actors/identities/resolve", {
          params: {
            path: { workspace_id: workspaceId },
            query: { include_inactive: includeInactive },
          },
          body: identity,
        }),
      );
    },
  };
}
