import json
from collections import defaultdict
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Integer,
    Select,
    Text,
    Uuid,
    case,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.selectable import CTE

from work_manager.application.knowledge.queries import KnowledgeQuery
from work_manager.application.knowledge.results import (
    ApplicabilityOptions,
    ApplicabilityReason,
    ApplicabilityReasonKind,
    ApplicableKnowledge,
)
from work_manager.application.queries import HierarchyPage, Page
from work_manager.core.relationships import RelationshipKind
from work_manager.core.work import WorkItem
from work_manager.persistence.hierarchy import COLLECTION_HIERARCHY, WORK_HIERARCHY
from work_manager.persistence.knowledge_models import KnowledgeRow
from work_manager.persistence.models import (
    CollectionRow,
    MembershipRow,
    RelationshipRow,
)

_REASON_LIMIT = 100
_NULL_ID = literal(None, type_=Uuid())
_NULL_TEXT = literal(None, type_=Text())
_NULL_DISTANCE = literal(None, type_=Integer())


def _work_paths(scope: UUID, item: UUID, options: ApplicabilityOptions) -> CTE:
    ancestors = WORK_HIERARCHY.walk(
        scope,
        item,
        ancestors=True,
        max_depth=options.maximum_ancestor_depth if options.include_ancestors else 0,
    )
    upward = select(ancestors.c.id.label("id"), ancestors.c.depth.label("distance"))
    if not options.include_descendants:
        return upward.cte()
    descendants = WORK_HIERARCHY.walk(
        scope,
        item,
        max_depth=options.maximum_descendant_depth,
        tree_visibility=HierarchyPage(),
    )
    return upward.union_all(
        select(descendants.c.id, -descendants.c.depth).where(descendants.c.depth > 0)
    ).cte()


def _collection_scopes(scope: UUID, paths: CTE, nested: bool) -> Select[UUID]:
    direct = (
        select(MembershipRow.collection_id)
        .join(
            CollectionRow,
            (CollectionRow.workspace_id == scope)
            & (CollectionRow.id == MembershipRow.collection_id),
        )
        .where(
            MembershipRow.workspace_id == scope,
            MembershipRow.work_item_id.in_(
                select(paths.c.id).where(paths.c.distance <= 0)
            ),
            MembershipRow.deleted_at.is_(None),
            MembershipRow.archived_at.is_(None),
            CollectionRow.deleted_at.is_(None),
            ~COLLECTION_HIERARCHY.effective_archive(COLLECTION_HIERARCHY.table, scope),
        )
    )
    if not nested:
        return direct
    collect = (
        select(
            CollectionRow.id.label("id"),
            CollectionRow.parent_collection_id.label("parent_id"),
        )
        .where(
            CollectionRow.workspace_id == scope,
            CollectionRow.id.in_(direct),
        )
        .cte(recursive=True)
    )
    parent = aliased(CollectionRow)
    collect = collect.union(
        select(parent.id, parent.parent_collection_id)
        .join(collect, collect.c.parent_id == parent.id)
        .where(
            parent.workspace_id == scope,
            parent.deleted_at.is_(None),
            parent.archived_at.is_(None),
        )
    )
    return select(collect.c.id)


def _facts(scope: UUID, item: WorkItem, options: ApplicabilityOptions) -> CTE:
    paths = _work_paths(scope, item.id, options)
    collection_ids = _collection_scopes(
        scope, paths, options.include_nested_collections
    )
    workspace = select(
        KnowledgeRow.id.label("record_id"),
        literal("workspace_scope").label("reason"),
        literal(scope, type_=Uuid()).label("resource_id"),
        _NULL_DISTANCE.label("distance"),
        _NULL_ID.label("relationship_id"),
        _NULL_TEXT.label("relationship_kind"),
        literal(False, type_=Boolean()).label("direct"),
    ).where(KnowledgeRow.workspace_id == scope, KnowledgeRow.scope_kind == "workspace")
    work_scope = (
        select(
            KnowledgeRow.id,
            case(
                (paths.c.distance == 0, "work_item_scope"),
                (paths.c.distance > 0, "ancestor_scope"),
                else_="descendant_scope",
            ),
            KnowledgeRow.work_item_id,
            func.abs(paths.c.distance),
            _NULL_ID,
            _NULL_TEXT,
            paths.c.distance == 0,
        )
        .join(paths, paths.c.id == KnowledgeRow.work_item_id)
        .where(
            KnowledgeRow.workspace_id == scope, KnowledgeRow.scope_kind == "work_item"
        )
    )
    collection = select(
        KnowledgeRow.id,
        literal("collection_scope"),
        KnowledgeRow.collection_id,
        _NULL_DISTANCE,
        _NULL_ID,
        _NULL_TEXT,
        literal(False, type_=Boolean()),
    ).where(
        KnowledgeRow.workspace_id == scope,
        KnowledgeRow.scope_kind == "collection",
        KnowledgeRow.collection_id.in_(collection_ids),
    )
    from_work = (
        select(
            KnowledgeRow.id,
            literal("provenance"),
            KnowledgeRow.source_work_item_id,
            _NULL_DISTANCE,
            _NULL_ID,
            _NULL_TEXT,
            paths.c.distance == 0,
        )
        .join(paths, paths.c.id == KnowledgeRow.source_work_item_id)
        .where(
            KnowledgeRow.workspace_id == scope,
            paths.c.distance <= 0,
        )
    )
    links = (
        select(
            RelationshipRow.source_id,
            case(
                (
                    RelationshipRow.kind == RelationshipKind.APPLIES_TO.value,
                    "applies_to",
                ),
                (
                    RelationshipRow.kind == RelationshipKind.PRODUCED_BY.value,
                    "origin_relationship",
                ),
                else_="work_relationship",
            ),
            RelationshipRow.target_id,
            _NULL_DISTANCE,
            RelationshipRow.id,
            RelationshipRow.kind,
            paths.c.distance == 0,
        )
        .join(paths, paths.c.id == RelationshipRow.target_id)
        .where(
            RelationshipRow.workspace_id == scope,
            RelationshipRow.source_kind == "knowledge_record",
            RelationshipRow.target_kind == "work_item",
            RelationshipRow.deleted_at.is_(None),
            paths.c.distance <= 0,
        )
    )
    candidates = [workspace, work_scope, collection, from_work, links]
    if options.match_external_references and (
        item.references or item.provenance.references
    ):
        refs = json.dumps(
            [
                {"uri": ref.uri.strip(), "revision": ref.revision, "anchor": ref.anchor}
                for ref in (*item.references, *item.provenance.references)
            ]
        )
        work_refs = func.json_each(refs).table_valued("value")
        knowledge_refs = func.json_each(KnowledgeRow.references).table_valued("value")
        matching_scope = (
            select(literal(1))
            .select_from(work_refs)
            .where(
                KnowledgeRow.external_scope["uri"].as_string()
                == func.json_extract(work_refs.c.value, "$.uri"),
                KnowledgeRow.external_scope["revision"]
                .as_string()
                .is_not_distinct_from(
                    func.json_extract(work_refs.c.value, "$.revision")
                ),
                KnowledgeRow.external_scope["anchor"]
                .as_string()
                .is_not_distinct_from(func.json_extract(work_refs.c.value, "$.anchor")),
            )
            .correlate(KnowledgeRow)
            .exists()
        )
        matching_ref = (
            select(literal(1))
            .select_from(work_refs)
            .join(
                knowledge_refs,
                func.json_extract(knowledge_refs.c.value, "$.uri")
                == func.json_extract(work_refs.c.value, "$.uri"),
            )
            .where(
                func.json_extract(
                    knowledge_refs.c.value, "$.revision"
                ).is_not_distinct_from(
                    func.json_extract(work_refs.c.value, "$.revision")
                ),
                func.json_extract(
                    knowledge_refs.c.value, "$.anchor"
                ).is_not_distinct_from(
                    func.json_extract(work_refs.c.value, "$.anchor")
                ),
            )
            .correlate(KnowledgeRow)
            .exists()
        )
        candidates.append(
            select(
                KnowledgeRow.id,
                literal("external_reference"),
                _NULL_ID,
                _NULL_DISTANCE,
                _NULL_ID,
                _NULL_TEXT,
                literal(False, type_=Boolean()),
            ).where(
                KnowledgeRow.workspace_id == scope, or_(matching_scope, matching_ref)
            )
        )
    return union_all(*candidates).cte()


def applicable_knowledge(
    session: Session,
    records: Select[KnowledgeRow],
    scope: UUID,
    item: WorkItem,
    query: KnowledgeQuery,
    options: ApplicabilityOptions,
    *,
    record_id: UUID | None = None,
) -> Page[ApplicableKnowledge]:
    facts = _facts(scope, item, options)
    eligible = select(facts.c.record_id)
    if options.only_direct:
        eligible = eligible.where(facts.c.direct)
    records = records.where(KnowledgeRow.id.in_(eligible))
    if options.historical_decisions_only:
        records = records.where(
            KnowledgeRow.decision_status.in_(("rejected", "superseded"))
        )
    elif options.exclude_historical_decisions:
        records = records.where(
            or_(
                KnowledgeRow.decision_status.is_(None),
                KnowledgeRow.decision_status.not_in(("rejected", "superseded")),
            )
        )
    if record_id is not None:
        records = records.where(KnowledgeRow.id == record_id)
    total = (
        session.scalar(
            select(func.count()).select_from(records.order_by(None).subquery())
        )
        or 0
    )
    data = list(session.scalars(records.limit(query.limit).offset(query.offset)))
    if not data:
        return Page([], total, query.limit, query.offset)
    reason_order = (
        facts.c.direct.desc(),
        facts.c.reason,
        facts.c.distance,
        facts.c.resource_id,
        facts.c.relationship_kind,
        facts.c.relationship_id,
    )
    ranked = (
        select(
            facts,
            func.row_number()
            .over(
                partition_by=facts.c.record_id,
                order_by=reason_order,
            )
            .label("sequence"),
        )
        .where(facts.c.record_id.in_(tuple(row.id for row in data)))
        .subquery()
    )
    reason_rows = session.execute(
        select(ranked)
        .where(ranked.c.sequence <= _REASON_LIMIT + 1)
        .order_by(ranked.c.record_id, ranked.c.sequence)
    )
    reasons: dict[UUID, list[ApplicabilityReason]] = defaultdict(list)
    for (
        identifier,
        kind,
        related,
        depth,
        link,
        relationship_kind,
        direct,
        _,
    ) in reason_rows:
        reasons[identifier].append(
            ApplicabilityReason(
                ApplicabilityReasonKind(kind),
                related,
                depth,
                link,
                RelationshipKind(relationship_kind)
                if relationship_kind is not None
                else None,
                bool(direct),
            )
        )
    return Page(
        [
            ApplicableKnowledge(
                row.to_domain(),
                tuple(reasons[row.id][:_REASON_LIMIT]),
                len(reasons[row.id]) > _REASON_LIMIT,
            )
            for row in data
        ],
        total,
        query.limit,
        query.offset,
    )
