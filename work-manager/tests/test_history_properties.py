from hypothesis import given
from hypothesis import strategies as st

from work_manager.core.history import (
    ChangeOperation,
    diff_documents,
    field_change_document,
    read_field_changes,
)
from work_manager.core.shared import JsonObject

_scalars = st.none() | st.booleans() | st.integers() | st.text(max_size=12)
_leaf = _scalars | st.lists(_scalars, max_size=4)
_documents = st.dictionaries(
    st.text(alphabet="abc/~", max_size=5),
    _leaf | st.dictionaries(st.text(max_size=4), _leaf, max_size=4),
    max_size=5,
)


@given(_documents, _documents)
def test_change_sets_reverse_and_keep_machine_readable_values(
    before: JsonObject,
    after: JsonObject,
) -> None:
    forward = diff_documents(before, after)
    reverse = {change.path: change for change in diff_documents(after, before)}
    assert len(forward) == len(reverse)
    assert (
        read_field_changes([field_change_document(value) for value in forward])
        == forward
    )
    for change in forward:
        inverse = reverse[change.path]
        assert inverse.new_value == change.previous_value
        assert inverse.previous_value == change.new_value
        assert (
            inverse.operation
            is {
                ChangeOperation.ADD: ChangeOperation.REMOVE,
                ChangeOperation.REMOVE: ChangeOperation.ADD,
                ChangeOperation.REPLACE: ChangeOperation.REPLACE,
            }[change.operation]
        )
    assert diff_documents(before, dict(reversed(tuple(before.items())))) == ()
    assert (
        diff_documents(
            dict(reversed(tuple(before.items()))), dict(reversed(tuple(after.items())))
        )
        == forward
    )


def test_integral_representations_match_and_booleans_remain_distinct() -> None:
    assert not diff_documents({"n": [1]}, {"n": [1.0]})
    assert len(diff_documents({"n": True}, {"n": 1})) == 1
