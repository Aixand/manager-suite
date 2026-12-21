from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import cast
from uuid import UUID

from sqlalchemy import Select, Table, select, text, update
from sqlalchemy.engine import MappingResult
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.queries import Page, PageQuery
from work_manager.core.discovery import (
    QueryExpression,
    ResourceFamily,
    SearchDocument,
    SearchIndexIntegrity,
)
from work_manager.core.documents import work_item_document
from work_manager.core.history import field_change_document
from work_manager.core.labels import (
    Label,
    LabelLink,
    label_document,
    label_link_document,
)
from work_manager.core.outcome_documents import outcome_document, structured_document
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef
from work_manager.persistence.discovery_compile import compile_predicate
from work_manager.persistence.discovery_models import (
    DiscoveryConfigRow,
    DiscoveryGenerationRow,
    LabelLinkRow,
    LabelRow,
)
from work_manager.persistence.hierarchy import WORK_HIERARCHY
from work_manager.persistence.history_models import RevisionRow
from work_manager.persistence.history_reads import HistoryReads
from work_manager.persistence.knowledge_models import KnowledgeRow
from work_manager.persistence.models import (
    ActivityRow,
    ActorRow,
    AssignmentRow,
    CollectionRow,
    RelationshipRow,
    WorkItemRow,
)
from work_manager.persistence.outcome_models import (
    AcceptanceRow,
    AssessmentRow,
    CriterionRow,
    EvidenceRow,
    WorkResultRow,
)
from work_manager.persistence.outcomes import OutcomeRepository
from work_manager.persistence.search_schema import (
    INDEX_COLUMNS,
    TEXT_COLUMNS,
)
from work_manager.persistence.shared import fetch_page

_MODELS = {
    ResourceFamily.WORK_ITEM: WorkItemRow,
    ResourceFamily.COLLECTION: CollectionRow,
    ResourceFamily.ACTOR: ActorRow,
    ResourceFamily.ASSIGNMENT: AssignmentRow,
    ResourceFamily.RELATIONSHIP: RelationshipRow,
    ResourceFamily.KNOWLEDGE_RECORD: KnowledgeRow,
    ResourceFamily.ACCEPTANCE_CRITERION: CriterionRow,
    ResourceFamily.WORK_RESULT: WorkResultRow,
    ResourceFamily.EVIDENCE: EvidenceRow,
    ResourceFamily.OUTCOME_ASSESSMENT: AssessmentRow,
    ResourceFamily.OUTCOME_ACCEPTANCE: AcceptanceRow,
    ResourceFamily.REVISION: RevisionRow,
    ResourceFamily.ACTIVITY_EVENT: ActivityRow,
    ResourceFamily.LABEL: LabelRow,
}
_SCAN_BATCH_SIZE = 128


def _search_documents(rows: MappingResult) -> Iterator[SearchDocument]:
    try:
        for row in rows:
            yield SearchDocument(
                ResourceFamily(str(row["family"])),
                UUID(str(row["identity"])),
                int(row["resource_version"])
                if row["resource_version"] is not None
                else None,
                {name: str(row[name]) for name in TEXT_COLUMNS},
                tuple(
                    name
                    for i, name in enumerate(TEXT_COLUMNS)
                    if row[name] != row[f"match_{i}"]
                ),
            )
    except OperationalError as exc:
        raise WorkManagerError(
            ErrorCode.SEARCH_INDEX_UNAVAILABLE,
            "SQLite full-text index is unavailable",
        ) from exc


@dataclass(slots=True)
class DiscoveryRepository:
    _session: Session
    _reads: HistoryReads
    _outcomes: OutcomeRepository

    def discovery_cut(self, scope: UUID) -> tuple[int, bytes]:
        generation = self._session.get(DiscoveryGenerationRow, scope)
        configuration = self._session.get(DiscoveryConfigRow, 1)
        if configuration is None:
            raise WorkManagerError(
                ErrorCode.PERSISTENCE_ERROR, "Discovery configuration is unavailable"
            )
        return (
            generation.generation if generation is not None else 0,
            configuration.cursor_key,
        )

    @contextmanager
    def discovery_candidates(
        self,
        scope: UUID,
        family: ResourceFamily,
        expression: QueryExpression,
        *,
        identifiers: tuple[UUID, ...] | None = None,
    ) -> Generator[Iterator[UUID]]:
        table = cast(Table, _MODELS[family].__table__)
        identifier = table.c.id
        statement = select(identifier).where(table.c.workspace_id == scope)
        if identifiers is not None:
            statement = statement.where(identifier.in_(identifiers))
        if family is ResourceFamily.OUTCOME_ASSESSMENT:
            statement = statement.where(table.c.criterion_id.is_(None))
        compiled = compile_predicate(table, expression)
        if compiled.condition is not None:
            statement = statement.where(compiled.condition)
        with closing(
            self._session.scalars(statement.order_by(identifier)).yield_per(
                _SCAN_BATCH_SIZE
            )
        ) as rows:
            yield (UUID(str(value)) for value in rows)

    def discovery_document(self, scope: UUID, ref: ResourceRef) -> JsonObject | None:
        if ref.kind is ResourceKind.LABEL:
            label = self.discovery_label(scope, ref.id)
            return label_document(label) if label is not None else None
        if ref.kind is ResourceKind.LABEL_LINK:
            link = self._session.scalar(
                select(LabelLinkRow).where(
                    LabelLinkRow.workspace_id == scope,
                    LabelLinkRow.id == ref.id,
                )
            )
            return label_link_document(link.to_domain()) if link is not None else None
        if ref.kind is ResourceKind.ACTIVITY_EVENT:
            event = self._session.scalar(
                select(ActivityRow).where(
                    ActivityRow.workspace_id == scope,
                    ActivityRow.id == ref.id,
                )
            )
            if event is None:
                return None
            value = event.to_domain()
            document = structured_document(value)
            document["field_changes"] = [
                field_change_document(change) for change in value.field_changes
            ]
            return document
        if ref.kind is ResourceKind.REVISION:
            revision = self._reads.history_revision(scope, ref.id)
            if revision is None:
                return None
            document = structured_document(revision)
            document["changes"] = [
                field_change_document(change) for change in revision.changes
            ]
            return document
        if ref.kind is ResourceKind.EVIDENCE:
            evidence = self._outcomes.get_evidence(scope, ref.id)
            return outcome_document(evidence) if evidence is not None else None
        if ref.kind in {
            ResourceKind.WORK_RESULT,
            ResourceKind.OUTCOME_ASSESSMENT,
            ResourceKind.CRITERION_ASSESSMENT,
            ResourceKind.OUTCOME_ACCEPTANCE,
        }:
            immutable = self._reads.history_document(scope, ref)
            return immutable.snapshot if immutable is not None else None
        snapshot = self._reads.history_current(scope, ref)
        return snapshot.document if snapshot is not None else None

    def discovery_work_documents(
        self, scope: UUID, identifiers: tuple[UUID, ...]
    ) -> dict[UUID, tuple[JsonObject, bool]]:
        archive = WORK_HIERARCHY.effective_archive(WORK_HIERARCHY.table, scope)
        rows = self._session.execute(
            select(WorkItemRow, archive).where(
                WorkItemRow.workspace_id == scope, WorkItemRow.id.in_(identifiers)
            )
        )
        return {
            row.id: (work_item_document(row.to_domain()), archived)
            for row, archived in rows
        }

    def history_target_exists(self, scope: UUID, target: ResourceRef) -> bool:
        if target.kind in {ResourceKind.LABEL, ResourceKind.LABEL_LINK}:
            return self.discovery_document(scope, target) is not None
        return self._reads.history_target_exists(scope, target)

    def discovery_label(self, scope: UUID, identifier: UUID) -> Label | None:
        row = self._session.scalar(
            select(LabelRow).where(
                LabelRow.workspace_id == scope,
                LabelRow.id == identifier,
            )
        )
        return row.to_domain() if row is not None else None

    def discovery_label_by_key(self, scope: UUID, key: str) -> Label | None:
        row = self._session.scalar(
            select(LabelRow).where(
                LabelRow.workspace_id == scope,
                LabelRow.key == key,
            )
        )
        return row.to_domain() if row is not None else None

    def discovery_add_label(self, value: Label) -> None:
        self._session.add(
            LabelRow(
                id=value.id,
                workspace_id=value.workspace_id,
                key=value.key,
                name=value.name,
                description=value.description,
                color=value.color,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                archived_at=value.archived_at,
                version=value.version,
            )
        )
        self._session.flush()

    def discovery_save_label(self, value: Label, expected: int) -> bool:
        return (
            self._session.scalar(
                update(LabelRow)
                .where(
                    LabelRow.workspace_id == value.workspace_id,
                    LabelRow.id == value.id,
                    LabelRow.version == expected,
                )
                .values(
                    name=value.name,
                    description=value.description,
                    color=value.color,
                    updated_at=value.updated_at,
                    archived_at=value.archived_at,
                    version=value.version,
                )
                .returning(LabelRow.id)
            )
            is not None
        )

    def discovery_label_link(
        self, scope: UUID, label: UUID, target: ResourceRef
    ) -> LabelLink | None:
        row = self._session.scalar(
            select(LabelLinkRow).where(
                LabelLinkRow.workspace_id == scope,
                LabelLinkRow.label_id == label,
                LabelLinkRow.target_kind == target.kind.value,
                LabelLinkRow.target_id == target.id,
            )
        )
        return row.to_domain() if row is not None else None

    def discovery_add_label_link(self, value: LabelLink) -> None:
        self._session.add(
            LabelLinkRow(
                id=value.id,
                workspace_id=value.workspace_id,
                label_id=value.label_id,
                target_kind=value.target.kind.value,
                target_id=value.target.id,
                target_work_item_id=value.target.id
                if value.target.kind is ResourceKind.WORK_ITEM
                else None,
                target_knowledge_id=value.target.id
                if value.target.kind is ResourceKind.KNOWLEDGE_RECORD
                else None,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                detached_at=value.detached_at,
                version=value.version,
            )
        )
        self._session.flush()

    def discovery_save_label_link(self, value: LabelLink, expected: int) -> bool:
        return (
            self._session.scalar(
                update(LabelLinkRow)
                .where(
                    LabelLinkRow.workspace_id == value.workspace_id,
                    LabelLinkRow.id == value.id,
                    LabelLinkRow.version == expected,
                )
                .values(
                    detached_at=value.detached_at,
                    updated_at=value.updated_at,
                    version=value.version,
                )
                .returning(LabelLinkRow.id)
            )
            is not None
        )

    def discovery_label_links(
        self,
        scope: UUID,
        page: PageQuery,
        *,
        target: ResourceRef | None = None,
        label_id: UUID | None = None,
        historical: bool = False,
    ) -> Page[LabelLink]:
        return fetch_page(
            self._session,
            self._label_link_rows(scope, target, label_id, historical),
            page,
            LabelLinkRow.to_domain,
        )

    @contextmanager
    def scan_label_links(
        self, scope: UUID, label_id: UUID, *, historical: bool = False
    ) -> Generator[Iterator[LabelLink]]:
        statement = self._label_link_rows(scope, None, label_id, historical)
        with closing(
            self._session.scalars(
                statement.execution_options(yield_per=_SCAN_BATCH_SIZE)
            )
        ) as rows:
            yield (row.to_domain() for row in rows)

    def _label_link_rows(
        self,
        scope: UUID,
        target: ResourceRef | None,
        label_id: UUID | None,
        historical: bool,
    ) -> Select[LabelLinkRow]:
        statement = select(LabelLinkRow).where(LabelLinkRow.workspace_id == scope)
        if target is not None:
            statement = statement.where(
                LabelLinkRow.target_kind == target.kind.value,
                LabelLinkRow.target_id == target.id,
            )
        if label_id is not None:
            statement = statement.where(LabelLinkRow.label_id == label_id)
        if not historical:
            statement = statement.join(
                LabelRow, LabelRow.id == LabelLinkRow.label_id
            ).where(
                LabelLinkRow.detached_at.is_(None),
                LabelRow.archived_at.is_(None),
            )
        return statement.order_by(LabelLinkRow.created_at, LabelLinkRow.id)

    def discovery_active_labels(
        self, scope: UUID, target: ResourceRef
    ) -> tuple[UUID, ...]:
        return tuple(
            self._session.scalars(
                select(LabelLinkRow.label_id)
                .join(LabelRow, LabelRow.id == LabelLinkRow.label_id)
                .where(
                    LabelLinkRow.workspace_id == scope,
                    LabelLinkRow.target_kind == target.kind.value,
                    LabelLinkRow.target_id == target.id,
                    LabelLinkRow.detached_at.is_(None),
                    LabelRow.archived_at.is_(None),
                )
                .order_by(LabelLinkRow.label_id),
            )
        )

    @contextmanager
    def discovery_search_documents(
        self,
        scope: UUID,
        match: str,
        families: tuple[ResourceFamily, ...],
    ) -> Generator[Iterator[SearchDocument]]:
        placeholders = ", ".join(f":family_{index}" for index in range(len(families)))
        highlights = ", ".join(
            f"highlight(discovery_fts, {i + 4}, char(1), char(2)) AS match_{i}"
            for i in range(len(TEXT_COLUMNS))
        )
        statement = text(
            f"SELECT {INDEX_COLUMNS}, {highlights} FROM discovery_fts "
            "WHERE discovery_fts MATCH :match AND workspace = :scope "
            f"AND family IN ({placeholders}) AND EXISTS ("
            "SELECT 1 FROM discovery_search_source AS source "
            "WHERE source.workspace = discovery_fts.workspace "
            "AND source.family = discovery_fts.family "
            "AND source.identity = discovery_fts.identity "
            "AND source.resource_version IS discovery_fts.resource_version AND "
            + " AND ".join(
                f"source.{field} = discovery_fts.{field}" for field in TEXT_COLUMNS
            )
            + ")"
        )
        arguments = {
            "scope": scope.hex,
            "match": match,
            **{f"family_{index}": value.value for index, value in enumerate(families)},
        }
        try:
            rows = (
                self._session.execute(statement, arguments)
                .mappings()
                .yield_per(_SCAN_BATCH_SIZE)
            )
        except OperationalError as exc:
            raise WorkManagerError(
                ErrorCode.SEARCH_INDEX_UNAVAILABLE,
                "SQLite full-text index is unavailable",
            ) from exc
        with closing(rows):
            yield _search_documents(rows)

    def discovery_index_integrity(self, scope: UUID) -> SearchIndexIntegrity:
        def population(source: str) -> Counter[tuple[object, ...]]:
            rows = self._session.execute(
                text(f"SELECT {INDEX_COLUMNS} FROM {source} WHERE workspace = :scope"),
                {"scope": scope.hex},
            )
            return Counter(tuple(row) for row in rows)

        canonical = population("discovery_search_source")
        indexed = population("discovery_fts")
        canonical_keys = {row[:3] for row in canonical}
        indexed_keys: Counter[tuple[object, ...]] = Counter()
        for row, count in indexed.items():
            indexed_keys[row[:3]] += count
        return SearchIndexIntegrity(
            sum(canonical.values()),
            sum(indexed.values()),
            len(canonical_keys - indexed_keys.keys()),
            len(indexed_keys.keys() - canonical_keys),
            sum(
                count
                for row, count in indexed.items()
                if row[:3] in canonical_keys and row not in canonical
            ),
            sum(count - 1 for count in indexed_keys.values() if count > 1),
        )

    def discovery_rebuild_index(self, scope: UUID) -> SearchIndexIntegrity:
        parameters = {"scope": scope.hex}
        self._session.execute(
            text("DELETE FROM discovery_fts WHERE workspace = :scope"), parameters
        )
        self._session.execute(
            text(
                f"INSERT INTO discovery_fts ({INDEX_COLUMNS}) SELECT {INDEX_COLUMNS} "
                "FROM discovery_search_source WHERE workspace = :scope"
            ),
            parameters,
        )
        self._session.execute(
            text(
                "INSERT INTO discovery_generations (workspace_id, generation) "
                "VALUES (:scope, 1) "
                "ON CONFLICT (workspace_id) DO UPDATE SET generation = generation + 1"
            ),
            parameters,
        )
        return self.discovery_index_integrity(scope)
