from dataclasses import dataclass, field

from work_manager.core.discovery import QueryReadCut
from work_manager.core.shared import JsonObject, ResourceRef, empty_metadata


@dataclass(frozen=True, slots=True)
class DocumentationExport:
    title: str
    subject: ResourceRef
    filename: str
    markdown: str
    data: JsonObject = field(default_factory=empty_metadata)
    read_cut: QueryReadCut | None = None
    truncated: bool = False
    csv: str | None = None
