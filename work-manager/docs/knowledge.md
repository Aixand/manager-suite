# Record decisions and work knowledge

Use an architecture decision record (ADR) to preserve a choice and its rationale
alongside the task that implements it.

```python
from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Implement persistence"})
    proposal = manager.create_adr(
        {
            "title": "Adopt SQLAlchemy",
            "scope": {"kind": "work_item", "resource_id": work.id},
            "details": {
                "decision": "Use SQLAlchemy for persistence.",
                "rationale": "Share relational constraints and transaction conventions.",
            },
        }
    )
    adopted = manager.accept_decision(scope, proposal.id, proposal.version)
    print(manager.render_adr_markdown(scope, adopted.id))
    print(manager.get_accepted_decision_snapshot(scope, adopted.id).revision.snapshot)
```

## Choose a scope

- Put explanations that describe a work item in its Markdown description, intent, or
  expected outcome. Use independent documents, notes, findings, assumptions, risks, or
  decisions when the information needs its own identity. Independent knowledge can be
  added to completed or cancelled work.
- A record has one primary scope. The default is the workspace. Work item, collection,
  and external locator scopes are also supported. Work-item ancestry and direct
  collection membership contribute context. `match_external_references=True` and
  `include_nested_collections=True` opt into additional matching.
  `get_work_knowledge_context` and `get_project_knowledge_context` return bounded pages
  with applicability reasons and truncation flags.
- Knowledge links use the existing relationship API with a `knowledge_record` source.
  Use `documents` for document-to-work links and `informs` for decisions or findings
  that inform work. Use `applies_to` for applicability, `produced_by` for origin, and
  `relates_to` for general associations. Two knowledge records can use symmetric
  `relates_to`. Links remain queryable after removal. Restoring a removed knowledge link
  requires its relationship version.

## Preserve decisions and findings

- Decision proposals can be incomplete. Acceptance requires a decision statement and
  rationale and records the immutable content revision. Rejection and reopening require
  reasons. Use `supersede_decision` with both versions and a reason to replace an
  accepted decision within the same primary scope. Archived accepted decisions still
  appear in current applicability until superseded. Decision acceptance records intent
  independently of implementation work.
- Findings keep discovery provenance. `create_work_from_finding` explicitly creates
  independent follow-up work. Assumption assessments and risk status changes have
  recorded attribution. Review dates are informational, and mitigation work uses
  explicit relationships.

## Record references

- Reference operations record locators, revisions, and optional hashes. Work references
  participate in work definition protection, and references in accepted decisions remain
  part of the immutable snapshot. `export_knowledge_record`,
  `export_accepted_decision_snapshot`, and the context export helpers provide validated
  JSON-compatible documents.
- Knowledge create, update, link, and archive batches are atomic. Creation batches
  accept an idempotency key and report a failed entry by its zero-based index.
