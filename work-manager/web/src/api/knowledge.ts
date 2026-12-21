import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  AssumptionAssessment,
  DecisionRecord,
  ExternalReferenceInput,
  KnowledgeCreateBody,
  KnowledgeKind,
  KnowledgeRecord,
  RiskStatus,
  Schemas,
} from "./types";

function asKnowledge(value: unknown): KnowledgeRecord {
  return value as KnowledgeRecord;
}

export function knowledgeApi(client: ApiClient) {
  return {
    async listKnowledge(workspaceId: string, kind: KnowledgeKind | "", offset: number, signal?: AbortSignal) {
      const page = unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/knowledge", {
          params: {
            path: { workspace_id: workspaceId },
            query: {
              offset,
              limit: 50,
              kind: kind || undefined,
              archive_state: "active",
              deletion_state: "active",
            },
          },
          signal,
        }),
      );
      return { ...page, items: page.items.map(asKnowledge) };
    },

    async getKnowledge(workspaceId: string, recordId: string, signal?: AbortSignal) {
      return asKnowledge(unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/knowledge/{record_id}", {
          params: { path: { workspace_id: workspaceId, record_id: recordId }, query: { include_archived: true } },
          signal,
        }),
      ));
    },

    async knowledgeSummary(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/knowledge/summary", {
          params: { path: { workspace_id: workspaceId } },
          body: { archive_state: "active", deletion_state: "active" },
          signal,
        }),
      );
    },

    async createKnowledge(workspaceId: string, body: KnowledgeCreateBody, idempotencyKey: string) {
      return asKnowledge(unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/knowledge", {
          params: { path: { workspace_id: workspaceId }, header: { "Idempotency-Key": idempotencyKey } },
          body,
        }),
      ));
    },

    async updateKnowledgeDetails(record: KnowledgeRecord, patch: { title?: string; summary?: string; content?: string }) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/knowledge/{record_id}", {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { patch: patch as never, expected_version: record.version },
        }),
      );
    },

    async knowledgeLifecycle(record: KnowledgeRecord, action: "archive" | "unarchive" | "restore") {
      return unwrap(
        await client.POST(`/api/v1/workspaces/{workspace_id}/knowledge/{record_id}/actions/${action}` as never, {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { expected_version: record.version },
        } as never),
      );
    },

    async setRiskStatus(record: KnowledgeRecord, status: RiskStatus, reason: string | null) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/knowledge/{record_id}/actions/set-risk-status", {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { status, reason, expected_version: record.version },
        }),
      );
    },

    async assessAssumption(record: KnowledgeRecord, assessment: AssumptionAssessment, reason: string | null) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/knowledge/{record_id}/actions/assess-assumption", {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { assessment, reason, expected_version: record.version },
        }),
      );
    },

    async addKnowledgeReference(record: KnowledgeRecord, reference: ExternalReferenceInput) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/knowledge/{target_id}/references/actions/add", {
          params: {
            path: { workspace_id: record.workspace_id, target_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { reference, expected_version: record.version, reason: null },
        }),
      );
    },

    async removeKnowledgeReference(record: KnowledgeRecord, reference: ExternalReferenceInput) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/knowledge/{target_id}/references/actions/remove", {
          params: {
            path: { workspace_id: record.workspace_id, target_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { reference, expected_version: record.version, reason: null },
        }),
      );
    },

    /** Edits a proposed decision. Accepted decisions change through correction, not this call. */
    async updateDecisionDraft(record: DecisionRecord, patch: { title?: string; summary?: string; details?: Record<string, unknown> }) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/decisions/{record_id}", {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { patch: patch as never, expected_version: record.version },
        }),
      );
    },

    async createWorkFromKnowledge(record: KnowledgeRecord, input: { title: string; description: string }, idempotencyKey: string) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/knowledge/{record_id}/actions/create-work", {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "Idempotency-Key": idempotencyKey },
          },
          body: { title: input.title, description: input.description, parent_id: null, metadata: {} },
        }),
      );
    },

    async listReferences(workspaceId: string, targetId: string, offset: number, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/knowledge/{target_id}/references", {
          params: { path: { workspace_id: workspaceId, target_id: targetId }, query: { offset, limit: 100 } },
          signal,
        }),
      );
    },

    async listDecisions(workspaceId: string, offset: number, signal?: AbortSignal) {
      const page = unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/decisions", {
          params: { path: { workspace_id: workspaceId }, query: { offset, limit: 50 } },
          signal,
        }),
      );
      return { ...page, items: page.items.map((item) => item as DecisionRecord) };
    },

    async getDecision(workspaceId: string, recordId: string, signal?: AbortSignal) {
      const record = unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/decisions/{record_id}", {
          params: { path: { workspace_id: workspaceId, record_id: recordId } },
          signal,
        }),
      );
      return record as DecisionRecord;
    },

    async createDecision(workspaceId: string, body: Schemas["CreateDecision"], idempotencyKey: string) {
      const record = unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/decisions", {
          params: { path: { workspace_id: workspaceId }, header: { "Idempotency-Key": idempotencyKey } },
          body,
        }),
      );
      return record as DecisionRecord;
    },

    async decisionTransition(record: DecisionRecord, action: "accept" | "reject" | "reopen", reason: string | null) {
      return unwrap(
        await client.POST(`/api/v1/workspaces/{workspace_id}/decisions/{record_id}/actions/${action}` as never, {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: { reason, expected_version: record.version },
        } as never),
      );
    },

    async supersedeDecision(record: DecisionRecord, replacement: DecisionRecord, reason: string | null) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/decisions/{record_id}/actions/supersede", {
          params: {
            path: { workspace_id: record.workspace_id, record_id: record.id },
            header: { "If-Match": `"${record.version}"` },
          },
          body: {
            replacement_decision_id: replacement.id,
            expected_replacement_version: replacement.version,
            expected_version: record.version,
            reason,
          },
        }),
      );
    },

    async decisionRevisions(workspaceId: string, recordId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/decisions/{record_id}/revisions", {
          params: { path: { workspace_id: workspaceId, record_id: recordId }, query: { limit: 50 } },
          signal,
        }),
      );
    },

    // ---- Recurrences and templates ----
  };
}
