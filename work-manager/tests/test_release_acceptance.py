from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from uuid import uuid4

import pytest

from work_manager import ErrorCode, WorkManagerError, open_work_manager
from work_manager.core.shared import ResourceKind, ResourceRef


def test_inactive_work_type_leaves_classification_unchanged(tmp_path: Path) -> None:
    database = tmp_path / "classification.sqlite"
    with open_work_manager(database) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        captured = manager.quick_capture({"content": "Classify this item"})
        retired = manager.resolve_work_type_by_key(scope, "bug")
        before = manager.list_activity(scope)
    with closing(connect(database)) as raw:
        raw.execute("UPDATE work_types SET active=0 WHERE id=?", (retired.id.hex,))
        raw.commit()
    with open_work_manager(database) as manager:
        for candidate, expected in (
            (uuid4(), ErrorCode.WORK_TYPE_NOT_FOUND),
            (retired.id, ErrorCode.WORK_TYPE_INACTIVE),
        ):
            with pytest.raises(WorkManagerError) as failure:
                manager.classify_work_item(
                    scope, captured.id, candidate, captured.version
                )
            assert failure.value.code is expected
        assert manager.get_work_item(scope, captured.id) == captured
        assert manager.list_activity(scope) == before


def test_workspace_restoration_preserves_original_revision_and_advances_version(
    tmp_path: Path,
) -> None:
    with open_work_manager(tmp_path / "history.sqlite") as manager:
        manager.initialize_storage()
        workspace = manager.create_workspace(
            {
                "name": "Workspace before",
                "description": "Original",
                "metadata": {"flag": True},
            }
        )
        scope = workspace.id
        original_defaults = manager.get_workspace_defaults(scope)
        ref = ResourceRef(ResourceKind.WORKSPACE, scope)
        source = manager.get_resource_revision(scope, ref, workspace.version)
        changed = manager.update_workspace(
            scope,
            {"name": "Workspace after", "description": "Changed", "metadata": {}},
            workspace.version,
        )
        with pytest.raises(WorkManagerError) as stale:
            manager.restore_resource_revision(
                scope,
                ref,
                {
                    "source_revision_id": source.id,
                    "expected_version": workspace.version,
                    "reason": "Restore outdated description",
                },
            )
        assert stale.value.code is ErrorCode.VERSION_CONFLICT
        assert manager.get_workspace(scope) == changed
        restored_from = manager.restore_resource_revision(
            scope,
            ref,
            {
                "source_revision_id": source.id,
                "expected_version": changed.version,
                "reason": "Restore original description",
            },
        )
        restored = manager.get_workspace(scope)
        assert restored.version == changed.version + 1
        assert (
            restored.name == workspace.name
            and restored.description == workspace.description
        )
        assert restored.metadata == workspace.metadata
        assert manager.get_workspace_defaults(scope) == original_defaults
        assert manager.get_revision(scope, source.id) == source
        assert restored_from.restored_from_revision_id == source.id
        assert manager.check_history_integrity(scope).valid
