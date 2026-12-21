from collections.abc import Generator
from pathlib import Path

import pytest

from work_manager import WorkManager, open_work_manager


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return tmp_path / "work-manager.db"


@pytest.fixture
def manager(database: Path) -> Generator[WorkManager, None, None]:
    with open_work_manager(database) as service:
        service.initialize_storage()
        yield service
