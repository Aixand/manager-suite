"""Typed bindings for knowledge operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.knowledge.batches import KnowledgeBatches
from work_manager.application.knowledge.context import KnowledgeContexts
from work_manager.application.knowledge.decisions import DecisionOperations
from work_manager.application.knowledge.kinds import KnowledgeKinds
from work_manager.application.knowledge.records import KnowledgeRecords
from work_manager.application.knowledge.references import KnowledgeReferences
from work_manager.application.relationships.operations import RelationshipOperations
from work_manager.delegation import Methods


def _context(ctx: ServiceContext) -> KnowledgeContexts:
    return KnowledgeContexts(ctx.storage)


context = Methods(_context)
list_applicable_knowledge = context(KnowledgeContexts.list_applicable_knowledge)
list_applicable_decisions = context(KnowledgeContexts.list_applicable_decisions)
list_current_decisions = context(KnowledgeContexts.list_current_decisions)
get_knowledge_applicability = context(KnowledgeContexts.get_knowledge_applicability)
list_work_findings = context(KnowledgeContexts.list_work_findings)
list_work_documents = context(KnowledgeContexts.list_work_documents)
list_work_assumptions = context(KnowledgeContexts.list_work_assumptions)
list_work_risks = context(KnowledgeContexts.list_work_risks)
get_knowledge_context = context(KnowledgeContexts.get_knowledge_context)
get_risk_context = context(KnowledgeContexts.get_risk_context)
get_work_knowledge_context = context(KnowledgeContexts.get_work_knowledge_context)
get_project_knowledge_context = context(KnowledgeContexts.get_project_knowledge_context)
get_knowledge_summary = context(KnowledgeContexts.get_knowledge_summary)


def _batches(ctx: ServiceContext) -> KnowledgeBatches:
    return KnowledgeBatches(
        ctx.storage,
        ctx.max_batch_size,
        RelationshipOperations(ctx.storage, ctx.max_batch_size),
    )


batches = Methods(_batches)
bulk_create_knowledge_records = batches(KnowledgeBatches.bulk_create_knowledge_records)
bulk_update_knowledge_records = batches(KnowledgeBatches.bulk_update_knowledge_records)
bulk_archive_knowledge_records = batches(
    KnowledgeBatches.bulk_archive_knowledge_records
)
bulk_link_knowledge = batches(KnowledgeBatches.bulk_link_knowledge)


def _references(ctx: ServiceContext) -> KnowledgeReferences:
    return KnowledgeReferences(ctx.storage)


references = Methods(_references)
add_knowledge_reference = references(KnowledgeReferences.add_knowledge_reference)
remove_knowledge_reference = references(KnowledgeReferences.remove_knowledge_reference)
list_knowledge_references = references(KnowledgeReferences.list_knowledge_references)
add_work_reference = references(KnowledgeReferences.add_work_reference)
remove_work_reference = references(KnowledgeReferences.remove_work_reference)
list_work_references = references(KnowledgeReferences.list_work_references)


def _kinds(ctx: ServiceContext) -> KnowledgeKinds:
    return KnowledgeKinds(ctx.storage, KnowledgeRecords(ctx.storage))


kinds = Methods(_kinds)
record_finding = kinds(KnowledgeKinds.record_finding)
get_finding = kinds(KnowledgeKinds.get_finding)
list_findings = kinds(KnowledgeKinds.list_findings)
update_finding = kinds(KnowledgeKinds.update_finding)
create_work_from_finding = kinds(KnowledgeKinds.create_work_from_finding)
create_assumption = kinds(KnowledgeKinds.create_assumption)
get_assumption = kinds(KnowledgeKinds.get_assumption)
list_assumptions = kinds(KnowledgeKinds.list_assumptions)
list_assumptions_due_for_review = kinds(KnowledgeKinds.list_assumptions_due_for_review)
assess_assumption = kinds(KnowledgeKinds.assess_assumption)
create_risk = kinds(KnowledgeKinds.create_risk)
get_risk = kinds(KnowledgeKinds.get_risk)
list_risks = kinds(KnowledgeKinds.list_risks)
update_risk = kinds(KnowledgeKinds.update_risk)
set_risk_status = kinds(KnowledgeKinds.set_risk_status)
create_note = kinds(KnowledgeKinds.create_note)
create_document = kinds(KnowledgeKinds.create_document)
get_document = kinds(KnowledgeKinds.get_document)
list_notes = kinds(KnowledgeKinds.list_notes)
list_documents = kinds(KnowledgeKinds.list_documents)
update_document = kinds(KnowledgeKinds.update_document)


def _decisions(ctx: ServiceContext) -> DecisionOperations:
    return DecisionOperations(ctx.storage, KnowledgeRecords(ctx.storage))


decisions = Methods(_decisions)
create_decision = decisions(DecisionOperations.create_decision)
get_decision = decisions(DecisionOperations.get_decision)
list_decisions = decisions(DecisionOperations.list_decisions)
update_decision_draft = decisions(DecisionOperations.update_decision_draft)
accept_decision = decisions(DecisionOperations.accept_decision)
reject_decision = decisions(DecisionOperations.reject_decision)
reopen_decision_proposal = decisions(DecisionOperations.reopen_decision_proposal)
get_decision_status = decisions(DecisionOperations.get_decision_status)
get_decision_history = decisions(DecisionOperations.get_decision_history)
list_decision_history = decisions(DecisionOperations.list_decision_history)
list_decision_revisions = decisions(DecisionOperations.list_decision_revisions)
get_decision_revision = decisions(DecisionOperations.get_decision_revision)
get_accepted_decision_snapshot = decisions(
    DecisionOperations.get_accepted_decision_snapshot
)
correct_decision_record = decisions(DecisionOperations.correct_decision_record)
supersede_decision = decisions(DecisionOperations.supersede_decision)
get_current_decision = decisions(DecisionOperations.get_current_decision)
get_decision_supersession_chain = decisions(
    DecisionOperations.get_decision_supersession_chain
)
get_decision_predecessors = decisions(DecisionOperations.get_decision_predecessors)
get_decision_successors = decisions(DecisionOperations.get_decision_successors)
create_adr = decisions(DecisionOperations.create_adr)
get_adr = decisions(DecisionOperations.get_adr)
list_adrs = decisions(DecisionOperations.list_adrs)
render_adr_markdown = decisions(DecisionOperations.render_adr_markdown)


def _records(ctx: ServiceContext) -> KnowledgeRecords:
    return KnowledgeRecords(ctx.storage)


records = Methods(_records)
create_knowledge_record = records(KnowledgeRecords.create_knowledge_record)
get_knowledge_record = records(KnowledgeRecords.get_knowledge_record)
list_knowledge_records = records(KnowledgeRecords.list_knowledge_records)
update_knowledge_record = records(KnowledgeRecords.update_knowledge_record)
change_knowledge_scope = records(KnowledgeRecords.change_knowledge_scope)
archive_knowledge_record = records(KnowledgeRecords.archive_knowledge_record)
unarchive_knowledge_record = records(KnowledgeRecords.unarchive_knowledge_record)
delete_knowledge_record = records(KnowledgeRecords.delete_knowledge_record)
restore_knowledge_record = records(KnowledgeRecords.restore_knowledge_record)
