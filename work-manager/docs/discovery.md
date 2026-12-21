# Discover work and assemble context

Find ready work by label, search for an exact phrase and collect implementation context for one result.

```python
from work_manager import open_work_manager
from work_manager.application import QuerySpecInput, export_context_package

with open_work_manager(":memory:") as manager:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Review the release checklist"})
    release = manager.create_label(scope, {"name": "Release"})
    manager.attach_label(scope, release.id, {"kind": "work_item", "id": work.id})

    query: QuerySpecInput = {
        "grammar_version": 1,
        "family": "work_item",
        "where": {
            "all": [
                {"field": "labels", "op": "has_all", "value": ["release"]},
                {"field": "ready", "op": "eq", "value": True},
            ]
        },
        "sort": [{"field": "priority", "direction": "desc"}],
    }
    page = manager.query_resources(scope, query, page_size=10)
    total = manager.count_resources(scope, query)
    hits = manager.search_resources(
        scope, '"release checklist"', ["work_item", "knowledge_record"]
    )
    package = manager.get_work_context(
        scope,
        work.id,
        {"profile": "implementation", "include": ["recent_activity"]},
    )
    print(
        total,
        page.items[0].target,
        hits.total,
        export_context_package(package)["manifest"],
    )
```

## Choose fields and visibility

- Call `get_query_capabilities()` for the field registry, types, permitted operators,
  and limits. `all` matches when empty and `any` matches nothing when empty. Comparison
  predicates on nullable fields evaluate false when the value is null. Use `is_null` to
  select nulls. Metadata accepts bounded object-key segments and distinguishes absent
  members, explicit nulls, integers, decimals, strings, and Booleans.
- Availability defaults to live work. Request `include_archived` to include archives or
  `historical` to include deleted records. Workspace and visibility checks apply before
  disclosure. Label keys use Unicode compatibility normalization and case folding. They
  replace spaces and underscores with hyphens then require ASCII letters, digits, and
  hyphens. Updating a display name preserves its key. Detach preserves the association
  identity and removes it from active label filters.

## Page through results and search text

- Structured pages use a stable UUID tie-breaker. The same query and cursor resume with
  the original evaluation time. A relevant workspace write invalidates the cursor and
  returns `STALE_CURSOR`. Restart the query to obtain the latest committed state. A
  read-cut token identifies the committed boundary used for a response. Historical state
  is available through explicit history operations.
- Search uses SQLite FTS5 with diacritic-insensitive Unicode tokenization, ordinary
  terms, and quoted phrases. Terms and phrases are combined with AND. Ranking prefers
  exact titles and title matches, then summary matches and the number of matched fields.
  Use per-family structured filters for scope. Opt in explicitly to text search of
  recorded revisions. Call `check_search_index_integrity` or `rebuild_search_index` for
  derived-index maintenance.
- Aggregation covers every matching resource within the exact evaluation limits. It
  reports the count of known and missing numbers. Null is a group of its own, and a work
  item with multiple labels or assignees can belong to several groups. The unique
  resource count is reported separately.

## Control context size

- Built-in context profiles are `minimal`, `planning`, `implementation`, `review`,
  `handover`, and `historical`. `get_context_profile` lists the default sections and
  expansion sizes. Explicit includes add sections and exclusions remove profile
  defaults. Historical context requires a resource version, definition revision, content
  revision, or timestamp. Set `include_later` to include explicitly identified later
  records.
- A context manifest distinguishes `complete`, `partial`, `omitted`, and `unavailable`
  sections, including uncovered history and critical diagnostics. Bound resources,
  relationships, depth, section sizes, or total bytes through `budget`. Use
  `serialize_context_package` for the exact UTF-8 encoding used by the byte budget.
  Section offsets and critical offsets request further context in a new read
  transaction.
