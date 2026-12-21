"""Typed bindings for outcomes operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.outcomes.acceptance import OutcomeAcceptanceOperations
from work_manager.application.outcomes.assessments import OutcomeAssessments
from work_manager.application.outcomes.batches import OutcomeBatches
from work_manager.application.outcomes.definitions import OutcomeDefinitions
from work_manager.application.outcomes.records import OutcomeRecords
from work_manager.application.outcomes.views import OutcomeViews
from work_manager.delegation import Methods


def _views(ctx: ServiceContext) -> OutcomeViews:
    return OutcomeViews(ctx.storage)


views = Methods(_views)
list_verified_work = views(OutcomeViews.list_verified_work)
list_unverified_work = views(OutcomeViews.list_unverified_work)
list_stale_verification = views(OutcomeViews.list_stale_verification)
list_stale_acceptance = views(OutcomeViews.list_stale_acceptance)
list_rejected_outcomes = views(OutcomeViews.list_rejected_outcomes)
list_work_requiring_reassessment = views(OutcomeViews.list_work_requiring_reassessment)
list_work_requiring_verification = views(OutcomeViews.list_work_requiring_verification)
list_work_requiring_acceptance = views(OutcomeViews.list_work_requiring_acceptance)
list_completed_unverified_work = views(OutcomeViews.list_completed_unverified_work)
get_child_verification_summary = views(OutcomeViews.get_child_verification_summary)
get_descendant_verification_summary = views(
    OutcomeViews.get_descendant_verification_summary
)
get_project_outcome_summary = views(OutcomeViews.get_project_outcome_summary)
get_workspace_outcome_summary = views(OutcomeViews.get_workspace_outcome_summary)
get_collection_outcome_summary = views(OutcomeViews.get_collection_outcome_summary)
get_work_outcome_context = views(OutcomeViews.get_work_outcome_context)
get_verification_context = views(OutcomeViews.get_verification_context)
get_acceptance_context = views(OutcomeViews.get_acceptance_context)
list_stale_assessments = views(OutcomeViews.list_stale_assessments)
get_verification_change_impact = views(OutcomeViews.get_verification_change_impact)
get_evidence_invalidation_impact = views(OutcomeViews.get_evidence_invalidation_impact)


def _batches(ctx: ServiceContext) -> OutcomeBatches:
    return OutcomeBatches(ctx.storage, ctx.max_batch_size)


batches = Methods(_batches)
bulk_register_evidence = batches(OutcomeBatches.bulk_register_evidence)
bulk_record_work_results = batches(OutcomeBatches.bulk_record_work_results)
bulk_assess_acceptance_criteria = batches(
    OutcomeBatches.bulk_assess_acceptance_criteria
)
bulk_assess_work_outcomes = batches(OutcomeBatches.bulk_assess_work_outcomes)


def _acceptance(ctx: ServiceContext) -> OutcomeAcceptanceOperations:
    return OutcomeAcceptanceOperations(ctx.storage)


acceptance = Methods(_acceptance)
complete_verified_work = acceptance(OutcomeAcceptanceOperations.complete_verified_work)
get_verification_summary = acceptance(
    OutcomeAcceptanceOperations.get_verification_summary
)
get_work_verification_status = acceptance(
    OutcomeAcceptanceOperations.get_work_verification_status
)
accept_work_outcome = acceptance(OutcomeAcceptanceOperations.accept_work_outcome)
accept_work_outcome_with_exception = acceptance(
    OutcomeAcceptanceOperations.accept_work_outcome_with_exception
)
reject_work_outcome = acceptance(OutcomeAcceptanceOperations.reject_work_outcome)
withdraw_outcome_acceptance = acceptance(
    OutcomeAcceptanceOperations.withdraw_outcome_acceptance
)
get_current_outcome_acceptance = acceptance(
    OutcomeAcceptanceOperations.get_current_outcome_acceptance
)
list_outcome_acceptance_history = acceptance(
    OutcomeAcceptanceOperations.list_outcome_acceptance_history
)


def _assessments(ctx: ServiceContext) -> OutcomeAssessments:
    return OutcomeAssessments(ctx.storage)


assessments = Methods(_assessments)
assess_acceptance_criterion = assessments(
    OutcomeAssessments.assess_acceptance_criterion
)
assess_work_outcome = assessments(OutcomeAssessments.assess_work_outcome)
get_criterion_assessment = assessments(OutcomeAssessments.get_criterion_assessment)
get_outcome_assessment = assessments(OutcomeAssessments.get_outcome_assessment)
list_criterion_assessments = assessments(OutcomeAssessments.list_criterion_assessments)
list_outcome_assessments = assessments(OutcomeAssessments.list_outcome_assessments)
get_current_criterion_assessment = assessments(
    OutcomeAssessments.get_current_criterion_assessment
)
get_current_outcome_assessment = assessments(
    OutcomeAssessments.get_current_outcome_assessment
)
get_assessment_applicability = assessments(
    OutcomeAssessments.get_assessment_applicability
)


def _records(ctx: ServiceContext) -> OutcomeRecords:
    return OutcomeRecords(ctx.storage)


records = Methods(_records)
record_work_result = records(OutcomeRecords.record_work_result)
supersede_work_result = records(OutcomeRecords.supersede_work_result)
get_work_result = records(OutcomeRecords.get_work_result)
list_work_results = records(OutcomeRecords.list_work_results)
get_latest_work_result = records(OutcomeRecords.get_latest_work_result)
register_evidence = records(OutcomeRecords.register_evidence)
get_evidence = records(OutcomeRecords.get_evidence)
list_evidence = records(OutcomeRecords.list_evidence)
list_work_evidence = records(OutcomeRecords.list_work_evidence)
list_criterion_evidence = records(OutcomeRecords.list_criterion_evidence)
get_evidence_applicability = records(OutcomeRecords.get_evidence_applicability)
list_applicable_evidence = records(OutcomeRecords.list_applicable_evidence)
list_historical_evidence = records(OutcomeRecords.list_historical_evidence)
reassociate_evidence = records(OutcomeRecords.reassociate_evidence)
withdraw_evidence = records(OutcomeRecords.withdraw_evidence)
invalidate_evidence = records(OutcomeRecords.invalidate_evidence)


def _definitions(ctx: ServiceContext) -> OutcomeDefinitions:
    return OutcomeDefinitions(ctx.storage)


definitions = Methods(_definitions)
set_expected_outcome = definitions(OutcomeDefinitions.set_expected_outcome)
clear_expected_outcome = definitions(OutcomeDefinitions.clear_expected_outcome)
get_work_definition = definitions(OutcomeDefinitions.get_work_definition)
get_work_definition_baseline = definitions(
    OutcomeDefinitions.get_work_definition_baseline
)
list_work_definition_baselines = definitions(
    OutcomeDefinitions.list_work_definition_baselines
)
capture_work_definition_baseline = definitions(
    OutcomeDefinitions.capture_work_definition_baseline
)
create_acceptance_criterion = definitions(
    OutcomeDefinitions.create_acceptance_criterion
)
get_acceptance_criterion = definitions(OutcomeDefinitions.get_acceptance_criterion)
list_acceptance_criteria = definitions(OutcomeDefinitions.list_acceptance_criteria)
update_acceptance_criterion = definitions(
    OutcomeDefinitions.update_acceptance_criterion
)
remove_acceptance_criterion = definitions(
    OutcomeDefinitions.remove_acceptance_criterion
)
restore_acceptance_criterion = definitions(
    OutcomeDefinitions.restore_acceptance_criterion
)
reorder_acceptance_criterion = definitions(
    OutcomeDefinitions.reorder_acceptance_criterion
)
