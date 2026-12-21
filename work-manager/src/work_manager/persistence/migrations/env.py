from alembic import context
from sqlalchemy.engine import Connection

from work_manager.config import database_url
from work_manager.persistence.database import create_database_engine
from work_manager.persistence.models import Base
from work_manager.persistence.search_schema import FTS_TABLES


def _include_name(name: str | None, type_: str, _parents: object) -> bool:
    return type_ != "table" or name not in FTS_TABLES


def _run_online(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        transactional_ddl=True,
        include_name=_include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations() -> None:
    configured = context.config.attributes.get("connection")
    if isinstance(configured, Connection):
        _run_online(configured)
        return

    url = database_url()
    if context.is_offline_mode():
        context.configure(
            url=url,
            target_metadata=Base.metadata,
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
            transactional_ddl=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_database_engine(url)
    try:
        with (
            engine.connect().execution_options(work_manager_write=True) as connection,
            connection.begin(),
        ):
            _run_online(connection)
    finally:
        engine.dispose()


run_migrations()
