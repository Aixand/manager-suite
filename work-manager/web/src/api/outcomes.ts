import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  AcceptanceCriterion,
  AssessmentResult,
  CriterionResult,
  EvidenceKind,
  OutcomeQueue,
  Schemas,
  WorkItem,
  WorkItemPage,
  WorkQuery,
} from "./types";

export function outcomesApi(client: ApiClient) {
  return {
    /** Outcome queues. Each one is a work-item query narrowed by verification or acceptance state. */
    async listOutcomeWork(
      workspaceId: string,
      queue: OutcomeQueue,
      query: WorkQuery,
      signal?: AbortSignal,
    ): Promise<WorkItemPage> {
      const body = query as unknown as Schemas["OutcomeWorkQueryInput"];
      const path = {
        "completed-unverified": "/api/v1/workspaces/{workspace_id}/outcomes/work/completed-unverified/query",
        "requires-verification": "/api/v1/workspaces/{workspace_id}/outcomes/work/requires-verification/query",
        "requires-acceptance": "/api/v1/workspaces/{workspace_id}/outcomes/work/requires-acceptance/query",
        rejected: "/api/v1/workspaces/{workspace_id}/outcomes/work/rejected/query",
        "requires-reassessment": "/api/v1/workspaces/{workspace_id}/outcomes/work/requires-reassessment/query",
      } as const;
      return unwrap(
        await client.POST(path[queue], {
          params: { path: { workspace_id: workspaceId } },
          body,
          signal,
        }),
      );
    },

    async outcomeSummary(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/outcomes/summary", {
          params: { path: { workspace_id: workspaceId } },
          body: {},
          signal,
        }),
      );
    },

    async verification(workspaceId: string, itemId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/outcome/verification",
          { params: { path: { workspace_id: workspaceId, work_item_id: itemId } }, signal },
        ),
      );
    },

    async acceptance(workspaceId: string, itemId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/outcome/acceptance",
          { params: { path: { workspace_id: workspaceId, work_item_id: itemId } }, signal },
        ),
      );
    },

    async latestResult(workspaceId: string, itemId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/results/latest",
          { params: { path: { workspace_id: workspaceId, work_item_id: itemId } }, signal },
        ),
      );
    },

    // ---------------------------------------------------------------- Criteria

    async listCriteria(workspaceId: string, itemId: string, removed: boolean, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/criteria", {
          params: { path: { workspace_id: workspaceId, work_item_id: itemId }, query: { removed, limit: 100 } },
          signal,
        }),
      );
    },

    async addCriterion(
      item: WorkItem,
      input: { title: string; description: string; required: boolean },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/criteria", {
          params: { path: { workspace_id: item.workspace_id, work_item_id: item.id } },
          body: {
            criterion: { title: input.title, description: input.description, required: input.required },
            expected_definition_revision: item.definition_revision,
          },
        }),
      );
    },

    async updateCriterion(
      criterion: AcceptanceCriterion,
      definitionRevision: number,
      patch: { title?: string; description?: string; required?: boolean },
    ) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/criteria/{criterion_id}", {
          params: { path: { workspace_id: criterion.workspace_id, criterion_id: criterion.id } },
          body: {
            expected_definition_revision: definitionRevision,
            expected_version: criterion.version,
            patch,
          },
        }),
      );
    },

    async removeCriterion(criterion: AcceptanceCriterion, definitionRevision: number) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/criteria/{criterion_id}/actions/remove", {
          params: { path: { workspace_id: criterion.workspace_id, criterion_id: criterion.id } },
          body: { expected_definition_revision: definitionRevision, expected_version: criterion.version },
        }),
      );
    },

    async restoreCriterion(criterion: AcceptanceCriterion, definitionRevision: number) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/criteria/{criterion_id}/actions/restore", {
          params: { path: { workspace_id: criterion.workspace_id, criterion_id: criterion.id } },
          body: { expected_definition_revision: definitionRevision, expected_version: criterion.version },
        }),
      );
    },

    /** Moves a criterion before or after a sibling. Pass the sibling's id as before or after. */
    async reorderCriterion(
      criterion: AcceptanceCriterion,
      definitionRevision: number,
      anchor: { before_id?: string; after_id?: string },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/criteria/{criterion_id}/actions/reorder", {
          params: { path: { workspace_id: criterion.workspace_id, criterion_id: criterion.id } },
          body: {
            expected_definition_revision: definitionRevision,
            expected_version: criterion.version,
            before_id: anchor.before_id ?? null,
            after_id: anchor.after_id ?? null,
          },
        }),
      );
    },

    /** Current assessment of one criterion, or null if none has been made. */
    async criterionAssessment(workspaceId: string, criterionId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/criteria/{criterion_id}/assessment", {
          params: { path: { workspace_id: workspaceId, criterion_id: criterionId } },
          signal,
        }),
      );
    },

    async assessCriterion(
      criterion: AcceptanceCriterion,
      input: {
        result: CriterionResult;
        rationale: string;
        definition_revision: number;
        expected_assessment_id: string | null;
        evidence_ids: string[];
      },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/criterion-assessments", {
          params: { path: { workspace_id: criterion.workspace_id } },
          body: {
            workspace_id: criterion.workspace_id,
            work_item_id: criterion.work_item_id,
            criterion_id: criterion.id,
            criterion_revision: criterion.criterion_revision,
            ...input,
          },
        }),
      );
    },

    /** Evidence recorded against one work item. */
    /** Evidence recorded against the item's current definition revision. */
    async listEvidence(workspaceId: string, itemId: string, definitionRevision: number, signal?: AbortSignal) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/evidence/query", {
          params: { path: { workspace_id: workspaceId, work_item_id: itemId } },
          body: { limit: 100, definition_revision: definitionRevision },
          signal,
        }),
      );
    },

    /** Registers evidence that supports, contradicts, or is inconclusive for the item. */
    async registerEvidence(
      item: WorkItem,
      input: {
        kind: EvidenceKind;
        title: string;
        summary: string;
        claim: "supporting" | "contradictory" | "inconclusive";
        work_result_id: string | null;
        criterion_ids: string[];
      },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/evidence", {
          params: { path: { workspace_id: item.workspace_id } },
          body: {
            workspace_id: item.workspace_id,
            work_item_id: item.id,
            definition_revision: item.definition_revision,
            kind: input.kind,
            title: input.title,
            summary: input.summary,
            claim: input.claim,
            work_result_id: input.work_result_id ?? undefined,
            criterion_ids: input.criterion_ids,
          },
        }),
      );
    },

    /** Records what was produced for an item at its current definition revision. */
    async recordResult(
      item: WorkItem,
      input: { summary: string; details: string; limitations: string[] },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/work-results", {
          params: { path: { workspace_id: item.workspace_id } },
          body: {
            workspace_id: item.workspace_id,
            work_item_id: item.id,
            definition_revision: item.definition_revision,
            summary: input.summary,
            details: input.details,
            limitations: input.limitations,
          },
        }),
      );
    },

    /**
     * Assesses the outcome against a work result. Pass the current assessment id as
     * expected, or null for the first assessment, so concurrent assessments are caught.
     */
    async assessOutcome(
      item: WorkItem,
      input: {
        result: AssessmentResult;
        rationale: string;
        summary: string;
        work_result_id: string;
        expected_assessment_id: string | null;
        definition_revision: number;
        evidence_ids: string[];
      },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/outcome-assessments", {
          params: { path: { workspace_id: item.workspace_id } },
          body: {
            workspace_id: item.workspace_id,
            work_item_id: item.id,
            ...input,
          },
        }),
      );
    },

    /** Records an acceptance decision: accept, reject, or accept with a documented exception. */
    async decideAcceptance(
      item: WorkItem,
      decision: "accept" | "reject" | "accept-with-exception",
      input: {
        definition_revision: number;
        expected_acceptance_id: string | null;
        outcome_assessment_id: string | null;
        work_result_id: string | null;
        reason: string;
      },
    ) {
      const path = {
        accept: "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/outcome/acceptance/actions/accept",
        reject: "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/outcome/acceptance/actions/reject",
        "accept-with-exception":
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/outcome/acceptance/actions/accept-with-exception",
      } as const;
      return unwrap(
        await client.POST(path[decision], {
          params: { path: { workspace_id: item.workspace_id, work_item_id: item.id } },
          body: {
            definition_revision: input.definition_revision,
            expected_acceptance_id: input.expected_acceptance_id,
            outcome_assessment_id: input.outcome_assessment_id ?? undefined,
            work_result_id: input.work_result_id ?? undefined,
            reason: input.reason,
          },
        }),
      );
    },

    async withdrawAcceptance(
      item: WorkItem,
      expectedAcceptanceId: string,
      reason: string,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/outcome/acceptance/actions/withdraw",
          {
            params: { path: { workspace_id: item.workspace_id, work_item_id: item.id } },
            body: { expected_acceptance_id: expectedAcceptanceId, reason: reason || null },
          },
        ),
      );
    },

    // ---------------------------------------------------------------- Reports
  };
}
