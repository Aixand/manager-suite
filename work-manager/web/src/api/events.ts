import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  EventSubscription,
} from "./types";

export function eventsApi(client: ApiClient) {
  return {
    async listEvents(workspaceId: string, cursor: string | undefined, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/events", {
          params: { path: { workspace_id: workspaceId }, query: { limit: 50, cursor } },
          signal,
        }),
      );
    },

    async listSubscriptions(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/event-subscriptions", {
          params: { path: { workspace_id: workspaceId }, query: { include_historical: false, limit: 100, offset: 0 } },
          signal,
        }),
      );
    },

    async createSubscription(
      workspaceId: string,
      input: { name: string; eventTypes: string[] },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/event-subscriptions", {
          params: { path: { workspace_id: workspaceId } },
          body: {
            name: input.name,
            visibility: "available",
            start: "latest",
            filters: input.eventTypes.length ? { event_types: input.eventTypes } : undefined,
          } as never,
        }),
      );
    },

    async subscriptionAction(subscription: EventSubscription, action: "pause" | "resume" | "retire") {
      return unwrap(
        await client.POST(
          `/api/v1/workspaces/{workspace_id}/event-subscriptions/{subscription_id}/actions/${action}` as never,
          {
            params: {
              path: { workspace_id: subscription.workspace_id, subscription_id: subscription.id },
              header: { "If-Match": `"${subscription.version}"` },
            },
            body: { expected_version: subscription.version },
          } as never,
        ),
      );
    },

    /** Reads the next batch of events for a subscription. Acknowledge them to move on. */
    async pollSubscription(subscription: EventSubscription, limit: number) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/event-subscriptions/{subscription_id}/poll", {
          params: { path: { workspace_id: subscription.workspace_id, subscription_id: subscription.id } },
          body: { limit },
        }),
      );
    },

    /** Confirms a polled batch so the subscription can move past it. */
    async acknowledgeEvents(subscription: EventSubscription, acknowledgement: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/event-subscriptions/{subscription_id}/acknowledge", {
          params: {
            path: { workspace_id: subscription.workspace_id, subscription_id: subscription.id },
          },
          body: { acknowledgement },
        }),
      );
    },

    // ---- History: revisions and restore ----
  };
}
