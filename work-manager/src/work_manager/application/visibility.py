"""Shared visibility mode and bounded list inputs for reports and events."""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from work_manager.application.validation import Identifier

ID = TypeAdapter(Identifier)
LIMIT = TypeAdapter(Annotated[int, Field(ge=1, le=100)])
VisibilityInput = Literal["available", "include_archived", "historical"]
VISIBILITY = TypeAdapter(VisibilityInput)
