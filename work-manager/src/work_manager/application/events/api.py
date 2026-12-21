"""Typed bindings for events operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.events.queries import EventQueryOperations
from work_manager.application.events.subscriptions import EventSubscriptionOperations
from work_manager.delegation import Methods


def _queries(ctx: ServiceContext) -> EventQueryOperations:
    return EventQueryOperations(ctx.storage)


queries = Methods(_queries)
get_event_stream_boundaries = queries(EventQueryOperations.get_event_stream_boundaries)
get_domain_event = queries(EventQueryOperations.get_domain_event)
list_domain_events = queries(EventQueryOperations.list_domain_events)
replay_domain_events = queries(EventQueryOperations.replay_domain_events)


def _subscriptions(ctx: ServiceContext) -> EventSubscriptionOperations:
    return EventSubscriptionOperations(ctx.storage)


subscriptions = Methods(_subscriptions)
create_event_subscription = subscriptions(
    EventSubscriptionOperations.create_event_subscription
)
get_event_subscription = subscriptions(
    EventSubscriptionOperations.get_event_subscription
)
list_event_subscriptions = subscriptions(
    EventSubscriptionOperations.list_event_subscriptions
)
update_event_subscription = subscriptions(
    EventSubscriptionOperations.update_event_subscription
)
pause_event_subscription = subscriptions(
    EventSubscriptionOperations.pause_event_subscription
)
resume_event_subscription = subscriptions(
    EventSubscriptionOperations.resume_event_subscription
)
retire_event_subscription = subscriptions(
    EventSubscriptionOperations.retire_event_subscription
)
get_subscription_position = subscriptions(
    EventSubscriptionOperations.get_subscription_position
)
reset_subscription_position = subscriptions(
    EventSubscriptionOperations.reset_subscription_position
)
poll_event_subscription = subscriptions(
    EventSubscriptionOperations.poll_event_subscription
)
acknowledge_event_batch = subscriptions(
    EventSubscriptionOperations.acknowledge_event_batch
)
