import type { components } from "../generated/api";

export type Schemas = components["schemas"];

export type Workspace = Schemas["Workspace"];
export type WorkItem = Schemas["WorkItem"];
export type WorkItemPatch = Schemas["WorkItemPatch"];
export type PlanningPatch = Schemas["PlanningPatch"];
export type Planning = Schemas["Planning"];
export type Status = Schemas["StatusDefinition"];
export type StatusTransition = Schemas["StatusTransition"];
export type StatusCategory = Schemas["CreateStatusDefinition"]["category"];
export type LifecycleConfiguration = Schemas["LifecycleConfiguration"];
export type Transition = Schemas["AllowedTransition"];
export type WorkQuery = Schemas["WorkItemQueryInput"];
export type WorkItemPage = Schemas["WorkItemPage"];
export type Collection = Schemas["Collection"];
export type Membership = Schemas["Membership"];
export type Label = Schemas["Label"];
export type Actor = Schemas["Actor"];
export type ActorKind = Schemas["CreateActor"]["kind"];
export type ExternalIdentity = Schemas["ExternalIdentity"];
export type ExternalIdentityInput = Schemas["ExternalIdentityInput"];
export type ActorContext = Schemas["ActorContext"];
export type ActorRetirementImpact = Schemas["ActorRetirementImpact"];
export type Assignment = Schemas["Assignment"];
export type AssignmentRole = Schemas["CreateAssignment"]["role"];
export type Relationship = Schemas["Relationship"];
export type DependencyDiscoveryContext =
  Schemas["DependencyDiscoveryContext"];
export type DependencyInfo = Schemas["DependencyInfo"];
export type OrganizationContext = Schemas["OrganizationContext"];
export type WorkTree = Schemas["WorkTree"];
export type WorkTreeNode = Schemas["WorkTreeNode"];
export type WorkloadSummary = Schemas["WorkloadSummary"];
export type ActorWorkload = Schemas["ActorWorkload"];
export type ActivityEvent = Schemas["ActivityEvent-Output"];
export type Priority = NonNullable<Schemas["PlanningPatch"]["priority"]>;
export type Disposition = Schemas["ChangeDisposition"]["disposition"];
export type Maturity = Schemas["ChangeMaturity"]["maturity"];
export type BulkWorkMutation = Schemas["BulkWorkMutationRequest"];
export type BulkOperationResult = Schemas["BulkOperationResult"];
export type BulkPreview = Schemas["BulkPreview"];
export type SearchPage = Schemas["SearchPage"];
export type WorkBlocker = Schemas["WorkBlocker"];
export type WorkResult = Schemas["WorkResult"];
export type VerificationSummary = Schemas["VerificationSummary"];
export type AcceptanceSummary = Schemas["AcceptanceSummary"];
export type OutcomeAcceptance = Schemas["OutcomeAcceptance"];
export type DocumentationExport = Schemas["DocumentationExport"];
export type ExportRequest = Schemas["ExportRequest"];
export type ImportConfiguration = Schemas["ImportConfiguration"];
export type ImportPreview = Schemas["ImportPreview"];
export type ImportResult = Schemas["ImportResult"];
export type PackageInspection = Schemas["PackageInspection"];
export type ImportValidationResult = Schemas["ImportValidationResult"];
/** A portability package as produced by export. Treated as an opaque JSON document. */
export type PortabilityPackage = Schemas["PortabilityPackage-Output"];
export type AssessmentResult = Schemas["AssessOutcome"]["result"];
export type EvidenceKind = Schemas["RegisterEvidence"]["kind"];
export type AcceptanceCriterion = Schemas["AcceptanceCriterion"];
export type CriterionResult = Schemas["AssessCriterion"]["result"];
export type CriterionAssessment = Schemas["CriterionAssessment"];
export type Evidence = Schemas["Evidence"];
export type OutcomeQueue =
  | "completed-unverified"
  | "requires-verification"
  | "requires-acceptance"
  | "rejected"
  | "requires-reassessment";

export type DiscoveryRecord = Schemas["DiscoveryRecord"];
export type QueryPage = Schemas["QueryPage"];
export type LabelTarget = { workspace_id: string; ref: { kind: "work_item" | "knowledge_record"; id: string } };
export type SavedView = Schemas["SavedView-Output"];
export type QuerySpec = Schemas["QuerySpecInput-Input"];
export type SavedViewPresentation = Schemas["ViewPresentation"];
export type QueryCapabilities = Schemas["QueryCapabilities"];
export type QueryFamilyCapabilities = Schemas["QueryFamilyCapabilities"];
export type QueryFieldDefinition = Schemas["QueryFieldDefinition"];
export type QueryPredicate = Schemas["QueryPredicateInput"];
export type KnowledgeKind = "decision" | "document" | "finding" | "assumption" | "risk" | "note";
/**
 * A knowledge record of any kind. The API returns one of several schemas that share
 * this shape; `details` holds the kind-specific fields, so it is read by key.
 */
export interface KnowledgeRecord {
  id: string;
  workspace_id: string;
  version: number;
  kind: string;
  title: string;
  summary?: string;
  content?: string;
  created_at: string;
  updated_at: string;
  archived_at?: string | null;
  references: ExternalReference[];
  details: Record<string, unknown>;
}
export type DecisionRecord = Schemas["DecisionRecord"];
export type ExternalReferenceInput = Schemas["ExternalReferenceInput"];
export type ExternalReference = Schemas["ExternalReference"];
export type DecisionDetails = Schemas["DecisionDetails"];
export type KnowledgeCreateBody =
  | Schemas["CreateDecisionRecord"]
  | Schemas["CreateFindingRecord"]
  | Schemas["CreateAssumptionRecord"]
  | Schemas["CreateRiskRecord"]
  | Schemas["CreateSimpleKnowledge"];
export type RiskStatus = Schemas["ChangeRiskStatus"]["status"];
export type AssumptionAssessment = Schemas["AssessAssumption"]["assessment"];
export type RecurrenceDefinition = Schemas["RecurrenceDefinition"];
export type RecurrenceOccurrence = Schemas["RecurrenceOccurrence"];
export type CreateRecurrenceBody = Schemas["CreateRecurrence"];
export type WorkTemplate = Schemas["WorkTemplate"];
export type TemplateInstantiationBody = Schemas["TemplateInstantiationInput"];
export type TemplatePlan = Schemas["TemplatePlan"];
export type TemplateNodeDocument = Schemas["TemplateNodeDocument"];
export type TemplateRelationship = Schemas["TemplateRelationship"];
export type EventSubscription = Schemas["EventSubscription"];
export type DomainEvent = Schemas["DomainEvent"];
export type HistoryTarget = Schemas["HistoryTarget"];
export type Revision = Schemas["Revision-Output"];
export type RestorationPreview = Schemas["RestorationPreview"];
export type DocumentationReportKind =
  | "adr"
  | "decision-log"
  | "change-log"
  | "overview"
  | "known-issues"
  | "technical-debt"
  | "verification"
  | "acceptance"
  | "evidence-register"
  | "traceability"
  | "outcome"
  | "work-trace"
  | "knowledge";

export type Queue = "inbox" | "backlog" | "selected" | "deferred";
export type View = Queue | "all";
