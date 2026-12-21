"""OpenAPI descriptions for the registered REST operations."""

from fastapi.routing import APIRoute

DESCRIPTION = """\
## Authentication and workspace access

Send an installation-issued Work Manager bearer credential in `Authorization`.
Workspace paths identify the scope of the request. The credential's current
grant determines its capabilities and the actor attributed to mutations.
Historical reads, package transfer, and event consumption may require separate
capabilities. The health and version routes are public.

## Versions, retries, and pagination

Send the strong `ETag` from a resource read as `If-Match` for supported
mutations. Some commands accept an `expected_version` body field. When supplying
both, use the same version. Definition and content revisions identify
semantic changes independently of resource versions.

Use `Idempotency-Key` on operations that declare it. Reuse the key only for
the same logical request. Offset pages include `total` and `has_more`. Discovery
uses its versioned grammar and opaque cursors tied to a query and read cut.
Pass the same query on continuation. A changed read cut returns `STALE_CURSOR`.

## Transfer and events

Transfer packages use the versioned JSON manifest and integrity digest.
Validate or preview a package before applying it to its destination workspace.
Preview does not commit imported data. Polling returns committed events in
order. Acknowledge a delivered batch to advance the durable subscription
position. Unacknowledged events can be delivered again.

## Limits and errors

Requests with bodies use a JSON media type. By default, JSON bodies and import
or export packages are limited to 32 MiB, result pages and bulk commands to 100,
and structured context to 64 KiB. The server can apply lower limits. The default
request deadline is 30 seconds and the default concurrency limit is eight.
The query capabilities operation lists grammar and evaluation limits.
Application failures include a stable error code, structured details, a request
ID, and retryability.\
"""

_GENERIC = frozenset(
    {"change", "clear", "context", "execute", "get", "preview", "queue"}
)
_ACRONYMS = frozenset({"adr", "api", "id", "mcp", "url"})
_DESCRIPTIONS = {
    "get_liveness": "Check whether the REST process can serve a request.",
    "get_readiness": "Check that the configured database can serve requests.",
    "get_interface_version": "Read the HTTP contract and installed package versions.",
    "list_workspaces": "List workspaces available to the authenticated principal.",
    "create_workspace": "Create a workspace and grant its administrator access.",
    "get_work_item": "Read a work item with its resource and definition versions.",
    "archive_work_item": "Archive a work item and hide its branch from ordinary reads.",
}


def describe_operation(route: APIRoute) -> None:
    identifier = route.operation_id
    if identifier is None:
        return
    tokens = identifier.split("_")
    name = " ".join(token.upper() if token in _ACRONYMS else token for token in tokens)
    title = name[0].upper() + name[1:]
    if route.summary is None or route.summary.lower() in _GENERIC:
        route.summary = title
    if route.description:
        return

    description = [_DESCRIPTIONS.get(identifier, f"{title}.")]
    if identifier.startswith("preview_"):
        description.append("Returns an estimate or plan without applying changes.")
    if {"limit", "offset"}.issubset(
        field.alias for field in route.dependant.query_params
    ):
        description.append("Use `limit` and `offset` to page through the result.")
    headers = {field.alias.lower() for field in route.dependant.header_params}
    if "if-match" in headers:
        description.append("Use `If-Match` to check the current resource version.")
    if "idempotency-key" in headers:
        description.append("Supply `Idempotency-Key` to retry the same command safely.")
    if "{workspace_id}" in route.path:
        description.append("Workspace access is checked against the current grant.")
    route.description = " ".join(description)
