from work_manager.application.access import Capability
from work_manager.application.discovery.context_models import (
    PROFILES,
    ContextRequest,
    Section,
)
from work_manager.application.discovery.validation import QuerySpecInput, SearchInput

HISTORICAL_FAMILIES = frozenset({"activity_event", "revision"})
HISTORICAL_SECTIONS = frozenset(
    {
        Section.DEFINITION_CHANGES,
        Section.RECENT_ACTIVITY,
        Section.HISTORY,
        Section.HISTORICAL,
    }
)
READ = frozenset({Capability.READ})
HISTORY = READ | {Capability.HISTORY_READ}


def query_access(query: QuerySpecInput) -> frozenset[Capability]:
    if (
        query.get("visibility", "available") != "available"
        or query["family"] in HISTORICAL_FAMILIES
    ):
        return HISTORY
    return READ


def search_access(search: SearchInput) -> frozenset[Capability]:
    if (
        search.get("visibility", "available") != "available"
        or search.get("historical", False)
        or HISTORICAL_FAMILIES.intersection(search["families"])
        or any(
            query_access(query) == HISTORY
            for query in search.get("filters", {}).values()
        )
    ):
        return HISTORY
    return READ


def context_access(request: ContextRequest) -> frozenset[Capability]:
    profile = PROFILES[request.get("profile", "implementation")]
    sections = (set(profile.sections) | set(request.get("include", []))) - set(
        request.get("exclude", [])
    )
    if (
        request.get("visibility", "available") != "available"
        or request["subject"]["kind"] in HISTORICAL_FAMILIES
        or "historical_anchor" in request
        or HISTORICAL_SECTIONS.intersection(sections)
    ):
        return HISTORY
    return READ
