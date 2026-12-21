"""Check a release dependency in a temporary Work Manager installation."""

from pathlib import Path
from tempfile import TemporaryDirectory

from work_manager import open_work_manager


def main() -> None:
    with TemporaryDirectory() as directory:
        database = Path(directory) / "release.db"
        with open_work_manager(database) as manager:
            workspace = manager.initialize_storage().defaults.workspace_id
            review = manager.create_work_item({"title": "Review release notes"})
            publish = manager.create_work_item({"title": "Publish release notes"})
            manager.add_dependency(workspace, publish.id, review.id)
            before = manager.get_dependency_readiness(workspace, publish.id)
            assert not before.ready and before.unsatisfied_count == 1
            print(f"Before review: {before.total_blockers} blocker")

            manager.complete_work_item(workspace, review.id, review.version)

        with open_work_manager(database) as manager:
            after = manager.get_dependency_readiness(workspace, publish.id)
            assert after.ready
            actionable = manager.list_actionable_work(workspace)
            assert [item.id for item in actionable.items] == [publish.id]
            print(f"Ready: {actionable.items[0].title.value}")


if __name__ == "__main__":
    main()
