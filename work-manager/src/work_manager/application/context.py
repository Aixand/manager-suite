"""Configuration shared by the facade. Services receive only what they use."""

from typing import Annotated

from pydantic import Field, TypeAdapter

from work_manager.application.ports import Storage
from work_manager.application.validation import validate

_BATCH_LIMIT = TypeAdapter(Annotated[int, Field(ge=1)])
DEFAULT_MAX_BATCH_SIZE = 100


class ServiceContext:
    def __init__(
        self, storage: Storage, *, max_batch_size: int = DEFAULT_MAX_BATCH_SIZE
    ) -> None:
        self.storage = storage
        self.max_batch_size = validate(_BATCH_LIMIT, max_batch_size)
