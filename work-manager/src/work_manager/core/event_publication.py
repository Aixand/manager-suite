from uuid import uuid5

from work_manager.core.events import DomainEvent, DomainEventType, EventPayload
from work_manager.core.shared import ActivityEvent, ActivityType, ResourceKind

# The public registry is independent of ActivityType. Only these aliases and
# activity names explicitly present in DomainEventType can reach the outbox.
_ALIASES = {
    ActivityType.WORK_ITEM_CAPTURED: DomainEventType.WORK_ITEM_CREATED,
    ActivityType.WORK_ITEM_DISCOVERED: DomainEventType.WORK_ITEM_CREATED,
    ActivityType.WORK_ITEM_FOLLOW_UP_CREATED: DomainEventType.WORK_ITEM_CREATED,
    ActivityType.WORK_ITEM_REFINED: DomainEventType.WORK_ITEM_DEFINITION_CHANGED,
    ActivityType.WORK_ITEM_TYPE_CHANGED: DomainEventType.WORK_ITEM_DEFINITION_CHANGED,
    ActivityType.WORK_ITEM_EXPECTED_OUTCOME_CHANGED: (
        DomainEventType.WORK_ITEM_DEFINITION_CHANGED
    ),
    ActivityType.WORK_ITEM_STATUS_CHANGED: DomainEventType.WORK_ITEM_LIFECYCLE_CHANGED,
    ActivityType.WORK_ITEM_STATUS_MIGRATED: DomainEventType.WORK_ITEM_LIFECYCLE_CHANGED,
    ActivityType.WORK_ITEM_DEFERRED: DomainEventType.WORK_ITEM_DISPOSITION_CHANGED,
    ActivityType.WORK_ITEM_RESUMED: DomainEventType.WORK_ITEM_DISPOSITION_CHANGED,
    ActivityType.WORK_ITEM_SELECTED: DomainEventType.WORK_ITEM_DISPOSITION_CHANGED,
    ActivityType.WORK_ITEM_UNSELECTED: DomainEventType.WORK_ITEM_DISPOSITION_CHANGED,
    ActivityType.WORK_ITEM_DUPLICATE_MARKED: DomainEventType.RELATIONSHIP_CREATED,
    ActivityType.WORK_ITEM_DUPLICATE_UNMARKED: DomainEventType.RELATIONSHIP_REMOVED,
    ActivityType.WORK_ITEM_SUPERSEDED: DomainEventType.RELATIONSHIP_CREATED,
    ActivityType.WORK_ITEM_SUPERSESSION_REMOVED: DomainEventType.RELATIONSHIP_REMOVED,
    ActivityType.KNOWLEDGE_CONTENT_RESTORED: DomainEventType.KNOWLEDGE_UPDATED,
    ActivityType.KNOWLEDGE_REFERENCE_ADDED: DomainEventType.KNOWLEDGE_UPDATED,
    ActivityType.KNOWLEDGE_REFERENCE_REMOVED: DomainEventType.KNOWLEDGE_UPDATED,
    ActivityType.TEMPLATE_EXTRACTED: DomainEventType.TEMPLATE_CREATED,
    ActivityType.OCCURRENCE_MATERIALIZED: DomainEventType.OCCURRENCE_MATERIALIZED,
    ActivityType.OCCURRENCE_SKIPPED: DomainEventType.OCCURRENCE_SKIPPED,
}
_NAMES = {event.value: event for event in DomainEventType}


def publish_activity(activity: ActivityEvent) -> DomainEvent | None:
    event_type = _ALIASES.get(activity.event_type) or _NAMES.get(activity.event_type)
    if (
        event_type is None
        or activity.operation_id is None
        or activity.recorded_at is None
    ):
        return None
    subject = activity.target
    if (
        event_type
        in {DomainEventType.RELATIONSHIP_CREATED, DomainEventType.RELATIONSHIP_REMOVED}
        and subject.kind is not ResourceKind.RELATIONSHIP
    ):
        link = next(
            (
                change.target
                for change in activity.revisions
                if change.target.kind is ResourceKind.RELATIONSHIP
            ),
            None,
        )
        if link is None:
            return None
        subject = link
    revision = next(
        (change for change in activity.revisions if change.target == subject),
        None,
    )
    if revision is None and not activity.field_changes:
        return None
    if (
        event_type is DomainEventType.WORK_ITEM_UPDATED
        and revision is not None
        and revision.definition_before != revision.definition_after
    ):
        event_type = DomainEventType.WORK_ITEM_DEFINITION_CHANGED

    return DomainEvent(
        event_id=uuid5(activity.id, f"domain-event:v1:{event_type}"),
        event_type=event_type,
        event_schema_version=1,
        workspace_id=activity.workspace_id,
        subject=subject,
        occurred_at=activity.occurred_at,
        published_at=activity.recorded_at,
        actor_id=activity.actor_id,
        operation_id=activity.operation_id,
        correlation_id=activity.correlation_id,
        resource_version=revision.after if revision else None,
        definition_revision=revision.definition_after if revision else None,
        content_revision=revision.content_after if revision else None,
        payload=EventPayload(
            revision.before if revision else None,
            revision.definition_before if revision else None,
            revision.content_before if revision else None,
        ),
    )
