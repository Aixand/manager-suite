"""Typed bindings for templates operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.templates.cloning import CloneOperations
from work_manager.application.templates.operations import TemplateOperations
from work_manager.delegation import Methods


def _cloning(ctx: ServiceContext) -> CloneOperations:
    return CloneOperations(ctx.storage)


cloning = Methods(_cloning)
preview_work_duplication = cloning(CloneOperations.preview_work_duplication)
preview_work_subtree_clone = cloning(CloneOperations.preview_work_subtree_clone)
duplicate_work_item = cloning(CloneOperations.duplicate_work_item)
clone_work_subtree = cloning(CloneOperations.clone_work_subtree)
preview_template_from_work = cloning(CloneOperations.preview_template_from_work)
create_template_from_work = cloning(CloneOperations.create_template_from_work)


def _operations(ctx: ServiceContext) -> TemplateOperations:
    return TemplateOperations(ctx.storage)


operations = Methods(_operations)
create_work_template = operations(TemplateOperations.create_work_template)
get_work_template = operations(TemplateOperations.get_work_template)
list_work_templates = operations(TemplateOperations.list_work_templates)
update_work_template = operations(TemplateOperations.update_work_template)
deactivate_work_template = operations(TemplateOperations.deactivate_work_template)
reactivate_work_template = operations(TemplateOperations.reactivate_work_template)
list_template_revisions = operations(TemplateOperations.list_template_revisions)
preview_template_instantiation = operations(
    TemplateOperations.preview_template_instantiation
)
instantiate_work_template = operations(TemplateOperations.instantiate_work_template)
list_template_instantiations = operations(
    TemplateOperations.list_template_instantiations
)
get_template_context = operations(TemplateOperations.get_template_context)
