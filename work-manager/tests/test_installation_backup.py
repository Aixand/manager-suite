from pathlib import Path

import pytest

from work_manager import (
    ErrorCode,
    InstallationAdmin,
    WorkManager,
    WorkManagerError,
    open_work_manager,
)


def test_backup_recovery_preserves_history_and_durable_positions(
    manager: WorkManager, database: Path, tmp_path: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    consumer = manager.create_event_subscription(scope, "Recovery")
    first = manager.create_work_item({"title": "First"})
    batch = manager.poll_event_subscription(scope, consumer.id)
    assert batch.acknowledgement is not None
    manager.acknowledge_event_batch(scope, consumer.id, batch.acknowledgement)
    second = manager.create_work_item({"title": "Second"})
    pending = manager.poll_event_subscription(scope, consumer.id)
    assert pending.acknowledgement is not None
    old_boundary = manager.get_event_stream_boundaries(scope)

    admin = InstallationAdmin(database)
    backup = tmp_path / "backup"
    manifest = admin.create_backup(backup)
    assert admin.inspect_backup(backup) == manifest
    assert admin.validate_backup(backup).event_count == 3
    assert manifest.stream_generation == old_boundary.stream_generation
    later = manager.create_work_item({"title": "After the backup"})
    manager.acknowledge_event_batch(scope, consumer.id, pending.acknowledgement)

    restored = tmp_path / "restored.db"
    receipt = admin.restore_backup(backup, restored)
    assert receipt.restored_stream_generation != manifest.stream_generation
    with open_work_manager(restored) as recovery:
        assert recovery.get_work_item(scope, first.id) == first
        assert recovery.get_work_item(scope, second.id) == second
        assert recovery.check_history_integrity(scope).valid
        assert recovery.list_work_items(scope).total == 2
        redelivery = recovery.poll_event_subscription(scope, consumer.id)
        assert redelivery.events == pending.events
        assert recovery.get_subscription_position(scope, consumer.id).version == 2
        with pytest.raises(WorkManagerError) as incompatible:
            recovery.acknowledge_event_batch(
                scope, consumer.id, pending.acknowledgement
            )
        assert incompatible.value.code is ErrorCode.EVENT_STREAM_GENERATION_MISMATCH
        assert (
            recovery.get_event_stream_boundaries(scope).stream_generation
            == receipt.restored_stream_generation
        )
    assert manager.get_work_item(scope, later.id) == later
    with pytest.raises(WorkManagerError) as exists:
        admin.restore_backup(backup, database)
    assert exists.value.code is ErrorCode.RECOVERY_TARGET_UNAVAILABLE


def test_backup_integrity_and_compatibility_errors_leave_target_absent(
    manager: WorkManager, database: Path, tmp_path: Path
) -> None:
    manager.create_work_item({"title": "Existing"})
    admin = InstallationAdmin(database)
    package = tmp_path / "backup"
    manifest = admin.create_backup(package)
    manifest_path = package / "manifest.json"
    manifest_path.write_text(
        manifest.model_copy(update={"migration_revision": "9999"}).model_dump_json()
    )
    with pytest.raises(WorkManagerError) as unsupported:
        admin.validate_backup(package)
    assert unsupported.value.code is ErrorCode.BACKUP_VERSION_UNSUPPORTED

    manifest_path.write_text(manifest.model_dump_json())
    with (package / manifest.database_file).open("ab") as artifact:
        artifact.write(b"unexpected bytes")
    with pytest.raises(WorkManagerError) as corrupted:
        admin.validate_backup(package)
    assert corrupted.value.code is ErrorCode.BACKUP_INTEGRITY_ERROR
    target = tmp_path / "restore.db"
    with pytest.raises(WorkManagerError):
        admin.restore_backup(package, target)
    assert not target.exists()
