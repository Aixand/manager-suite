from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Projection:
    family: str
    table: str
    columns: dict[str, str]
    version: str = "version"


# The revision 0012 contract is kept here so the migration, triggers, rebuild,
# and integrity check use identical lexical projections.
TEXT_COLUMNS = (
    "title",
    "summary",
    "description",
    "content",
    "intent",
    "expected_outcome",
    "original_content",
    "decision",
    "rationale",
    "observation",
    "statement",
)
PROJECTIONS = (
    Projection(
        "work_item",
        "work_items",
        {
            "title": "title",
            "description": "description",
            "intent": "intent",
            "expected_outcome": "expected_outcome",
            "original_content": "json_extract(provenance, '$.original_content')",
        },
    ),
    Projection(
        "knowledge_record",
        "knowledge_records",
        {
            "title": "title",
            "summary": "summary",
            "content": "body",
            "decision": "json_extract(details, '$.decision')",
            "rationale": "json_extract(details, '$.rationale')",
            "observation": "json_extract(details, '$.observation')",
            "statement": "json_extract(details, '$.statement')",
        },
    ),
    Projection(
        "collection", "collections", {"title": "name", "description": "description"}
    ),
    Projection(
        "acceptance_criterion",
        "acceptance_criteria",
        {"title": "title", "description": "description"},
    ),
    Projection(
        "work_result",
        "work_results",
        {"summary": "summary", "content": "details"},
        "NULL",
    ),
    Projection(
        "evidence",
        "evidence",
        {"title": "title", "summary": "summary", "content": "content"},
    ),
    Projection("actor", "actors", {"title": "name", "description": "description"}),
    Projection("label", "labels", {"title": "name", "description": "description"}),
)
INDEX_FIELDS = ("workspace", "family", "identity", "resource_version", *TEXT_COLUMNS)
INDEX_COLUMNS = ", ".join(INDEX_FIELDS)
FTS_TABLES = frozenset(
    {
        "discovery_fts",
        "discovery_fts_config",
        "discovery_fts_content",
        "discovery_fts_data",
        "discovery_fts_docsize",
        "discovery_fts_idx",
    }
)


def projection_select(value: Projection) -> str:
    parts = [
        "workspace_id AS workspace",
        f"'{value.family}' AS family",
        "id AS identity",
        f"{value.version} AS resource_version",
    ]
    for field in TEXT_COLUMNS:
        source = value.columns.get(field)
        parts.append(
            f"coalesce({source}, '') AS {field}"
            if source is not None
            else f"'' AS {field}"
        )
    return f"SELECT {', '.join(parts)} FROM {value.table}"
