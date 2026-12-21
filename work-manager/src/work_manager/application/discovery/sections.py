from dataclasses import dataclass, replace
from datetime import datetime

from work_manager.application.common import require_work_item
from work_manager.application.discovery.adapters import (
    KnowledgeDiscoveryInput,
    applicable_in_view,
    historical_in_view,
    visible_blocker,
)
from work_manager.application.discovery.budget import ContextEntry, SectionPlan
from work_manager.application.discovery.context_models import ContextDiagnostic, Section
from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.navigation import traverse
from work_manager.application.discovery.reader import PinnedReader
from work_manager.application.discovery.redaction import redact_context
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.history.revisions import coverage_for
from work_manager.application.history.validation import HistoricalAnchorInput
from work_manager.application.outcomes.queries import CriterionQuery
from work_manager.application.outcomes.validation import OutcomeContextQueryInput
from work_manager.application.outcomes.views import work_outcome_state
from work_manager.application.queries import (
    AssignmentQuery,
    HierarchyPage,
    PageQuery,
    Visibility,
    WorkItemQuery,
)
from work_manager.core.coordination import BlockerInfo
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.documents import status_document, work_item_document
from work_manager.core.history import RevisionKind
from work_manager.core.knowledge import KnowledgeKind
from work_manager.core.outcome_documents import structured_document
from work_manager.core.outcomes import AcceptanceState, DiagnosticKind
from work_manager.core.relationships import RelationshipDirection, RelationshipKind
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef

_KNOWLEDGE = {
    Section.KNOWLEDGE: None,
    Section.DECISIONS: KnowledgeKind.DECISION,
    Section.FINDINGS: KnowledgeKind.FINDING,
    Section.ASSUMPTIONS: KnowledgeKind.ASSUMPTION,
    Section.RISKS: KnowledgeKind.RISK,
    Section.DOCUMENTS: KnowledgeKind.DOCUMENT,
}
_COMMON = frozenset(
    {
        Section.DEFINITION,
        Section.LABELS,
        Section.RECENT_ACTIVITY,
        Section.HISTORY,
        Section.HISTORICAL,
        Section.REFERENCES,
    }
)
_WORK_ONLY = frozenset(Section) - _COMMON


@dataclass(frozen=True, slots=True)
class ContextExpansion:
    ancestor_depth: int
    descendant_depth: int
    dependency_depth: int
    project: bool
    historical_anchor: HistoricalAnchorInput | None
    include_later: bool
    evaluated_at: datetime


class SectionAssembler:
    def __init__(
        self,
        reader: PinnedReader,
        view: DiscoveryView,
        target: ResourceRef,
        expansion: ContextExpansion,
    ) -> None:
        self.reader, self.view, self.target, self.expansion = (
            reader,
            view,
            target,
            expansion,
        )
        self.scope = view.scope
        self.document = view.require(target)
        self.repo = view.repo
        self.is_work = target.kind is ResourceKind.WORK_ITEM
        self.allow_archive = view.visibility is not DiscoveryVisibility.AVAILABLE
        self.allow_deleted = view.visibility is DiscoveryVisibility.HISTORICAL
        self._blockers: list[BlockerInfo] | None = None
        self._blocker_source_limited = False

    def _entry(
        self,
        value: object,
        target: ResourceRef | None = None,
        *,
        view: DiscoveryView | None = None,
    ) -> ContextEntry:
        return ContextEntry(
            redact_context(view or self.view, structured_document(value)), target
        )

    def _result(
        self,
        items: list[ContextEntry],
        limit: int,
        offset: int,
        more: bool = False,
    ) -> SectionPlan:
        return SectionPlan(
            tuple(items[:limit]), limit, offset, more or len(items) > limit
        )

    def plan(self, section: Section, limit: int, offset: int) -> SectionPlan:
        if section in _WORK_ONLY and not self.is_work:
            return SectionPlan(
                (),
                limit,
                offset,
                unavailable=True,
                unavailable_reason="section_requires_work_item",
            )
        page = PageQuery(limit=max(limit, 1), offset=offset)
        if section is Section.DEFINITION:
            fields = {
                "id",
                "workspace_id",
                "title",
                "name",
                "description",
                "version",
                "kind",
                "definition_revision",
                "content_revision",
                "type_id",
                "intent",
                "expected_outcome",
                "summary",
                "content",
            }
            selected = {key: raw for key, raw in self.document.items() if key in fields}
            return self._result(
                [self._entry(selected)] if offset == 0 else [], limit, offset
            )
        if section is Section.ORIGINAL_CAPTURE:
            provenance = self.document.get("provenance")
            return self._result(
                [self._entry({"provenance": provenance})]
                if provenance and offset == 0
                else [],
                limit,
                offset,
            )
        if section is Section.REFERENCES:
            references = self.document.get("references")
            selected_refs = (
                [self._entry(value) for value in references if isinstance(value, dict)]
                if isinstance(references, list)
                else []
            )
            return self._result(selected_refs[offset:], limit, offset)
        if section in {
            Section.ORGANIZATION,
            Section.ANCESTORS,
            Section.CHILDREN,
            Section.DESCENDANTS,
            Section.COLLECTIONS,
        }:
            return self._organization(section, limit, offset)
        if section in {Section.DEPENDENCIES, Section.DEPENDENTS, Section.BLOCKERS}:
            return self._dependency(section, limit, offset)
        if section in _KNOWLEDGE:
            return self._knowledge(section, limit, offset)
        if section in {
            Section.RESULTS,
            Section.CRITERIA,
            Section.EVIDENCE,
            Section.ASSESSMENTS,
            Section.OUTCOMES,
            Section.ACCEPTANCE,
        }:
            return self._outcomes(section, limit, offset)
        if section is Section.LIFECYCLE:
            work = require_work_item(self.repo, self.scope, self.target.id)
            status = self.repo.get_status(self.scope, work.status_id)
            payload: JsonObject = {
                "status": status_document(status) if status is not None else None,
                "maturity": work.maturity.value,
                "disposition": work.disposition.value,
            }
            payload.update(
                {
                    name: value
                    for name, value in self.document.items()
                    if name
                    in {
                        "started_at",
                        "completed_at",
                        "cancelled_at",
                        "status_changed_at",
                    }
                }
            )
            return self._result(
                [self._entry(payload)] if offset == 0 else [], limit, offset
            )
        if section is Section.PLANNING:
            work = require_work_item(self.repo, self.scope, self.target.id)
            context = self.reader.get_planning_context(
                self.scope,
                work.id,
                {
                    "limit": max(limit, 1),
                    "offset": offset,
                    "max_depth": max(1, self.expansion.descendant_depth),
                    "include_archived": self.allow_archive,
                    "include_deleted": self.allow_deleted,
                },
                as_of=self.expansion.evaluated_at,
            )
            content: JsonObject = {
                "planning": self.document.get("planning", {"priority": "none"}),
                "progress": self.document.get("progress"),
                "temporal_state": structured_document(context.temporal_state),
                "conflicts": [
                    structured_document(value)
                    for value in context.planning_conflicts.items
                ],
            }
            if self.expansion.descendant_depth > 0:
                content.update(
                    descendant_progress=structured_document(
                        context.descendant_progress
                    ),
                    effort_summary=structured_document(context.effort_summary),
                )
            return self._result(
                [self._entry(content)],
                limit,
                offset,
                context.planning_conflicts.has_more,
            )
        if section is Section.ASSIGNMENTS:
            assignments = self.repo.list_assignments(
                self.scope,
                AssignmentQuery(
                    work_item_id=self.target.id,
                    limit=page.limit,
                    offset=offset,
                    available_only=not self.repo.allows_history,
                ),
            )
            return self._result(
                [
                    self._entry(value, ResourceRef(ResourceKind.ASSIGNMENT, value.id))
                    for value in assignments.items
                    if self.view.visible(ResourceRef(ResourceKind.ASSIGNMENT, value.id))
                ],
                limit,
                offset,
                assignments.has_more,
            )
        if section is Section.LABELS:
            if self.target.kind not in {
                ResourceKind.WORK_ITEM,
                ResourceKind.KNOWLEDGE_RECORD,
            }:
                return SectionPlan((), limit, offset, unavailable=True)
            links = self.repo.discovery_label_links(
                self.scope,
                page,
                target=self.target,
                historical=self.allow_deleted,
            )
            labels: list[ContextEntry] = []
            for link in links.items:
                ref = ResourceRef(ResourceKind.LABEL, link.label_id)
                value = self.view.document(ref)
                if value is not None and self.view.visible(ref):
                    labels.append(self._entry(value, ref))
            return self._result(labels, limit, offset, links.has_more)
        if section is Section.HISTORICAL:
            return self._historical(limit, offset)
        return self._history(section, limit, offset)

    def _organization(self, section: Section, limit: int, offset: int) -> SectionPlan:
        depth = (
            self.expansion.ancestor_depth
            if section is Section.ANCESTORS
            else self.expansion.descendant_depth
        )
        page = HierarchyPage(
            limit=max(limit, 1),
            offset=offset,
            max_depth=depth,
            archive_state=Visibility.ANY if self.allow_archive else Visibility.ACTIVE,
            deletion_state=Visibility.ANY if self.allow_deleted else Visibility.ACTIVE,
        )
        if section is Section.ORGANIZATION:
            context = self.reader.get_organization_context(
                self.scope,
                self.target.id,
                {
                    "limit": 1,
                    "archive_state": page.archive_state.value,
                    "deletion_state": page.deletion_state.value,
                },
            )
            parent = context.parent
            values = (
                [
                    self._entry(
                        work_item_document(parent),
                        ResourceRef(ResourceKind.WORK_ITEM, parent.id),
                    )
                ]
                if parent is not None
                and self.view.visible(ResourceRef(ResourceKind.WORK_ITEM, parent.id))
                and offset == 0
                else []
            )
            return self._result(values, limit, offset)
        if section is Section.COLLECTIONS:
            result = self.repo.list_members(
                self.scope, page, work_item_id=self.target.id
            )
            return self._result(
                [
                    self._entry(
                        value.collection,
                        ResourceRef(ResourceKind.COLLECTION, value.collection.id),
                    )
                    for value in result.items
                    if self.view.visible(
                        ResourceRef(ResourceKind.MEMBERSHIP, value.membership.id)
                    )
                ],
                limit,
                offset,
                result.has_more,
            )
        if section is Section.CHILDREN:
            children = self.repo.list_work_items(
                self.scope,
                WorkItemQuery(
                    parent_id=self.target.id,
                    parent_filtered=True,
                    archive_state=page.archive_state,
                    deletion_state=page.deletion_state,
                    limit=page.limit,
                    offset=offset,
                ),
            )
            if depth == 0:
                return SectionPlan(
                    (),
                    limit,
                    offset,
                    boundary_reason="depth_limit" if children.items else None,
                )
        else:
            children = self.repo.work_navigation(
                self.scope, self.target.id, page, ancestors=section is Section.ANCESTORS
            )
        entries = [
            self._entry(
                work_item_document(value), ResourceRef(ResourceKind.WORK_ITEM, value.id)
            )
            for value in children.items
            if self.view.visible(ResourceRef(ResourceKind.WORK_ITEM, value.id))
        ]
        return self._result(entries, limit, offset, children.has_more)

    def _dependency(self, section: Section, limit: int, offset: int) -> SectionPlan:
        outgoing = section is Section.DEPENDENCIES
        prefix = int(outgoing)
        depth = self.expansion.dependency_depth
        page_offset = max(0, offset - prefix)
        if section is Section.BLOCKERS:
            entries: list[ContextEntry] = []
            for blocker in self._visible_blockers()[
                offset : offset + max(1, limit) + 1
            ]:
                target = (
                    ResourceRef(ResourceKind.WORK_BLOCKER, blocker.explicit_blocker_id)
                    if blocker.explicit_blocker_id
                    else ResourceRef(ResourceKind.RELATIONSHIP, blocker.relationship_id)
                    if blocker.relationship_id
                    else None
                )
                entries.append(self._entry(blocker, target))
            return SectionPlan(
                tuple(entries[:limit]),
                limit,
                offset,
                len(entries) > limit,
                boundary_reason="blocker_source_limit"
                if self._blocker_source_limited
                else None,
            )
        entries = (
            [
                self._entry(
                    {
                        "ready": self.repo.dependency_counts(
                            self.scope,
                            self.target.id,
                            available_only=not self.allow_archive,
                        ).ready
                    }
                )
            ]
            if outgoing and offset == 0
            else []
        )
        if depth != 1:
            expanded = traverse(
                self.view,
                self.target,
                (RelationshipKind.DEPENDS_ON,),
                RelationshipDirection.OUTGOING
                if outgoing
                else RelationshipDirection.INCOMING,
                depth,
                100,
                150,
                False,
            )
            entries.extend(
                self._entry(edge, ResourceRef(ResourceKind.RELATIONSHIP, edge.id))
                for edge in expanded.edges[page_offset:]
            )
            return SectionPlan(
                tuple(entries[:limit]),
                limit,
                offset,
                len(entries) > limit,
                boundary_reason=expanded.diagnostics[0]
                if expanded.diagnostics
                else None,
            )
        remaining, more, source_limit = self._direct_dependency_entries(
            outgoing,
            page_offset,
            max(1, limit + 1),
        )
        entries.extend(remaining)
        return SectionPlan(
            tuple(entries[:limit]),
            limit,
            offset,
            len(entries) > limit or more,
            boundary_reason="dependency_source_limit" if source_limit else None,
        )

    def _direct_dependency_entries(
        self,
        outgoing: bool,
        offset: int,
        limit: int,
    ) -> tuple[list[ContextEntry], bool, bool]:
        entries: list[ContextEntry] = []
        visible = 0
        load = (
            self.reader.list_prerequisites if outgoing else self.reader.list_dependents
        )
        for source_offset in range(0, MAX_CANDIDATES, 100):
            self.repo.check_request_deadline()
            page = load(
                self.scope,
                self.target.id,
                {"limit": 100, "offset": source_offset},
                available_only=not self.allow_archive,
            )
            for value in page.items:
                ref = ResourceRef(ResourceKind.RELATIONSHIP, value.relationship.id)
                if not self.view.visible(ref):
                    continue
                if visible >= offset:
                    if len(entries) == limit:
                        return entries, True, False
                    entries.append(self._entry(value, ref))
                visible += 1
            if not page.has_more:
                return entries, False, False
        return entries, False, True

    def _visible_blockers(self) -> list[BlockerInfo]:
        if self._blockers is not None:
            return self._blockers
        visible: list[BlockerInfo] = []
        for offset in range(0, MAX_CANDIDATES, 100):
            self.repo.check_request_deadline()
            page = self.reader.list_blockers(
                self.scope,
                self.target.id,
                {"limit": 100, "offset": offset},
                available_only=not self.allow_archive,
            )
            visible.extend(
                value for value in page.items if visible_blocker(self.view, value)
            )
            self._blocker_source_limited = page.has_more
            if not page.has_more:
                break
        self._blockers = visible
        return visible

    def _knowledge(self, section: Section, limit: int, offset: int) -> SectionPlan:
        query: KnowledgeDiscoveryInput = {
            "limit": max(limit, 1),
            "offset": offset,
            "include_archived_work": self.allow_archive,
            "include_deleted_work": self.allow_deleted,
            "include_ancestors": self.expansion.ancestor_depth > 0,
            "maximum_ancestor_distance": self.expansion.ancestor_depth,
            "maximum_descendant_distance": self.expansion.descendant_depth,
        }
        page = applicable_in_view(
            self.repo,
            self.scope,
            self.target.id,
            query,
            kind=_KNOWLEDGE[section],
            project=self.expansion.project,
            accepted_only=section is Section.DECISIONS,
        )
        resolved = (
            DiscoveryView(self.repo, self.scope, DiscoveryVisibility.INCLUDE_ARCHIVED)
            if section is Section.DECISIONS
            else self.view
        )
        return self._result(
            [
                self._entry(
                    value,
                    ResourceRef(ResourceKind.KNOWLEDGE_RECORD, value.record.id),
                    view=resolved,
                )
                for value in page.items
            ],
            limit,
            offset,
            page.has_more,
        )

    def _outcomes(self, section: Section, limit: int, offset: int) -> SectionPlan:
        if section is Section.CRITERIA:
            page = self.repo.list_criteria(
                self.scope,
                self.target.id,
                CriterionQuery(limit=max(limit, 1), offset=offset),
            )
            return self._result(
                [
                    self._entry(
                        value, ResourceRef(ResourceKind.ACCEPTANCE_CRITERION, value.id)
                    )
                    for value in page.items
                ],
                limit,
                offset,
                page.has_more,
            )
        if section is Section.RESULTS:
            revision = (
                None
                if self.repo.allows_history
                else require_work_item(
                    self.repo, self.scope, self.target.id
                ).definition_revision
            )
            results = self.repo.list_work_results(
                self.scope,
                self.target.id,
                revision,
                PageQuery(limit=max(limit, 1), offset=offset),
            )
            return self._result(
                [
                    self._entry(value, ResourceRef(ResourceKind.WORK_RESULT, value.id))
                    for value in results.items
                ],
                limit,
                offset,
                results.has_more,
            )
        query: OutcomeContextQueryInput = {
            "limit": max(1, limit),
            "offset": max(0, offset - 1) if section is Section.ASSESSMENTS else offset,
            "include_archived": self.allow_archive,
            "include_deleted": self.allow_deleted,
        }
        report = self.reader.get_work_outcome_context(self.scope, self.target.id, query)
        if section is Section.EVIDENCE:
            return self._result(
                [
                    self._entry(
                        value, ResourceRef(ResourceKind.EVIDENCE, value.evidence.id)
                    )
                    for value in report.applicable_evidence.items
                ],
                limit,
                offset,
                report.applicable_evidence.has_more,
            )
        if section is Section.ASSESSMENTS:
            entries: list[ContextEntry] = []
            latest = report.outcome_assessment
            stale = report.stale_outcome_assessment
            primary = latest or (stale.assessment if stale is not None else None)
            ref = (
                ResourceRef(ResourceKind.OUTCOME_ASSESSMENT, primary.id)
                if primary is not None
                else None
            )
            if ref is not None and self.view.visible(ref):
                if not offset:
                    entries.append(self._entry(latest or stale, ref))
            elif offset and not self.repo.allows_history:
                report = self.reader.get_work_outcome_context(
                    self.scope, self.target.id, {**query, "offset": offset}
                )
            entries.extend(
                self._entry(
                    value,
                    ResourceRef(ResourceKind.CRITERION_ASSESSMENT, value.assessment.id),
                )
                for value in report.criterion_assessments.items
            )
            return self._result(
                entries, limit, offset, report.criterion_assessments.has_more
            )
        if section is Section.ACCEPTANCE:
            acceptance = report.acceptance
            if (
                not self.repo.allows_history
                and acceptance.state is AcceptanceState.STALE
            ):
                acceptance = replace(acceptance, record=None, diagnostics=())
            record = acceptance.record
            ref = (
                ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, record.id)
                if record is not None
                else None
            )
            return self._result(
                [self._entry(acceptance, ref)] if not offset else [],
                limit,
                offset,
                bool(
                    record
                    and record.exception
                    and record.exception.diagnostics_truncated
                ),
            )
        definition_revision = report.current_baseline.definition_revision
        baseline = self.repo.history_revision_number(
            self.scope,
            self.target,
            RevisionKind.WORK_DEFINITION,
            definition_revision,
        )
        return self._result(
            [
                self._entry(
                    {
                        "verification": structured_document(report.verification),
                        "definition_revision": definition_revision,
                        "definition_baseline_id": str(baseline.id)
                        if baseline
                        else None,
                        "baseline_criteria_total": report.baseline_criteria_total,
                        "dependency_inconsistent": report.dependency_inconsistent,
                    }
                )
            ]
            if not offset
            else [],
            limit,
            offset,
            report.verification.diagnostics_truncated,
        )

    def _historical(self, limit: int, offset: int) -> SectionPlan:
        anchor = self.expansion.historical_anchor
        if anchor is None:
            return SectionPlan(
                (),
                limit,
                offset,
                unavailable=True,
                unavailable_reason="historical_anchor_required",
            )
        report = historical_in_view(
            self.reader,
            self.view,
            self.target,
            {**anchor, "limit": 100, "offset": 0},
            self.expansion.include_later,
        )
        entries = [
            self._entry(
                {
                    "state": structured_document(report.state)
                    if report.state is not None
                    else None,
                    "immutable_record": structured_document(report.immutable_record)
                    if report.immutable_record is not None
                    else None,
                    "definition_baseline": structured_document(
                        report.definition_baseline
                    )
                    if report.definition_baseline is not None
                    else None,
                    "coverage_missing": report.coverage_missing,
                    "baseline_criteria_total": report.baseline_criteria_total,
                }
            )
        ]
        entries.extend(
            self._entry(value, value.link.target) for value in report.known_related
        )
        entries.extend(
            ContextEntry(
                redact_context(
                    self.view, {"later": True, "record": structured_document(value)}
                ),
                value.link.target,
                retain_version=True,
            )
            for value in report.later_related
        )
        entries.extend(
            self._entry(value, ResourceRef(ResourceKind.ACTIVITY_EVENT, value.id))
            for value in report.activity.items
        )
        remaining = entries[offset:]
        return SectionPlan(
            tuple(remaining[:limit]),
            limit,
            offset,
            len(remaining) > limit,
            boundary_reason="historical_source_limit" if report.truncated else None,
        )

    def _history(self, section: Section, limit: int, offset: int) -> SectionPlan:
        terms = HistoryQuery(limit=max(limit, 1), offset=offset)
        if section is Section.RECENT_ACTIVITY:
            activity = self.repo.history_activity(
                self.scope,
                HistoryQuery(limit=MAX_CANDIDATES),
                (self.target,),
                touched=True,
            )
            records = [
                self._entry(value, ResourceRef(ResourceKind.ACTIVITY_EVENT, value.id))
                for value in activity.items
                if self.view.visible(value.target)
            ][offset:]
            return SectionPlan(
                tuple(records[:limit]),
                limit,
                offset,
                len(records) > limit,
                boundary_reason="activity_source_limit" if activity.has_more else None,
            )
        kind = (
            RevisionKind.WORK_DEFINITION
            if section is Section.DEFINITION_CHANGES
            else None
        )
        page = self.repo.history_revisions(
            self.scope,
            self.target,
            HistoryQuery(
                limit=terms.limit,
                offset=max(0, offset - int(section is Section.HISTORY)),
                revision_kind=kind,
            ),
        )
        records = [
            self._entry(value, ResourceRef(ResourceKind.REVISION, value.id))
            for value in page.items
        ]
        if section is Section.HISTORY and not offset:
            records.insert(
                0, self._entry(coverage_for(self.repo, self.scope, self.target))
            )
        return self._result(records, limit, offset, page.has_more)

    def critical(
        self, offset: int
    ) -> tuple[
        tuple[ContextDiagnostic, ...], tuple[ContextDiagnostic, ...], bool, bool
    ]:
        if not self.is_work:
            return (), (), False, False
        item = require_work_item(self.repo, self.scope, self.target.id)
        dependency = self.repo.dependency_counts(
            self.scope, item.id, available_only=not self.allow_archive
        )
        outcome = work_outcome_state(self.repo, item)
        summary: list[ContextDiagnostic] = []
        details: list[ContextDiagnostic] = []
        if not dependency.ready:
            summary.append(
                ContextDiagnostic(
                    "work_blocked",
                    "Canonical dependency readiness reports unresolved blockers.",
                    True,
                )
            )
            for blocker in self._visible_blockers():
                target = (
                    ResourceRef(ResourceKind.WORK_BLOCKER, blocker.explicit_blocker_id)
                    if blocker.explicit_blocker_id
                    else ResourceRef(ResourceKind.WORK_ITEM, blocker.prerequisite_id)
                    if blocker.prerequisite_id
                    else None
                )
                details.append(
                    ContextDiagnostic(
                        blocker.reason_code.value, "Unresolved blocker.", True, target
                    )
                )
        if outcome.verification.unsatisfied_required_count:
            summary.append(
                ContextDiagnostic(
                    "required_criteria_failed",
                    "A current required criterion is unsatisfied.",
                    True,
                )
            )
            required = {
                value.criterion_id
                for value in outcome.baseline.criteria
                if value.required
            }
            for issue in outcome.verification.diagnostics:
                if (
                    issue.kind is DiagnosticKind.CRITERION_UNSATISFIED
                    and issue.criterion_id is not None
                    and issue.criterion_id in required
                ):
                    target = ResourceRef(
                        ResourceKind.ACCEPTANCE_CRITERION, issue.criterion_id
                    )
                    details.append(
                        ContextDiagnostic(
                            issue.kind.value,
                            "Required criterion is unsatisfied.",
                            True,
                            target,
                        )
                    )
        if outcome.outstanding_exception:
            summary.append(
                ContextDiagnostic(
                    "acceptance_exception",
                    "An acceptance decision records unresolved verification.",
                    True,
                )
            )
        if self._blocker_source_limited:
            summary.append(
                ContextDiagnostic(
                    "blocker_source_limit",
                    "The bounded read could not inspect every blocker.",
                    True,
                )
            )
        return (
            tuple(summary),
            tuple(details[offset : offset + 100]),
            len(details) > offset + 100,
            self._blocker_source_limited,
        )
