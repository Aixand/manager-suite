import { type ApiClient, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  CreateRecurrenceBody,
  RecurrenceDefinition,
} from "./types";

export function recurrencesApi(client: ApiClient) {
  return {
    async listRecurrences(workspaceId: string, signal?: AbortSignal) {
      return collectPages<RecurrenceDefinition>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces/{workspace_id}/recurrences", {
            params: { path: { workspace_id: workspaceId }, query: { offset, limit: 100, include_inactive: true } },
            signal,
          }),
        ),
      );
    },

    async createRecurrence(workspaceId: string, body: CreateRecurrenceBody, idempotencyKey: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/recurrences", {
          params: { path: { workspace_id: workspaceId }, header: { "Idempotency-Key": idempotencyKey } },
          body,
        }),
      );
    },

    async recurrenceAction(recurrence: RecurrenceDefinition, action: "pause" | "resume" | "retire") {
      return unwrap(
        await client.POST(`/api/v1/workspaces/{workspace_id}/recurrences/{recurrence_id}/actions/${action}` as never, {
          params: {
            path: { workspace_id: recurrence.workspace_id, recurrence_id: recurrence.id },
            header: { "If-Match": `"${recurrence.version}"` },
          },
          body: { expected_version: recurrence.version },
        } as never),
      );
    },

    async recurrenceOccurrences(workspaceId: string, recurrenceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/recurrences/{recurrence_id}/occurrences", {
          params: { path: { workspace_id: workspaceId, recurrence_id: recurrenceId }, query: { offset: 0, limit: 50 } },
          signal,
        }),
      );
    },

    /** Materializes every due occurrence, up to the batch limit. */
    async materializeDueRecurrences(workspaceId: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/recurrences/due/materialize", {
          params: { path: { workspace_id: workspaceId } },
          body: { limit: 50 },
        }),
      );
    },

    /** Occurrences the schedule will produce in a window, without storing them. */
    async previewOccurrences(recurrence: RecurrenceDefinition, windowStart: string, windowEnd: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/recurrences/{recurrence_id}/occurrences/preview", {
          params: { path: { workspace_id: recurrence.workspace_id, recurrence_id: recurrence.id } },
          body: { window_start: windowStart, window_end: windowEnd, limit: 50 },
        }),
      );
    },

    async skipOccurrence(recurrence: RecurrenceDefinition, scheduledFor: string, reason: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/recurrences/{recurrence_id}/occurrences/skip", {
          params: { path: { workspace_id: recurrence.workspace_id, recurrence_id: recurrence.id } },
          body: { scheduled_for: scheduledFor, reason },
        }),
      );
    },

    async materializeOccurrence(recurrence: RecurrenceDefinition, scheduledFor: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/recurrences/{recurrence_id}/occurrences/materialize", {
          params: { path: { workspace_id: recurrence.workspace_id, recurrence_id: recurrence.id } },
          body: { scheduled_for: scheduledFor },
        }),
      );
    },

    /** Occurrences that are due now, across all recurrences. */
    async dueRecurrences(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/recurrences/due", {
          params: { path: { workspace_id: workspaceId }, query: { limit: 100 } },
          signal,
        }),
      );
    },
  };
}
