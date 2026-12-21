import sys

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import TypeAdapter

from work_manager.application import CreateWorkItem, ErrorCode, WorkManagerError
from work_manager.application.validation import validate
from work_manager.core.shared import Title, new_id

_ITEM = TypeAdapter(CreateWorkItem)


@given(st.text())
@example("\x1c")
@example("  capture me \n")
def test_title_normalization(value: str) -> None:
    normalized = value.strip()
    if normalized and "\x00" not in value:
        assert (
            Title(value).value
            == validate(_ITEM, {"title": value})["title"]
            == normalized
        )
    else:
        with pytest.raises(WorkManagerError) as exc:
            validate(_ITEM, {"title": value})
        assert exc.value.code is ErrorCode.VALIDATION_ERROR
        if not normalized:
            with pytest.raises(ValueError, match="contain text"):
                Title(value)


def test_generated_identity() -> None:
    ids = {new_id() for _ in range(200)}
    assert len(ids) == 200
    assert {identifier.version for identifier in ids} == {
        7 if sys.version_info >= (3, 14) else 4
    }
